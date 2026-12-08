# Offline encrypted backups — synthetic local Docker pilot only

This is an operator recovery aid for the **synthetic-only local Docker pilot**, not production backup certification. No real customer documents, provider credentials, remote services, or network calls belong in this rehearsal. The primitives import neither application configuration nor the application entry point.

## Stop writers first

Stop **every** API process, worker, ingestion task, scheduled writer, and other process that can change the volume. Verify this operationally before backup or restore. The explicit offline-confirmation argument is only an operator acknowledgement: it does **not** lock the volume, prove quiescence, stop services, or make a live Chroma/SQLite snapshot consistent. Keep writers stopped through validation, restore, access reset, and verification.

Back up the **entire application/evidence state**: SQLite database and any WAL/SHM sidecars, Chroma files, uploads, chunks, document registry, users, job state, and empty directories. The single fixed exclusion is top-level `model_cache`, the regenerable Hugging Face cache; its symlinks are not followed or archived. This exclusion policy is authenticated as `excluded_paths: ["model_cache"]` in the encrypted manifest and reported by inspection. There are no configurable arbitrary exclusions; nested directories with that name inside uploads/documents are retained. Provision pinned model artifacts/caches separately before offline operation. Model warmup and cache restoration are **not** claimed by this rehearsal's application/evidence recovery scope. Never select only the database or omit sidecars. Source changes detectable during the scan/stream cause failure, but change detection is not a substitute for stopping writers.

## Key custody and archive placement

Use a fresh random 32-byte AES key, represented as URL-safe base64 text in a dedicated file (a trailing newline is accepted). For example, on an operator machine:

```python
import base64, os
from pathlib import Path
key_file = Path("pilot-backup.key")
with key_file.open("xb") as output:
    os.chmod(key_file, 0o600)
    output.write(base64.urlsafe_b64encode(os.urandom(32)) + b"\n")
```

Never pass raw key material on the command line, paste it into logs, commit it, put it inside the backed-up data directory, or store it alongside archives without independent access controls. Mount the key file read-only in the maintenance container. The library accepts a **key-file path**, never a raw key argument. Lost keys make archives unrecoverable. Anyone holding both key and archive can recover all included synthetic secrets and data.

Store archives outside the source tree. Each archive filename is immutable: an existing file, including a symlink, is refused. Use a new name for every run; do not delete an old archive to make a backup command succeed. New archive and restored regular files request mode `0600`; directories request `0700`. These are POSIX mode requests, **not Windows ACL enforcement**. Restrict the host directory/volume ACL and access to decrypted temporary storage separately. The restore/inspect process needs disk space for the encrypted archive plus a fully decrypted temporary payload and a validated tree; SQLite checks use an additional disposable DB/WAL/SHM copy. Temporary storage is not secure-erased. Prefer an encrypted host disk.

## Logical paths are not rebased

Original registry, chunk, and Chroma paths can be absolute. The declared logical root is stored **inside the authenticated encrypted manifest**. For this local Docker pilot it must be `/workspace/data` during backup and restore. Restore into a fresh physical Docker volume mounted at the **same logical `/workspace/data`**. The physical host directory or staging path may differ; the application-visible logical root may not.

Restore requires an expected logical root and refuses an exact-string mismatch. It does not rewrite historical snapshots, registry paths, chunk references, Chroma contents, or paths embedded in SQLite/JSON. Declaring a new root does not perform a native-machine rebase. A successful cryptographic restore alone does not establish that historical absolute paths are usable under a different mount.

## Operator sequence

1. Populate only synthetic fixture data. Confirm the active and recovery volumes both use logical `/workspace/data`.
2. Stop all writers and verify they are stopped. Use the operator maintenance CLI in a one-off Docker container, mounting the data volume, an external archive directory, and a read-only key file. Do not run the serving application in that container.
3. Create a new encrypted archive with explicit offline confirmation and declared logical root `/workspace/data`. Save the returned archive SHA256, byte count, member counts, and logical root in a private operator record. The report contains no per-member path list or file contents.
4. Inspect the archive with the key. Inspection authenticates and verifies the complete snapshot and checks SQLite integrity; it is not a header-only listing. Supply private writable temporary storage (`TMPDIR` in Docker) with sufficient free space.
5. Provision a **fresh empty** physical recovery volume mounted at `/workspace/data`. Keep the existing data volume and archive unchanged. Restore through the **operator CLI**, with explicit offline confirmation and expected logical root `/workspace/data`.
6. The operator CLI passes `require_access_reset=True`: it publishes a regular `.restore-access-pending` guard **before any restored payload can become visible** (included in an absent destination's atomic directory rename; created first for an existing empty mounted root). The application refuses workspace transactions while that guard exists. The CLI must invalidate restored authentication sessions and revoke restored public auditor grants, recording the reset in append-only audit, **before** removing the guard and starting the application. Old sessions or grants revoked since the snapshot must not be resurrected. The low-level library's default remains exact-byte restoration without the guard and does **not** perform this access reset. Do not start the app immediately after calling the library directly.
7. Verify the reset and read synthetic recovered documents, SQLite-backed jobs, Chroma retrieval, users, chunks, and uploads using the existing local Docker rehearsal. Run SQLite integrity checks and verify all expected fixture records. Only then restart writers on the recovery volume. Retain a rollback path to the untouched original volume.

Maintenance CLI commands (run inside the backend maintenance container, **not** on a native host with a different logical root):

```sh
python -m app.ops keygen --output /keys/pilot-backup.key
python -m app.ops backup-create --data-dir /workspace/data --archive /archives/pilot-001.enc --key-file /keys/pilot-backup.key --logical-root /workspace/data --offline-confirmed
python -m app.ops backup-inspect --archive /archives/pilot-001.enc --key-file /keys/pilot-backup.key
python -m app.ops backup-restore --archive /archives/pilot-001.enc --destination /workspace/data --key-file /keys/pilot-backup.key --logical-root /workspace/data --offline-confirmed
```

Generate the key only once in a separately authorized key-provisioning step; subsequent maintenance containers mount that existing file read-only. All archive and temporary output and key files must be outside the source data tree. Restore into an existing empty mounted volume stages privately in the platform temporary directory (`TMPDIR`, normally `/tmp` in Docker), so the read-only `/workspace` parent need not be writable. Size this storage for the full decrypted payload, validated tree, and disposable SQLite checks; the local synthetic deployment's small `/tmp` tmpfs is not a general large-archive capacity guarantee. Point `TMPDIR` to approved private disk-backed staging for larger archives. Restore to an absent destination instead uses sibling staging, requiring its parent to be writable for atomic rename. Inspection also uses `TMPDIR`; creation stages beneath the archive directory. Container/host writes must follow the operator's authorization and mount policy; these commands are not permission to write outside an approved workspace or volume.

Deployment-specific Docker mounts and TLS/rehearsal details belong in the local pilot deployment runbook. Do not infer native-host rebase support, production durability, cross-version database migration, or concurrent-writer safety from this procedure.

## Low-level library API (not the operator restore workflow)

The provider-independent implementation is [backup.py](../backend/app/ops/backup.py). Its stable API is:

```python
create_backup(data_dir: Path, archive: Path, key_file: Path, *,
              offline_confirmed: bool, logical_root: str | None = None) -> dict
inspect_backup(archive: Path, key_file: Path) -> dict
restore_backup(archive: Path, destination: Path, key_file: Path, *,
               offline_confirmed: bool, logical_root: str,
               require_access_reset: bool = False) -> dict
```

Pass `/workspace/data` explicitly for Docker. The library's omitted creation root defaults to the resolved physical source directory; that convenience must not be used to imply a Docker/native rebase. Safety/format failures raise `BackupError` (a `ValueError`); filesystem failures can raise `OSError`. Reports include only format version, logical root, the fixed `model_cache` exclusion policy, file/directory counts, total plaintext bytes, archive bytes, and encrypted archive SHA256.

## Format and restore guarantees

Version 1 uses streaming `cryptography` AES-256-GCM with a fresh random 96-bit nonce. The fixed format/version/nonce header is additional authenticated data; the 128-bit authentication tag ends the archive. The encrypted payload contains a length-prefixed strict JSON manifest and raw file streams, not a tar archive. Member paths and member SHA256 values are not publicly exposed. Cryptography is pinned by the deployment to `50.0.2`.

The manifest enumerates the complete scanned application/evidence tree (except the fixed top-level model cache exclusion) and each regular file's byte length and SHA256. Restore checks the GCM tag **before parsing or publishing content**, then validates all members, lengths, hashes, declared logical root, and `PRAGMA integrity_check` for every detected SQLite database opened with `mode=ro` and `query_only`. SQLite checks run on a disposable DB/WAL/SHM copy so validation does not change the restored bytes.

Unsafe paths, traversal, absolute member paths, alternate streams, Windows reserved names, duplicate/casefold-colliding paths, missing directory parents, symbolic links, hardlinks, Windows reparse points, devices, and unsupported member types are rejected. Source links/special files are rejected too. Defaults cap uncompressed file content at **20 GiB**, members at **100,000**, and manifest JSON at **32 MiB**. There is no compression and no `tar.extractall`; oversized ciphertext is capped before decryption, and member/payload sizes must match exactly. These limits bound accepted input, not required free disk space or validation time.

With `require_access_reset=True`, the reserved top-level guard name (including case aliases and directory collisions) is refused in archive members. A fully validated stage receives the owner-only regular guard before publication. Existing-empty mounted roots create and flush that guard first, before copying any payload; it is intentionally retained after copy/reset failure, even when all payload files roll back. Do not manually delete it to bypass a failed reset: keep writers stopped, inspect the failure, and complete the operator access reset or discard the failed recovery volume. Default `False` preserves generic exact-byte restoration without adding a guard.

An existing nonempty destination is refused before validation and again before publication; existing user data is never intentionally overwritten. An absent destination uses a validated sibling staging tree and directory rename. An existing empty directory (including a Docker named-volume mount root that cannot be renamed) stages under `TMPDIR` and uses exclusive file creation **only after full authentication and validation**. That copy is not an atomic whole-volume transaction: a reader could see partial content, hence the offline requirement. On copy failure, rollback removes only owned regular files whose identity and bytes still match the copied prefix, and removes owned directories only if empty. If other actors alter the destination, cleanup can intentionally leave material rather than delete unrelated data. Keep services stopped, inspect failures, and use a new empty recovery volume if cleanup is incomplete. Neither the offline flag nor these safeguards provides protection against hostile concurrent filesystem mutation.

## Focused evidence

[Tests](../backend/tests/test_backup_ops.py) cover a real SQLite WAL fixture and complete file-tree byte roundtrip, encrypted secret/path absence, wrong keys/corruption/header tampering, unsafe member types/paths/collisions, caps and digest mismatch, SQLite corruption, logical-root mismatch, immutable archives, nonempty destinations, empty-volume publication, copy-failure rollback, key validation, and link rejection where supported. POSIX permissions are asserted on POSIX; Windows symlink tests can skip when the host lacks symlink privilege. These tests do not replace the Docker/TLS application-level rehearsal.
