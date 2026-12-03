import json
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from app.core.workspace_store import load_state, save_state, transaction


def save_risk_report(result: dict, owner: str) -> None:
    report = {
        **result,
        "id": str(uuid4()),
        "owner": owner,
        "analyzed_at": datetime.now(timezone.utc).isoformat(),
    }
    with transaction() as db:
        reports = load_state(db, "risk_reports")
        reports.append(report)
        save_state(db, "risk_reports", reports)


def load_analyzed_risks(owner: str, include_legacy: bool = False) -> list[dict]:
    with transaction() as db:
        reports = [
            report for report in load_state(db, "risk_reports") if report["owner"] == owner
        ]
    if include_legacy:
        for path in sorted(Path("risk_reports").glob("*.json")):
            try:
                report = json.loads(path.read_text(encoding="utf-8"))
            except (json.JSONDecodeError, OSError):
                continue
            if isinstance(report, dict):
                reports.append(report)
    return reports
