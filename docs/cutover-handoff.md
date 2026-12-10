# Cutover handoff

Status: **adapter-complete, intentionally unwired.** The branch
`scaling/multi-replica` (draft PR #16) contains tested contracts for every
component; `main` remains the shipped single-host SQLite system. This document
is the decision record and the checklist for a future cutover branch.

## What is proven

Contract-tested on SQLite and/or Postgres, as noted:

- identity/users/sessions (SQLite + Postgres)
- Redis quotas and login budgets
- document registry versions, deletion and recovery audit
- control/obligation review decisions with paired audit
- conversations and answer feedback
- assurance records and append-only events
- obligation report creation/list/get/review
- agent runs and risk reports
- document jobs with fenced leases and exclusive locks
- Postgres lexical search (tsvector/GIN)
- pgvector dense search and hybrid RRF
- S3-compatible object storage (tested against Moto; MinIO images unavailable)
- durable Postgres worker queue (`FOR UPDATE SKIP LOCKED`)

## What is not proven

- The application does not select any of these stores. `main` still uses SQLite,
  FTS5, embedded Chroma, local files and SQLite-backed workers.
- There is no data migration/backfill or dual-write.
- There is no multi-replica deployment, TLS/edge configuration, or live load.
- There is no measured RTO/RPO, no failover drill, and no independent
  security/accuracy evaluation.
- Object storage was validated against Moto's S3 protocol, not a production
  MinIO/S3 deployment.

## Non-negotiable cutover preconditions

1. **One relational store.** Postgres (with pgvector) must hold all relational
   state and audit. Do not wire one domain while another keeps writing SQLite:
   that splits the audit trail and breaks atomic decision+audit.
2. **Dual-run parity.** The same scenarios must run against SQLite and Postgres
   adapters and match on: statuses, counts, ownership visibility, audit actions,
   session revocation, job fencing, review conflicts and registry versions.
3. **Data migration.** Script and verify backfill of documents, chunks, users,
   sessions, controls, reviews, obligations, conversations, feedback, assurance,
   agent runs, risk reports and jobs. Checksums/row counts before and after.
4. **Search migration.** Rebuild tsvector/pgvector from the registry; verify
   current-version filtering and that superseded versions never leak.
5. **Files.** Copy uploads/extracted text/chunks to object storage, or explicitly
   keep a shared volume for the first cutover. Never leave a path that mixes
   hosts.
6. **Rollback.** Keep the SQLite volume read-only; define the exact rollback
   procedure and test it before the switch.
7. **Feature switch.** One explicit `COMPLIANCE_STORAGE_BACKEND=postgres` switch;
   startup fails closed if any dependency is missing.

## Suggested wiring order

1. Identity and quotas are already switchable; run the full auth suite against
   Postgres + Redis first.
2. Registry, document jobs, audit and reviews together.
3. Obligations, conversations, feedback, assurance.
4. Agent runs, risk reports.
5. Lexical + dense search and hybrid RRF.
6. Files/object storage and queue-backed workers.
7. Flip the single storage switch; dual-run read comparison before writes.

## Cutover gates

- All dual-run parity tests pass.
- A restore from a Postgres-era backup revokes sessions/grants and passes.
- A worker kill during a claimed job is recovered by another worker exactly once.
- A multi-replica load test reports no 5xx, no lost audit rows and no duplicate
  review decisions.
- Rollback to the retained SQLite snapshot is exercised.
- Then repeat the independent accuracy/security/legal gates; they are not
  inherited from the SQLite pilot.

## Recommendation

Do not merge or wire this branch into `main` until a dedicated cutover branch
has the parity harness and a real deployment target. The value of this branch is
that every future component has a tested contract and the risky migration is
explicitly scoped, not hidden behind a partial switch.

Draft PR: https://github.com/AbizerJesawada/agentic-compliance-copilot/pull/16
