# Synthetic local pilot retention

This is an **example for a synthetic-only, local Docker pilot**, not a legally prescribed schedule or authorization to delete real customer data. Data classification, jurisdiction-specific retention, legal holds, contractual duties, incident preservation, and approved disposal rules still need to be established before any real-data operation. The `synthetic_only: true` acknowledgement is an operator attestation, not a classifier or guarantee. Never use this pilot tool against customer data.

## Dry-run first; never scheduled

The [example policy](../deploy/pilot/retention.example.json) enables only expired authentication-session deletion and rate-limit-event deletion older than one day. Optional content cleanup is disabled (`null`). The library does not run a scheduler, start application services, initialize a database, import app configuration, read source files, or make network calls. Creating a plan opens the existing `state.sqlite3` read-only and makes no changes.

1. Use a synthetic data directory. Review the complete policy and its holds, and ensure needed preservation is handled separately. This tool does not create backups.
2. Create a dry-run plan through the pilot CLI's retention-plan command. Inspect the JSON plan and independently record the complete-plan SHA256 returned by `plan_sha256`. Plans are sensitive operational metadata even though they exclude content.
3. Stop **all** API, worker, ingestion, and other database writers before applying. The operator must explicitly supply `--offline-confirmed`; the library cannot prove Docker services are stopped. Do not start a second app against the directory.
4. Apply only the reviewed plan, with the unchanged exact policy, unchanged data root, `--offline-confirmed`, and an explicit confirmation matching the entire plan's SHA256. CLI help documents the root CLI's exact option names. No default command automatically applies a plan.
5. Inspect the returned counters and the appended `pilot.retention.applied` audit entry, then restart the same pilot services. If anything changed, regenerate and review a new plan; never edit a stale plan to force it through.

The [library](../backend/app/ops/retention.py) contract is:

```python
create_plan(data_dir: Path, policy: dict, *, now: datetime | None = None) -> dict
plan_sha256(plan: dict) -> str
apply_plan(data_dir: Path, plan: dict, policy: dict, *,
           confirm_sha256: str, offline_confirmed: bool) -> dict
```

`now` must be timezone-aware. `apply_plan` uses the plan's fixed planning timestamp, so it does not silently add newly aged-out rows. Default CLI behavior must remain dry-run. `ValueError`, SQLite errors, or filesystem errors mean no successful apply; no fallback migration or broad cleanup is attempted.

## Policy and exact scope

Unknown fields, invalid values, implicit synthetic acknowledgement, and unsupported schemas fail closed. `max_actions` defaults to 500 and accepts 1–10,000; exceeding it fails the whole plan, rather than silently producing partial coverage. Each scanned table is separately capped at 100,000 rows. Days must be finite numbers between 1 and 36,500. Changing even an explicitly supplied default changes the **exact policy hash** and invalidates an existing plan.

| Policy field | Behavior |
| --- | --- |
| `synthetic_only` | Must explicitly be `true`. No real-data authorization is implied. |
| `rate_limit_retention_days` | Default 1; delete older rate-limit rows. Expired auth sessions are always eligible unless held. |
| `auditor_room_grace_days` | Default `null`; opt in to expired **or** revoked `audit_room` cleanup only after this grace period. Expiry uses access expiry; revocation uses the recorded `revoked_at`. Missing access grants and already purged rooms are skipped. |
| `conversation_retention_days` | Default `null`; delete old normalized conversation-message rows, preserving fresh rows. |
| `feedback_retention_days` | Default `null`; delete old normalized feedback rows, preserving fresh rows. |
| `completed_job_retention_days` | Default `null`; clear payload/result/error only for `completed` jobs with old `updated_at`. Keep job identity/status metadata. Never clean failed, queued, or running jobs. |
| `legal_holds.owners` | Exact owner names, also compared as SHA256 for normalized chat ownership. Room holds protect both current and **all historical event owners**. Rate-limit bucket matching intentionally overprotects by substring. |
| `legal_holds.record_ids` | Exact IDs for the corresponding candidate records, room IDs, feedback/job IDs, auth-session digest IDs, or rate-limit IDs. Message sequence IDs must be strings in this list. |

Holds are explicit policy input, not an integration with a legal case system. Owner renaming outside recorded room history cannot be inferred. Populate all known historical aliases and record IDs before planning. Room history actors are retained; owner holds refer to owners, not every actor who reviewed a record.

Room cleanup replaces **both** current `assurance_records.data` and **every** matching `assurance_events.data` with minimal tombstones. Tombstones retain SHA256 of the original serialized JSON and any original source SHA256s, not excerpts, redaction selections, reviewer notes, or token data. Original record identity, owner, timestamps and revision remain; event sequence, owner, actor, recorded time, action and revision remain. No assurance event is deleted. The public `auditor_room_access` row, including public snapshot and token digest, is deleted. The existing public endpoint then returns 404, including for a formerly correct token. Other rooms, unrelated assurance records and their snapshots remain unchanged.

There is **no** deletion of documents, uploads, policies, exceptions, vendor records, replay records, source files, or existing audit entries. Normalized optional cleanup does not remove legacy JSON files or `workspace_state` copies: this is deliberately not a claim of complete historical erasure.

## Atomicity and limits

Plans contain only identifiers, cryptographic digests, counts, format/planning metadata and table names—not text, token secrets, owners, source payloads, or filesystem paths. Root binding uses a digest of the canonical data-root path. Auth-session identifiers are already token digests, never raw tokens. Plans are integrity-confirmed, **not signed authorization objects**; possession of writable data and an ability to regenerate the hash is not an authorization boundary.

Apply obtains one `BEGIN IMMEDIATE` transaction, rebuilds the entire candidate plan at the recorded time, and compares it before any data mutation. This checks exact policy/root binding, every targeted row digest/revision, all historical room-event data and event membership, and the complete public access row. A changed public view count, owner, snapshot, event, expiry, or eligible set invalidates the plan. Any mismatch rolls back. Audit insertion happens inside the same transaction; failure rolls back content changes too. Existing audit entries are never rewritten. The new audit metadata contains only plan ID/SHA and counters, with a fixed service actor.

Existing required tables must match the supported column layout; no migration or schema creation is performed. Enabled tables with triggers are rejected. Identifiers used in SQL come only from hard-coded table/column allowlists. Data directory ancestors and database/WAL/SHM/journal paths must not be symlinks or junctions. Stop all writers and ensure the directory is not writable by an untrusted process: path checks are not protection against a hostile filesystem administrator racing the operation.

`secure_delete` is enabled for apply, but this is **logical live-database content cleanup, not certified forensic media sanitization**. WAL, snapshots, filesystem journals, backups, exported plans and legacy copies require separately approved handling. Never promise that a retention apply erases all copies or satisfies a statutory erasure request.

## Local tests

[Retention tests](../backend/tests/test_retention_ops.py) use isolated synthetic SQLite databases under the workspace. They cover default read-only planning, fresh data, legal holds including historical room owners, optional cleanup boundaries, stale row/event/access changes and rollback, exact policy/root/hash confirmation, missing schemas/databases, action caps, audit failure rollback, preserved snapshot digests and revisions, and public 404 after room purge. No app configuration or network service is required.
