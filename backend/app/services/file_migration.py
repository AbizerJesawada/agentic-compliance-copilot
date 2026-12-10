"""Copy registered document files to S3-compatible object storage.

Keys are content-addressed and contain no local paths. The migration verifies
every uploaded object by SHA-256 and deliberately leaves registry paths
unchanged until the application cutover.
"""

from __future__ import annotations

import hashlib
import json
import mimetypes
import re
from pathlib import Path
from typing import Iterable
from uuid import UUID

from app.services.object_store import ObjectStore

ROLES = (
    ("source", "file_path"),
    ("extracted", "extracted_text_path"),
    ("chunks", "chunks_path"),
)
SAFE_SUFFIX = re.compile(r"\.[a-z0-9]{1,10}")
MANIFEST_KEY = "manifests/document-files.json"


def _suffix(path: Path) -> str:
    suffix = path.suffix.lower()
    return suffix if SAFE_SUFFIX.fullmatch(suffix) else ".bin"


def _content_type(role: str, path: Path) -> str:
    if role == "extracted":
        return "text/plain; charset=utf-8"
    if role == "chunks":
        return "application/json"
    return mimetypes.guess_type(path.name)[0] or "application/octet-stream"


def _key(document_id: str, role: str, digest: str, path: Path) -> str:
    return f"documents/{document_id}/{role}/{digest}{_suffix(path)}"


def migrate_document_files(
    documents: Iterable[dict],
    store: ObjectStore,
    *,
    strict: bool = True,
) -> dict:
    """Upload every registered file and verify the remote checksum.

    ``strict`` refuses to upload anything if a referenced local file is missing.
    """
    plan: list[dict] = []
    missing: list[dict] = []
    for document in documents:
        document_id = str(document["id"])
        try:
            UUID(document_id)
        except (ValueError, TypeError, AttributeError) as error:
            raise ValueError(f"Document id must be a UUID: {document_id!r}") from error
        for role, field in ROLES:
            raw_path = document.get(field)
            if not raw_path:
                continue
            path = Path(raw_path)
            if not path.is_file():
                missing.append({
                    "document_id": document_id,
                    "role": role,
                    "path": str(path),
                })
                continue
            plan.append({
                "document_id": document_id,
                "role": role,
                "path": path,
            })

    if missing and strict:
        raise FileNotFoundError(
            "Referenced document files are missing: "
            + ", ".join(f"{item['role']}:{item['path']}" for item in missing)
        )

    verified = []
    for item in plan:
        data = item["path"].read_bytes()
        digest = hashlib.sha256(data).hexdigest()
        key = _key(item["document_id"], item["role"], digest, item["path"])
        content_type = _content_type(item["role"], item["path"])
        store.put(key, data, content_type=content_type)
        remote = store.get(key)
        remote_digest = hashlib.sha256(remote).hexdigest()
        if remote_digest != digest:
            raise RuntimeError(f"Object checksum mismatch for {key}")
        verified.append({
            "document_id": item["document_id"],
            "role": item["role"],
            "object_key": key,
            "sha256": digest,
            "size": len(data),
            "content_type": content_type,
        })

    verified.sort(key=lambda item: (item["document_id"], item["role"]))
    manifest = {"version": 1, "files": verified}
    store.put(
        MANIFEST_KEY,
        json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode("utf-8"),
        content_type="application/json",
    )

    return {
        "files": verified,
        "missing": missing,
        "total_files": len(verified),
        "total_bytes": sum(item["size"] for item in verified),
        "manifest_key": MANIFEST_KEY,
        "registry_paths_rewritten": False,
    }


def store_document_files(store: ObjectStore, document: dict) -> dict:
    """Upload one document and merge its entries into the existing manifest."""
    document_id = str(document["id"])
    entries = []
    for role, field in ROLES:
        raw_path = document.get(field)
        if not raw_path:
            continue
        path = Path(raw_path)
        if not path.is_file():
            raise FileNotFoundError(f"Referenced document file is missing: {path}")
        data = path.read_bytes()
        digest = hashlib.sha256(data).hexdigest()
        key = _key(document_id, role, digest, path)
        content_type = _content_type(role, path)
        store.put(key, data, content_type=content_type)
        if hashlib.sha256(store.get(key)).hexdigest() != digest:
            raise RuntimeError(f"Object checksum mismatch for {key}")
        entries.append({
            "document_id": document_id, "role": role, "object_key": key,
            "sha256": digest, "size": len(data), "content_type": content_type,
        })
    try:
        manifest = load_manifest(store)
    except Exception:
        manifest = {"version": 1, "files": []}
    kept = [
        item for item in manifest["files"]
        if item["document_id"] != document_id
    ]
    files = sorted(kept + entries, key=lambda item: (item["document_id"], item["role"]))
    store.put(
        MANIFEST_KEY,
        json.dumps({"version": 1, "files": files}, sort_keys=True, separators=(",", ":")).encode("utf-8"),
        content_type="application/json",
    )
    return {"files": entries, "manifest_key": MANIFEST_KEY}


def load_manifest(store: ObjectStore) -> dict:
    manifest = json.loads(store.get(MANIFEST_KEY).decode("utf-8"))
    if not isinstance(manifest, dict) or manifest.get("version") != 1:
        raise ValueError("Unsupported document file manifest.")
    if not isinstance(manifest.get("files"), list):
        raise ValueError("Document file manifest is missing its files list.")
    seen = set()
    for item in manifest["files"]:
        key = (item["document_id"], item["role"])
        if key in seen:
            raise ValueError(f"Duplicate document file entry: {key}")
        seen.add(key)
    return manifest


def file_key(manifest: dict, document_id: str, role: str) -> str:
    for item in manifest["files"]:
        if item["document_id"] == document_id and item["role"] == role:
            return item["object_key"]
    raise KeyError(f"No {role} file for document {document_id}")


def read_file(
    store: ObjectStore, document_id: str, role: str, *, manifest: dict | None = None,
) -> bytes:
    current = manifest or load_manifest(store)
    return store.get(file_key(current, document_id, role))


def read_extracted_text(
    store: ObjectStore, document_id: str, *, manifest: dict | None = None,
) -> str:
    return read_file(store, document_id, "extracted", manifest=manifest).decode("utf-8")


def read_chunks(
    store: ObjectStore, document_id: str, *, manifest: dict | None = None,
) -> list[dict]:
    return json.loads(
        read_file(store, document_id, "chunks", manifest=manifest).decode("utf-8")
    )
