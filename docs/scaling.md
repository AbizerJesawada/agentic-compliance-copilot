# Scaling beyond one host

This is a migration plan. The first foundation slice lives on the
`scaling/multi-replica` branch; the shipped `main` system remains single-host by
design: SQLite in WAL mode holds workspace state, sessions, quotas, leases and
audit; FTS5 supplies lexical candidates; Chroma is embedded; uploads live on a
local volume. That is appropriate for the supervised synthetic pilot and is
**not** a multi-replica deployment.

Do not half-migrate. A partial move (for example Redis only for quotas while
sessions and leases stay in SQLite) still leaves a single point of failure and
can create split-brain quota or audit behaviour.

> Cutover is not started. See [cutover handoff](cutover-handoff.md) for the
> preconditions, wiring order, parity gates and rollback requirements.

## Step 1 status (branch `scaling/multi-replica`)

Implemented on the branch, not merged to `main`:

- `backend/tests/test_storage_contract.py` freezes atomic rollback, serialized
  writers, idempotent migrations and the restore access-reset gate.
- `deploy/scaling/docker-compose.yml` starts disposable Postgres 17 and Redis 7
  on ports 55432/56379 with development-only credentials.
- `backend/requirements-scaling.txt` pins the optional drivers.

The application does **not** select Postgres or Redis yet. The next step is a
repository contract for users and sessions, then a Postgres adapter and its
contract tests. Start the infrastructure with:

```bash
docker compose -f deploy/scaling/docker-compose.yml up -d
cd backend && python -m unittest tests.test_storage_contract -v
```

## Step 2 status (branch `scaling/multi-replica`)

Implemented on the branch:

- `app/services/auth_store.py` defines the `IdentityStore` contract with
  `SQLiteIdentityStore` (JSON users + SQLite sessions) and
  `PostgresIdentityStore` (users + sessions tables).
- `COMPLIANCE_IDENTITY_BACKEND=postgres` and `COMPLIANCE_POSTGRES_URL` select the
  Postgres adapter; selecting it without a URL fails closed at startup.
- Contract tests cover users, replacement, session lifecycle, expiry, revocation
  and role replacement. The Postgres auth test also proves create/login/token/
  revoke through the real `app.services.auth` path.
- `.github/workflows/scaling-identity.yml` starts Postgres 17 and runs both
  suites on pull requests that touch the identity path.

Still SQLite/local: quotas, registry, audit, obligations, assurance records,
Chroma, the index lease and object storage. There is no multi-replica
deployment; this step proves only that the identity slice can run on Postgres.

```bash
docker compose -f deploy/scaling/docker-compose.yml up -d postgres
cd backend
COMPLIANCE_IDENTITY_BACKEND=postgres \
COMPLIANCE_POSTGRES_URL=postgresql://compliance:compliance-dev-only@127.0.0.1:55432/compliance \
COMPLIANCE_TEST_POSTGRES_URL=postgresql://compliance:compliance-dev-only@127.0.0.1:55432/compliance \
python -m unittest tests.test_identity_store_contract tests.test_auth_postgres -v
```


## Step 3 status (branch `scaling/multi-replica`)

Implemented on the branch:

- `app/core/workflow_limits.py` adds `RedisWorkflowLimiter`: one Lua script
  prunes, checks every bucket, then records every reservation or none.
  Release, expiry, `blocked_for` and `clear` preserve the SQLite semantics.
- `COMPLIANCE_RATE_LIMIT_BACKEND=redis` and `COMPLIANCE_REDIS_URL` select it;
  selecting Redis without a URL or with an unreachable server fails closed.
  SQLite remains the default.
- `tests/test_rate_limit_redis.py` covers reserve/release, multi-bucket atomicity,
  expiry, non-recording checks, clearing and concurrent reservations.
- `.github/workflows/scaling-rate-limit.yml` runs the contract against Redis 7.

Still local: registry, audit, obligations, assurance records, Chroma and the
index lease. This step moves only quotas; it is not a multi-replica deployment.

```bash
docker compose -f deploy/scaling/docker-compose.yml up -d redis
cd backend
COMPLIANCE_RATE_LIMIT_BACKEND=redis \
COMPLIANCE_REDIS_URL=redis://127.0.0.1:56379/0 \
COMPLIANCE_TEST_REDIS_URL=redis://127.0.0.1:56379/0 \
python -m unittest tests.test_rate_limit_redis -v
```

## Step 4a status (branch `scaling/multi-replica`)

Implemented on the branch:

- `deploy/scaling/postgres/core.sql` defines the first relational tables for
  audit events, control reviews, obligation reports and agent runs, with status
  checks, JSONB payloads and TIMESTAMPTZ timestamps.
- `backend/tests/test_postgres_core_contract.py` proves the key invariant on a
  real Postgres: a decision and its audit entry commit together, an exception
  rolls both back, and an invalid status rejects the whole transaction.
- `.github/workflows/scaling-postgres-core.yml` runs the contract with Postgres
  17 on pull requests.

This is a schema-level foundation, not an application adapter. The registry,
conversations, feedback, assurance records, Chroma and leases remain SQLite.
Wiring control reviews and obligations to this schema is the next step.

```bash
docker compose -f deploy/scaling/docker-compose.yml up -d postgres
cd backend
COMPLIANCE_TEST_POSTGRES_URL=postgresql://compliance:compliance-dev-only@127.0.0.1:55432/compliance \
python -m unittest tests.test_postgres_core_contract -v
```

## Step 4b status (branch `scaling/multi-replica`)

Implemented on the branch:

- `app/services/core_review_store.py` defines the review contract with
  `SQLiteReviewStore` (current tables + audit) and `PostgresReviewStore`
  (core schema + audit in one transaction).
- Control review and obligation report decisions now have an application-level
  contract test for: decision + audit write, second decision conflict without a
  second audit row, missing records and invalid decisions.
- `.github/workflows/scaling-review-contract.yml` runs both adapters against
  Postgres 17.

The adapters are **not wired into the API yet**. The app still uses the old
SQLite path; wiring waits until registry, conversations, feedback and assurance
are ported so the audit trail is not split between databases.

```bash
docker compose -f deploy/scaling/docker-compose.yml up -d postgres
cd backend
COMPLIANCE_TEST_POSTGRES_URL=postgresql://compliance:compliance-dev-only@127.0.0.1:55432/compliance \
python -m unittest tests.test_review_store_contract -v
```

## Step 4c-1 status (branch `scaling/multi-replica`)

Implemented on the branch:

- The Postgres core schema now includes `documents` with owner/version/status
  fields and the same owner/filename indexes.
- `app/services/document_registry_store.py` provides `SQLiteDocumentRegistry`
  and `PostgresDocumentRegistry`. Both preserve saved-filename idempotency,
  version assignment, supersession, current/history filtering, deletion splicing
  and the recovery audit entry.
- `.github/workflows/scaling-registry-contract.yml` runs both adapters against
  Postgres 17.

The registry adapters are **not wired into the API**. Conversations, feedback
and assurance records remain SQLite, so the application is still single-host.

```bash
docker compose -f deploy/scaling/docker-compose.yml up -d postgres
cd backend
COMPLIANCE_TEST_POSTGRES_URL=postgresql://compliance:compliance-dev-only@127.0.0.1:55432/compliance \
python -m unittest tests.test_document_registry_contract -v
```

## Step 4c-2a status (branch `scaling/multi-replica`)

Implemented on the branch:

- The Postgres core schema now includes `conversation_messages` and
  `answer_feedback`.
- `app/services/messaging_store.py` provides `SQLiteMessagingStore` and
  `PostgresMessagingStore`, preserving owner scoping, sequence ordering,
  session summaries, bounded history and the legacy-feedback opt-in.
- `.github/workflows/scaling-messaging-contract.yml` runs both adapters against
  Postgres 17.

Still SQLite/local: assurance records, Chroma and leases. The messaging adapters
are not wired, so the application remains single-host.

```bash
docker compose -f deploy/scaling/docker-compose.yml up -d postgres
cd backend
COMPLIANCE_TEST_POSTGRES_URL=postgresql://compliance:compliance-dev-only@127.0.0.1:55432/compliance \
python -m unittest tests.test_messaging_store_contract -v
```

## Step 4c-2b status (branch `scaling/multi-replica`)

Implemented on the branch:

- The Postgres core schema now includes `assurance_records` and
  `assurance_events`.
- `app/services/assurance_record_store.py` provides
  `SQLiteAssuranceRecordStore` and `PostgresAssuranceRecordStore`, preserving
  owner/reviewer visibility, optimistic revisions, append-only events and the
  paired audit entry.
- `.github/workflows/scaling-assurance-contract.yml` runs both adapters against
  Postgres 17.

Every relational domain now has an adapter: identity, quotas, registry, reviews,
conversations, feedback and assurance. The application still runs the SQLite
path; no adapter is wired. The remaining work is the cutover and dual-run
verification, plus Chroma/lease and object-storage migration.

```bash
docker compose -f deploy/scaling/docker-compose.yml up -d postgres
cd backend
COMPLIANCE_TEST_POSTGRES_URL=postgresql://compliance:compliance-dev-only@127.0.0.1:55432/compliance \
python -m unittest tests.test_assurance_store_contract -v
```

## Step 4d-1 status (branch `scaling/multi-replica`)

Implemented on the branch:

- `app/services/obligation_report_store.py` provides full report persistence:
  create with analysis + audit, owner/reviewer list and get, and review through
  the already-tested review adapters.
- SQLite mirrors the shipped API SQL; Postgres uses the core schema.
- `.github/workflows/scaling-obligation-contract.yml` runs both adapters against
  Postgres 17.

Still missing before cutover: document jobs, risk reports, agent-run persistence,
Chroma/index-lease and object storage. Nothing is wired; the app remains SQLite.

```bash
docker compose -f deploy/scaling/docker-compose.yml up -d postgres
cd backend
COMPLIANCE_TEST_POSTGRES_URL=postgresql://compliance:compliance-dev-only@127.0.0.1:55432/compliance \
python -m unittest tests.test_obligation_report_store_contract -v
```

## Step 4d-2 status (branch `scaling/multi-replica`)

Implemented on the branch:

- The Postgres core schema now includes `risk_reports`; `agent_runs` was already
  present.
- `agent_run_store.py` provides create/list/get/review persistence with owner
  and reviewer visibility, audit entries and review conflicts.
- `risk_report_store.py` provides save/list persistence with owner scoping.
- `.github/workflows/scaling-agent-risk-contract.yml` runs both contracts
  against Postgres 17.

Still missing before cutover: document jobs, Chroma/index-lease and object
storage. Nothing is wired; the app remains SQLite.

```bash
docker compose -f deploy/scaling/docker-compose.yml up -d postgres
cd backend
COMPLIANCE_TEST_POSTGRES_URL=postgresql://compliance:compliance-dev-only@127.0.0.1:55432/compliance \
python -m unittest tests.test_agent_run_store_contract tests.test_risk_report_store_contract -v
```

## Step 4d-3 status (branch `scaling/multi-replica`)

Implemented on the branch:

- The Postgres core schema now includes `document_jobs`.
- `app/services/document_job_store.py` provides `SQLiteDocumentJobStore` and
  `PostgresDocumentJobStore`. Both preserve queued/running/failed/completed
  states, fenced attempt checks, explicit retry, pending-job recovery and
  exclusive per-job operation locks. Postgres uses row locks plus a session
  advisory lock instead of the SQLite OS lock.
- `.github/workflows/scaling-document-jobs-contract.yml` runs both contracts
  against Postgres 17.

All major relational surfaces now have adapters, but none is wired. Remaining
before cutover: Chroma/index-lease and object-storage migration, then the
backend switch with dual-run verification.

```bash
docker compose -f deploy/scaling/docker-compose.yml up -d postgres
cd backend
COMPLIANCE_TEST_POSTGRES_URL=postgresql://compliance:compliance-dev-only@127.0.0.1:55432/compliance \
python -m unittest tests.test_document_job_store_contract -v
```

## Step 5a status (branch `scaling/multi-replica`)

Implemented on the branch:

- The Postgres core schema now includes `document_chunks` with a generated
  English `tsvector` and a GIN index.
- `app/services/postgres_lexical.py` provides upsert, delete-by-file/source and
  ranked `websearch_to_tsquery` search with JSONB provenance.
- `.github/workflows/scaling-postgres-lexical.yml` runs the contract against
  Postgres 17.

Not implemented: the dense channel (embedded Chroma → server/pgvector), RRF
wiring and the application cutover. The lexical adapter is unwired.

```bash
docker compose -f deploy/scaling/docker-compose.yml up -d postgres
cd backend
COMPLIANCE_TEST_POSTGRES_URL=postgresql://compliance:compliance-dev-only@127.0.0.1:55432/compliance \
python -m unittest tests.test_postgres_lexical_contract -v
```

## Step 5b status (branch `scaling/multi-replica`)

Implemented on the branch:

- `deploy/scaling/postgres/dense.sql` enables pgvector and creates a
  `chunk_embeddings` table with an HNSW cosine index.
- `app/services/postgres_dense.py` provides 384-dimensional upsert,
  delete-by-id and cosine nearest-neighbour search.
- Local Compose exposes pgvector on port 55433; the CI workflow uses the
  pgvector Postgres image.

Not implemented: RRF wiring between lexical and dense channels, model
embedding generation against the new store, object storage and the application
cutover. Both search adapters are unwired.

```bash
docker compose -f deploy/scaling/docker-compose.yml up -d pgvector
cd backend
COMPLIANCE_TEST_PGVECTOR_URL=postgresql://compliance:compliance-dev-only@127.0.0.1:55433/compliance \
python -m unittest tests.test_postgres_dense_contract -v
```

## Step 5c status (branch `scaling/multi-replica`)

Implemented on the branch:

- `app/services/postgres_hybrid.py` fuses the Postgres lexical channel and
  pgvector channel using the shipped bounded weighted RRF.
- Dense-only candidates are enriched from `document_chunks`; lexical-only
  candidates keep their provenance.
- Contract tests cover mixed retrieval, dense-only retrieval and top-k.

Not implemented: embedding generation against the new stores, application
wiring, object storage and cutover. The hybrid adapter is unwired.

```bash
docker compose -f deploy/scaling/docker-compose.yml up -d pgvector
cd backend
COMPLIANCE_TEST_PGVECTOR_URL=postgresql://compliance:compliance-dev-only@127.0.0.1:55433/compliance \
python -m unittest tests.test_postgres_hybrid_contract -v
```

## Step 6a status (branch `scaling/multi-replica`)

Implemented on the branch:

- `app/services/object_store.py` provides an S3-compatible put/get/exists/delete
  adapter using boto3 with path-style addressing.
- Local Compose exposes Moto's S3 service on port 59000; the CI workflow runs the
  same contract against Moto.
- The contract covers put/get, overwrite, existence, deletion and missing keys.

MinIO images were unavailable in this environment, so the contract is against
Moto's S3-compatible server. This validates the protocol, not a specific MinIO
deployment. The adapter is not wired; uploads remain local files.

```bash
docker compose -f deploy/scaling/docker-compose.yml up -d moto
cd backend
COMPLIANCE_TEST_S3_ENDPOINT=http://127.0.0.1:59000 \
COMPLIANCE_TEST_S3_ACCESS_KEY=compliance \
COMPLIANCE_TEST_S3_SECRET_KEY=compliance-dev-only \
COMPLIANCE_TEST_S3_BUCKET=compliance-test \
python -m unittest tests.test_object_store_contract -v
```

## Step 6b status (branch `scaling/multi-replica`)

Implemented on the branch:

- The Postgres core schema now includes `worker_tasks` with a claim index.
- `app/services/task_queue.py` provides durable enqueue, `FOR UPDATE SKIP
  LOCKED` claim, ack, delayed nack, lease extension and max-attempt failure.
- Contract tests cover claim/ack, delayed retry, queue isolation and concurrent
  unique claims.

Not implemented: wiring the document/monitor workers to this queue, object-store
file migration and the cutover. Workers still poll the SQLite journal.

```bash
docker compose -f deploy/scaling/docker-compose.yml up -d postgres
cd backend
COMPLIANCE_TEST_POSTGRES_URL=postgresql://compliance:compliance-dev-only@127.0.0.1:55432/compliance \
python -m unittest tests.test_task_queue_contract -v
```

## Target shape

| Concern | Current | Multi-replica target |
|---|---|---|
| Workspace state, registry, reviews, audit | SQLite WAL | PostgreSQL with serialisable/`READ COMMITTED` transactions |
| Sessions and revocation | SQLite rows | PostgreSQL rows, same digest and expiry semantics |
| Quotas and login throttles | SQLite reservations; in-process fallback | Redis with an atomic Lua script, or PostgreSQL advisory/row locks |
| Document/index lease | SQLite `BEGIN IMMEDIATE` lease file | PostgreSQL advisory lock or a dedicated coordination table |
| Lexical search | SQLite FTS5 | PostgreSQL `tsvector` + GIN, or an external search service |
| Dense search | Embedded Chroma | Chroma server or pgvector, with the same generation/fencing rules |
| Uploads and extracted text | Local volume | Object storage with server-side encryption and signed access |
| Workers | Compose workers on one host | Queue-backed workers with idempotent job leases |
| Backup | SQLite backup + encrypted archive | PostgreSQL base backup/PITR + object-store versioning |

## Migration sequence

1. **Freeze the invariants.** Keep the existing tests for owner scoping,
   reviewer decisions, atomic audit, session revocation, current-version
   filtering, path containment and fail-closed readiness. Add a contract test
   suite that runs against both storage adapters.
2. **Introduce repositories.** Wrap the direct `workspace_store`/SQL calls behind
   interfaces for registry, sessions, audit, reviews, assurance records and
   leases. Keep SQLite as the default adapter; no behaviour change.
3. **Add PostgreSQL.** Provide dialect-specific migrations and repository
   implementations. Use `SERIALIZABLE` only where the invariant requires it;
   otherwise use explicit row locks and compare-and-set revisions. Replace the
   SQLite index-lease file with a PostgreSQL advisory lock.
4. **Move quotas.** Implement the same reserve/release semantics atomically in
   Redis or PostgreSQL. Test concurrent reservations, failed logins and
   cross-worker revocation; the current per-worker limiter is not sufficient.
5. **Move search.** Backfill PostgreSQL full-text or an external search index
   from the registry, then switch reads behind a feature flag. Keep the existing
   candidate cap and generation filters; verify superseded versions never leak.
6. **Move files.** Upload to object storage with a server-generated key, write
   the registry row only after the object is durable, and keep the existing
   containment checks. Add a migration/backfill for existing blobs.
7. **Deploy replicas.** Run at least three API replicas behind TLS, separate
   workers, and a queue. Make migrations a pre-deploy job; readiness must fail
   while migrations or access-reset markers are pending.
8. **Prove it.** Run concurrent uploads, searches, reviews and revocations
   against the multi-replica stack; inject worker death and database failover;
   measure p95/p99, error rate, RPO and RTO. Repeat the independent evaluation
   and security review on the new deployment.

## Acceptance criteria

- Two API replicas can serve the same session and revoke it immediately.
- Quotas and failed-login budgets are shared across replicas, not per process.
- A review decision and its audit entry commit atomically under concurrency.
- Superseded documents never appear in a current-version search.
- A worker crash releases or fences its job without duplicate writes.
- Backup/restore is lossless at the target size, with a measured recovery time.
- A multi-replica load test reports zero 5xx and no lost/duplicated audit rows.
- The synthetic pilot evidence is repeated on the new topology; it is not
  inherited by assertion.

## Non-goals

- This plan does not make the current SQLite deployment highly available.
- It does not provide a hosted service, a managed TLS domain or a support SLA.
- It does not replace the independent accuracy study, legal review or security
  review. Those remain external gates.

The realistic unit of work is a separate multi-session branch with a database
and hosting decision, not a patch to the single-host pilot.
