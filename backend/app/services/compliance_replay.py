"""Bitemporal replay from append-only facts, never present-day mutable sources."""
from collections import defaultdict
from datetime import date, datetime, time, timezone
import json

from fastapi import HTTPException
from app.services import assurance_store as store


def instant(value: str) -> datetime:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError("A timezone-aware timestamp is required.")
    return parsed.astimezone(timezone.utc)


def register_policy(db, user: dict, data: dict, *, source: dict) -> dict:
    if user["role"] not in {"reviewer", "admin"}:
        raise HTTPException(403, "Reviewer access is required.")
    if not data["series_key"].strip():
        raise HTTPException(422, "Enter an explicit policy series key.")
    if data.get("valid_until") and data["valid_until"] <= data["valid_from"]:
        raise HTTPException(422, "Policy valid_until must be after valid_from (exclusive end).")
    # The caller snapshots ALL extracted text before entering this transaction.
    if source["document_version"] != data["document_version"]:
        raise HTTPException(409, "Selected document version does not match the registered document.")
    return store.create_record(db, "policy_timeline", user["username"], {
        **data, "source": source,
    }, "policy_timeline.registered")


def historical_records(db, user: dict, known_at: datetime) -> list[dict]:
    """Latest known revision, not a join to the current record or document registry."""
    store.prepare(db)
    sql = ("SELECT sequence,record_id,kind,owner,recorded_at,revision,action,actor,data "
           "FROM assurance_events WHERE kind IN ('exception','policy_timeline','live_run','vendor_evaluation')")
    args = ()
    if user["role"] not in {"reviewer", "admin"}:
        sql += " AND owner=?"
        args = (user["username"],)
    chosen = {}
    for sequence, record_id, kind, owner, recorded_at, revision, action, actor, payload in db.execute(sql, args):
        if instant(recorded_at) > known_at:
            continue
        previous = chosen.get(record_id)
        if previous and (previous["revision"], previous["sequence"]) >= (revision, sequence):
            continue
        chosen[record_id] = {"id": record_id, "kind": kind, "owner": owner, "revision": revision,
                             "sequence": sequence, "recorded_at": recorded_at, "action": action,
                             "actor": actor, "data": json.loads(payload)}
    return sorted(chosen.values(), key=lambda r: (r["kind"], r["id"]))


def policy_contains(data: dict, as_of: date) -> bool:
    start, end = data.get("valid_from"), data.get("valid_until")
    return bool(start and date.fromisoformat(start) <= as_of and (not end or as_of < date.fromisoformat(end)))


def exception_coverage(data: dict, as_of: date) -> bool:
    # Approvals cannot retroactively cover earlier days; a known revocation only
    # terminates coverage on its UTC date, not the preceding historical interval.
    if data.get("status") not in {"approved", "revoked"} or not data.get("approved_at"):
        return False
    if not date.fromisoformat(data["valid_from"]) <= as_of <= date.fromisoformat(data["expires_on"]):
        return False
    if instant(data["approved_at"]).date() > as_of:
        return False
    return not data.get("revoked_at") or as_of < instant(data["revoked_at"]).date()


def source_state(record: dict, as_of: date) -> dict:
    data = record["data"]
    result = {**record, "state": "unknown", "reason": "No explicit matching scope/time coverage.", "checks": [],
              "projection_as_of": as_of.isoformat(), "data_semantics": "original_source_snapshot_not_day_verdict"}
    raw_checks = data.get("checks", [])
    if isinstance(raw_checks, dict):
        raw_checks = [{"control_key": key, **check} for key, check in raw_checks.items()]
    start, end = data.get("period_start"), data.get("period_end")
    day_start = datetime.combine(as_of, time.min, timezone.utc)
    # A replay date means a WHOLE UTC day, not a guessed upload/observation time.
    from datetime import timedelta
    day_end = day_start + timedelta(days=1)
    try:
        if record["kind"] == "vendor_evaluation" and start and end and len(start) == len(end) == 10:
            # Vendor observation windows are inclusive explicit UTC calendar dates.
            full_day = date.fromisoformat(start) <= as_of <= date.fromisoformat(end)
            exact_day = date.fromisoformat(start) == as_of == date.fromisoformat(end)
        else:
            full_day = bool(start and end and instant(start) <= day_start and instant(end) >= day_end)
            exact_day = bool(start and end and instant(start) == day_start and instant(end) == day_end)
    except (ValueError, TypeError):
        full_day = exact_day = False
    if not full_day:
        return result
    if not exact_day:
        result["reason"] = "Source aggregate spans a broader interval; its pass/fail cannot be attributed to this individual day."
        result["checks"] = [{**check, "status": "unknown"} for check in raw_checks]
        return result
    if record["kind"] == "live_run":
        verified = data.get("source_type") == "github_api" and data.get("coverage_complete") is True
        for check in raw_checks:
            # Branch protection observations are point-in-time, never period proof.
            period_check = check.get("control_key") == "merged_pr_approvals"
            trusted = verified and period_check
            result["checks"].append({**check, "status": check.get("status", "unknown") if trusted else "unknown"})
        result["state"] = "source_states_only" if verified else "unknown"
        result["reason"] = "Period PR checks preserved; branch configuration remains point-in-time and unknown historically."
    else:
        result["state"] = "source_states_only" if data.get("status") == "fail" else "unknown"
        result["observed_status"] = data.get("status", "unknown")
        result["checks"] = data.get("checks", [])
        result["promise_id"] = data.get("promise_id")
        result["promise_states"] = data.get("promise_states", data.get("promises", []))
        result["reason"] = "Recorded promise/observation states only; imported passing rows cannot prove whole-period compliance."
    return result


def replay(db, user: dict, *, as_of: date, scope, known_at: datetime | None = None) -> dict:
    now = datetime.now(timezone.utc)
    known_at = known_at or now
    if known_at.tzinfo is None or known_at.utcoffset() is None:
        raise HTTPException(422, "known_at must be timezone-aware.")
    known_at = known_at.astimezone(timezone.utc)
    if known_at > now:
        raise HTTPException(422, "known_at cannot be in the future.")
    if as_of > now.date():
        raise HTTPException(422, "Historical replay as_of cannot be in the future.")
    records = historical_records(db, user, known_at)
    scoped = [r for r in records if r["data"].get("scope") == scope]
    policies = [r for r in scoped if r["kind"] == "policy_timeline" and policy_contains(r["data"], as_of)]
    groups = defaultdict(list)
    for policy in policies:
        groups[policy["data"]["series_key"]].append(policy["id"])
    conflicts = [{"series_key": key, "record_ids": ids} for key, ids in sorted(groups.items()) if len(ids) > 1]
    exceptions = [{**r, "coverage_state": "covered_by_exception" if exception_coverage(r["data"], as_of) else "not_covered"}
                  for r in scoped if r["kind"] == "exception"]
    sources = [source_state(r, as_of) for r in scoped if r["kind"] in {"live_run", "vendor_evaluation"}]
    for kind in ("live_run", "vendor_evaluation"):
        if not any(r["kind"] == kind for r in sources):
            sources.append({"kind": kind, "state": "unknown", "reason": "No matching scoped record known at cutoff with time coverage."})
    limitations = ["Exceptions are scoped risk acceptance, not blanket compliance.",
                   "Source states are not an automated legal or compliance determination.",
                   "Date replay requires whole UTC-day coverage; point-in-time branch settings are not period evidence."]
    if not policies:
        limitations.append("No effective policy version known at this cutoff; policy state is unknown.")
    return store.create_record(db, "replay_report", user["username"], {
        "as_of": as_of.isoformat(), "known_at": known_at.isoformat(), "scope": scope,
        "status": "ambiguous" if conflicts else "unknown", "policy_state": "ambiguous" if conflicts else "known" if policies else "unknown",
        "policies": policies, "policy_conflicts": conflicts, "exceptions": exceptions,
        "source_states": sources, "limitations": limitations,
    }, "compliance_replay.created")
