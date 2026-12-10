"""Document registry backed by a normalized SQLite table.

The public API is unchanged. A legacy ``document_registry/documents.json`` (or
the workspace_state key ``documents``) is imported exactly once, the first time
the table is touched, so upgrades do not lose existing documents.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from app.core.config import settings
from app.core.migrations import ensure_schema_objects, legacy_imported, mark_legacy_imported
from app.core.workspace_store import load_state, transaction
from app.services.audit_trail import append_audit

REGISTRY_DIR = settings.data_dir / "document_registry"
REGISTRY_FILE = REGISTRY_DIR / "documents.json"

COLUMNS = (
    "id", "owner", "original_filename", "saved_filename", "file_path",
    "extracted_text_path", "chunks_path", "size_bytes", "character_count",
    "status", "version", "created_at", "superseded_by",
)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _row_to_dict(row) -> dict:
    document = dict(zip(COLUMNS, row))
    for key in ("size_bytes", "character_count", "version"):
        document[key] = int(document[key] or 0)
    return document


def _legacy_entries(db) -> list[dict]:
    if REGISTRY_FILE.is_file():
        try:
            entries = json.loads(REGISTRY_FILE.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            entries = []
        if isinstance(entries, list):
            return entries
    try:
        return load_state(db, "documents", REGISTRY_FILE)
    except (OSError, ValueError):
        return []


def _ensure(db) -> None:
    ensure_schema_objects(db, 3, 7)
    if legacy_imported(db, "documents"):
        return
    for entry in _legacy_entries(db):
        if not entry.get("id"):
            continue
        db.execute(
            "INSERT OR IGNORE INTO documents (id, owner, original_filename, saved_filename, "
            "file_path, extracted_text_path, chunks_path, size_bytes, character_count, "
            "status, version, created_at, superseded_by) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                entry["id"],
                entry.get("owner") or "legacy",
                entry.get("original_filename") or "unknown",
                entry.get("saved_filename"),
                entry.get("file_path") or "",
                entry.get("extracted_text_path") or "",
                entry.get("chunks_path"),
                int(entry.get("size_bytes") or 0),
                int(entry.get("character_count") or 0),
                entry.get("status") or "uploaded",
                int(entry.get("version") or 1),
                entry.get("created_at") or _now(),
                entry.get("superseded_by"),
            ),
        )
    mark_legacy_imported(db, "documents")


def _postgres_registry():
    if settings.storage_backend != "postgres":
        return None
    from app.services.document_registry_store import PostgresDocumentRegistry

    return PostgresDocumentRegistry(settings.postgres_url)


def load_registry() -> list[dict]:
    postgres = _postgres_registry()
    if postgres is not None:
        return postgres.load_registry()
    with transaction() as db:
        _ensure(db)
        rows = db.execute(
            f"SELECT {', '.join(COLUMNS)} FROM documents ORDER BY created_at, id"
        ).fetchall()
        return [_row_to_dict(row) for row in rows]


def register_document(
    original_filename: str,
    saved_filename: str,
    file_path: Path,
    extracted_text_path: Path,
    chunks_path: Path | None,
    size_bytes: int,
    character_count: int,
    owner: str,
) -> dict:
    postgres = _postgres_registry()
    if postgres is not None:
        return postgres.register_document(
            original_filename, saved_filename, file_path, extracted_text_path,
            chunks_path, size_bytes, character_count, owner,
        )
    with transaction() as db:
        return _register_document(
            db, original_filename, saved_filename, file_path, extracted_text_path,
            chunks_path, size_bytes, character_count, owner,
        )


def _register_document(
    db, original_filename: str, saved_filename: str, file_path: Path,
    extracted_text_path: Path, chunks_path: Path | None, size_bytes: int,
    character_count: int, owner: str,
) -> dict:
    _ensure(db)
    # A durable upload job may retry after registry commit but before ack. Its
    # server-assigned saved filename identifies that same upload, not a version.
    existing = db.execute(
        f"SELECT {', '.join(COLUMNS)} FROM documents WHERE owner = ? AND saved_filename = ?",
        (owner, saved_filename),
    ).fetchone()
    if existing:
        return _row_to_dict(existing)
    previous = db.execute(
        "SELECT id, version FROM documents WHERE owner = ? AND original_filename = ? "
        "ORDER BY version DESC LIMIT 1",
        (owner, original_filename),
    ).fetchone()
    version = (previous[1] if previous else 0) + 1

    document = {
        "id": str(uuid4()),
        "owner": owner,
        "original_filename": original_filename,
        "saved_filename": saved_filename,
        "file_path": str(file_path),
        "extracted_text_path": str(extracted_text_path),
        "chunks_path": str(chunks_path) if chunks_path else None,
        "size_bytes": size_bytes,
        "character_count": character_count,
        "status": "indexed" if chunks_path else "uploaded",
        "version": version,
        "created_at": _now(),
        "superseded_by": None,
    }

    if previous:
        db.execute(
            "UPDATE documents SET superseded_by = ?, "
            "status = CASE WHEN status = 'deleting' THEN status ELSE 'superseded' END WHERE id = ?",
            (document["id"], previous[0]),
        )

    db.execute(
        f"INSERT INTO documents ({', '.join(COLUMNS)}) VALUES ({', '.join('?' * len(COLUMNS))})",
        tuple(document[column] for column in COLUMNS),
    )
    return document


def get_previous_version(
    documents: list[dict],
    original_filename: str,
    owner: str | None = None,
) -> dict | None:
    matching = [
        document
        for document in documents
        if document.get("original_filename") == original_filename
        and (owner is None or document.get("owner") == owner)
    ]
    if not matching:
        return None
    return max(matching, key=lambda document: document.get("version", 0))


def list_documents() -> list[dict]:
    return load_registry()


def retrieval_documents(*, include_history: bool = False) -> list[dict]:
    """Registry metadata only; never opens source or chunk files during search.

    Historical mode permits indexed superseded versions, not failed uploads.
    A newer failed upload still supersedes its predecessor in default mode.
    """
    postgres = _postgres_registry()
    if postgres is not None:
        return postgres.retrieval_documents(include_history=include_history)
    with transaction() as db:
        _ensure(db)
        predicate = ("status IN ('indexed', 'superseded') AND chunks_path IS NOT NULL"
                     if include_history else
                     "status = 'indexed' AND superseded_by IS NULL AND chunks_path IS NOT NULL")
        rows = db.execute(
            f"SELECT {', '.join(COLUMNS)} FROM documents WHERE {predicate}"
        ).fetchall()
        return [_row_to_dict(row) for row in rows]


def get_document(document_id: str) -> dict | None:
    postgres = _postgres_registry()
    if postgres is not None:
        return postgres.get_document(document_id)
    with transaction() as db:
        _ensure(db)
        row = db.execute(
            f"SELECT {', '.join(COLUMNS)} FROM documents WHERE id = ?", (document_id,),
        ).fetchone()
        return _row_to_dict(row) if row else None


def delete_document(document_id: str) -> bool:
    postgres = _postgres_registry()
    if postgres is not None:
        return postgres.delete_document(document_id)
    with transaction() as db:
        return _delete_document(db, document_id)


def record_index_recovery(document_id: str, chunks_path: Path, username: str, count: int) -> bool:
    postgres = _postgres_registry()
    if postgres is not None:
        return postgres.record_index_recovery(document_id, chunks_path, username, count)
    with transaction() as db:
        _ensure(db)
        result = db.execute(
            "UPDATE documents SET chunks_path = ?, status = 'indexed' "
            "WHERE id = ? AND status = 'uploaded'",
            (str(chunks_path), document_id),
        )
        if result.rowcount != 1:
            return False
        append_audit(db, "document.index_recovered", username, {
            "document_id": document_id, "indexed_count": count,
        })
        return True


def _delete_document(db, document_id: str) -> bool:
    _ensure(db)
    removed = db.execute("SELECT superseded_by FROM documents WHERE id = ?", (document_id,)).fetchone()
    if removed is None:
        return False
    # Splice history in this transaction. Only removal of the latest version
    # promotes its predecessor. Never resurrect a partially deleted version.
    successor = removed[0]
    db.execute(
        "UPDATE documents SET superseded_by = ?, status = CASE "
        "WHEN status = 'deleting' THEN status WHEN ? IS NOT NULL THEN 'superseded' "
        "WHEN chunks_path IS NULL THEN 'uploaded' ELSE 'indexed' END WHERE superseded_by = ?",
        (successor, successor, document_id),
    )
    db.execute("DELETE FROM documents WHERE id = ?", (document_id,))
    return True
