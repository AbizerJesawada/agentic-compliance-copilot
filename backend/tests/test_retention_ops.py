"""Synthetic, local SQLite fixtures; no application configuration or network."""
import hashlib
import json
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from app.ops.retention import apply_plan, create_plan, plan_sha256

NOW = datetime(2026, 1, 20, tzinfo=timezone.utc)
OLD = (NOW - timedelta(days=30)).isoformat()
POLICY = {"synthetic_only": True}
DDL = """
CREATE TABLE auth_sessions(session_hash TEXT PRIMARY KEY,username TEXT,role TEXT,expires_at REAL);
CREATE TABLE rate_limit_events(id TEXT PRIMARY KEY,bucket TEXT,operation TEXT,at REAL);
CREATE TABLE audit_events(sequence INTEGER PRIMARY KEY AUTOINCREMENT,id TEXT UNIQUE,timestamp TEXT,action TEXT,username TEXT,details TEXT);
CREATE TABLE assurance_records(id TEXT PRIMARY KEY,kind TEXT,owner TEXT,created_at TEXT,updated_at TEXT,revision INTEGER,data TEXT);
CREATE TABLE assurance_events(sequence INTEGER PRIMARY KEY AUTOINCREMENT,record_id TEXT,kind TEXT,owner TEXT,recorded_at TEXT,revision INTEGER,action TEXT,actor TEXT,data TEXT);
CREATE TABLE auditor_room_access(room_id TEXT PRIMARY KEY,token_sha256 TEXT,snapshot TEXT,expires_at REAL,max_views INTEGER,views INTEGER,revoked INTEGER);
CREATE TABLE conversation_messages(sequence INTEGER PRIMARY KEY AUTOINCREMENT,owner TEXT,session_id TEXT,role TEXT,content TEXT,created_at TEXT);
CREATE TABLE answer_feedback(id TEXT PRIMARY KEY,owner TEXT,session_id TEXT,query TEXT,helpful INTEGER,comment TEXT,created_at TEXT);
CREATE TABLE document_jobs(id TEXT PRIMARY KEY,owner TEXT,kind TEXT,status TEXT,stage TEXT,payload TEXT,result TEXT,error TEXT,attempts INTEGER,lease_until TEXT,created_at TEXT,updated_at TEXT);
CREATE TABLE documents(id TEXT PRIMARY KEY,content TEXT);
"""


@pytest.fixture
def data(tmp_path):
    db = sqlite3.connect(tmp_path / "state.sqlite3")
    db.executescript(DDL)
    db.execute("INSERT INTO auth_sessions VALUES('expired-digest','synthetic','analyst',?)", (NOW.timestamp() - 10,))
    db.execute("INSERT INTO auth_sessions VALUES('fresh-digest','synthetic','analyst',?)", (NOW.timestamp() + 1000,))
    db.execute("INSERT INTO rate_limit_events VALUES('old-rate','synthetic','login',?)", ((NOW - timedelta(days=3)).timestamp(),))
    db.execute("INSERT INTO rate_limit_events VALUES('fresh-rate','synthetic','login',?)", (NOW.timestamp(),))
    db.execute("INSERT INTO documents VALUES('keep','SYNTHETIC DOCUMENT')")
    db.commit()
    db.close()
    return tmp_path


def run(data, sql, args=()):
    with sqlite3.connect(data / "state.sqlite3") as db:
        return db.execute(sql, args).fetchall()


def room(data, identifier="room", *, owner="synthetic", historical_owner=None, expired=True, revoked=False, kind="audit_room"):
    source_digest = hashlib.sha256(b"SYNTHETIC ORIGINAL").hexdigest()
    raw = json.dumps({"status": "revoked" if revoked else "published", "revoked_at": OLD,
                      "items": [{"original_text": "SYNTHETIC ORIGINAL", "redacted_text": "SYNTHETIC PUBLIC", "source_sha256": source_digest}]})
    run(data, "INSERT INTO assurance_records VALUES(?,?,?,?,?,?,?)", (identifier, kind, owner, OLD, OLD, 2, raw))
    for rev in (1, 2):
        run(data, "INSERT INTO assurance_events(record_id,kind,owner,recorded_at,revision,action,actor,data) VALUES(?,?,?,?,?,?,?,?)",
            (identifier, kind, historical_owner or owner, OLD, rev, "auditor_room.published", "synthetic-reviewer", raw))
    run(data, "INSERT INTO auditor_room_access VALUES(?,?,?,?,?,?,?)",
        (identifier, hashlib.sha256(b"synthetic-token").hexdigest(), '{"text":"SYNTHETIC PUBLIC"}',
         (NOW + timedelta(days=-10 if expired else 10)).timestamp(), 10, 1, int(revoked)))
    return raw, source_digest


def apply(data, plan, policy=POLICY):
    return apply_plan(data, plan, policy, confirm_sha256=plan_sha256(plan), offline_confirmed=True)


def test_default_dry_run_and_minimal_audit(data):
    plan = create_plan(data, POLICY, now=NOW)
    assert plan["counts"] == {"auth_sessions": 1, "rate_limit_events": 1}
    assert run(data, "SELECT count(*) FROM auth_sessions") == [(2,)]
    assert "synthetic" not in json.dumps(plan)
    result = apply(data, plan)
    assert result["counts"] == plan["counts"]
    assert run(data, "SELECT session_hash FROM auth_sessions") == [("fresh-digest",)]
    assert run(data, "SELECT id FROM rate_limit_events") == [("fresh-rate",)]
    audit = run(data, "SELECT action,username,details FROM audit_events")[0]
    assert audit[:2] == ("pilot.retention.applied", "pilot-retention")
    assert json.loads(audit[2]) == result
    assert run(data, "SELECT content FROM documents") == [("SYNTHETIC DOCUMENT",)]


def test_room_tombstones_every_snapshot_but_preserves_history(data):
    raw, source_digest = room(data)
    room(data, "fresh", expired=False)
    room(data, "not-room", kind="vendor_promise")
    policy = {**POLICY, "auditor_room_grace_days": 3}
    before = run(data, "SELECT sequence,record_id,kind,owner,recorded_at,revision,action,actor FROM assurance_events WHERE record_id='room'")
    plan = create_plan(data, policy, now=NOW)
    assert plan["counts"]["assurance_records"] == 1
    assert plan["counts"]["assurance_events"] == 2
    assert plan["counts"]["auditor_room_access"] == 1
    assert not any(text in json.dumps(plan) for text in ("SYNTHETIC ORIGINAL", "SYNTHETIC PUBLIC", "synthetic-token"))
    apply(data, plan, policy)
    assert run(data, "SELECT sequence,record_id,kind,owner,recorded_at,revision,action,actor FROM assurance_events WHERE record_id='room'") == before
    for (value,) in run(data, "SELECT data FROM assurance_records WHERE id='room' UNION ALL SELECT data FROM assurance_events WHERE record_id='room'"):
        tombstone = json.loads(value)
        assert tombstone == {"status": "retention_purged", "original_data_sha256": hashlib.sha256(raw.encode()).hexdigest(), "source_sha256": [source_digest]}
    assert run(data, "SELECT count(*) FROM auditor_room_access WHERE room_id='room'") == [(0,)]
    assert "SYNTHETIC ORIGINAL" in run(data, "SELECT data FROM assurance_records WHERE id='fresh'")[0][0]
    assert "SYNTHETIC ORIGINAL" in run(data, "SELECT data FROM assurance_records WHERE id='not-room'")[0][0]


def test_holds_protect_original_owner_and_record_id(data):
    room(data, "changed-owner", owner="new-owner", historical_owner="original-owner")
    room(data, "held-id")
    room(data, "held-current", owner="held-owner")
    policy = {**POLICY, "auditor_room_grace_days": 3,
              "legal_holds": {"owners": ["original-owner", "held-owner"], "record_ids": ["held-id"]}}
    assert not any(a["table"] == "assurance_records" for a in create_plan(data, policy, now=NOW)["actions"])


@pytest.mark.parametrize("mutation", [
    "UPDATE assurance_records SET revision=revision+1 WHERE id='room'",
    "UPDATE assurance_records SET data='{}' WHERE id='room'",
    "UPDATE assurance_events SET data='{}' WHERE record_id='room'",
    "INSERT INTO assurance_events(record_id,kind,owner,recorded_at,revision,action,actor,data) VALUES('room','audit_room','new','2020-01-01T00:00:00+00:00',3,'new','actor','{}')",
    "UPDATE auditor_room_access SET views=views+1 WHERE room_id='room'",
    "DELETE FROM auditor_room_access WHERE room_id='room'",
])
def test_stale_plan_rolls_back_all_changes(data, mutation):
    room(data)
    policy = {**POLICY, "auditor_room_grace_days": 3}
    plan = create_plan(data, policy, now=NOW)
    run(data, mutation)
    with pytest.raises(ValueError, match="Stale"):
        apply(data, plan, policy)
    assert run(data, "SELECT count(*) FROM auth_sessions") == [(2,)]
    assert run(data, "SELECT count(*) FROM audit_events") == [(0,)]
    assert run(data, "SELECT count(*) FROM auditor_room_access") == ([(0,)] if mutation.startswith("DELETE") else [(1,)])


def test_apply_confirmation_root_policy_and_tamper_fail_closed(data, tmp_path):
    plan = create_plan(data, POLICY, now=NOW)
    with pytest.raises(ValueError, match="offline"):
        apply_plan(data, plan, POLICY, confirm_sha256=plan_sha256(plan), offline_confirmed=False)
    with pytest.raises(ValueError, match="SHA256"):
        apply_plan(data, plan, POLICY, confirm_sha256="0" * 64, offline_confirmed=True)
    with pytest.raises(ValueError, match="Stale"):
        apply(data, plan, {**POLICY, "max_actions": 500})  # exact policy hash, even equivalent defaults
    copied = data / "other"
    copied.mkdir()
    import shutil
    shutil.copyfile(data / "state.sqlite3", copied / "state.sqlite3")
    with pytest.raises(ValueError, match="Stale"):
        apply(copied, plan)
    plan["counts"] = {}
    with pytest.raises(ValueError, match="Stale"):
        apply(data, plan)
    assert run(data, "SELECT count(*) FROM auth_sessions") == [(2,)]


def test_optional_content_cleanup_and_hashed_owner_holds(data):
    owner_hash = hashlib.sha256(b"held-owner").hexdigest()
    for owner in ("synthetic", owner_hash):
        run(data, "INSERT INTO conversation_messages(owner,session_id,role,content,created_at) VALUES(?,?,?,?,?)", (owner, "session", "user", "SYNTHETIC CHAT", OLD))
    run(data, "INSERT INTO answer_feedback VALUES('feedback','synthetic','session','SYNTHETIC QUERY',1,'SYNTHETIC COMMENT',?)", (OLD,))
    run(data, "INSERT INTO conversation_messages(owner,session_id,role,content,created_at) VALUES(?,?,?,?,?)", ("fresh", "session", "user", "FRESH CHAT", NOW.isoformat()))
    run(data, "INSERT INTO answer_feedback VALUES('fresh-feedback','fresh','session','FRESH QUERY',1,'FRESH COMMENT',?)", (NOW.isoformat(),))
    for status in ("completed", "failed", "queued", "running"):
        run(data, "INSERT INTO document_jobs VALUES(?,?,?,?,?,?,?,?,?,?,?,?)", (status, "synthetic", "process", status, status, '{"text":"SYNTHETIC PAYLOAD"}', '{"text":"SYNTHETIC RESULT"}', "SYNTHETIC ERROR", 1, None, OLD, OLD))
    policy = {**POLICY, "conversation_retention_days": 3, "feedback_retention_days": 3,
              "completed_job_retention_days": 3, "legal_holds": {"owners": ["held-owner"], "record_ids": []}}
    apply(data, create_plan(data, policy, now=NOW), policy)
    assert run(data, "SELECT owner FROM conversation_messages ORDER BY sequence") == [(owner_hash,), ("fresh",)]
    assert run(data, "SELECT id FROM answer_feedback") == [("fresh-feedback",)]
    assert run(data, "SELECT payload,result,error FROM document_jobs WHERE id='completed'") == [("{}", None, None)]
    assert all("SYNTHETIC PAYLOAD" in r[0] for r in run(data, "SELECT payload FROM document_jobs WHERE id!='completed'"))


def test_revoked_grace_and_fresh_records(data):
    room(data, "revoked", expired=False, revoked=True)
    room(data, "fresh-revoked", expired=False, revoked=True)
    run(data, "UPDATE assurance_records SET data=replace(data,?,?) WHERE id='fresh-revoked'", (OLD, NOW.isoformat()))
    policy = {**POLICY, "auditor_room_grace_days": 3}
    ids = [a["id"] for a in create_plan(data, policy, now=NOW)["actions"] if a["table"] == "assurance_records"]
    assert ids == ["revoked"]


def test_missing_schema_db_caps_naive_and_bad_policy(data):
    with pytest.raises(ValueError):
        create_plan(data, {}, now=NOW)
    with pytest.raises(ValueError):
        create_plan(data, {**POLICY, "max_actions": 1}, now=NOW)
    with pytest.raises(ValueError):
        create_plan(data, POLICY, now=datetime(2026, 1, 20))
    with pytest.raises(ValueError):
        create_plan(data, {**POLICY, "client_sql": "DELETE FROM documents"}, now=NOW)
    missing = data / "missing"
    missing.mkdir()
    with pytest.raises(ValueError):
        create_plan(missing, POLICY, now=NOW)
    assert not (missing / "state.sqlite3").exists()
    run(data, "DROP TABLE audit_events")
    with pytest.raises(ValueError, match="schema"):
        create_plan(data, POLICY, now=NOW)


def test_trigger_refused_and_audit_failure_rolls_back(data):
    run(data, "CREATE TRIGGER bad AFTER DELETE ON auth_sessions BEGIN DELETE FROM documents; END")
    with pytest.raises(ValueError, match="Triggers"):
        create_plan(data, POLICY, now=NOW)
    run(data, "DROP TRIGGER bad")
    plan = create_plan(data, POLICY, now=NOW)
    # Audit ID collision causes failure after mutations; transaction must roll back.
    run(data, "INSERT INTO audit_events(id,timestamp,action,username,details) VALUES(?,?,?,?,?)", (plan["plan_id"], OLD, "preexisting", "synthetic", "{}"))
    with pytest.raises(sqlite3.IntegrityError):
        apply(data, plan)
    assert run(data, "SELECT count(*) FROM auth_sessions") == [(2,)]
    assert run(data, "SELECT count(*) FROM rate_limit_events") == [(2,)]


def test_missing_optional_schema_and_schema_shape_fail_closed(data):
    run(data, "DROP TABLE conversation_messages")
    with pytest.raises(ValueError, match="schema"):
        create_plan(data, {**POLICY, "conversation_retention_days": 3}, now=NOW)
    run(data, "ALTER TABLE auth_sessions ADD COLUMN unsupported TEXT")
    with pytest.raises(ValueError, match="schema"):
        create_plan(data, POLICY, now=NOW)


def test_symlink_data_root_refused(data):
    link = data / "linked-root"
    try:
        link.symlink_to(data, target_is_directory=True)
    except OSError:
        pytest.skip("Windows symlink creation privilege unavailable")
    with pytest.raises(ValueError, match="Symlinks"):
        create_plan(link, POLICY, now=NOW)


def test_windows_reparse_point_rejected_without_python312(data, monkeypatch):
    from types import SimpleNamespace
    original = Path.lstat

    def lstat(path):
        if path == data:
            return SimpleNamespace(st_mode=0o040755, st_file_attributes=0x400)
        return original(path)

    monkeypatch.setattr(Path, "lstat", lstat)
    with pytest.raises(ValueError, match="Symlinks/junctions"):
        create_plan(data, POLICY, now=NOW)


def test_auth_rate_holds_and_stale_auth_rollback(data):
    policy = {**POLICY, "legal_holds": {"owners": ["synthetic"], "record_ids": []}}
    assert create_plan(data, policy, now=NOW)["actions"] == []
    plan = create_plan(data, POLICY, now=NOW)
    run(data, "UPDATE auth_sessions SET expires_at=expires_at+1 WHERE session_hash='expired-digest'")
    with pytest.raises(ValueError, match="Stale"):
        apply(data, plan)
    assert run(data, "SELECT count(*) FROM rate_limit_events") == [(2,)]


def test_public_404_after_purge_without_app_imports(data):
    # Execute the actual public_view body with only its dependencies replaced.
    # This avoids importing config/LLM/network just to verify public endpoint semantics.
    import ast
    import contextlib
    import hmac
    from fastapi import HTTPException
    from types import SimpleNamespace
    source = Path(__file__).parents[1] / "app" / "services" / "auditor_room.py"
    module = ast.parse(source.read_text(encoding="utf-8"))
    node = next(n for n in module.body if isinstance(n, ast.FunctionDef) and n.name == "public_view")

    @contextlib.contextmanager
    def transaction():
        with sqlite3.connect(data / "state.sqlite3") as db:
            yield db

    namespace = {"transaction": transaction, "prepare": lambda db: None, "hashlib": hashlib,
                 "hmac": hmac, "datetime": SimpleNamespace(now=lambda tz: NOW), "timezone": timezone,
                 "HTTPException": HTTPException, "json": json}
    exec(compile(ast.Module(body=[node], type_ignores=[]), str(source), "exec"), namespace)
    room(data, expired=False, revoked=True)
    policy = {**POLICY, "auditor_room_grace_days": 3}
    apply(data, create_plan(data, policy, now=NOW), policy)
    with pytest.raises(HTTPException) as error:
        namespace["public_view"]("room", "synthetic-token")
    assert error.value.status_code == 404
