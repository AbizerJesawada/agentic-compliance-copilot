"""Build an isolated Compose stack and test all five workflows with synthetic data.

No original .env, credentials, documents, volumes or containers are used. Only
this script's randomly named Compose project/volume is removed at the end.
Images/build cache remain. Matching model weights are intentionally not fetched:
this offline smoke checks application workflows, not embedding-model quality.
"""
from __future__ import annotations

import json
import os
import re
import secrets
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

import httpx

ROOT = Path(__file__).resolve().parents[2]
API_PORT, WEB_PORT = 8037, 3037


def main():
    suffix = uuid4().hex[:8]
    project = "compliance-assurance-smoke-" + suffix
    directory = ROOT / (".docker-smoke-" + suffix)
    directory.mkdir()
    env_file = directory / "backend.env"
    env_file.write_text("TOKEN_SECRET=" + secrets.token_hex(32) + "\nCOMPLIANCE_ENV=development\n"
                        "COMPLIANCE_DEMO_ACCOUNTS=0\nGOOGLE_API_KEY=\nCOMPLIANCE_GITHUB_TOKEN=\n"
                        "HF_HUB_OFFLINE=1\nTRANSFORMERS_OFFLINE=1\nCOMPLIANCE_LOG_LEVEL=WARNING\n", encoding="utf-8")
    environment = {**os.environ, "COMPLIANCE_BACKEND_ENV_FILE": str(env_file),
                   "COMPLIANCE_API_PORT": str(API_PORT), "COMPLIANCE_WEB_PORT": str(WEB_PORT),
                   "COMPLIANCE_PUBLIC_API_URL": f"http://127.0.0.1:{API_PORT}",
                   "COMPLIANCE_CORS_ORIGINS": f"http://127.0.0.1:{WEB_PORT}"}
    cleanup = False
    report = {"project": project, "synthetic_only": True, "checks": [], "model_indexing": "not_required_offline_no_weights"}

    def docker(args, label):
        logfile = directory / (label + ".log")
        print(f"Docker {label}: {logfile}", flush=True)
        with logfile.open("wb") as output:
            result = subprocess.run(["docker", *args], cwd=ROOT, env=environment, stdout=output,
                                    stderr=subprocess.STDOUT, check=False)
        if result.returncode:
            raise RuntimeError(f"Docker {label} failed ({result.returncode}); inspect {logfile}")
        return logfile.read_text(encoding="utf-8", errors="replace")

    def compose(args, label):
        return docker(["compose", "-p", project, *args], label)

    def expect(response, status=200):
        if response.status_code != status:
            raise RuntimeError(f"Unexpected HTTP status {response.status_code} for {response.request.url.path}; expected {status}")
        return response.json()

    try:
        docker(["version", "--format", "{{.Server.Version}}"], "engine")
        if compose(["ps", "-a", "--quiet"], "collision-check").strip():
            raise RuntimeError("Compose project collision; refusing to touch existing resources")
        cleanup = True
        compose(["up", "-d", "--build", "--wait", "--wait-timeout", "240"], "build-start")
        password = secrets.token_urlsafe(24)
        code = ("from app.services.auth import create_user; "
                f"create_user('smoke-analyst', {password!r}, 'analyst'); "
                f"create_user('smoke-reviewer', {password!r}, 'reviewer')")
        compose(["exec", "-T", "backend", "python", "-c", code], "create-synthetic-users")
        api, web = f"http://127.0.0.1:{API_PORT}", f"http://127.0.0.1:{WEB_PORT}"
        with httpx.Client(base_url=api, timeout=90, trust_env=False, headers={"Origin": web}) as analyst, \
             httpx.Client(base_url=api, timeout=90, trust_env=False, headers={"Origin": web}) as reviewer, \
             httpx.Client(base_url=api, timeout=30, trust_env=False) as guest:
            health = expect(analyst.get("/health"))
            report["api_version"] = health["version"]
            expect(analyst.get("/ready"))
            expect(analyst.post("/documents/auth/login", json={"username": "smoke-analyst", "password": password}))
            expect(reviewer.post("/documents/auth/login", json={"username": "smoke-reviewer", "password": password}))
            report["checks"].append("cookie_auth_and_readiness")
            policy_text = ("Synthetic policy and contract.\n"
                           "The supplier must respond to support requests within 4 elapsed hours of opening.\n"
                           "Independent daily review is required.\nContact ops@example.test. Independent daily review is required.\n")
            policy = expect(analyst.post("/documents/upload", files={"file": ("synthetic-policy.txt", policy_text, "text/plain")}))
            evidence = expect(analyst.post("/documents/upload", files={"file": (
                "synthetic-events.csv", (ROOT / "sample-data/vendor-events-demo.csv").read_bytes(), "text/csv")}))
            report["checks"].append("registered_source_upload_offline")
            scope = "vendor:synthetic/support"
            promise = expect(analyst.post("/vendor-promises", json={
                "vendor_name": "Synthetic Supplier", "title": "Four hour support response", "scope": scope,
                "metric": "response_hours", "threshold_hours": 4, "contract_document_id": policy["document_id"],
                "contract_quote": "The supplier must respond to support requests within 4 elapsed hours of opening.",
            }), 201)
            expect(reviewer.post(f"/vendor-promises/{promise['id']}/review", json={
                "decision": "approved", "note": "Independent synthetic commitment review", "expected_revision": 1,
            }))
            assessment = expect(analyst.post(f"/vendor-promises/{promise['id']}/evaluate", json={
                "evidence_document_id": evidence["document_id"], "period_start": "2026-11-01", "period_end": "2026-11-30",
            }), 201)
            assert assessment["data"]["totals"] == {"pass": 1, "fail": 2, "unknown": 0}
            assert assessment["data"]["coverage_complete"] is False
            report["checks"].append("vendor_promise_review_and_deterministic_evaluation")
            today = datetime.now(timezone.utc).date()
            exception = expect(analyst.post("/exceptions", json={
                "control_key": "vendor:" + promise["id"], "scope": scope, "reason": "Synthetic time-limited transition",
                "compensating_control": "Independent daily review", "source_document_id": policy["document_id"],
                "source_quote": "Independent daily review is required.", "valid_from": today.isoformat(),
                "expires_on": (today + timedelta(days=7)).isoformat(),
            }), 201)
            expect(reviewer.post(f"/exceptions/{exception['id']}/approve", json={
                "expected_revision": 1, "note": "Independent compensation and expiry review",
            }))
            report["checks"].append("exception_independent_approval")
            expect(reviewer.post("/compliance-replay/policies", json={
                "document_id": policy["document_id"], "document_version": policy["version"], "series_key": "synthetic-policy",
                "scope": scope, "valid_from": (today - timedelta(days=1)).isoformat(),
                "valid_until": (today + timedelta(days=30)).isoformat(),
            }), 201)
            replay = expect(reviewer.post("/compliance-replay", json={"as_of": today.isoformat(), "scope": scope}), 201)
            assert replay["data"]["policy_state"] == "known"
            assert replay["data"]["status"] == "unknown"
            assert any(item["coverage_state"] == "covered_by_exception" for item in replay["data"]["exceptions"])
            report["checks"].append("bitemporal_policy_and_exception_replay")
            fixture = json.loads((ROOT / "sample-data/live-evidence-demo.json").read_text(encoding="utf-8"))
            run = expect(reviewer.post("/live-evidence/import", json=fixture), 201)
            assert run["data"]["source_type"] == "imported_unverified"
            assert {check["control_key"] for check in run["data"]["checks"]} == {
                "branch_required_approvals", "branch_force_pushes_disabled", "merged_pr_approvals"}
            report["checks"].append("read_only_live_fixture_deterministic_checks")
            room = expect(analyst.post("/auditor-room", json={"items": [{"document_id": policy["document_id"],
                "quote": "Contact ops@example.test. Independent daily review is required.",
                "redactions": ["ops@example.test"], "suggest_emails": False}]}), 201)
            shared = expect(reviewer.post(f"/auditor-room/{room['id']}/publish", json={
                "expected_revision": 1, "note": "All redacted excerpts independently reviewed", "expires_in_hours": 1, "max_views": 3,
            }))
            secret = shared["token"]
            public = expect(guest.get(f"/auditor-room/public/{room['id']}", headers={"Authorization": "Bearer " + secret}))
            assert "ops@example.test" not in json.dumps(public)
            assert policy["document_id"] not in json.dumps(public)
            assert public["label"] == "Manual redaction approved"
            expect(reviewer.post(f"/auditor-room/{room['id']}/revoke", json={
                "expected_revision": shared["record"]["revision"], "note": "Synthetic audit finished; revoke access",
            }))
            assert guest.get(f"/auditor-room/public/{room['id']}", headers={"Authorization": "Bearer " + secret}).status_code == 404
            report["checks"].append("redacted_public_room_token_and_revocation")
            frontend = guest.get(web + "/assurance")
            assert frontend.status_code == 200 and "Assurance" in frontend.text
            assert guest.get(web + "/auditor-room/access").status_code == 200
            report["checks"].append("frontend_assurance_and_public_routes")
            expect(analyst.post("/documents/auth/logout"))
            assert analyst.get("/documents/auth/me").status_code == 401
            report["checks"].append("logout_revocation")
        report["status"] = "passed"
        (directory / "result.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
        print(json.dumps(report, indent=2), flush=True)
    except Exception as error:
        report["status"] = "failed"
        report["error_type"] = type(error).__name__
        (directory / "result.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
        if cleanup:
            try:
                compose(["logs", "--no-color", "--tail", "80"], "failure-logs")
            except Exception:
                pass
        raise
    finally:
        if cleanup:
            # Verify the exact randomly created project before removing its own
            # containers and volume. Never prune global Docker resources.
            if not re.fullmatch(r"compliance-assurance-smoke-[a-f0-9]{8}", project):
                raise RuntimeError("Unsafe cleanup project name")
            compose(["down", "--volumes", "--remove-orphans"], "cleanup")


if __name__ == "__main__":
    main()
