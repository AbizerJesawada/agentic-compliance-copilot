# Cutover progress

Branch: `cutover/postgres` (stacked on `scaling/multi-replica`).
This branch does not change the application default; it builds executable parity
gates before any wiring.

## Completed parity

- Identity: users and sessions, including create/get/delete, on SQLite and
  Postgres.
- Document registry: version assignment, supersession, current/history
  filtering and deletion splicing, on SQLite and Postgres.
- Reviews and obligation reports: control approval, obligation report creation,
  review decision, visibility and analysis round-trip, on both backends.
- Messaging: conversation turns, bounded session summaries, owner isolation,
  feedback filters and legacy opt-in, on both backends.
- Assurance: owner/reviewer visibility, revisions, stale-revision conflicts,
  append-only events and audit actions, on both backends.
- Agent runs: creation, owner/reviewer visibility, review decisions, conflicts,
  missing-run behaviour and audit actions, on both backends.
- Risk reports: save, owner scoping, multiple-report ordering and payload
  round-trip, on both backends.
- Document jobs: create, pending discovery, owner/admin listing, claim,
  checkpoint, stale-lease rejection, finish, failure, explicit retry and invalid
  operation-lock identifiers, on both backends.

Cutover parity caught a real mismatch: the Postgres risk-report adapter listed
newest-first while SQLite returned insertion order. The adapter now uses
ascending analysis time so export behaviour matches the shipped backend.

CI: `.github/workflows/cutover-parity.yml` runs all eight parity tests against
Postgres 17.

## Completed migration slice

`app/services/postgres_migration.py` performs a one-shot relational backfill:

- copies users, documents, controls, obligations, conversations, feedback,
  assurance records/events, agent runs, risk reports, document jobs and audit
- preserves identifiers, timestamps and event sequence order
- truncates the target relational tables and commits atomically
- revokes sessions by clearing `auth_sessions`
- computes per-table SHA-256 checksums and refuses to commit on any mismatch
- is idempotent: a second run produces the same checksums and row counts

```bash
cd backend
COMPLIANCE_TEST_POSTGRES_URL=postgresql://compliance:compliance-dev-only@127.0.0.1:55432/compliance \
python -m unittest tests.test_cutover_migration -v
```

Not copied by the relational slice: uploaded files, extracted text, chunks,
lexical/dense search indexes, Redis quotas, legacy risk JSON files and active
sessions.

CI: `.github/workflows/cutover-migration.yml` runs the migration against
Postgres 17.

## Completed file migration slice

`app/services/file_migration.py` copies registered source, extracted-text and
chunks files to S3-compatible storage:

- content-addressed keys under `documents/{id}/{role}/{sha256}{suffix}`
- no local filesystem paths in object keys
- SHA-256 verification of every uploaded object
- strict preflight fails before upload if any referenced file is missing
- non-strict mode reports missing files and uploads the valid ones
- idempotent: a second run produces the same manifest
- writes `manifests/document-files.json` with document/role -> object-key mappings
- provides `load_manifest`, `read_file`, `read_extracted_text` and `read_chunks`
  helpers for the future object-storage read path

Registry paths are deliberately not rewritten yet. The application still reads
local files until the cutover switch lands.

```bash
docker compose -f deploy/scaling/docker-compose.yml up -d moto
cd backend
COMPLIANCE_TEST_S3_ENDPOINT=http://127.0.0.1:59000 \
COMPLIANCE_TEST_S3_ACCESS_KEY=compliance \
COMPLIANCE_TEST_S3_SECRET_KEY=compliance-dev-only \
python -m unittest tests.test_file_migration -v
```

CI: `.github/workflows/cutover-files.yml` runs the file migration against Moto.

## Completed search rebuild slice

`app/services/search_rebuild.py` rebuilds both Postgres indexes from current
registered chunks:

- rejects superseded or non-indexed documents before touching the target
- validates every chunks file and chunk id before reset
- truncates stale lexical/dense rows, then inserts the current registry state
- computes embeddings through an injected batch function
- verifies lexical and dense row counts and checks for orphan dense rows
- preserves the shipped chunk-id and metadata shape, including document version

The embedding callable is injected so the migration does not load the model
itself. Application embedding wiring is still separate.

```bash
docker compose -f deploy/scaling/docker-compose.yml up -d pgvector
cd backend
COMPLIANCE_TEST_PGVECTOR_URL=postgresql://compliance:compliance-dev-only@127.0.0.1:55433/compliance \
python -m unittest tests.test_search_rebuild -v
```

CI: `.github/workflows/cutover-search.yml` runs the rebuild against
`pgvector/pgvector:pg17`.

## Completed rollback drill

`app/services/cutover_rollback.py` exercises the full rollback path:

- creates an encrypted pre-cutover backup with the shipped backup primitives
- runs the verified relational migration to Postgres
- restores the backup to a new directory with the access-reset marker
- revokes sessions, rewrites restricted grants and writes the reset audit event
- removes the fail-closed marker only after reset succeeds
- verifies SQLite integrity, zero restored sessions and the reset audit row

The drill is intentionally separate from the application; it does not mutate the
source workspace or switch any backend.

```bash
cd backend
COMPLIANCE_TEST_POSTGRES_URL=postgresql://compliance:compliance-dev-only@127.0.0.1:55432/compliance \
python -m unittest tests.test_cutover_rollback -v
```

CI: `.github/workflows/cutover-rollback.yml` runs the drill against Postgres 17.

## Not started

- Any application wiring or backend switch.
- Registry path rewrite to object keys.
- Application embedding/query wiring for the rebuilt indexes.
- Deployment and proof.

## Known boundaries

SQLite risk export can optionally read legacy `risk_reports/*.json` files.
Postgres has no equivalent file path. The relational migration copies
`workspace_state` risk reports; legacy JSON files must be backfilled separately
before cutover.

The relational migration copies relational rows only. Files are copied by the
file migration slice, and search indexes are rebuilt by the search slice. Redis
quotas are rebuilt or migrated by later slices. Object keys are content-addressed;
orphan cleanup after a failed or repeated migration is not implemented.

## Rule for this branch

Do not wire a domain until its parity test passes on both backends and its audit
path is proven atomic. The application remains SQLite until the single backend
switch lands.
