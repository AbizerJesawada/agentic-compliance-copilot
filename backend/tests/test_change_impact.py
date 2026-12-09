import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from fastapi.testclient import TestClient

from app.core import workspace_store
from app.main import app
from app.services import audit_trail, auth
from app.services.change_impact import ImpactLimit, analyze


POSTGRES_URL = os.environ.get("COMPLIANCE_TEST_POSTGRES_URL", "")
SCHEMA_PATH = Path(__file__).resolve().parents[2] / "deploy" / "scaling" / "postgres" / "core.sql"


def document(identifier, text):
    return {"id": identifier, "name": identifier + ".txt", "text": text}


OLD = "Vendors must report a confirmed data breach within 72 hours."
NEW = "Vendors must report a confirmed data breach within 24 hours."
POLICY = "Vendors must report a confirmed data breach within 72 hours."


class ImpactAnalysisTests(unittest.TestCase):
    def test_pairs_changed_deadline_and_preserves_evidence_lines(self):
        result = analyze(document("v1", OLD), document("v2", NEW), [
            document("internal", "Vendor guide\n\n" + POLICY),
            document("unrelated", "Payroll must process employee expense claims in 10 days."),
        ])
        change, = result["changes"]
        self.assertEqual(change["kind"], "modified")
        self.assertEqual(change["after"]["quote"], NEW)
        self.assertEqual(len(change["evidence"]), 1)
        evidence = change["evidence"][0]
        self.assertEqual((evidence["document_id"], evidence["start_line"], evidence["quote"]),
                         ("internal", 3, POLICY))
        self.assertEqual(evidence["signal"], "different_time_limit")
        self.assertNotEqual(result["before"]["sha256"], result["after"]["sha256"])

    def test_compares_fractional_hours_with_minutes(self):
        updated = NEW.replace("24 hours", "1.5 hours")
        for duration, signal in (("90 minutes", "related_passage"),
                                 ("60 minutes", "different_time_limit"),
                                 ("5 hours", "different_time_limit")):
            with self.subTest(duration=duration):
                result = analyze(document("v1", OLD), document("v2", updated), [
                    document("internal", POLICY.replace("72 hours", duration)),
                ])
                change, = result["changes"]
                evidence, = change["evidence"]
                self.assertEqual(evidence["signal"], signal)

    def test_does_not_mark_reordering_or_whitespace_as_a_new_obligation(self):
        other = "Contracts require an independent security audit."
        result = analyze(document("v1", OLD + "\n\n" + other),
                         document("v2", other + "\n\n" + OLD.replace("must ", "must  ")), [])
        self.assertEqual(result["changes"], [])

    def test_disjoint_passages_are_not_paired_and_no_evidence_means_unknown(self):
        result = analyze(document("v1", "Vendors retain access logs."),
                         document("v2", "Employees encrypt laptops."),
                         [document("policy", "Facilities badge visitors.")])
        self.assertEqual([change["kind"] for change in result["changes"]], ["removed", "added"])
        self.assertTrue(all(not change["evidence"] for change in result["changes"]))

    def test_bounded_passages_and_ambiguous_alignment(self):
        with self.assertRaises(ImpactLimit):
            analyze(document("v1", "x" * 120001), document("v2", NEW), [])
        analysis = analyze(document("v1", OLD), document("v2", NEW + "\n\n" + NEW), [])
        self.assertEqual([item["kind"] for item in analysis["changes"]], ["removed", "added", "added"])


class ImpactApiTests(unittest.TestCase):
    def setUp(self):
        folder = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(workspace_store, "DATABASE_PATH", folder / "state.sqlite3"))
        self.enterContext(patch.object(audit_trail, "AUDIT_FILE", folder / "legacy.json"))
        self.enterContext(patch.object(auth, "USERS_FILE", folder / "users.json"))
        auth.save_users([
            {"username": username, "role": role}
            for username, role in (("alice", "analyst"), ("bob", "analyst"), ("robin", "reviewer"))
        ])
        records = []
        for identifier, text in (("old", OLD), ("new", NEW), ("policy", POLICY)):
            path = folder / (identifier + ".txt")
            path.write_text(text, encoding="utf-8")
            records.append({"id": identifier, "original_filename": path.name,
                            "extracted_text_path": str(path)})
        self.enterContext(patch("app.api.change_impact.list_documents", return_value=records))
        self.client = self.enterContext(TestClient(app))

    def headers(self, name):
        role = "reviewer" if name == "robin" else "analyst"
        return {"Authorization": "Bearer " + auth.create_token(name, role)}

    def test_report_scope_and_atomic_review(self):
        payload = {"before_id": "old", "after_id": "new", "policy_ids": ["policy"]}
        self.assertEqual(self.client.post("/change-impact", json=payload).status_code, 401)
        created = self.client.post("/change-impact", headers=self.headers("alice"), json=payload)
        self.assertEqual(created.status_code, 201, created.text)
        report = created.json()
        self.assertEqual(report["status"], "pending_review")
        self.assertEqual(report["analysis"]["changes"][0]["evidence"][0]["quote"], POLICY)
        endpoint = "/change-impact/" + report["id"]
        self.assertEqual(self.client.get(endpoint, headers=self.headers("bob")).status_code, 404)
        self.assertEqual(self.client.get("/change-impact", headers=self.headers("bob")).json(), {"reports": []})

        review = {"decision": "reviewed", "note": "Check the internal reporting window."}
        self.assertEqual(self.client.post(endpoint + "/review", headers=self.headers("alice"), json=review).status_code, 403)
        with patch("app.services.impact_report_store.append_audit", side_effect=RuntimeError("audit failed")):
            with self.assertRaises(RuntimeError):
                self.client.post(endpoint + "/review", headers=self.headers("robin"), json=review)
        self.assertEqual(self.client.get(endpoint, headers=self.headers("alice")).json()["status"], "pending_review")
        updated = self.client.post(endpoint + "/review", headers=self.headers("robin"), json=review)
        self.assertEqual(updated.status_code, 200)
        self.assertEqual(updated.json()["reviewer"], "robin")
        self.assertEqual(self.client.post(endpoint + "/review", headers=self.headers("robin"), json=review).status_code, 409)
        self.assertEqual([entry["action"] for entry in audit_trail.list_audit_entries()], ["impact.reviewed", "impact.created"])

    @unittest.skipUnless(POSTGRES_URL, "set COMPLIANCE_TEST_POSTGRES_URL and install requirements-scaling")
    def test_postgres_storage_backend(self):
        import psycopg

        with psycopg.connect(POSTGRES_URL) as connection:
            connection.execute(SCHEMA_PATH.read_text(encoding="utf-8"))
            connection.execute("TRUNCATE impact_reports, audit_events RESTART IDENTITY")
        payload = {"before_id": "old", "after_id": "new", "policy_ids": ["policy"]}
        with patch("app.services.storage.backend", return_value="postgres"), patch(
            "app.services.storage.postgres_url", return_value=POSTGRES_URL,
        ):
            created = self.client.post(
                "/change-impact", headers=self.headers("alice"), json=payload,
            )
            self.assertEqual(created.status_code, 201, created.text)
            report = created.json()
            reviewed = self.client.post(
                f"/change-impact/{report['id']}/review",
                headers=self.headers("robin"),
                json={"decision": "reviewed", "note": "Postgres review."},
            )
            self.assertEqual(reviewed.status_code, 200, reviewed.text)
            self.assertEqual(reviewed.json()["status"], "reviewed")
        with psycopg.connect(POSTGRES_URL) as connection:
            self.assertEqual(
                connection.execute("SELECT COUNT(*) FROM impact_reports").fetchone()[0], 1,
            )
            actions = [
                row[0] for row in connection.execute(
                    "SELECT action FROM audit_events ORDER BY sequence"
                ).fetchall()
            ]
        self.assertEqual(actions, ["impact.created", "impact.reviewed"])

    def test_rejects_duplicate_selection_and_unknown_document(self):
        for policy, expected in (("old", 422), ("no-such-doc", 404)):
            with self.subTest(policy=policy):
                response = self.client.post("/change-impact", headers=self.headers("alice"), json={
                    "before_id": "old", "after_id": "new", "policy_ids": [policy],
                })
                self.assertEqual(response.status_code, expected)
