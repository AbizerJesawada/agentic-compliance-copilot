# Multi-replica deployment runbook

Status: **not deployed.** This is the operator procedure for a real target. Do
not enable Postgres until the cutover gate is green and this runbook has been
exercised on staging.

## Required topology

- 3+ backend replicas behind a load balancer
- one Postgres 17 database with the `vector` extension
- one Redis instance with persistence
- one S3-compatible bucket
- one frontend replica or CDN
- TLS certificate and DNS name
- monitoring for 5xx, latency, DB/Redis/S3 errors and worker failures

## Required environment

```text
COMPLIANCE_ENV=production
COMPLIANCE_STORAGE_BACKEND=postgres
COMPLIANCE_IDENTITY_BACKEND=postgres
COMPLIANCE_RATE_LIMIT_BACKEND=redis
COMPLIANCE_POSTGRES_URL=postgresql://...
COMPLIANCE_REDIS_URL=redis://...
COMPLIANCE_S3_ENDPOINT=https://...
COMPLIANCE_S3_ACCESS_KEY=...
COMPLIANCE_S3_SECRET_KEY=...
COMPLIANCE_S3_BUCKET=...
TOKEN_SECRET=<32+ random bytes, never committed>
COMPLIANCE_CORS_ORIGINS=https://<host>
```

The application fails closed at startup unless all of the above are present.

## Cutover sequence

1. Freeze writes or enter maintenance.
2. Create and verify the encrypted SQLite backup.
3. Apply `deploy/scaling/postgres/core.sql` and `dense.sql`.
4. Run relational migration; verify per-table checksums.
5. Run file migration; verify manifest and object checksums.
6. Rebuild lexical/dense indexes; verify counts and superseded exclusion.
7. Confirm the cutover gate is green.
8. Start the replicated stack with Postgres enabled.
9. Smoke test login, upload, search, review, audit and auditor-room access.
10. Re-enable traffic only after all smoke tests pass.

## Rollback

1. Stop all writers.
2. Restore the pre-cutover encrypted backup to a new volume.
3. Run the access reset; confirm sessions/grants are revoked.
4. Start the SQLite image with `COMPLIANCE_STORAGE_BACKEND=sqlite`.
5. Verify the restored workspace and audit trail before reopening traffic.

## Proof still required after deployment

- multi-replica load and failure injection
- measured RTO/RPO
- independent security review
- independent accuracy evaluation
- legal/privacy sign-off and named operations owner

## Local multi-replica smoke result

A local stack with 3 backend replicas, Postgres/pgvector, Redis, Moto and Caddy
was started from `deploy/scaling/stack.yml`.

Observed:

- all 3 backend replicas healthy
- `/api/ready` returned 200 with Postgres/Redis/S3 enabled
- 12 health requests distributed 4/4/4 across replicas
- after one replica was stopped, 30/30 requests still returned 200
- restarting the stopped replica restored 3 healthy replicas

This proves local topology and failover behavior only. It is not a production
deployment and does not satisfy the external proof gates.

## Local load/failure observation

`backend/scripts/scaling_load_test.py` was run against the local stack:

- 300 requests, concurrency 30, no failed replica: 0 errors
- one replica killed before Caddy health checks: 20/300 errors
- after adding active upstream health checks and waiting 12 seconds:
  300/300 requests succeeded with one replica down
- local p50 was about 2.05 s on this Windows/Docker host

The failed-replica test exposed a real requirement: passive retries alone are
not enough. Active upstream health checks are required before any production
load/RTO claim.


