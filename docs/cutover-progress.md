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

## Not started

- Any application wiring or backend switch.
- Data migration/backfill, search/file migration, rollback drill.
- Deployment and proof.

## Known parity boundary

SQLite risk export can optionally read legacy `risk_reports/*.json` files.
Postgres has no equivalent file path; legacy reports must be backfilled during
migration rather than read at runtime.

## Rule for this branch

Do not wire a domain until its parity test passes on both backends and its audit
path is proven atomic. The application remains SQLite until the single backend
switch lands.
