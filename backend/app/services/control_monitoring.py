"""Evaluate retained evidence and validate a remediation handoff."""

from datetime import date, datetime, timedelta
from hashlib import sha256
from pathlib import Path

from app.services.change_impact import MAX_BYTES


def inspect_source(source, record, max_age_days: int, today: date) -> list[str]:
    if record is None:
        return ["missing"]
    signals = []
    if record.get("superseded_by"):
        signals.append("superseded")
    try:
        with Path(record["extracted_text_path"]).open("rb") as file:
            content = file.read(MAX_BYTES + 1)
        if len(content) > MAX_BYTES or sha256(content).hexdigest() != source["sha256"]:
            signals.append("changed")
    except (OSError, KeyError, TypeError):
        signals.append("unreadable")
    observed = source["observed_on"]
    if not observed:
        signals.append("undated")
    else:
        observed_on = date.fromisoformat(observed)
        if observed_on > today:
            signals.append("future_date")
        elif today - observed_on > timedelta(days=max_age_days):
            signals.append("expired")
    return signals


def monitor_signals(report, registry, max_age_days, today):
    # Consider the retained candidates, including counterevidence, but skip documents
    # the investigation selected without finding a relevant passage.
    cited = {row["document_id"] for row in report["analysis"]["evidence"]}
    return [
        {"document_id": source["id"], "name": source["name"], "signals": signals}
        for source in report["analysis"]["sources"]
        if source["id"] in cited
        if (signals := inspect_source(source, registry.get(source["id"]), max_age_days, today))
    ]


def forecast_expiry(report, alerts, max_age_days, today, horizon_days):
    cited = {row["document_id"] for row in report["analysis"]["evidence"]}
    blocked = {row["document_id"] for row in alerts}
    result = []
    for source in report["analysis"]["sources"]:
        if source["id"] not in cited or source["id"] in blocked or not source["observed_on"]:
            continue
        observed = date.fromisoformat(source["observed_on"])
        # Compare day differences first so extreme input dates cannot overflow.
        until_stale = max_age_days + 1 - (today - observed).days
        if 0 < until_stale <= horizon_days:
            result.append({"name": source["name"], "document_id": source["id"],
                           "expires_on": (today + timedelta(days=until_stale)).isoformat()})
    return result


def verification_error(original, follow_up, opened_at, registry, max_age_days, today):
    if follow_up["claim"] != original["claim"] or follow_up["decision"] != "supported":
        return "The follow-up must be reviewer-approved as supported and cover the same claim."
    if datetime.fromisoformat(follow_up["created_at"]) <= datetime.fromisoformat(opened_at):
        return "Run the follow-up after remediation opens."
    originals = {row["sha256"] for row in original["analysis"]["sources"]}
    candidates = {
        row["document_id"] for row in follow_up["analysis"]["evidence"]
        if row["period"] == "in_period" and row["relation"] in {"supports", "unassessed"} and not row.get("screened")
    }
    opened_on = datetime.fromisoformat(opened_at).date()
    if not any(
        source["id"] in candidates and source["sha256"] not in originals
        and source["observed_on"] and date.fromisoformat(source["observed_on"]) >= opened_on
        and not inspect_source(source, registry.get(source["id"]), max_age_days, today)
        for source in follow_up["analysis"]["sources"]
    ):
        return "The follow-up needs new, current cited evidence observed since remediation opened."
    return None
