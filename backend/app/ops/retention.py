"""Offline, synthetic-only retention. No application imports or implicit schema creation."""
from __future__ import annotations

import hashlib
import hmac
import json
import math
import sqlite3
import stat
from datetime import datetime, timedelta, timezone
from pathlib import Path
from app.ops.paths import workspace_root

_COLUMNS = {
    "auth_sessions": "session_hash username role expires_at",
    "rate_limit_events": "id bucket operation at",
    "audit_events": "sequence id timestamp action username details",
    "assurance_records": "id kind owner created_at updated_at revision data",
    "assurance_events": "sequence record_id kind owner recorded_at revision action actor data",
    "auditor_room_access": "room_id token_sha256 snapshot expires_at max_views views revoked",
    "conversation_messages": "sequence owner session_id role content created_at",
    "answer_feedback": "id owner session_id query helpful comment created_at",
    "document_jobs": "id owner kind status stage payload result error attempts lease_until created_at updated_at",
}
_DEFAULTS = {"synthetic_only": True, "max_actions": 500, "rate_limit_retention_days": 1,
             "auditor_room_grace_days": None, "conversation_retention_days": None,
             "feedback_retention_days": None, "completed_job_retention_days": None,
             "legal_holds": {"owners": [], "record_ids": []}}
_MAX_SCAN = 100000


def _json(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


def _digest(value):
    return hashlib.sha256(_json(value).encode("utf-8")).hexdigest()


def plan_sha256(plan: dict) -> str:
    """Hash the entire plan, not just its action list."""
    return _digest(plan)


def _policy(policy):
    if not isinstance(policy, dict) or set(policy) - set(_DEFAULTS):
        raise ValueError("Unknown retention policy fields")
    result = {**_DEFAULTS, **policy}
    if result["synthetic_only"] is not True:
        raise ValueError("Retention is restricted to explicitly acknowledged synthetic data")
    # Require affirmative acknowledgement, not an implicit default.
    if policy.get("synthetic_only") is not True:
        raise ValueError("synthetic_only:true is required")
    cap = result["max_actions"]
    if type(cap) is not int or not 1 <= cap <= 10000:
        raise ValueError("max_actions must be between 1 and 10000")
    for key in (k for k in result if k.endswith("_days")):
        value = result[key]
        if value is None and key != "rate_limit_retention_days":
            continue
        if type(value) not in (int, float) or not math.isfinite(value) or not 1 <= value <= 36500:
            raise ValueError("Retention/grace days must be between 1 and 36500")
    holds = result["legal_holds"]
    if not isinstance(holds, dict) or set(holds) != {"owners", "record_ids"}:
        raise ValueError("legal_holds requires owners and record_ids lists")
    for values in holds.values():
        if not isinstance(values, list) or any(not isinstance(v, str) or not v for v in values):
            raise ValueError("Legal hold identifiers must be nonempty strings")
    return result


def _is_link(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    # Python 3.11 lacks Path.is_junction: reject every Windows reparse point.
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, "st_file_attributes", 0) & 0x400)


def _root(data_dir):
    path = Path(data_dir).absolute()
    for part in (path, *path.parents):
        if _is_link(part):
            raise ValueError("Symlinks/junctions are not allowed")
    if not path.is_dir():
        raise ValueError("Existing data directory required")
    db = path / "state.sqlite3"
    for candidate in (db, Path(str(db) + "-wal"), Path(str(db) + "-shm"), Path(str(db) + "-journal")):
        if _is_link(candidate):
            raise ValueError("Unsafe database path")
    if not db.is_file():
        raise ValueError("Existing state.sqlite3 required")
    return workspace_root(path)


def _connect(data_dir, *, write=False):
    root, path = _root(data_dir)
    db = sqlite3.connect(path.as_uri() + ("?mode=rw" if write else "?mode=ro"), uri=True, timeout=5)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA trusted_schema=OFF")
    if write:
        db.execute("PRAGMA secure_delete=ON")
    return root, db


def _tables(db, policy):
    names = {"auth_sessions", "rate_limit_events", "audit_events"}
    if policy["auditor_room_grace_days"] is not None:
        names.update(("assurance_records", "assurance_events", "auditor_room_access"))
    for key, table in (("conversation_retention_days", "conversation_messages"),
                       ("feedback_retention_days", "answer_feedback"),
                       ("completed_job_retention_days", "document_jobs")):
        if policy[key] is not None:
            names.add(table)
    for name in sorted(names):
        schema = db.execute("SELECT type FROM sqlite_master WHERE name=?", (name,)).fetchone()
        if not schema or schema[0] != "table":
            raise ValueError("Required retention schema missing")
        # Identifiers come exclusively from this module's allowlist.
        columns = [r[1] for r in db.execute("PRAGMA table_info(" + name + ")")]
        if columns != _COLUMNS[name].split():
            raise ValueError("Unsupported retention schema")
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='trigger' AND tbl_name=?", (name,)).fetchone():
            raise ValueError("Triggers are not supported by retention")
    return names


def _time(value):
    stamp = datetime.fromisoformat(value)
    if stamp.tzinfo is None or stamp.utcoffset() is None:
        raise ValueError("Aware timestamps required")
    return stamp.astimezone(timezone.utc)


def _rows(db, table):
    rows = db.execute("SELECT * FROM " + table + " LIMIT ?", (_MAX_SCAN + 1,)).fetchall()
    if len(rows) > _MAX_SCAN:
        raise ValueError("Retention scan cap exceeded; use a separately reviewed procedure")
    return [dict(row) for row in rows]


def _build(db, root, policy, exact_policy, now):
    tables = _tables(db, policy)
    owners = set(policy["legal_holds"]["owners"])
    owners |= {hashlib.sha256(o.encode()).hexdigest() for o in owners}
    held = set(policy["legal_holds"]["record_ids"])
    actions = []

    def add(table, identifier, row, **extra):
        actions.append({"table": table, "id": identifier, "row_sha256": _digest(row), **extra})
        if len(actions) > policy["max_actions"]:
            raise ValueError("Retention action cap exceeded; no partial plan produced")

    for row in _rows(db, "auth_sessions"):
        if row["username"] not in owners and row["session_hash"] not in held and row["expires_at"] <= now.timestamp():
            add("auth_sessions", row["session_hash"], row)
    for row in _rows(db, "rate_limit_events"):
        # Buckets can encode hashed usernames; substring holds intentionally overprotect.
        if not any(owner in row["bucket"] for owner in owners) and row["id"] not in held and row["at"] < (now - timedelta(days=policy["rate_limit_retention_days"])).timestamp():
            add("rate_limit_events", row["id"], row)
    if "assurance_records" in tables:
        events_by_record = {}
        for event in _rows(db, "assurance_events"):
            events_by_record.setdefault(event["record_id"], []).append(event)
        access = {r["room_id"]: r for r in _rows(db, "auditor_room_access")}
        cutoff = now - timedelta(days=policy["auditor_room_grace_days"])
        for row in _rows(db, "assurance_records"):
            if row["kind"] != "audit_room" or row["id"] in held or row["owner"] in owners:
                continue
            history = sorted(events_by_record.get(row["id"], []), key=lambda e: e["sequence"])
            if any(e["owner"] in owners for e in history):
                continue
            data = json.loads(row["data"])
            grant = access.get(row["id"])
            if data.get("status") == "retention_purged" or grant is None:
                continue
            expired = grant["expires_at"] <= cutoff.timestamp()
            revoked = grant["revoked"] == 1 and data.get("revoked_at") and _time(data["revoked_at"]) <= cutoff
            if expired or revoked:
                add("assurance_records", row["id"], row, events_sha256=_digest(history),
                    access_sha256=_digest(grant), event_count=len(history))
    for table, key, id_column, date_column in (
        ("conversation_messages", "conversation_retention_days", "sequence", "created_at"),
        ("answer_feedback", "feedback_retention_days", "id", "created_at"),
        ("document_jobs", "completed_job_retention_days", "id", "updated_at"),
    ):
        if table not in tables:
            continue
        for row in _rows(db, table):
            if row["owner"] in owners or str(row[id_column]) in held:
                continue
            if table == "document_jobs" and row["status"] != "completed":
                continue
            if _time(row[date_column]) < now - timedelta(days=policy[key]):
                if table == "document_jobs" and row["payload"] == "{}" and row["result"] is None and row["error"] is None:
                    continue
                add(table, row[id_column], row)
    actions.sort(key=lambda a: (a["table"], str(a["id"])))
    counts = {table: sum(a["table"] == table for a in actions) for table in sorted({a["table"] for a in actions})}
    room_actions = [a for a in actions if a["table"] == "assurance_records"]
    if room_actions:
        counts["assurance_events"] = sum(a["event_count"] for a in room_actions)
        counts["auditor_room_access"] = len(room_actions)
    result = {"format_version": 1, "created_at": now.isoformat(), "data_root_sha256": _digest(str(root)),
              "policy_sha256": _digest(exact_policy), "actions": actions, "counts": counts}
    result["plan_id"] = _digest(result)
    return result


def create_plan(data_dir: Path, policy: dict, *, now: datetime | None = None) -> dict:
    """Read-only dry run. Policy must explicitly acknowledge synthetic-only data."""
    validated = _policy(policy)
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("now must be timezone-aware")
    root, db = _connect(data_dir)
    try:
        db.execute("BEGIN")
        return _build(db, root, validated, policy, now.astimezone(timezone.utc))
    finally:
        db.close()


def _tombstone(raw):
    data = json.loads(raw)
    digests = set()

    def walk(value):
        if isinstance(value, dict):
            for key, item in value.items():
                if key == "source_sha256" and isinstance(item, str) and len(item) == 64 and all(c in "0123456789abcdef" for c in item):
                    digests.add(item)
                else:
                    walk(item)
        elif isinstance(value, list):
            for item in value:
                walk(item)
    walk(data)
    return _json({"status": "retention_purged", "original_data_sha256": hashlib.sha256(raw.encode()).hexdigest(),
                  "source_sha256": sorted(digests)})


def apply_plan(data_dir: Path, plan: dict, policy: dict, *, confirm_sha256: str, offline_confirmed: bool) -> dict:
    """Revalidate the whole plan before any mutation in one immediate transaction."""
    validated = _policy(policy)
    if offline_confirmed is not True:
        raise ValueError("Explicit offline confirmation required")
    digest = plan_sha256(plan)
    if not isinstance(confirm_sha256, str) or not hmac.compare_digest(digest, confirm_sha256):
        raise ValueError("Plan SHA256 confirmation mismatch")
    root, db = _connect(data_dir, write=True)
    try:
        db.execute("BEGIN IMMEDIATE")
        if not isinstance(plan, dict) or not isinstance(plan.get("created_at"), str):
            raise ValueError("Invalid retention plan")
        expected = _build(db, root, validated, policy, _time(plan["created_at"]))
        if _json(expected) != _json(plan):
            raise ValueError("Stale plan, changed policy, data root, row, event or access set")
        if db.execute("SELECT 1 FROM audit_events WHERE action='pilot.retention.applied' AND id=?", (plan["plan_id"],)).fetchone():
            raise ValueError("Plan already applied")
        for action in plan["actions"]:
            table, identifier = action["table"], action["id"]
            if table == "assurance_records":
                row = db.execute("SELECT data FROM assurance_records WHERE id=?", (identifier,)).fetchone()
                db.execute("UPDATE assurance_records SET data=? WHERE id=?", (_tombstone(row[0]), identifier))
                for event in db.execute("SELECT sequence,data FROM assurance_events WHERE record_id=?", (identifier,)).fetchall():
                    db.execute("UPDATE assurance_events SET data=? WHERE sequence=?", (_tombstone(event[1]), event[0]))
                db.execute("DELETE FROM auditor_room_access WHERE room_id=?", (identifier,))
            elif table == "document_jobs":
                db.execute("UPDATE document_jobs SET payload='{}',result=NULL,error=NULL WHERE id=?", (identifier,))
            else:
                column = {"auth_sessions": "session_hash", "rate_limit_events": "id",
                          "conversation_messages": "sequence", "answer_feedback": "id"}[table]
                db.execute("DELETE FROM " + table + " WHERE " + column + "=?", (identifier,))
        result = {"plan_id": plan["plan_id"], "plan_sha256": digest, "counts": plan["counts"]}
        db.execute("INSERT INTO audit_events(id,timestamp,action,username,details) VALUES(?,?,?,?,?)",
                   (plan["plan_id"], datetime.now(timezone.utc).isoformat(), "pilot.retention.applied", "pilot-retention", _json(result)))
        db.commit()
        return result
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()
