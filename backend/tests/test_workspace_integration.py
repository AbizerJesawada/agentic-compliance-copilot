import asyncio
import importlib.util
import json
import os
import shutil
import unittest
from contextlib import chdir, contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import chromadb
import httpx
from fastapi.testclient import TestClient
from concurrent.futures import ThreadPoolExecutor

from app.main import app
from app.core import workspace_store
from app.services import audit_trail, auth, control_discovery, control_review, document_registry, vector_store


class WorkspaceIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(workspace_store, "DATABASE_PATH", self.directory / "state.sqlite3"))
        self.enterContext(patch.object(control_review, "REVIEW_QUEUE_FILE", self.directory / "legacy-controls.json"))
        self.enterContext(patch.object(audit_trail, "AUDIT_FILE", self.directory / "legacy-audit.json"))
        self.enterContext(patch.object(auth, "USERS_FILE", self.directory / "users.json"))
        self.enterContext(patch.object(
            document_registry, "REGISTRY_FILE", self.directory / "documents.json",
        ))
        self.enterContext(patch("app.api.documents.log_action"))
        auth.save_users([
            {
                "username": username,
                "role": role,
                "password_hash": auth.hash_password("integration-test-password"),
            }
            for username, role in (("alice", "analyst"), ("robin", "reviewer"))
        ])
        self.client = self.enterContext(TestClient(app))

    def test_investigation_http_permissions_and_export(self):
        from app.api import evidence_investigations

        text = self.directory / "offboarding.txt"
        text.write_text("All terminated accounts were disabled within 24 hours.", encoding="utf-8")
        sources = [{"id": "log", "original_filename": "offboarding.txt", "extracted_text_path": str(text)}]
        payload = {
            "claim": "All terminated accounts were disabled within 24 hours.",
            "period_start": "2026-04-01", "period_end": "2026-06-30",
            "sources": [{"document_id": "log", "observed_on": "2026-06-30"}],
        }
        self.assertEqual(self.client.post("/evidence-investigations", json=payload).status_code, 401)
        headers = self.login("alice")
        with patch.object(evidence_investigations, "list_documents", return_value=sources):
            response = self.client.post("/evidence-investigations", json=payload, headers=headers)
        self.assertEqual(response.status_code, 201, response.text)
        resource = "/evidence-investigations/" + response.json()["id"]
        disposition = {"decision": "more_evidence_needed", "note": "Obtain the full export."}
        self.assertEqual(self.client.post(resource + "/review", json=disposition, headers=headers).status_code, 403)
        reviewed = self.client.post(resource + "/review", json=disposition, headers=self.login("robin"))
        self.assertEqual(reviewed.status_code, 200, reviewed.text)
        export = self.client.get(resource + "/export", headers=headers)
        self.assertEqual(export.json()["decision"], "more_evidence_needed")
        self.assertIn("attachment", export.headers["content-disposition"])

    def test_monitor_worker_persists_retry_state_after_failure(self):
        from app.services import monitor_jobs

        with patch.object(monitor_jobs, "list_documents", side_effect=RuntimeError("offline")):
            with self.assertRaisesRegex(RuntimeError, "offline"):
                monitor_jobs.scan_due()
            self.assertFalse(monitor_jobs.scan_due())
        with workspace_store.transaction() as db:
            self.assertEqual(db.execute("SELECT failures,lease FROM monitor_scan").fetchone(), (1, None))
            db.execute("UPDATE monitor_scan SET due=''")
        self.assertTrue(monitor_jobs.scan_due())
        with workspace_store.transaction() as db:
            self.assertEqual(db.execute("SELECT failures FROM monitor_scan").fetchone()[0], 0)

    def test_index_recovery_uses_retained_chunks_and_is_idempotent(self):
        from app.api import documents

        alice, robin = self.login("alice"), self.login("robin")
        with (
            patch.object(documents, "UPLOAD_DIR", self.directory / "uploads"),
            patch.object(documents, "EXTRACTED_TEXT_DIR", self.directory / "text"),
            patch.object(documents, "CHUNKS_DIR", self.directory / "chunks"),
            patch.object(documents, "index_chunks_file", side_effect=RuntimeError("index offline")) as index,
        ):
            upload = self.client.post("/documents/upload", headers=alice, files={
                "file": ("policy.txt", "Access reviews take place every quarter.", "text/plain"),
            })
            self.assertEqual(upload.status_code, 200, upload.text)
            self.assertTrue(upload.json()["index_error"])
            document_id = upload.json()["document_id"]
            route = f"/documents/{document_id}/retry-index"
            self.assertEqual(self.client.post(route, headers=robin).status_code, 403)
            self.assertEqual(self.client.post(route, headers=alice).status_code, 503)
            index.side_effect = None
            index.return_value = {"indexed_count": 1}
            self.assertEqual(self.client.post(route, headers=alice).json()["indexed_count"], 1)
            self.assertEqual(self.client.post(route, headers=alice).json(), {"status": "indexed"})
            self.assertEqual(index.call_count, 3)
            self.assertEqual(document_registry.get_document(document_id)["status"], "indexed")
            self.assertEqual(audit_trail.list_audit_entries()[0]["action"], "document.index_recovered")

    def test_monitor_detects_drift_and_requires_new_evidence_to_close_remediation(self):
        from app.api import change_impact, control_monitoring, evidence_investigations
        from app.services import monitor_jobs

        today = datetime.now(timezone.utc).date().isoformat()
        analyst, reviewer = self.login("alice"), self.login("robin")
        fixture = []
        claim = "All terminated accounts were disabled within 24 hours."

        def investigate(identifier, body, decision):
            path = self.directory / f"{identifier}.txt"
            path.write_text(body, encoding="utf-8")
            fixture.append({"id": identifier, "original_filename": path.name, "extracted_text_path": str(path)})
            result = self.client.post("/evidence-investigations", json={
                "claim": claim, "period_start": today, "period_end": today,
                "sources": [{"document_id": identifier, "observed_on": today}],
            }, headers=analyst)
            self.assertEqual(result.status_code, 201, result.text)
            report_id = result.json()["id"]
            reviewed = self.client.post(f"/evidence-investigations/{report_id}/review", json={
                "decision": decision, "note": "Reviewed the offboarding record.",
            }, headers=reviewer)
            self.assertEqual(reviewed.status_code, 200, reviewed.text)
            return report_id

        with (
            patch.object(evidence_investigations, "list_documents", return_value=fixture),
            patch.object(control_monitoring, "list_documents", return_value=fixture),
            patch.object(monitor_jobs, "list_documents", return_value=fixture),
            patch.object(change_impact, "list_documents", return_value=fixture),
        ):
            original_body = "Terminated accounts were not disabled within 24 hours."
            baseline = investigate("original", original_body, "contradicted")
            for identifier, body in (
                ("old-rule", "Disable terminated accounts within 48 hours."),
                ("new-rule", "Disable terminated accounts within 24 hours."),
            ):
                source = self.directory / f"{identifier}.txt"
                source.write_text(body, encoding="utf-8")
                fixture.append({"id": identifier, "original_filename": source.name,
                                "extracted_text_path": str(source)})
            impact = self.client.post("/change-impact", json={
                "before_id": "old-rule", "after_id": "new-rule", "policy_ids": ["original"],
            }, headers=analyst)
            self.assertEqual(impact.status_code, 201, impact.text)
            impact_id = impact.json()["id"]
            fixture[0]["superseded_by"] = "replacement"
            self.assertEqual(self.client.get("/control-monitors", headers=analyst).status_code, 403)
            payload = {"control_name": "Offboarding", "investigation_id": baseline, "max_age_days": 30,
                       "impact_id": impact_id}
            created = self.client.post("/control-monitors", json=payload, headers=reviewer)
            self.assertEqual(created.status_code, 201, created.text)
            self.assertEqual(self.client.post("/control-monitors", json=payload, headers=reviewer).status_code, 409)
            monitor = self.client.get("/control-monitors", headers=reviewer).json()["monitors"][0]
            self.assertEqual(monitor["evidence_signals"][0]["signals"], ["superseded"])
            self.assertTrue(monitor_jobs.scan_due(interval_seconds=0))
            self.assertTrue(monitor_jobs.scan_due(interval_seconds=0))
            self.assertEqual(self.client.get("/control-monitors/alerts", headers=analyst).status_code, 403)
            alerts = self.client.get("/control-monitors/alerts", headers=reviewer).json()["alerts"]
            self.assertEqual({item["kind"] for item in alerts}, {"superseded", "regulatory_review_pending"})
            self.assertEqual(len(alerts), 2)
            decision = self.client.post(f"/change-impact/{impact_id}/review", json={
                "decision": "reviewed", "note": "Reviewed the requirement change.",
            }, headers=reviewer)
            self.assertEqual(decision.status_code, 200, decision.text)
            endpoint = f"/control-monitors/{monitor['id']}/remediation"
            opened = self.client.post(endpoint, json={"plan": "Repair the offboarding process.", "due_on": today},
                                      headers=reviewer)
            self.assertEqual(opened.status_code, 201, opened.text)
            verify = endpoint + "/" + opened.json()["id"] + "/verify"
            unchanged = investigate("copied", original_body, "supported")
            note = "Reviewed the latest operational export."
            rejected = self.client.post(verify, json={"investigation_id": unchanged, "note": note}, headers=reviewer)
            self.assertEqual(rejected.status_code, 422, rejected.text)
            fresh = investigate("replacement", claim + " The replacement export contains all records.", "supported")
            accepted = self.client.post(verify, json={"investigation_id": fresh, "note": note}, headers=reviewer)
            self.assertEqual(accepted.status_code, 200, accepted.text)
            updated = self.client.get("/control-monitors", headers=reviewer).json()["monitors"][0]
            self.assertEqual(updated["active_baseline_id"], fresh)
            self.assertEqual(updated["evidence_signals"], [])
            simulation = self.client.post(f"/control-monitors/{monitor['id']}/simulate", json={
                "effective_on": today, "max_age_days": 30, "retire_document_ids": ["replacement"],
            }, headers=reviewer)
            self.assertEqual(simulation.status_code, 200, simulation.text)
            self.assertEqual(simulation.json()["introduced"][0]["signals"], ["missing"])
            forecast = self.client.post(f"/control-monitors/{monitor['id']}/simulate", json={
                "effective_on": (datetime.now(timezone.utc).date() + timedelta(days=10)).isoformat(),
                "max_age_days": 5,
            }, headers=reviewer)
            self.assertEqual(forecast.status_code, 200, forecast.text)
            self.assertEqual(forecast.json()["current_policy"], [])
            self.assertEqual(forecast.json()["introduced"][0]["signals"], ["expired"])
            denied = self.client.post(f"/control-monitors/{monitor['id']}/simulate", json={
                "effective_on": today, "max_age_days": 30,
            }, headers=analyst)
            self.assertEqual(denied.status_code, 403)
            unchanged_monitor = self.client.get("/control-monitors", headers=reviewer).json()["monitors"][0]
            self.assertEqual(unchanged_monitor["evidence_signals"], [])
            self.assertTrue(monitor_jobs.scan_due(interval_seconds=0))
            self.assertEqual(self.client.get("/control-monitors/alerts", headers=reviewer).json()["alerts"], [])
            exported = self.client.get(f"/control-monitors/{monitor['id']}/audit-package", headers=reviewer)
            self.assertEqual(exported.status_code, 200, exported.text)
            package = exported.json()
            self.assertEqual(package["original_investigation"]["id"], baseline)
            self.assertEqual(package["active_investigation"]["id"], fresh)
            self.assertEqual(package["regulatory_impact"]["id"], impact_id)
            self.assertEqual(package["remediations"][0]["verification_id"], fresh)
            self.assertIsNotNone(package["alerts"][0]["resolved"])
            projected = self.client.get("/control-monitors?horizon_days=31", headers=reviewer).json()["monitors"][0]
            self.assertEqual(projected["forecast"][0]["document_id"], "replacement")
            self.assertEqual(audit_trail.list_audit_entries()[0]["action"], "remediation.verified")

    def login(self, username):
        response = self.client.post("/documents/auth/login", json={
            "username": username, "password": "integration-test-password",
        })
        self.assertEqual(response.status_code, 200)
        return {"Authorization": "Bearer " + response.json()["token"]}

    def test_two_persistent_workspaces_and_snapshot_restore(self):
        from chromadb.api.types import EmbeddingFunction
        from time import perf_counter

        class FixtureEmbedding(EmbeddingFunction):
            def __init__(self):
                pass

            @staticmethod
            def name():
                return "default"

            def get_config(self):
                return {}

            @staticmethod
            def build_from_config(config):
                return FixtureEmbedding()

            def __call__(self, input):
                return [[1, 0] if "orchard" in value else [0, 1] for value in input]

        @contextmanager
        def workspace(root, secret):
            root.mkdir(exist_ok=True)
            chroma = chromadb.PersistentClient(path=str(root / "chroma_db"))
            try:
                collection = chroma.get_or_create_collection(
                    "compliance_documents", embedding_function=embedding,
                )
                with (
                    chdir(root),
                    patch.object(workspace_store, "DATABASE_PATH", Path("workspace_data/state.sqlite3")),
                    patch.object(auth, "USERS_FILE", Path("users.json")),
                    patch.object(auth, "TOKEN_SECRET", secret),
                    patch.object(vector_store, "get_collection", return_value=collection),
                ):
                    if not auth.USERS_FILE.exists():
                        auth.save_users([{
                            "username": "alice", "role": "analyst",
                            "password_hash": auth.hash_password("integration-test-password"),
                        }])
                    yield
            finally:
                chroma.close()

        def upload(body):
            headers = self.login("alice")
            response = self.client.post("/documents/upload", files={
                "file": ("policy.txt", body, "text/plain"),
            }, headers=headers)
            self.assertEqual(response.status_code, 200, response.text)
            self.assertIsNone(response.json()["index_error"])
            return headers, response.json()["document_id"]

        def assert_corpus(headers, document_id, body):
            listed = self.client.get("/documents", headers=headers)
            self.assertEqual([row["id"] for row in listed.json()["documents"]], [document_id])
            content = self.client.get(f"/documents/{document_id}/content", headers=headers)
            self.assertEqual(content.json()["content"], body)
            search = self.client.post("/documents/search-hybrid", headers=headers, json={
                "query": "orchard harbor", "top_k": 3,
            })
            self.assertEqual(search.status_code, 200, search.text)
            self.assertEqual([row["text"] for row in search.json()["matches"]], [body])

        a = self.directory / "organization-a"
        b = self.directory / "organization-b"
        restored = self.directory / "restored-a"
        a_secret, b_secret = "a" * 32, "b" * 32
        a_text = "The orchard backup policy retains weekly records."
        b_text = "The harbor access policy reviews contractor badges."
        real_embeddings = os.getenv("COMPLIANCE_TEST_REAL_EMBEDDINGS") == "1"
        if real_embeddings:
            from chromadb.utils.embedding_functions import SentenceTransformerEmbeddingFunction

            embedding = SentenceTransformerEmbeddingFunction(
                model_name=os.getenv("COMPLIANCE_TEST_EMBEDDING_PATH", "all-MiniLM-L6-v2"), device="cpu",
            )
        else:
            embedding = FixtureEmbedding()

        with workspace(a, a_secret):
            a_headers, a_id = upload(a_text)
            assert_corpus(a_headers, a_id, a_text)
        with workspace(b, b_secret):
            b_headers, b_id = upload(b_text)
            self.assertEqual(self.client.get("/documents", headers=a_headers).status_code, 401)
            self.assertEqual(self.client.get(f"/documents/{a_id}/content", headers=b_headers).status_code, 404)
            assert_corpus(b_headers, b_id, b_text)
        shutil.copytree(a, restored)
        with workspace(restored, a_secret):
            self.assertEqual(self.client.get("/documents", headers=b_headers).status_code, 401)
            headers = self.login("alice")
            assert_corpus(headers, a_id, a_text)
            today = datetime.now(timezone.utc).date().isoformat()
            operations = int(os.getenv("COMPLIANCE_TEST_MIXED_OPERATIONS", "36"))
            self.assertTrue(0 < operations <= 3600 and operations % 3 == 0)
            per_account = 60
            account_headers = [headers]
            if operations > per_account:
                users = auth.load_users()
                for index in range(1, (operations + per_account - 1) // per_account):
                    username = f"workload-{index}"
                    users.append({**users[0], "username": username})
                    account_headers.append({"Authorization": "Bearer " + auth.create_token(username, "analyst")})
                auth.save_users(users)

            def workload(index):
                account = account_headers[index // per_account]
                if index % 3 == 0:
                    response = self.client.post("/documents/upload", files={
                        "file": (f"fixture-{index}.txt", f"Orchard report {index} retains backups.", "text/plain"),
                    }, headers=account)
                    self.assertEqual(response.status_code, 200, response.text)
                    self.assertIsNone(response.json()["index_error"])
                elif index % 3 == 1:
                    response = self.client.post("/documents/search-hybrid", json={
                        "query": "orchard backups", "top_k": 3,
                    }, headers=account)
                    self.assertEqual(response.status_code, 200, response.text)
                    self.assertTrue(response.json()["matches"])
                else:
                    response = self.client.post("/evidence-investigations", json={
                        "claim": a_text, "period_start": today, "period_end": today,
                        "sources": [{"document_id": a_id, "observed_on": today}],
                    }, headers=account)
                    self.assertEqual(response.status_code, 201, response.text)
                    self.assertEqual(response.json()["analysis"]["evidence"][0]["quote"], a_text)

            started = perf_counter()
            with ThreadPoolExecutor(max_workers=8) as pool:
                list(pool.map(workload, range(operations)))
            if real_embeddings:
                print(f"Completed {operations} mixed operations with cached embeddings in {perf_counter() - started:.2f}s.")
            self.assertEqual(len(self.client.get("/documents", headers=headers).json()["documents"]), 1 + operations // 3)
            for index, account in enumerate(account_headers):
                saved = self.client.get("/evidence-investigations", headers=account).json()["investigations"]
                self.assertEqual(len(saved), min(per_account, operations - index * per_account) // 3)

    def test_failed_assistant_turn_does_not_leave_partial_history(self):
        headers = self.login("alice")
        query = {"session_id": "offboarding", "query": "What is the offboarding deadline?"}
        with patch("app.api.assistant.run_rag_graph", side_effect=RuntimeError("retrieval unavailable")):
            with self.assertRaisesRegex(RuntimeError, "retrieval unavailable"):
                self.client.post("/documents/assistant/query", json=query, headers=headers)
        path = "/documents/assistant/sessions/offboarding"
        self.assertEqual(self.client.get(path, headers=headers).status_code, 404)
        with patch("app.api.assistant.run_rag_graph", return_value={"answer": "24 hours."}):
            response = self.client.post("/documents/assistant/query", json=query, headers=headers)
        self.assertEqual(response.status_code, 200, response.text)
        turn = self.client.get(path, headers=headers).json()["messages"]
        self.assertEqual([(message["role"], message["content"]) for message in turn],
                         [("user", query["query"]), ("assistant", "24 hours.")])

    def test_document_api_requires_a_valid_token(self):
        self.assertEqual(self.client.get("/health").status_code, 200)
        self.assertEqual(self.client.get("/documents").status_code, 401)
        headers = self.login("alice")
        self.assertEqual(self.client.get("/documents", headers=headers).status_code, 200)
        headers["Authorization"] += "tampered"
        self.assertEqual(self.client.get("/documents", headers=headers).status_code, 401)
        with patch.object(auth, "TOKEN_TTL_HOURS", -1):
            expired = self.login("alice")
        self.assertEqual(self.client.get("/documents", headers=expired).status_code, 401)

    def test_control_review_checks_role_and_uses_authenticated_identity(self):
        payload = {"control_id": "sample", "decision": "approved", "reviewer": "alice"}
        with patch("app.api.documents.review_control", return_value={}) as review:
            response = self.client.post(
                "/documents/controls/review", json=payload, headers=self.login("alice"),
            )
            self.assertEqual(response.status_code, 403)
            review.assert_not_called()
            response = self.client.post(
                "/documents/controls/review", json=payload, headers=self.login("robin"),
            )
            self.assertEqual(response.status_code, 200)
            self.assertEqual(review.call_args.kwargs["reviewer"], "robin")

    def test_document_delete_removes_only_its_chroma_passages(self):
        source = self.directory / "policy.txt"
        chunk_path = self.directory / "policy_fixed.json"
        upload_path = self.directory / "upload.txt"
        for path in (source, chunk_path, upload_path):
            path.touch()
        registry = self.directory / "documents.json"
        registry.write_text(json.dumps([{
            "id": "sample",
            "owner": "robin",
            "original_filename": "policy.txt",
            "file_path": str(upload_path),
            "extracted_text_path": str(source),
            "chunks_path": str(chunk_path),
        }]), encoding="utf-8")

        collection = chromadb.EphemeralClient().create_collection(
            "test_document_delete", embedding_function=None,
        )
        collection.add(
            ids=["primary", "alternate", "other"],
            embeddings=[[1, 0], [1, 0], [0, 1]],
            documents=["primary passage", "alternate passage", "unrelated passage"],
            metadatas=[
                {"chunks_file": str(chunk_path)},
                {"source_path": source.as_posix()},
                {"source_path": "another-policy.txt"},
            ],
        )
        self.assertIn(
            collection.query(query_embeddings=[[1, 0]], n_results=3)["ids"][0][0],
            {"primary", "alternate"},
        )

        with (
            patch.object(vector_store, "CHROMA_DIR", self.directory),
            patch.object(vector_store, "get_collection", return_value=collection),
            patch.object(document_registry, "REGISTRY_FILE", registry),
            patch.object(document_registry, "REGISTRY_DIR", self.directory),
            patch("app.api.documents.CHUNKS_DIR", self.directory),
        ):
            denied = self.client.delete("/documents/sample", headers=self.login("alice"))
            self.assertEqual(denied.status_code, 403)
            response = self.client.delete("/documents/sample", headers=self.login("robin"))
            self.assertEqual(response.status_code, 200)

        self.assertEqual(collection.query(query_embeddings=[[1, 0]], n_results=3)["ids"], [["other"]])
        self.assertEqual(document_registry.list_documents(), [])
        self.assertEqual(json.loads(registry.read_text(encoding="utf-8"))[0]["id"], "sample")
        self.assertFalse(any(path.exists() for path in (source, chunk_path, upload_path)))

    def test_mcp_search_forwards_bearer_token_to_the_document_api(self):
        if importlib.util.find_spec("mcp") is None:
            self.skipTest("Install mcp-server requirements to run the MCP integration test.")
        server_path = Path(__file__).resolve().parents[2] / "mcp-server" / "server.py"
        spec = importlib.util.spec_from_file_location("compliance_mcp_test", server_path)
        server = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(server)

        def send_to_api(request):
            response = self.client.request(
                request.method, request.url.path, headers=request.headers, content=request.content,
            )
            return httpx.Response(response.status_code, content=response.content)

        def build_client(**kwargs):
            return httpx.Client(transport=httpx.MockTransport(send_to_api), **kwargs)

        token = self.login("alice")["Authorization"].removeprefix("Bearer ")
        with (
            patch.object(server, "Client", side_effect=build_client),
            patch.dict("os.environ", {"COMPLIANCE_BACKEND_TOKEN": token}),
            patch("app.api.documents.hybrid_search", return_value={"matches": []}) as search,
        ):
            result = asyncio.run(server.mcp.call_tool(
                "search_compliance_documents", {"query": "retention", "top_k": 3},
            ))
            search.assert_called_once_with(query="retention", top_k=3)
            self.assertIn("matches", str(result))

    def test_evaluation_reports_model_usage_and_latency(self):
        cases = self.directory / "cases.json"
        cases.write_text(json.dumps([{
            "id": "retention", "question": "How long?", "expected_keywords": ["one year"],
        }]), encoding="utf-8")
        usage = {"input_tokens": 14, "output_tokens": 3, "total_tokens": 17}
        with (
            patch("app.api.evaluation.EVALUATION_CASES_PATH", cases),
            patch("app.api.evaluation.save_evaluation_report", return_value="report.json"),
            patch("app.api.evaluation.run_rag_graph", return_value={
                "answer": "One year.", "confidence": "high", "retrieved_chunk_count": 1,
                "answer_type": "generative", "token_usage": usage, "llm_error": None,
            }),
        ):
            response = self.client.post("/documents/evaluate-rag", headers=self.login("robin"))
        self.assertEqual(response.status_code, 200)
        result = response.json()["results"][0]
        self.assertEqual(result["token_usage"], usage)
        self.assertTrue(result["passed"])
        self.assertGreaterEqual(result["response_time_ms"], 0)

    def test_conversations_are_private_even_when_session_ids_match(self):
        with patch("app.api.assistant.run_rag_graph", return_value={"answer": "Sample."}):
            response = self.client.post(
                "/documents/assistant/query", headers=self.login("alice"),
                json={"query": "Private draft", "session_id": "shared-id"},
            )
            self.assertEqual(response.status_code, 200)
        path = "/documents/assistant/sessions/shared-id"
        self.assertEqual(self.client.get(path, headers=self.login("alice")).status_code, 200)
        self.assertEqual(self.client.get(path, headers=self.login("robin")).status_code, 404)

    def test_concurrent_review_has_one_winner_and_one_audit_entry(self):
        control = control_review.save_pending_controls(
            [{"control_name": "Audit", "evidence": "Audit annually.", "recommendation": "Check."}],
            "What should be checked?",
        )[0]

        def decide(decision):
            try:
                return control_review.review_control(control["id"], decision, "robin")["status"]
            except ValueError:
                return "conflict"

        with ThreadPoolExecutor(max_workers=2) as executor:
            outcomes = list(executor.map(decide, ("approved", "rejected")))
        self.assertEqual(outcomes.count("conflict"), 1)
        self.assertEqual(len(audit_trail.list_audit_entries()), 1)
        self.assertEqual(
            audit_trail.list_audit_entries()[0]["action"],
            "control." + next(item for item in outcomes if item != "conflict"),
        )

    def test_review_rolls_back_when_audit_fails(self):
        control = control_review.save_pending_controls(
            [{"control_name": "Audit", "evidence": "Audit annually.", "recommendation": "Check."}],
            "Audit requirements?",
        )[0]
        with patch.object(control_review, "append_audit", side_effect=RuntimeError("write failed")):
            with self.assertRaises(RuntimeError):
                control_review.review_control(control["id"], "approved", "robin")
        self.assertEqual(control_review.list_controls()[0]["status"], "pending_review")

    def test_upload_rejects_oversized_file(self):
        with (
            patch("app.api.documents.MAX_UPLOAD_BYTES", 3),
            patch("app.api.documents.UPLOAD_DIR", self.directory / "uploads"),
            patch("app.api.documents.EXTRACTED_TEXT_DIR", self.directory / "text"),
            patch("app.api.documents.CHUNKS_DIR", self.directory / "chunks"),
        ):
            response = self.client.post(
                "/documents/upload", headers=self.login("alice"),
                files={"file": ("policy.txt", b"four", "text/plain")},
            )
        self.assertEqual(response.status_code, 413)

    def test_discovery_saves_the_matching_chunk_reference(self):
        from langchain_core.runnables import RunnableLambda

        candidate = {"control_name": "Audit", "evidence": "Audit annually.",
                     "recommendation": "Check the audit record."}
        with (
            patch.object(control_discovery, "search_similar_chunks", return_value={
                "matches": [{
                    "id": "policy-1", "text": "Audit annually.",
                    "metadata": {"source_path": "policy.txt", "chunk_index": 1},
                }],
            }),
            patch.object(control_discovery, "get_llm", return_value=RunnableLambda(
                lambda _: json.dumps([candidate, {**candidate, "evidence": "Invented."}]),
            )),
        ):
            result = control_discovery.run_control_discovery("audit", "audit", 3)
        self.assertEqual(len(result["saved_pending_controls"]), 1)
        record = control_review.list_controls()[0]
        self.assertEqual(record["source"]["chunk_id"], "policy-1")
        self.assertEqual(record["status"], "pending_review")
