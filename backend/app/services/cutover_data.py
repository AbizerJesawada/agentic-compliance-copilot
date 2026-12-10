"""One-shot data cutover: relational rows, files, then search indexes.

This composes the verified slices but does not switch the application. The
returned report is the evidence that the target Postgres/pgvector/object-store
state matches the current SQLite workspace.
"""

from __future__ import annotations

from pathlib import Path
from typing import Callable, Sequence

from app.services.file_migration import migrate_document_files
from app.services.object_store import ObjectStore
from app.services.postgres_migration import migrate_relational_state
from app.services.search_rebuild import rebuild_search_indexes

SCHEMA_DIR = (
    Path(__file__).resolve().parents[3] / "deploy" / "scaling" / "postgres"
)


def _prepare_search_schema(pgvector_url: str) -> None:
    import psycopg

    with psycopg.connect(pgvector_url) as connection:
        connection.execute((SCHEMA_DIR / "core.sql").read_text(encoding="utf-8"))
        connection.execute((SCHEMA_DIR / "dense.sql").read_text(encoding="utf-8"))


def run_data_cutover(
    *,
    postgres_url: str,
    pgvector_url: str,
    object_store: ObjectStore,
    documents: Sequence[dict],
    source_database: Path,
    users_file: Path,
    embed: Callable[[list[str]], Sequence[Sequence[float]]],
) -> dict:
    """Populate the target stores from the shipped SQLite workspace."""
    relational = migrate_relational_state(
        postgres_url=postgres_url,
        source_database=source_database,
        users_file=users_file,
    )
    files = migrate_document_files(documents, object_store)
    _prepare_search_schema(pgvector_url)
    current = [
        document for document in documents
        if document.get("status") == "indexed" and not document.get("superseded_by")
    ]
    search = rebuild_search_indexes(pgvector_url, current, embed)
    return {
        "status": "data_cutover_ready",
        "relational": relational,
        "files": files,
        "search": search,
        "application_wiring_required": True,
    }
