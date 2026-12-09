"""Control-monitor, remediation, alert and scan persistence.

SQLite preserves the shipped API/worker SQL. Postgres mirrors the same tables,
partial unique index and scan lease so the API and worker can share state.
"""

from __future__ import annotations

import sqlite3
from datetime import date, datetime, timezone
from typing import Protocol
from uuid import uuid4

from app.core.workspace_store import transaction
from app.services.audit_trail import append_audit
from app.services.core_review_store import ReviewConflictError, ReviewNotFoundError


class ControlMonitoringStore(Protocol):
    def create_monitor(self, control_name, baseline_id, impact_id, max_age_days, actor) -> dict: ...
    def list_monitors(self, *, offset=0, limit=25) -> list[dict]: ...
    def get_monitor(self, monitor_id) -> dict: ...
    def latest_action(self, monitor_id) -> dict | None: ...
    def list_remediations(self, monitor_id) -> list[dict]: ...
    def active_baseline_id(self, monitor_id) -> str: ...
    def open_remediation(self, monitor_id, plan, due_on, actor) -> dict: ...
    def verify_remediation(self, monitor_id, action_id, investigation_id, note, reviewer) -> dict: ...
    def list_alerts(self) -> dict: ...
    def list_alerts_for_monitor(self, monitor_id) -> list[dict]: ...
    def scan_monitors(self) -> list[dict]: ...
    def claim_scan(self, lease, lease_until, now) -> bool: ...
    def complete_scan(self, lease, due, alerts: set[tuple]) -> bool: ...
    def fail_scan(self, lease, due) -> None: ...


def _iso(value) -> str | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.astimezone(timezone.utc).isoformat()
    if isinstance(value, date):
        return value.isoformat()
    return str(value)


class SQLiteControlMonitoringStore:
    @staticmethod
    def _ensure(db) -> None:
        db.row_factory = sqlite3.Row
        db.execute(
            "CREATE TABLE IF NOT EXISTS control_monitors (id TEXT PRIMARY KEY, "
            "control_name TEXT NOT NULL, baseline_id TEXT NOT NULL UNIQUE, impact_id TEXT, "
            "max_age_days INTEGER NOT NULL, created_at TEXT NOT NULL)"
        )
        db.execute(
            "CREATE TABLE IF NOT EXISTS control_remediations (id TEXT PRIMARY KEY, "
            "monitor_id TEXT NOT NULL, opened_at TEXT NOT NULL, plan TEXT NOT NULL, "
            "due_on TEXT NOT NULL, verification_id TEXT UNIQUE, closed_at TEXT, note TEXT, reviewer TEXT)"
        )
        db.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS one_open_remediation "
            "ON control_remediations(monitor_id) WHERE closed_at IS NULL"
        )
        db.execute(
            "CREATE INDEX IF NOT EXISTS monitor_remediations "
            "ON control_remediations(monitor_id, opened_at DESC)"
        )
        db.execute(
            "CREATE TABLE IF NOT EXISTS monitor_alerts (monitor_id TEXT NOT NULL, "
            "subject TEXT NOT NULL, kind TEXT NOT NULL, opened TEXT NOT NULL, resolved TEXT, "
            "PRIMARY KEY(monitor_id,subject,kind))"
        )
        db.execute(
            "CREATE TABLE IF NOT EXISTS monitor_scan (id INTEGER PRIMARY KEY CHECK(id=1), "
            "due TEXT NOT NULL, lease TEXT, lease_until TEXT, failures INTEGER NOT NULL DEFAULT 0)"
        )
        db.execute("INSERT OR IGNORE INTO monitor_scan(id,due) VALUES (1,'')")

    @staticmethod
    def _monitor(row) -> dict:
        return dict(row)

    @staticmethod
    def _action(row) -> dict | None:
        if row is None:
            return None
        action = dict(row)
        for key in ("opened_at", "due_on", "closed_at"):
            action[key] = _iso(action.get(key))
        return action

    def create_monitor(self, control_name, baseline_id, impact_id, max_age_days, actor):
        monitor_id = str(uuid4())
        with transaction() as db:
            self._ensure(db)
            changed = db.execute(
                "INSERT INTO control_monitors VALUES (?,?,?,?,?,?) "
                "ON CONFLICT(baseline_id) DO NOTHING",
                (monitor_id, control_name, baseline_id, impact_id, max_age_days,
                 datetime.now(timezone.utc).isoformat()),
            )
            if not changed.rowcount:
                raise ReviewConflictError("This investigation already has a monitor.")
            append_audit(db, "monitor.created", actor, {"monitor_id": monitor_id})
            return self._monitor(db.execute(
                "SELECT * FROM control_monitors WHERE id = ?", (monitor_id,),
            ).fetchone())

    def list_monitors(self, *, offset=0, limit=25):
        with transaction() as db:
            self._ensure(db)
            return [self._monitor(row) for row in db.execute(
                "SELECT * FROM control_monitors ORDER BY created_at DESC, id LIMIT ? OFFSET ?",
                (limit, offset),
            ).fetchall()]

    def get_monitor(self, monitor_id):
        with transaction() as db:
            self._ensure(db)
            row = db.execute(
                "SELECT * FROM control_monitors WHERE id = ?", (monitor_id,),
            ).fetchone()
            if row is None:
                raise ReviewNotFoundError("Control monitor not found.")
            return self._monitor(row)

    def latest_action(self, monitor_id):
        with transaction() as db:
            self._ensure(db)
            return self._action(db.execute(
                "SELECT * FROM control_remediations WHERE monitor_id = ? "
                "ORDER BY opened_at DESC LIMIT 1", (monitor_id,),
            ).fetchone())

    def list_remediations(self, monitor_id):
        with transaction() as db:
            self._ensure(db)
            return [self._action(row) for row in db.execute(
                "SELECT * FROM control_remediations WHERE monitor_id = ? ORDER BY opened_at",
                (monitor_id,),
            ).fetchall()]

    def active_baseline_id(self, monitor_id):
        with transaction() as db:
            self._ensure(db)
            row = db.execute(
                "SELECT verification_id FROM control_remediations "
                "WHERE monitor_id = ? AND closed_at IS NOT NULL "
                "ORDER BY closed_at DESC LIMIT 1", (monitor_id,),
            ).fetchone()
            if row:
                return row["verification_id"]
            monitor = db.execute(
                "SELECT baseline_id FROM control_monitors WHERE id = ?", (monitor_id,),
            ).fetchone()
            if monitor is None:
                raise ReviewNotFoundError("Control monitor not found.")
            return monitor["baseline_id"]

    def open_remediation(self, monitor_id, plan, due_on, actor):
        now = datetime.now(timezone.utc)
        with transaction() as db:
            self._ensure(db)
            if db.execute(
                "SELECT 1 FROM control_monitors WHERE id = ?", (monitor_id,),
            ).fetchone() is None:
                raise ReviewNotFoundError("Control monitor not found.")
            existing = db.execute(
                "SELECT 1 FROM control_remediations WHERE monitor_id = ? AND closed_at IS NULL",
                (monitor_id,),
            ).fetchone()
            if existing:
                raise ReviewConflictError("This monitor already has an open remediation.")
            action_id = str(uuid4())
            db.execute(
                "INSERT INTO control_remediations (id, monitor_id, opened_at, plan, due_on) "
                "VALUES (?,?,?,?,?)",
                (action_id, monitor_id, now.isoformat(), plan, due_on.isoformat()),
            )
            append_audit(db, "remediation.opened", actor, {
                "monitor_id": monitor_id, "id": action_id,
            })
            return self._action(db.execute(
                "SELECT * FROM control_remediations WHERE id = ?", (action_id,),
            ).fetchone())

    def verify_remediation(self, monitor_id, action_id, investigation_id, note, reviewer):
        now = datetime.now(timezone.utc)
        with transaction() as db:
            self._ensure(db)
            action = db.execute(
                "SELECT * FROM control_remediations WHERE id = ? AND monitor_id = ?",
                (action_id, monitor_id),
            ).fetchone()
            if action is None or action["closed_at"]:
                raise ReviewConflictError("The selected remediation is no longer open.")
            if db.execute(
                "SELECT 1 FROM control_remediations WHERE verification_id = ?",
                (investigation_id,),
            ).fetchone():
                raise ReviewConflictError("This investigation was already used to verify a remediation.")
            db.execute(
                "UPDATE control_remediations SET verification_id=?, closed_at=?, note=?, reviewer=? "
                "WHERE id=? AND closed_at IS NULL",
                (investigation_id, now.isoformat(), note, reviewer, action_id),
            )
            append_audit(db, "remediation.verified", reviewer, {
                "monitor_id": monitor_id, "id": action_id,
                "investigation_id": investigation_id,
            })
            return self._action(db.execute(
                "SELECT * FROM control_remediations WHERE id = ?", (action_id,),
            ).fetchone())

    def list_alerts(self):
        with transaction() as db:
            self._ensure(db)
            rows = db.execute(
                "SELECT a.*,m.control_name FROM monitor_alerts a "
                "JOIN control_monitors m ON m.id=a.monitor_id "
                "WHERE a.resolved IS NULL ORDER BY a.opened DESC,m.id,a.subject,a.kind LIMIT 100"
            ).fetchall()
            scan = db.execute("SELECT due,failures FROM monitor_scan WHERE id=1").fetchone()
            return {
                "alerts": [dict(row) for row in rows],
                "next_scan": scan["due"] or None,
                "consecutive_failures": scan["failures"],
            }

    def list_alerts_for_monitor(self, monitor_id):
        with transaction() as db:
            self._ensure(db)
            return [dict(row) for row in db.execute(
                "SELECT * FROM monitor_alerts WHERE monitor_id=? ORDER BY opened,subject,kind",
                (monitor_id,),
            ).fetchall()]

    def scan_monitors(self):
        with transaction() as db:
            self._ensure(db)
            has_impact = db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='impact_reports'"
            ).fetchone() is not None
            if not has_impact:
                return [dict(row) for row in db.execute(
                    "SELECT m.*,NULL AS impact_status FROM control_monitors m"
                ).fetchall()]
            return [dict(row) for row in db.execute(
                "SELECT m.*,i.status AS impact_status FROM control_monitors m "
                "LEFT JOIN impact_reports i ON i.id=m.impact_id"
            ).fetchall()]

    def claim_scan(self, lease, lease_until, now):
        with transaction() as db:
            self._ensure(db)
            return db.execute(
                "UPDATE monitor_scan SET lease=?, lease_until=? WHERE id=1 AND due<=? "
                "AND (lease_until IS NULL OR lease_until<=?)",
                (lease, lease_until.isoformat(), now.isoformat(), now.isoformat()),
            ).rowcount == 1

    def complete_scan(self, lease, due, alerts):
        now = datetime.now(timezone.utc)
        with transaction() as db:
            self._ensure(db)
            changed = db.execute(
                "UPDATE monitor_scan SET due=?, lease=NULL, lease_until=NULL, failures=0 "
                "WHERE id=1 AND lease=?",
                (due.isoformat(), lease),
            ).rowcount
            if not changed:
                return False
            active = {tuple(row) for row in db.execute(
                "SELECT monitor_id,subject,kind FROM monitor_alerts WHERE resolved IS NULL"
            )}
            db.executemany(
                "INSERT INTO monitor_alerts VALUES (?,?,?,?,NULL) "
                "ON CONFLICT(monitor_id,subject,kind) DO UPDATE SET opened=excluded.opened,resolved=NULL",
                [(*key, now.isoformat()) for key in alerts - active],
            )
            db.executemany(
                "UPDATE monitor_alerts SET resolved=? WHERE monitor_id=? AND subject=? AND kind=?",
                [(now.isoformat(), *key) for key in active - alerts],
            )
            return True

    def fail_scan(self, lease, due):
        with transaction() as db:
            self._ensure(db)
            db.execute(
                "UPDATE monitor_scan SET due=?, lease=NULL, lease_until=NULL, failures=failures+1 "
                "WHERE id=1 AND lease=?", (due.isoformat(), lease),
            )


class PostgresControlMonitoringStore:
    def __init__(self, url: str):
        self.url = url

    def _connect(self):
        try:
            import psycopg
            from psycopg.rows import dict_row
        except ImportError as error:
            raise RuntimeError(
                "psycopg is required for the Postgres control-monitoring store. "
                "Install backend/requirements-scaling.txt."
            ) from error
        return psycopg.connect(self.url, row_factory=dict_row)

    @staticmethod
    def _ensure(connection) -> None:
        connection.execute(
            "INSERT INTO monitor_scan (id, due) VALUES (1, now() - interval '1 second') "
            "ON CONFLICT (id) DO NOTHING"
        )

    @staticmethod
    def _monitor(row: dict) -> dict:
        monitor = dict(row)
        monitor["created_at"] = _iso(monitor.get("created_at"))
        return monitor

    @staticmethod
    def _action(row: dict | None) -> dict | None:
        if row is None:
            return None
        action = dict(row)
        for key in ("opened_at", "due_on", "closed_at"):
            action[key] = _iso(action.get(key))
        return action

    def create_monitor(self, control_name, baseline_id, impact_id, max_age_days, actor):
        from psycopg.types.json import Jsonb

        monitor_id = str(uuid4())
        now = datetime.now(timezone.utc)
        with self._connect() as connection:
            changed = connection.execute(
                "INSERT INTO control_monitors "
                "(id, control_name, baseline_id, impact_id, max_age_days, created_at) "
                "VALUES (%s,%s,%s,%s,%s,%s) ON CONFLICT (baseline_id) DO NOTHING",
                (monitor_id, control_name, baseline_id, impact_id, max_age_days, now),
            ).rowcount
            if not changed:
                raise ReviewConflictError("This investigation already has a monitor.")
            connection.execute(
                "INSERT INTO audit_events (id, \"timestamp\", action, username, details) "
                "VALUES (%s,%s,'monitor.created',%s,%s)",
                (str(uuid4()), now, actor, Jsonb({"monitor_id": monitor_id})),
            )
            return self._monitor(connection.execute(
                "SELECT * FROM control_monitors WHERE id = %s", (monitor_id,),
            ).fetchone())

    def list_monitors(self, *, offset=0, limit=25):
        with self._connect() as connection:
            return [self._monitor(row) for row in connection.execute(
                "SELECT * FROM control_monitors ORDER BY created_at DESC, id LIMIT %s OFFSET %s",
                (limit, offset),
            ).fetchall()]

    def get_monitor(self, monitor_id):
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM control_monitors WHERE id = %s", (monitor_id,),
            ).fetchone()
        if row is None:
            raise ReviewNotFoundError("Control monitor not found.")
        return self._monitor(row)

    def latest_action(self, monitor_id):
        with self._connect() as connection:
            return self._action(connection.execute(
                "SELECT * FROM control_remediations WHERE monitor_id = %s "
                "ORDER BY opened_at DESC LIMIT 1", (monitor_id,),
            ).fetchone())

    def list_remediations(self, monitor_id):
        with self._connect() as connection:
            return [self._action(row) for row in connection.execute(
                "SELECT * FROM control_remediations WHERE monitor_id = %s ORDER BY opened_at",
                (monitor_id,),
            ).fetchall()]

    def active_baseline_id(self, monitor_id):
        with self._connect() as connection:
            row = connection.execute(
                "SELECT verification_id FROM control_remediations "
                "WHERE monitor_id = %s AND closed_at IS NOT NULL "
                "ORDER BY closed_at DESC LIMIT 1", (monitor_id,),
            ).fetchone()
            if row:
                return row["verification_id"]
            monitor = connection.execute(
                "SELECT baseline_id FROM control_monitors WHERE id = %s", (monitor_id,),
            ).fetchone()
        if monitor is None:
            raise ReviewNotFoundError("Control monitor not found.")
        return monitor["baseline_id"]

    def open_remediation(self, monitor_id, plan, due_on, actor):
        from psycopg.types.json import Jsonb

        now = datetime.now(timezone.utc)
        with self._connect() as connection:
            if connection.execute(
                "SELECT 1 FROM control_monitors WHERE id = %s", (monitor_id,),
            ).fetchone() is None:
                raise ReviewNotFoundError("Control monitor not found.")
            if connection.execute(
                "SELECT 1 FROM control_remediations WHERE monitor_id = %s AND closed_at IS NULL",
                (monitor_id,),
            ).fetchone():
                raise ReviewConflictError("This monitor already has an open remediation.")
            action_id = str(uuid4())
            connection.execute(
                "INSERT INTO control_remediations (id, monitor_id, opened_at, plan, due_on) "
                "VALUES (%s,%s,%s,%s,%s)",
                (action_id, monitor_id, now, plan, due_on),
            )
            connection.execute(
                "INSERT INTO audit_events (id, \"timestamp\", action, username, details) "
                "VALUES (%s,%s,'remediation.opened',%s,%s)",
                (str(uuid4()), now, actor,
                 Jsonb({"monitor_id": monitor_id, "id": action_id})),
            )
            return self._action(connection.execute(
                "SELECT * FROM control_remediations WHERE id = %s", (action_id,),
            ).fetchone())

    def verify_remediation(self, monitor_id, action_id, investigation_id, note, reviewer):
        from psycopg.types.json import Jsonb

        now = datetime.now(timezone.utc)
        with self._connect() as connection:
            action = connection.execute(
                "SELECT * FROM control_remediations WHERE id = %s AND monitor_id = %s FOR UPDATE",
                (action_id, monitor_id),
            ).fetchone()
            if action is None or action["closed_at"]:
                raise ReviewConflictError("The selected remediation is no longer open.")
            if connection.execute(
                "SELECT 1 FROM control_remediations WHERE verification_id = %s",
                (investigation_id,),
            ).fetchone():
                raise ReviewConflictError("This investigation was already used to verify a remediation.")
            connection.execute(
                "UPDATE control_remediations SET verification_id=%s, closed_at=%s, note=%s, reviewer=%s "
                "WHERE id=%s AND closed_at IS NULL",
                (investigation_id, now, note, reviewer, action_id),
            )
            connection.execute(
                "INSERT INTO audit_events (id, \"timestamp\", action, username, details) "
                "VALUES (%s,%s,'remediation.verified',%s,%s)",
                (str(uuid4()), now, reviewer, Jsonb({
                    "monitor_id": monitor_id, "id": action_id,
                    "investigation_id": investigation_id,
                })),
            )
            return self._action(connection.execute(
                "SELECT * FROM control_remediations WHERE id = %s", (action_id,),
            ).fetchone())

    def list_alerts(self):
        with self._connect() as connection:
            self._ensure(connection)
            rows = connection.execute(
                "SELECT a.*,m.control_name FROM monitor_alerts a "
                "JOIN control_monitors m ON m.id=a.monitor_id "
                "WHERE a.resolved IS NULL ORDER BY a.opened DESC,m.id,a.subject,a.kind LIMIT 100"
            ).fetchall()
            scan = connection.execute(
                "SELECT due,failures FROM monitor_scan WHERE id=1"
            ).fetchone()
        return {
            "alerts": [dict(row) for row in rows],
            "next_scan": _iso(scan["due"]) if scan and scan["due"] else None,
            "consecutive_failures": scan["failures"] if scan else 0,
        }

    def list_alerts_for_monitor(self, monitor_id):
        with self._connect() as connection:
            return [dict(row) for row in connection.execute(
                "SELECT * FROM monitor_alerts WHERE monitor_id=%s ORDER BY opened,subject,kind",
                (monitor_id,),
            ).fetchall()]

    def scan_monitors(self):
        with self._connect() as connection:
            return [dict(row) for row in connection.execute(
                "SELECT m.*,i.status AS impact_status FROM control_monitors m "
                "LEFT JOIN impact_reports i ON i.id=m.impact_id"
            ).fetchall()]

    def claim_scan(self, lease, lease_until, now):
        with self._connect() as connection:
            self._ensure(connection)
            return connection.execute(
                "UPDATE monitor_scan SET lease=%s, lease_until=%s WHERE id=1 AND due<=%s "
                "AND (lease_until IS NULL OR lease_until<=%s)",
                (lease, lease_until, now, now),
            ).rowcount == 1

    def complete_scan(self, lease, due, alerts):
        now = datetime.now(timezone.utc)
        with self._connect() as connection:
            self._ensure(connection)
            changed = connection.execute(
                "UPDATE monitor_scan SET due=%s, lease=NULL, lease_until=NULL, failures=0 "
                "WHERE id=1 AND lease=%s", (due, lease),
            ).rowcount
            if not changed:
                return False
            active = {
                (row["monitor_id"], row["subject"], row["kind"])
                for row in connection.execute(
                    "SELECT monitor_id,subject,kind FROM monitor_alerts WHERE resolved IS NULL"
                ).fetchall()
            }
            for key in alerts - active:
                connection.execute(
                    "INSERT INTO monitor_alerts VALUES (%s,%s,%s,%s,NULL) "
                    "ON CONFLICT(monitor_id,subject,kind) DO UPDATE SET opened=excluded.opened,resolved=NULL",
                    (*key, now),
                )
            for key in active - alerts:
                connection.execute(
                    "UPDATE monitor_alerts SET resolved=%s WHERE monitor_id=%s AND subject=%s AND kind=%s",
                    (now, *key),
                )
            return True

    def fail_scan(self, lease, due):
        with self._connect() as connection:
            self._ensure(connection)
            connection.execute(
                "UPDATE monitor_scan SET due=%s, lease=NULL, lease_until=NULL, failures=failures+1 "
                "WHERE id=1 AND lease=%s", (due, lease),
            )
