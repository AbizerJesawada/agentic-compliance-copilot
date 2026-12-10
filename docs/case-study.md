# Case study: SQLite to multi-replica Postgres

This case study documents a migration performed on the project without claiming
a production deployment. The resume-ready artifact is the verified `main`
branch and the reproducible local stack.

## Problem

The original application was a single-host FastAPI service using SQLite (WAL),
embedded Chroma and local files. That shape is simple and reliable for a pilot,
but it cannot support multiple replicas because:

- SQLite and embedded Chroma are local to one host.
- document files and job leases are local.
- rate limits and sessions need shared state.
- audit and review decisions must remain atomic with the relational state.

## Target architecture

```mermaid
flowchart LR
  U[Browser] --> C[Caddy / TLS]
  C --> A1[API replica 1]
  C --> A2[API replica 2]
  C --> A3[API replica 3]
  A1 --> P[(Postgres 17 + pgvector)]
  A2 --> P
  A3 --> P
  A1 --> R[(Redis)]
  A2 --> R
  A3 --> R
  A1 --> S[(S3-compatible storage)]
  A2 --> S
  A3 --> S
  W1[Document worker] --> P
  W1 --> S
  W2[Monitor worker] --> P
```

## Migration approach

1. **Dual-backend adapters**
   - SQLite remains the default.
   - Postgres implementations cover identity, registry, reviews, obligations,
     messaging, assurance, agent runs, risk reports, jobs, control monitoring,
     auditor rooms, files and search.

2. **Checksum-verified data migration**
   - Relational rows preserve identifiers, timestamps and event sequence order.
   - Files use content-addressed object keys.
   - Search indexes are rebuilt from current chunks.
   - Per-table checksums refuse commit on mismatch.

3. **Rollback as a first-class path**
   - Encrypted pre-cutover backup.
   - Restore to a new volume.
   - Session/grant revocation and access-reset audit.
   - Fail-closed marker removed only after reset succeeds.

4. **Fail-closed cutover switch**
   - `COMPLIANCE_STORAGE_BACKEND=postgres` requires Postgres, Postgres identity,
     Redis rate limiting and object storage.
   - Readiness performs live Postgres, Redis and S3 checks.

5. **Search policy**
   - Postgres mode is current-only.
   - History requests fail closed instead of silently falling back to SQLite.

## Evidence

- 39 CI workflows green on the final cutover commit.
- 400+ backend tests and browser/frontend checks.
- Cutover parity, rollback drill and final gate workflows.
- Local three-replica stack:
  - 3/3 healthy
  - 4/4/4 request distribution
  - 300/300 requests succeeded with one replica down after active health checks
  - Postgres down -> readiness 503; restored -> 200
  - Redis down -> readiness 503; restored -> 200

Raw command outputs are in [demo evidence](demo-evidence.md).

## Limitations

- This is **local multi-replica validation**, not a production deployment.
- No trusted public TLS certificate or real DNS target is included.
- Object storage in the local stack is Moto, not a production S3 deployment.
- No independent security review, accuracy evaluation, legal/privacy sign-off or
  named operations owner is claimed.
- Historical search is deferred by the current-only cutover policy.

## Resume summary

> Migrated a FastAPI compliance platform from SQLite/Chroma/local files to a
> Postgres + pgvector + Redis + S3-compatible architecture using dual-backend
> adapters, checksum-verified data/file/search migration and an encrypted
> rollback drill. Built and locally validated a three-replica Docker stack with
> active health checks and fail-closed dependency readiness; 300/300 requests
> succeeded during a one-replica outage.
