"""Agent-run persistence contract for the multi-replica branch."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Protocol
from uuid import uuid4

from app.core.migrations import ensure_schema_objects
from app.core.workspace_store import transaction
from app.services.audit_trail import append_audit
from app.services.core_review_store import ReviewConflictError, ReviewNotFoundError


SUMMARY_COLUMNS = (
    "id", "owner", "created_at", "goal", "verdict", "sufficiency",
    "requires_review", "steps", "termination", "elapsed_ms",
    "status", "reviewer", "reviewed_at", "note",
)


class AgentRunStore(Protocol):
    def create_run(self, owner: str, goal: str, result: dict, *, action="agent.investigated") -> dict: ...
    def list_runs(self, user: dict) -> list[dict]: ...
    def get_run(self, run_id: str, user: dict) -> dict: ...
    def review_run(self, run_id: str, decision: str, reviewer: str, note: str) -> dict: ...


class SQLiteAgentRunStore:
    def _ensure(self, db) -> None:
        ensure_schema_objects(db, 8)

    def create_run(self, owner, goal, result, *, action="agent.investigated"):
        run_id = str(uuid4())
        with transaction() as db:
            self._ensure(db)
            db.execute(
                "INSERT INTO agent_runs (id, owner, created_at, goal, verdict, sufficiency, "
                "requires_review, steps, termination, elapsed_ms, data) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (run_id, owner, datetime.now(timezone.utc).isoformat(), goal,
                 result["verdict"], result["sufficiency"]["score"],
                 1 if result["requires_review"] else 0, result["steps"],
                 result["termination"], result["elapsed_ms"],
                 json.dumps(result, ensure_ascii=False)),
            )
            append_audit(db, action, owner, {
                "run_id": run_id, "verdict": result["verdict"], "steps": result["steps"],
            })
        return self.get_run(run_id, {"username": owner, "role": "analyst"})

    def list_runs(self, user):
        with transaction() as db:
            self._ensure(db)
            if user["role"] in {"reviewer", "admin"}:
                rows = db.execute(
                    f"SELECT {', '.join(SUMMARY_COLUMNS)} FROM agent_runs "
                    "ORDER BY created_at DESC, id LIMIT 50"
                ).fetchall()
            else:
                rows = db.execute(
                    f"SELECT {', '.join(SUMMARY_COLUMNS)} FROM agent_runs "
                    "WHERE owner = ? ORDER BY created_at DESC, id LIMIT 50",
                    (user["username"],),
                ).fetchall()
        return [dict(zip(SUMMARY_COLUMNS, row)) for row in rows]

    def get_run(self, run_id, user):
        with transaction() as db:
            self._ensure(db)
            row = db.execute("SELECT * FROM agent_runs WHERE id = ?", (run_id,)).fetchone()
            if row is None:
                raise ReviewNotFoundError("Agent run not found.")
            record = dict(zip(
                ("id", "owner", "created_at", "goal", "verdict", "sufficiency",
                 "requires_review", "steps", "termination", "elapsed_ms", "status",
                 "reviewer", "reviewed_at", "note", "data"),
                row,
            ))
            if record["owner"] != user["username"] and user["role"] not in {"reviewer", "admin"}:
                raise ReviewNotFoundError("Agent run not found.")
            record["requires_review"] = bool(record["requires_review"])
            record["result"] = json.loads(record.pop("data"))
            return record

    def review_run(self, run_id, decision, reviewer, note):
        with transaction() as db:
            self._ensure(db)
            row = db.execute("SELECT status FROM agent_runs WHERE id = ?", (run_id,)).fetchone()
            if row is None:
                raise ReviewNotFoundError("Agent run not found.")
            if row[0] != "pending_review":
                raise ReviewConflictError("This agent run already has a reviewer decision.")
            db.execute(
                "UPDATE agent_runs SET status = ?, reviewer = ?, reviewed_at = ?, note = ? "
                "WHERE id = ? AND status = 'pending_review'",
                (decision, reviewer, datetime.now(timezone.utc).isoformat(), note, run_id),
            )
            append_audit(db, "agent.reviewed", reviewer, {
                "run_id": run_id, "decision": decision,
            })
        return self.get_run(run_id, {"username": reviewer, "role": "reviewer"})


class PostgresAgentRunStore:
    def __init__(self, url: str):
        self.url = url

    def _connect(self):
        try:
            import psycopg
            from psycopg.rows import dict_row
        except ImportError as error:
            raise RuntimeError(
                "psycopg is required for the Postgres agent store. "
                "Install backend/requirements-scaling.txt."
            ) from error
        return psycopg.connect(self.url, row_factory=dict_row)

    def create_run(self, owner, goal, result, *, action="agent.investigated"):
        from psycopg.types.json import Jsonb

        run_id = str(uuid4())
        with self._connect() as connection:
            connection.execute(
                "INSERT INTO agent_runs "
                "(id, owner, created_at, goal, verdict, sufficiency, requires_review, "
                "steps, termination, elapsed_ms, data) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                (run_id, owner, datetime.now(timezone.utc), goal, result["verdict"],
                 result["sufficiency"]["score"], bool(result["requires_review"]),
                 result["steps"], result["termination"], result["elapsed_ms"], Jsonb(result)),
            )
            connection.execute(
                "INSERT INTO audit_events (id, \"timestamp\", action, username, details) "
                "VALUES (%s, %s, %s, %s, %s)",
                (str(uuid4()), datetime.now(timezone.utc), action, owner,
                 Jsonb({"run_id": run_id, "verdict": result["verdict"], "steps": result["steps"]})),
            )
        return self.get_run(run_id, {"username": owner, "role": "analyst"})

    def list_runs(self, user):
        with self._connect() as connection:
            if user["role"] in {"reviewer", "admin"}:
                return connection.execute(
                    f"SELECT {', '.join(SUMMARY_COLUMNS)} FROM agent_runs "
                    "ORDER BY created_at DESC, id LIMIT 50"
                ).fetchall()
            return connection.execute(
                f"SELECT {', '.join(SUMMARY_COLUMNS)} FROM agent_runs "
                "WHERE owner = %s ORDER BY created_at DESC, id LIMIT 50",
                (user["username"],),
            ).fetchall()

    def get_run(self, run_id, user):
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM agent_runs WHERE id = %s", (run_id,),
            ).fetchone()
        if row is None or (row["owner"] != user["username"] and user["role"] not in {"reviewer", "admin"}):
            raise ReviewNotFoundError("Agent run not found.")
        row = dict(row)
        row["requires_review"] = bool(row["requires_review"])
        row["result"] = row.pop("data")
        return row

    def review_run(self, run_id, decision, reviewer, note):
        from psycopg.types.json import Jsonb

        with self._connect() as connection:
            row = connection.execute(
                "SELECT status FROM agent_runs WHERE id = %s FOR UPDATE", (run_id,),
            ).fetchone()
            if row is None:
                raise ReviewNotFoundError("Agent run not found.")
            if row["status"] != "pending_review":
                raise ReviewConflictError("This agent run already has a reviewer decision.")
            connection.execute(
                "UPDATE agent_runs SET status = %s, reviewer = %s, reviewed_at = %s, note = %s "
                "WHERE id = %s AND status = 'pending_review'",
                (decision, reviewer, datetime.now(timezone.utc), note, run_id),
            )
            connection.execute(
                "INSERT INTO audit_events (id, \"timestamp\", action, username, details) "
                "VALUES (%s, %s, 'agent.reviewed', %s, %s)",
                (str(uuid4()), datetime.now(timezone.utc), reviewer,
                 Jsonb({"run_id": run_id, "decision": decision})),
            )
        return self.get_run(run_id, {"username": reviewer, "role": "reviewer"})
