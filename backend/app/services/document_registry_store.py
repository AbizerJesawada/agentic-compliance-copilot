"""Document-registry contract for the multi-replica branch.

SQLite delegates to the shipped registry. The Postgres adapter mirrors versioning,
saved-filename idempotency, history filtering, deletion splicing and recovery
audit against ``deploy/scaling/postgres/core.sql``. It is not wired yet.
"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Protocol
from uuid import uuid4

from app.services import document_registry


class DocumentRegistry(Protocol):
    def load_registry(self) -> list[dict]: ...
    def register_document(
        self, original_filename: str, saved_filename: str, file_path: Path,
        extracted_text_path: Path, chunks_path: Path | None, size_bytes: int,
        character_count: int, owner: str,
    ) -> dict: ...
    def retrieval_documents(self, *, include_history: bool = False) -> list[dict]: ...
    def get_document(self, document_id: str) -> dict | None: ...
    def delete_document(self, document_id: str) -> bool: ...
    def record_index_recovery(self, document_id: str, chunks_path: Path, username: str, count: int) -> bool: ...


class SQLiteDocumentRegistry:
    def load_registry(self):
        return document_registry.load_registry()

    def register_document(self, original_filename, saved_filename, file_path, extracted_text_path,
                          chunks_path, size_bytes, character_count, owner):
        return document_registry.register_document(
            original_filename, saved_filename, file_path, extracted_text_path,
            chunks_path, size_bytes, character_count, owner,
        )

    def retrieval_documents(self, *, include_history=False):
        return document_registry.retrieval_documents(include_history=include_history)

    def get_document(self, document_id):
        return document_registry.get_document(document_id)

    def delete_document(self, document_id):
        return document_registry.delete_document(document_id)

    def record_index_recovery(self, document_id, chunks_path, username, count):
        return document_registry.record_index_recovery(document_id, chunks_path, username, count)


class PostgresDocumentRegistry:
    def __init__(self, url: str):
        self.url = url

    def _connect(self):
        try:
            import psycopg
            from psycopg.rows import dict_row
        except ImportError as error:
            raise RuntimeError(
                "psycopg is required for the Postgres document registry. "
                "Install backend/requirements-scaling.txt."
            ) from error
        return psycopg.connect(self.url, row_factory=dict_row)

    @staticmethod
    def _normalise(row: dict) -> dict:
        document = dict(row)
        for key in ("size_bytes", "character_count", "version"):
            document[key] = int(document[key] or 0)
        return document

    def load_registry(self) -> list[dict]:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT * FROM documents ORDER BY created_at, id"
            ).fetchall()
        return [self._normalise(row) for row in rows]

    def register_document(self, original_filename, saved_filename, file_path, extracted_text_path,
                          chunks_path, size_bytes, character_count, owner) -> dict:
        with self._connect() as connection:
            existing = connection.execute(
                "SELECT * FROM documents WHERE owner = %s AND saved_filename = %s",
                (owner, saved_filename),
            ).fetchone()
            if existing:
                return self._normalise(existing)

            # Serialise version assignment per owner+filename without a gap lock.
            connection.execute(
                "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
                (f"{owner}\n{original_filename}",),
            )
            previous = connection.execute(
                "SELECT id, version FROM documents WHERE owner = %s AND original_filename = %s "
                "ORDER BY version DESC LIMIT 1",
                (owner, original_filename),
            ).fetchone()
            version = (int(previous["version"]) if previous else 0) + 1
            document = {
                "id": str(uuid4()),
                "owner": owner,
                "original_filename": original_filename,
                "saved_filename": saved_filename,
                "file_path": str(file_path),
                "extracted_text_path": str(extracted_text_path),
                "chunks_path": str(chunks_path) if chunks_path else None,
                "size_bytes": int(size_bytes),
                "character_count": int(character_count),
                "status": "indexed" if chunks_path else "uploaded",
                "version": version,
                "created_at": datetime.now(timezone.utc),
                "superseded_by": None,
            }
            if previous:
                connection.execute(
                    "UPDATE documents SET superseded_by = %s, "
                    "status = CASE WHEN status = 'deleting' THEN status ELSE 'superseded' END "
                    "WHERE id = %s",
                    (document["id"], previous["id"]),
                )
            connection.execute(
                "INSERT INTO documents (id, owner, original_filename, saved_filename, file_path, "
                "extracted_text_path, chunks_path, size_bytes, character_count, status, version, "
                "created_at, superseded_by) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                tuple(document[key] for key in (
                    "id", "owner", "original_filename", "saved_filename", "file_path",
                    "extracted_text_path", "chunks_path", "size_bytes", "character_count",
                    "status", "version", "created_at", "superseded_by",
                )),
            )
            return document

    def retrieval_documents(self, *, include_history=False) -> list[dict]:
        predicate = (
            "status IN ('indexed', 'superseded') AND chunks_path IS NOT NULL"
            if include_history else
            "status = 'indexed' AND superseded_by IS NULL AND chunks_path IS NOT NULL"
        )
        with self._connect() as connection:
            rows = connection.execute(
                f"SELECT * FROM documents WHERE {predicate}"
            ).fetchall()
        return [self._normalise(row) for row in rows]

    def get_document(self, document_id: str) -> dict | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM documents WHERE id = %s", (document_id,),
            ).fetchone()
        return None if row is None else self._normalise(row)

    def delete_document(self, document_id: str) -> bool:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT superseded_by FROM documents WHERE id = %s FOR UPDATE", (document_id,),
            ).fetchone()
            if row is None:
                return False
            successor = row["superseded_by"]
            connection.execute(
                "UPDATE documents SET superseded_by = %s, status = CASE "
                "WHEN status = 'deleting' THEN status WHEN %s::text IS NOT NULL THEN 'superseded' "
                "WHEN chunks_path IS NULL THEN 'uploaded' ELSE 'indexed' END "
                "WHERE superseded_by = %s",
                (successor, successor, document_id),
            )
            connection.execute("DELETE FROM documents WHERE id = %s", (document_id,))
            return True

    def record_index_recovery(self, document_id: str, chunks_path: Path, username: str, count: int) -> bool:
        from psycopg.types.json import Jsonb

        with self._connect() as connection:
            result = connection.execute(
                "UPDATE documents SET chunks_path = %s, status = 'indexed' "
                "WHERE id = %s AND status = 'uploaded'",
                (str(chunks_path), document_id),
            )
            if result.rowcount != 1:
                return False
            connection.execute(
                "INSERT INTO audit_events (id, \"timestamp\", action, username, details) "
                "VALUES (%s, %s, 'document.index_recovered', %s, %s)",
                (str(uuid4()), datetime.now(timezone.utc), username,
                 Jsonb({"document_id": document_id, "indexed_count": count})),
            )
            return True
