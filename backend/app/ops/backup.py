"""Offline, provider-independent encrypted backups. No application configuration imports.

The caller MUST stop every writer; offline_confirmed is an acknowledgement, not a lock.
Format v1: fixed authenticated header, AES-256-GCM ciphertext, 16-byte GCM tag.
The encrypted payload is a length-prefixed strict JSON manifest followed by file bytes.
There is deliberately no tar extraction or publicly readable path index.
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import shutil
import sqlite3
import stat
import struct
import tempfile

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

MAGIC = b"SYNBACK\x00"
VERSION = 1
HEADER = struct.Struct(">8sB12s")
TAG_SIZE = 16
CHUNK_SIZE = 1024 * 1024
MAX_TOTAL_BYTES = 20 * 1024**3
MAX_MEMBERS = 100_000
MAX_MANIFEST_BYTES = 32 * 1024**2
EXCLUDED_PATHS = ["model_cache"]  # Fixed regenerable HF cache, never arbitrary data.
ACCESS_RESET_PENDING = ".restore-access-pending"
_ACCESS_RESET_NOTICE = b"Keep application writers stopped until operator access reset succeeds.\n"


class BackupError(ValueError):
    """A backup failed validation or an offline safety precondition."""


def _key(path: Path) -> bytes:
    try:
        with Path(path).open("rb") as source:
            raw = source.read(257)
        if len(raw) > 256:
            raise ValueError()
        key = base64.b64decode(raw.strip(), altchars=b"-_", validate=True)
        if len(key) != 32:
            raise ValueError()
        return key
    except (OSError, ValueError, binascii.Error):
        raise BackupError("Key file must contain base64-encoded 32-byte key material") from None


def _offline(confirmed: bool) -> None:
    if confirmed is not True:
        raise BackupError("Stop all writers and explicitly confirm offline operation")


def _plain(path: Path, directory: bool | None = None) -> os.stat_result:
    info = path.lstat()
    if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
        raise BackupError("Links and reparse points are forbidden")
    if not (stat.S_ISDIR(info.st_mode) or stat.S_ISREG(info.st_mode)):
        raise BackupError("Special files are forbidden")
    if stat.S_ISREG(info.st_mode) and info.st_nlink != 1:
        raise BackupError("Hardlinked files are forbidden")
    if directory is not None and stat.S_ISDIR(info.st_mode) != directory:
        raise BackupError("Unexpected filesystem object type")
    return info


def _path(value: object) -> str:
    if not isinstance(value, str) or not value or len(value) > 4096:
        raise BackupError("Invalid member path")
    parts = value.split("/")
    reserved = {"CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$",
                *(f"COM{i}" for i in "123456789¹²³"), *(f"LPT{i}" for i in "123456789¹²³")}
    if any(p in ("", ".", "..") or p[-1:] in (".", " ") or
           any(ord(c) < 32 or c in '\\:<>\"|?*' for c in p) or
           p.split(".")[0].rstrip(" ").upper() in reserved for p in parts):
        raise BackupError("Unsafe member path")
    if PurePosixPath(value).is_absolute():
        raise BackupError("Absolute member path")
    return value


def _hash(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while block := stream.read(CHUNK_SIZE):
            digest.update(block)
    return digest.hexdigest()


def _sqlite_check(path: Path) -> None:
    with path.open("rb") as stream:
        is_sqlite = stream.read(16) == b"SQLite format 3\x00"
    if not is_sqlite and path.suffix.lower() not in {".sqlite", ".sqlite3", ".db"}:
        return
    # SQLite may create/update SHM even with mode=ro. Check a disposable copy of
    # the DB/WAL/SHM family so the byte-for-byte restored snapshot stays untouched.
    with tempfile.TemporaryDirectory(prefix=".sqlite-check-", dir=path.parent) as temporary:
        check = Path(temporary) / path.name
        for suffix in ("", "-wal", "-shm"):
            source = Path(str(path) + suffix)
            if source.exists():
                shutil.copyfile(source, Path(str(check) + suffix))
        try:
            connection = sqlite3.connect(check.resolve().as_uri() + "?mode=ro", uri=True)
            try:
                connection.execute("PRAGMA query_only=ON")
                result = connection.execute("PRAGMA integrity_check").fetchall()
                if result != [("ok",)]:
                    raise BackupError("SQLite integrity check failed")
            finally:
                connection.close()
        except sqlite3.Error:
            raise BackupError("SQLite integrity check failed") from None


def _logical(value: object) -> str:
    if not isinstance(value, str) or not value or len(value) > 4096 or "\x00" in value:
        raise BackupError("A declared logical root is required")
    if not (value.startswith("/") or (len(value) > 2 and value[1] == ":" and value[2] in "/\\")):
        raise BackupError("Logical root must be absolute")
    return value


def _manifest(data_dir: Path, logical_root: str) -> dict:
    _plain(data_dir, True)
    members = []
    total = 0
    def walk_error(error: OSError) -> None:
        raise error  # Never silently omit unreadable directories.

    for current, directories, files in os.walk(data_dir, followlinks=False, onerror=walk_error):
        if Path(current) == data_dir:
            directories[:] = [name for name in directories if name not in EXCLUDED_PATHS]
            files = [name for name in files if name not in EXCLUDED_PATHS]
        for name in sorted(directories + files):
            path = Path(current) / name
            info = _plain(path)
            relative = _path(path.relative_to(data_dir).as_posix())
            entry = {"path": relative, "type": "dir" if stat.S_ISDIR(info.st_mode) else "file"}
            if entry["type"] == "file":
                total += info.st_size
                if total > MAX_TOTAL_BYTES:
                    raise BackupError("Data exceeds uncompressed size cap")
                entry.update(size=info.st_size, sha256=_hash(path))
            members.append(entry)
            if len(members) > MAX_MEMBERS:
                raise BackupError("Member count exceeds cap")
    members.sort(key=lambda item: item["path"])
    result = {"version": VERSION, "logical_root": logical_root, "members": members,
              "excluded_paths": list(EXCLUDED_PATHS)}
    _validate_manifest(result)
    return result


def _validate_manifest(manifest: object) -> tuple[list[dict], int]:
    if not isinstance(manifest, dict) or set(manifest) != {"version", "logical_root", "members", "excluded_paths"} or type(manifest["version"]) is not int or manifest["version"] != VERSION:
        raise BackupError("Invalid manifest version or fields")
    if manifest["excluded_paths"] != EXCLUDED_PATHS:
        raise BackupError("Unsupported exclusion policy")
    _logical(manifest["logical_root"])
    entries = manifest["members"]
    if not isinstance(entries, list) or len(entries) > MAX_MEMBERS:
        raise BackupError("Invalid member count")
    seen = {}
    total = 0
    for entry in entries:
        if not isinstance(entry, dict):
            raise BackupError("Invalid manifest member")
        path = _path(entry.get("path"))
        if path.split("/")[0].casefold() in {p.casefold() for p in EXCLUDED_PATHS}:
            raise BackupError("Excluded cache cannot appear as a member")
        folded = path.casefold()
        if folded in seen:
            raise BackupError("Duplicate or case-colliding member")
        kind = entry.get("type")
        if kind == "dir" and set(entry) == {"path", "type"}:
            pass
        elif kind == "file" and set(entry) == {"path", "type", "size", "sha256"}:
            size, digest = entry["size"], entry["sha256"]
            if type(size) is not int or size < 0 or not isinstance(digest, str) or len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest):
                raise BackupError("Invalid file size or SHA256")
            total += size
        else:
            raise BackupError("Unsupported member type or fields")
        seen[folded] = (path, kind)
    if total > MAX_TOTAL_BYTES:
        raise BackupError("Uncompressed size cap exceeded")
    for entry in entries:
        parts = entry["path"].split("/")
        for i in range(1, len(parts)):
            parent = "/".join(parts[:i])
            if seen.get(parent.casefold()) != (parent, "dir"):
                raise BackupError("Missing, colliding or non-directory parent")
    return entries, total


def _json_unique(pairs: list) -> dict:
    result = {}
    for key, value in pairs:
        if key in result:
            raise BackupError("Duplicate manifest field")
        result[key] = value
    return result


def _metadata(manifest: dict, archive: Path) -> dict:
    entries, total = _validate_manifest(manifest)
    return {"version": VERSION, "logical_root": manifest["logical_root"],
            "excluded_paths": list(manifest["excluded_paths"]),
            "file_count": sum(e["type"] == "file" for e in entries),
            "directory_count": sum(e["type"] == "dir" for e in entries),
            "total_bytes": total, "archive_bytes": archive.stat().st_size,
            "archive_sha256": _hash(archive)}


def create_backup(data_dir: Path, archive: Path, key_file: Path, *, offline_confirmed: bool,
                  logical_root: str | None = None) -> dict:
    _offline(offline_confirmed)
    data_dir, archive, key_file = Path(data_dir).absolute(), Path(archive).absolute(), Path(key_file).absolute()
    _plain(data_dir, True)
    for candidate in (archive, key_file):
        if candidate.resolve().is_relative_to(data_dir.resolve()):
            raise BackupError("Archive and key must be outside the data tree")
    if archive.exists() or archive.is_symlink():
        raise BackupError("Archive already exists; backups never overwrite")
    key = _key(key_file)
    manifest = _manifest(data_dir, _logical(logical_root if logical_root is not None else str(data_dir.resolve())))
    encoded = json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode()
    if len(encoded) > MAX_MANIFEST_BYTES:
        raise BackupError("Manifest size cap exceeded")
    # SQLite inspection happens on a private validated snapshot, never on the source.
    with tempfile.TemporaryDirectory(prefix=".backup-", dir=archive.parent) as temporary:
        temp_archive = Path(temporary) / "archive"
        nonce = os.urandom(12)
        header = HEADER.pack(MAGIC, VERSION, nonce)
        encryptor = Cipher(algorithms.AES(key), modes.GCM(nonce)).encryptor()
        encryptor.authenticate_additional_data(header)
        with temp_archive.open("xb") as output:
            os.chmod(temp_archive, 0o600)
            output.write(header)
            output.write(encryptor.update(struct.pack(">Q", len(encoded)) + encoded))
            for entry in manifest["members"]:
                if entry["type"] != "file":
                    continue
                source = data_dir / entry["path"]
                _plain(source, False)
                digest, size = hashlib.sha256(), 0
                with source.open("rb") as stream:
                    while block := stream.read(CHUNK_SIZE):
                        digest.update(block)
                        size += len(block)
                        if size > entry["size"]:
                            raise BackupError("Source changed during backup")
                        output.write(encryptor.update(block))
                if size != entry["size"] or digest.hexdigest() != entry["sha256"]:
                    raise BackupError("Source changed during backup")
            output.write(encryptor.finalize())
            output.write(encryptor.tag)
            output.flush()
            os.fsync(output.fileno())
        # Fully authenticate, hash and check SQLite before making the archive visible.
        _validate_archive(temp_archive, key, Path(temporary) / "verify")
        if _manifest(data_dir, manifest["logical_root"]) != manifest:
            raise BackupError("Source tree changed during backup")
        try:
            os.link(temp_archive, archive)  # Atomic, fails rather than overwriting.
        except FileExistsError:
            raise BackupError("Archive already exists; backups never overwrite") from None
    return _metadata(manifest, archive)


def _validate_archive(archive: Path, key: bytes, stage: Path) -> dict:
    _plain(archive, False)
    length = archive.stat().st_size
    if length < HEADER.size + TAG_SIZE + 8 or length > HEADER.size + TAG_SIZE + 8 + MAX_MANIFEST_BYTES + MAX_TOTAL_BYTES:
        raise BackupError("Invalid archive size or size cap exceeded")
    stage.mkdir(mode=0o700)
    payload = stage.parent / (stage.name + ".payload")
    try:
        with archive.open("rb") as source, payload.open("xb") as output:
            os.chmod(payload, 0o600)
            header = source.read(HEADER.size)
            magic, version, nonce = HEADER.unpack(header)
            if magic != MAGIC or version != VERSION:
                raise BackupError("Unsupported archive header")
            source.seek(-TAG_SIZE, os.SEEK_END)
            tag = source.read(TAG_SIZE)
            source.seek(HEADER.size)
            decryptor = Cipher(algorithms.AES(key), modes.GCM(nonce, tag)).decryptor()
            decryptor.authenticate_additional_data(header)
            remaining = length - HEADER.size - TAG_SIZE
            while remaining:
                block = source.read(min(CHUNK_SIZE, remaining))
                if not block:
                    raise BackupError("Truncated archive")
                remaining -= len(block)
                output.write(decryptor.update(block))
            output.write(decryptor.finalize())
        with payload.open("rb") as stream:
            size_bytes = stream.read(8)
            if len(size_bytes) != 8:
                raise BackupError("Truncated manifest")
            size = struct.unpack(">Q", size_bytes)[0]
            if size > MAX_MANIFEST_BYTES:
                raise BackupError("Manifest size cap exceeded")
            encoded = stream.read(size)
            try:
                manifest = json.loads(encoded, object_pairs_hook=_json_unique)
            except (ValueError, UnicodeError):
                raise BackupError("Invalid manifest JSON") from None
            entries, total = _validate_manifest(manifest)
            if payload.stat().st_size != 8 + size + total:
                raise BackupError("Payload length does not match manifest")
            for entry in sorted(entries, key=lambda e: len(e["path"].split("/"))):
                if entry["type"] == "dir":
                    (stage / entry["path"]).mkdir(mode=0o700)
            for entry in entries:
                if entry["type"] != "file":
                    continue
                target = stage / entry["path"]
                digest = hashlib.sha256()
                with target.open("xb") as output:
                    os.chmod(target, 0o600)
                    remaining = entry["size"]
                    while remaining:
                        block = stream.read(min(CHUNK_SIZE, remaining))
                        if not block:
                            raise BackupError("Truncated file")
                        remaining -= len(block)
                        digest.update(block)
                        output.write(block)
                if digest.hexdigest() != entry["sha256"]:
                    raise BackupError("Member SHA256 mismatch")
        for entry in entries:
            if entry["type"] == "file":
                _sqlite_check(stage / entry["path"])
        return manifest
    except InvalidTag:
        raise BackupError("Archive authentication failed (corruption or wrong key)") from None
    finally:
        payload.unlink(missing_ok=True)


def inspect_backup(archive: Path, key_file: Path) -> dict:
    archive = Path(archive)
    with tempfile.TemporaryDirectory(prefix="backup-inspect-") as temporary:
        manifest = _validate_archive(archive, _key(key_file), Path(temporary) / "verified")
        return _metadata(manifest, archive)


def _destination_preflight(destination: Path) -> bool:
    # Refuse symlink/reparse traversal in every existing ancestor.
    for parent in reversed((destination, *destination.parents)):
        if os.path.lexists(parent):
            _plain(parent, True)
    if destination.exists():
        if any(destination.iterdir()):
            raise BackupError("Restore destination must be absent or empty")
        return True
    if not destination.parent.is_dir():
        raise BackupError("Restore destination parent must already exist")
    return False


def _write_access_marker(directory: Path) -> None:
    # Exclusive creation and owner-only permissions from creation, not after write.
    descriptor = os.open(directory / ACCESS_RESET_PENDING,
                         os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "wb") as output:
        output.write(_ACCESS_RESET_NOTICE)
        output.flush()
        os.fsync(output.fileno())
    if os.name != "nt":
        directory_fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)


def restore_backup(archive: Path, destination: Path, key_file: Path, *, offline_confirmed: bool,
                   logical_root: str, require_access_reset: bool = False) -> dict:
    _offline(offline_confirmed)
    if type(require_access_reset) is not bool:
        raise BackupError("require_access_reset must be a boolean")
    logical_root = _logical(logical_root)
    destination = Path(destination).absolute()
    initially_existing = _destination_preflight(destination)
    archive = Path(archive)
    key = _key(key_file)
    # A mounted empty volume may have a read-only parent (/workspace). Use the
    # operator's TMPDIR there; absent destinations retain sibling atomic rename.
    staging_parent = None if initially_existing else destination.parent
    with tempfile.TemporaryDirectory(prefix=".restore-", dir=staging_parent) as temporary:
        stage = Path(temporary) / "verified"
        manifest = _validate_archive(archive, key, stage)
        if manifest["logical_root"] != logical_root:
            raise BackupError("Logical root mismatch; historical absolute paths are not rebased")
        metadata = _metadata(manifest, archive)
        if require_access_reset:
            # A reserved file/directory (including case aliases) may not replace
            # or obscure the fail-closed marker. Default exact-byte restore is unchanged.
            if any(entry["path"].split("/")[0].casefold() == ACCESS_RESET_PENDING.casefold()
                   for entry in manifest["members"]):
                raise BackupError("Archive collides with the reserved access reset marker")
            _write_access_marker(stage)
        existing = _destination_preflight(destination)
        if not existing:
            os.rename(stage, destination)
            return metadata
        # Named-volume mount roots cannot be renamed. Only copy after full validation.
        # Exclusive creates prevent overwrites even when the offline requirement is violated.
        created_files, created_dirs = [], []
        try:
            if require_access_reset:
                # For mounted roots publish the guard FIRST, before any restored
                # directory/file. Keep it on failure even if payload rollback succeeds.
                _write_access_marker(destination)
            for entry in sorted(manifest["members"], key=lambda e: (len(e["path"].split("/")), e["path"])):
                target = destination / entry["path"]
                _plain(target.parent, True)
                if entry["type"] == "dir":
                    target.mkdir(mode=0o700)
                    created_dirs.append(target)
                else:
                    with target.open("xb") as output:
                        created_files.append((target, entry, os.fstat(output.fileno())))
                        os.chmod(target, 0o600)
                        with (stage / entry["path"]).open("rb") as source:
                            shutil.copyfileobj(source, output, CHUNK_SIZE)
            return metadata
        except Exception:
            for path, entry, owned in reversed(created_files):
                # Remove only the same inode containing an exact prefix we copied.
                try:
                    current = _plain(path, False)
                    if (current.st_dev, current.st_ino) != (owned.st_dev, owned.st_ino) or current.st_size > entry["size"]:
                        continue
                    prefix = hashlib.sha256()
                    with (stage / entry["path"]).open("rb") as source:
                        remaining = current.st_size
                        while remaining:
                            block = source.read(min(CHUNK_SIZE, remaining))
                            prefix.update(block)
                            remaining -= len(block)
                    if _hash(path) == prefix.hexdigest():
                        path.unlink()
                except (OSError, BackupError):
                    pass
            for path in reversed(created_dirs):
                try:
                    path.rmdir()
                except OSError:
                    pass
            raise
