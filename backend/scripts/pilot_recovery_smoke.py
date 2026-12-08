"""Synthetic HTTPS backup/restore/retention rehearsal, never a user's live stack.

The old volume is kept intact while restoring into a fresh project-owned volume.
No system CA installation, provider credentials, original environment or customer
files are used. Models are offline; this does not certify RAG/model accuracy.
"""
from __future__ import annotations

import json
from pathlib import Path
import time

from pilot_https_smoke import PilotStack, ORIGIN, WRITERS


def expect(response, status=200):
    if response.status_code != status:
        raise RuntimeError(f"Synthetic API {response.request.url.path}: status {response.status_code}, expected {status}")
    return response.json()


def ops(pilot, *arguments, check=True):
    return pilot.compose("--profile", "ops", "run", "--rm", "-T", "--no-deps", "maintenance", *arguments, check=check)


def fixture_python(pilot, source: str, data: dict):
    # Only synthetic fixture maintenance on this new, stopped stack. Do not log stdin.
    return pilot.compose("--profile", "ops", "run", "--rm", "-T", "--no-deps", "--entrypoint", "python",
                         "maintenance", "-c", source, input=json.dumps(data))


def main():
    with PilotStack() as pilot:
        print(f"Synthetic recovery rehearsal: {pilot.project}", flush=True)
        pilot.start()
        accounts = pilot.seed_accounts()
        report = {"synthetic_only": True, "project": pilot.project, "checks": [], "model_quality": "not_assessed"}
        with pilot.client(headers={"Origin": ORIGIN}) as analyst, pilot.client(headers={"Origin": ORIGIN}) as reviewer, pilot.client() as guest:
            for client, role in ((analyst, "analyst"), (reviewer, "reviewer")):
                expect(client.post("/api/documents/auth/login", json={key:accounts[role][key] for key in ("username","password")}))
            old_session = analyst.cookies.get("compliance_session")
            assert old_session
            text = ("Synthetic supplier contract.\nThe supplier must respond to support requests within 4 elapsed hours of opening.\n"
                    "Contact pilot@example.test. Independent daily review is required.\n")
            document = expect(analyst.post("/api/documents/upload", files={"file": ("synthetic-recovery.txt", text, "text/plain")}))
            csv = expect(analyst.post("/api/documents/upload", files={"file": ("synthetic-events.csv",
                (pilot.ROOT/"sample-data/vendor-events-demo.csv").read_bytes(), "text/csv")}))
            promise = expect(analyst.post("/api/vendor-promises", json={"vendor_name":"Synthetic supplier", "title":"Response promise",
                "scope":"pilot:support", "metric":"response_hours", "threshold_hours":4,
                "contract_document_id":document["document_id"],
                "contract_quote":"The supplier must respond to support requests within 4 elapsed hours of opening."}),201)
            expect(reviewer.post(f"/api/vendor-promises/{promise['id']}/review", json={"expected_revision":1,"decision":"approved","note":"Independent synthetic review"}))
            rooms = []
            for _ in range(2):
                room = expect(analyst.post("/api/auditor-room", json={"items":[{"document_id":document["document_id"],
                    "quote":"Contact pilot@example.test. Independent daily review is required.","redactions":["pilot@example.test"]}]}),201)
                shared = expect(reviewer.post(f"/api/auditor-room/{room['id']}/publish", json={"expected_revision":1,
                    "note":"Every redacted excerpt independently reviewed", "expires_in_hours":1,"max_views":100}))
                rooms.append((room, shared))
            active_room, active_share = rooms[0]
            expired_room, _ = rooms[1]
            token = active_share["token"]
            public = expect(guest.get(f"/api/auditor-room/public/{active_room['id']}",headers={"Authorization":"Bearer "+token}))
            assert "pilot@example.test" not in json.dumps(public)
            report["checks"].append("real_https_cookie_and_independent_synthetic_workflows")
        pilot.stop_writers()
        # Build an old revoked-room fixture and stale security window ONLY in the
        # disposable synthetic database, not through a production maintenance API.
        fixture_python(pilot, '''import json,sqlite3,sys
from contextlib import closing
x=json.load(sys.stdin)
with closing(sqlite3.connect('/workspace/data/state.sqlite3')) as db, db:
 db.execute("INSERT INTO rate_limit_events VALUES ('old-fixture','fixture','pilot-test',1)")
 row=db.execute('SELECT data FROM assurance_records WHERE id=?',(x['room'],)).fetchone()
 data=json.loads(row[0]); data.update(status='revoked',revoked_at='2000-01-01T00:00:00+00:00')
 db.execute("UPDATE assurance_records SET data=?,updated_at='2000-01-01T00:00:00+00:00' WHERE id=?",(json.dumps(data),x['room']))
 db.execute('UPDATE auditor_room_access SET revoked=1,expires_at=1 WHERE room_id=?',(x['room'],))
''', {"room":expired_room["id"]})
        archive = "/archives/recovery.cbackup"
        backup = json.loads(ops(pilot,"backup-create","--data-dir","/workspace/data","--archive",archive,
            "--key-file","/run/secrets/backup_key","--logical-root","/workspace/data","--offline-confirmed").stdout)
        assert backup["file_count"] > 0
        report["backup_file_count"] = backup["file_count"]
        report["backup_bytes"] = backup["archive_bytes"]
        inspected = json.loads(ops(pilot,"backup-inspect","--archive",archive,"--key-file","/run/secrets/backup_key").stdout)
        assert inspected["archive_sha256"] == backup["archive_sha256"]
        # Generate a different key in the private maintenance container; never emit it.
        ops(pilot,"keygen","--output","/archives/wrong.key")
        wrong = ops(pilot,"backup-inspect","--archive",archive,"--key-file","/archives/wrong.key",check=False)
        assert wrong.returncode == 2
        report["checks"].append("authenticated_encrypted_backup_and_wrong_key_rejection")
        original_volume = pilot.workspace_volume
        pilot.create_workspace_volume("restore")
        started = time.monotonic()
        restored = json.loads(ops(pilot,"backup-restore","--archive",archive,"--destination","/workspace/data",
            "--key-file","/run/secrets/backup_key","--logical-root","/workspace/data","--offline-confirmed").stdout)
        assert restored["access_reset"]["sessions_revoked"] >= 2
        assert restored["access_reset"]["public_grants_revoked"] >= 1
        assert pilot.workspace_volume != original_volume
        report["checks"].append("fresh_volume_verified_restore_and_audited_access_reset")
        policy = {"synthetic_only":True,"auditor_room_grace_days":1,"legal_holds":{"owners":[],"record_ids":[active_room["id"]]}}
        # This is a new script-owned private file, never an existing user policy.
        (pilot.state/"archives"/"retention-policy.json").write_text(json.dumps(policy),encoding="utf-8")
        planned = json.loads(ops(pilot,"retention-plan","--data-dir","/workspace/data","--policy","/archives/retention-policy.json",
            "--output","/archives/retention-plan.json").stdout)
        assert planned["status"] == "dry_run_only"
        assert planned["counts"].get("assurance_records") == 1
        assert planned["counts"].get("rate_limit_events",0) >= 1
        # No confirmation means no apply. Correct confirmation is explicit and audited.
        rejected = ops(pilot,"retention-apply","--data-dir","/workspace/data","--policy","/archives/retention-policy.json",
            "--plan","/archives/retention-plan.json","--confirm-sha256","0"*64,"--offline-confirmed",check=False)
        assert rejected.returncode == 2
        applied = json.loads(ops(pilot,"retention-apply","--data-dir","/workspace/data","--policy","/archives/retention-policy.json",
            "--plan","/archives/retention-plan.json","--confirm-sha256",planned["plan_sha256"],"--offline-confirmed").stdout)
        assert applied["counts"] == planned["counts"]
        report["checks"].append("dry_run_retention_wrong_confirmation_rejected_and_audited_apply")
        pilot.compose("up","--detach","--force-recreate","--wait","--wait-timeout","240",*WRITERS,log_output=True)
        # Same proxy CA and same operator TOKEN_SECRET: old credentials must still
        # be rejected because restore reset revoked their persisted access state.
        with pilot.client(headers={"Origin":ORIGIN}) as client:
            assert client.get("/api/documents/auth/me",headers={"Authorization":"Bearer "+old_session}).status_code == 401
            assert client.get(f"/api/auditor-room/public/{active_room['id']}",headers={"Authorization":"Bearer "+token}).status_code == 404
            expect(client.post("/api/documents/auth/login",json={k:accounts["analyst"][k] for k in ("username","password")}))
            evaluation = expect(client.post(f"/api/vendor-promises/{promise['id']}/evaluate",json={
                "evidence_document_id":csv["document_id"],"period_start":"2026-11-01","period_end":"2026-11-30"}),201)
            assert evaluation["data"]["totals"] == {"pass":1,"fail":2,"unknown":0}
            old = expect(client.get(f"/api/auditor-room/{expired_room['id']}"))
            assert old["data"]["status"] == "retention_purged"
            assert "pilot@example.test" not in json.dumps(old)
            kept = expect(client.get(f"/api/auditor-room/{active_room['id']}"))
            assert kept["data"]["status"] == "revoked"
            assert client.get("/api/openapi.json").status_code == 404
        report["checks"].append("restored_users_sources_contracts_and_privacy_tombstones_work")
        report["checks"].append("old_session_and_public_link_do_not_resurrect")
        report["observed_restore_and_restart_seconds"] = round(time.monotonic()-started,2)
        report["status"] = "passed"
        (pilot.state/"recovery-result.json").write_text(json.dumps(report,indent=2),encoding="utf-8")
        print(json.dumps(report,indent=2),flush=True)
        # Context cleanup removes only its labelled test resources; original
        # volume stayed intact throughout restoration, and no live stack was used.


if __name__ == "__main__":
    main()
