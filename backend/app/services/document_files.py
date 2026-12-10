"""Read registered document files from local storage or the object manifest."""

from __future__ import annotations

from pathlib import Path

from app.core.config import settings

ROLE_BY_FIELD = {
    "file_path": "source",
    "extracted_text_path": "extracted",
    "chunks_path": "chunks",
}


def _object_store():
    if settings.storage_backend != "postgres" or not settings.s3_bucket:
        return None
    from app.services.object_store import S3ObjectStore

    return S3ObjectStore(
        settings.s3_endpoint, settings.s3_access_key, settings.s3_secret_key,
        settings.s3_bucket,
    )


def read_bytes(document: dict, field: str) -> bytes:
    store = _object_store()
    if store is None:
        return Path(document[field]).read_bytes()
    from app.services.file_migration import read_file

    return read_file(store, str(document["id"]), ROLE_BY_FIELD[field])


def read_text(document: dict, field: str) -> str:
    return read_bytes(document, field).decode("utf-8")
