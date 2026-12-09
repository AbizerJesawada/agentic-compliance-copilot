"""Risk-report persistence contract for the multi-replica branch."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Protocol
from uuid import uuid4

from app.services import risk_reports


class RiskReportStore(Protocol):
    def save(self, result: dict, owner: str) -> dict: ...
    def list(self, owner: str, include_legacy: bool = False) -> list[dict]: ...


class SQLiteRiskReportStore:
    def save(self, result, owner):
        risk_reports.save_risk_report(result, owner)
        return risk_reports.load_analyzed_risks(owner)[-1]

    def list(self, owner, include_legacy=False):
        return risk_reports.load_analyzed_risks(owner, include_legacy=include_legacy)


class PostgresRiskReportStore:
    def __init__(self, url: str):
        self.url = url

    def _connect(self):
        try:
            import psycopg
            from psycopg.rows import dict_row
        except ImportError as error:
            raise RuntimeError(
                "psycopg is required for the Postgres risk-report store. "
                "Install backend/requirements-scaling.txt."
            ) from error
        return psycopg.connect(self.url, row_factory=dict_row)

    @staticmethod
    def _decode(row: dict) -> dict:
        return {
            **row["data"],
            "id": row["id"],
            "owner": row["owner"],
            "analyzed_at": row["analyzed_at"].isoformat() if row["analyzed_at"] else "",
        }

    def save(self, result, owner):
        from psycopg.types.json import Jsonb

        report = {
            **result,
            "id": str(uuid4()),
            "owner": owner,
            "analyzed_at": datetime.now(timezone.utc).isoformat(),
        }
        with self._connect() as connection:
            connection.execute(
                "INSERT INTO risk_reports (id, owner, analyzed_at, data) "
                "VALUES (%s, %s, %s, %s)",
                (report["id"], owner, datetime.now(timezone.utc), Jsonb(result)),
            )
        return report

    def list(self, owner, include_legacy=False):
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT id, owner, analyzed_at, data FROM risk_reports "
                "WHERE owner = %s ORDER BY analyzed_at DESC",
                (owner,),
            ).fetchall()
        return [self._decode(row) for row in rows]
