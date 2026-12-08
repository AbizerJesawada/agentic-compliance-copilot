"""Deterministic vendor commitments against explicitly supplied dated CSV facts.

This checks the provided event population, not vendor-wide compliance. CSV
completeness/authenticity is not independently verified, so absence of a breach
never becomes a blanket pass. Human reviewers approve the encoded promise.
"""
from __future__ import annotations

import csv
import hashlib
import io
import re
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path

from fastapi import HTTPException
from app.services.assurance_store import document_snapshot
from app.services.document_registry import get_document

MAX_ROWS = 500
MAX_CSV_BYTES = 256000
EVENT_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:/-]{0,99}\Z")
ALLOWED_COLUMNS = {"event_id", "opened_at", "responded_at", "resolved_at", "delivered_at"}
METRIC_COLUMN = {"response_hours": "responded_at", "resolution_hours": "resolved_at", "delivery_date": "delivered_at"}


def aware(value: str, field: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (ValueError, AttributeError) as error:
        raise HTTPException(422, f"{field} must contain an ISO timestamp with a timezone.") from error
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise HTTPException(422, f"{field} must include a timezone.")
    return parsed.astimezone(timezone.utc)


def read_event_csv(document_id: str, metric: str, *, observed_at: datetime) -> tuple[list[dict], dict]:
    document = get_document(document_id)
    if not document or document.get("status") == "deleting":
        raise HTTPException(404, "Vendor evidence document not found.")
    if Path(document.get("original_filename") or "").suffix.lower() != ".csv":
        raise HTTPException(422, "Select an uploaded CSV evidence export.")
    try:
        with Path(document["file_path"]).open("rb") as source:
            payload = source.read(MAX_CSV_BYTES + 1)
        if len(payload) > MAX_CSV_BYTES:
            raise HTTPException(422, "The event CSV exceeds the 256,000-byte limit.")
        text = payload.decode("utf-8-sig")
    except (OSError, UnicodeError, KeyError) as error:
        raise HTTPException(422, "The CSV evidence cannot be read as UTF-8.") from error
    snapshot = document_snapshot(document_id, max_chars=1000)
    reader = csv.DictReader(io.StringIO(text, newline=""))
    header = reader.fieldnames or []
    required = {"event_id", "opened_at", METRIC_COLUMN[metric]}
    if len(set(header)) != len(header) or not required <= set(header) or not set(header) <= ALLOWED_COLUMNS:
        raise HTTPException(422, "CSV headers must be unique, include event_id/opened_at and the metric timestamp, and contain only supported columns.")
    rows, seen = [], set()
    try:
        for row in reader:
            if len(rows) >= MAX_ROWS:
                raise HTTPException(422, "The CSV exceeds 500 events; split the export explicitly.")
            if None in row or any(value is None for value in row.values()):
                raise HTTPException(422, "CSV rows must have the same number of fields as the header.")
            identifier = row["event_id"].strip()
            if not EVENT_ID.fullmatch(identifier) or identifier in seen:
                raise HTTPException(422, "CSV event IDs must be distinct and use letters, numbers, or ._:/- characters.")
            seen.add(identifier)
            opened = aware(row["opened_at"].strip(), "opened_at")
            if opened > observed_at:
                raise HTTPException(422, "Future opened_at values are not observed evidence.")
            values = {"event_id": identifier, "opened_at": opened, "csv_row": reader.line_num}
            for column in header:
                if column in {"event_id", "opened_at"}:
                    continue
                raw = row[column].strip()
                value = aware(raw, column) if raw else None
                if value is not None and (value < opened or value > observed_at):
                    raise HTTPException(422, "Event outcome timestamps must be at or after opening and not in the future.")
                values[column] = value
            rows.append(values)
    except csv.Error as error:
        raise HTTPException(422, "The event CSV is malformed.") from error
    return rows, {"document_id": document_id, "document_name": document["original_filename"],
                  "document_version": document.get("version", 1), "sha256": snapshot["sha256"],
                  "raw_csv_sha256": hashlib.sha256(payload).hexdigest(), "source_type": "imported_unverified"}


def evaluate(promise: dict, document_id: str, period_start: date, period_end: date, *, observed_at: datetime | None = None) -> dict:
    observed_at = observed_at or datetime.now(timezone.utc)
    if observed_at.tzinfo is None:
        raise ValueError("observed_at requires a timezone")
    observed_at = observed_at.astimezone(timezone.utc)
    if period_start > period_end or period_end > observed_at.date() or (period_end - period_start).days > 366:
        raise HTTPException(422, "Choose an ordered, non-future review period of at most 367 calendar days.")
    data = promise["data"]
    if data["status"] != "approved":
        raise HTTPException(409, "A different reviewer must approve the encoded promise before evaluation.")
    metric = data["metric"]
    events, source = read_event_csv(document_id, metric, observed_at=observed_at)
    start = datetime.combine(period_start, time.min, timezone.utc)
    end = datetime.combine(period_end + timedelta(days=1), time.min, timezone.utc)
    # Outcome events beyond the requested review period cannot retrospectively
    # satisfy a commitment as of that period. Evaluation knowledge is recorded now.
    cutoff = min(observed_at, end)
    rows = []
    totals = {"pass": 0, "fail": 0, "unknown": 0}
    for event in events:
        if not start <= event["opened_at"] < end:
            continue
        opened = event["opened_at"]
        outcome = event.get(METRIC_COLUMN[metric])
        deadline = (aware(data["due_at"], "due_at") if metric == "delivery_date"
                    else opened + timedelta(hours=data["threshold_hours"]))
        observed_outcome = outcome if outcome is not None and outcome < end else None
        if observed_outcome is not None:
            status = "pass" if observed_outcome <= deadline else "fail"
            explanation = "Observed completion met the encoded deadline." if status == "pass" else "Observed completion missed the encoded deadline."
        elif cutoff > deadline:
            status, explanation = "fail", "No completion in the supplied export by the elapsed encoded deadline."
        else:
            status, explanation = "unknown", "The deadline had not elapsed within the review period and no completion was observed."
        totals[status] += 1
        rows.append({"event_id": event["event_id"], "csv_row": event["csv_row"], "status": status,
                     "opened_at": opened.isoformat(), "outcome_at": observed_outcome.isoformat() if observed_outcome else None,
                     "deadline_at": deadline.isoformat(), "elapsed_hours": round((observed_outcome - opened).total_seconds() / 3600, 4) if observed_outcome else None,
                     "explanation": explanation})
    status = "fail" if totals["fail"] else "unknown"
    explanation = ("The supplied export contains an observed deadline breach; source completeness/authenticity remains unverified."
                   if status == "fail" else "No breach established in supplied events; vendor-wide completeness is unverified, so the overall result remains unknown.")
    return {"promise_id": promise["id"], "promise_revision": promise["revision"],
            "vendor_name": data["vendor_name"], "title": data["title"], "metric": metric,
            "scope": data["scope"], "control_key": "vendor:" + promise["id"],
            "period_start": period_start.isoformat(), "period_end": period_end.isoformat(),
            "evaluated_at": observed_at.isoformat(), "as_of": cutoff.isoformat(),
            "source_type": "imported_unverified", "coverage_complete": False,
            "status": status, "explanation": explanation, "source": source,
            "contract_source": data["contract_source"], "rows": rows, "totals": totals,
            "events_supplied": len(events), "events_in_period": len(rows), "events_outside_period": len(events) - len(rows),
            "checks": [{"control_key": "vendor:" + promise["id"], "status": status,
                        "explanation": explanation, "evidence_ids": [source["document_id"]]}]}
