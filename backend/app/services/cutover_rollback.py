"""Repeatable rollback drill: snapshot, migrate, restore, revoke access.

The drill uses the shipped encrypted backup primitives. It restores to a new
directory, resets sessions/grants, removes the fail-closed marker, and verifies
the restored SQLite workspace before reporting success.
"""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path

from app.ops import backup
from app.ops.access_reset import PENDING, reset_restored_access
from app.services.postgres_migration import migrate_relational_state


def run_rollback_drill(
    *,
    data_dir: Path,
    postgres_url: str,
    work_dir: Path,
    key_file: Path,
    users_file: Path | None = None,
    logical_root: str = "/workspace/data",
) -> dict:
    data_dir = Path(data_dir).absolute()
    work_dir = Path(work_dir).absolute()
    if work_dir.resolve().is_relative_to(data_dir.resolve()):
        raise ValueError("Rollback work directory must be outside the data directory.")
    archive = work_dir / "pre-cutover.cbackup"
    restored = work_dir / "restored"
    if archive.exists() or restored.exists():
        raise FileExistsError("Rollback drill outputs already exist; use a new work directory.")
    work_dir.mkdir(parents=True, exist_ok=True)
    source_database = data_dir / "state.sqlite3"
    users_path = Path(users_file or data_dir / "users.json")

    backup_meta = backup.create_backup(
        data_dir, archive, key_file,
        offline_confirmed=True, logical_root=logical_root,
    )
    migration = migrate_relational_state(
        postgres_url=postgres_url,
        source_database=source_database,
        users_file=users_path,
    )
    restore_meta = backup.restore_backup(
        archive, restored, key_file,
        offline_confirmed=True, logical_root=logical_root,
        require_access_reset=True,
    )
    marker = restored / PENDING
    if not marker.exists():
        raise RuntimeError("Restore did not publish the fail-closed access marker.")
    access = reset_restored_access(restored, offline_confirmed=True)
    marker.unlink()

    database = restored / "state.sqlite3"
    with closing(sqlite3.connect(database)) as connection:
        integrity = connection.execute("PRAGMA integrity_check").fetchone()[0]
        counts = {
            "documents": connection.execute("SELECT COUNT(*) FROM documents").fetchone()[0],
            "sessions": connection.execute("SELECT COUNT(*) FROM auth_sessions").fetchone()[0],
            "audit_events": connection.execute("SELECT COUNT(*) FROM audit_events").fetchone()[0],
        }
        reset_audit = connection.execute(
            "SELECT COUNT(*) FROM audit_events WHERE action = 'workspace.restore_access_reset'"
        ).fetchone()[0]
    if integrity != "ok" or counts["sessions"] != 0 or reset_audit != 1:
        raise RuntimeError(
            f"Restored workspace verification failed: integrity={integrity} "
            f"counts={counts} reset_audit={reset_audit}"
        )

    return {
        "archive": str(archive),
        "archive_sha256": backup_meta["archive_sha256"],
        "restored_data_dir": str(restored),
        "migration_tables": migration["tables"],
        "restore_file_count": restore_meta["file_count"],
        "access_reset": access,
        "restored_counts": counts,
        "restore_access_reset_audited": True,
        "marker_removed": True,
    }
