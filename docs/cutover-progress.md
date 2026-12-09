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

CI: `.github/workflows/cutover-parity.yml` runs both against Postgres 17.

## Not started

- Agent-run, risk-report and document-jobs parity.
- Any application wiring or backend switch.
- Data migration/backfill, search/file migration, rollback drill.
- Deployment and proof.

## Rule for this branch

Do not wire a domain until its parity test passes on both backends and its audit
path is proven atomic. The application remains SQLite until the single backend
switch lands.
