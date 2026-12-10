# Local multi-replica demo evidence

Captured from `main` at `82e6c78` using `deploy/scaling/stack.yml`.

## Readiness

```json
{"status":"ready","checked":{"postgres":true,"redis":true,"object_storage":true},"environment":"production"}
```

## Replicas

```text
compliance-scaling-stack-backend-1-1 Up (healthy)
compliance-scaling-stack-backend-2-1 Up (healthy)
compliance-scaling-stack-backend-3-1 Up (healthy)
```

## Load distribution

12 health requests were distributed across all three replicas.

## Baseline load

```json
{"concurrency":30,"error_rate":0.0,"errors":0,"max_ms":2120.27,"p50_ms":2056.45,"p95_ms":2099.92,"requests":300}
```

## One replica stopped

After stopping one backend replica and waiting for active health-check failover:

```json
{"concurrency":30,"error_rate":0.0,"errors":0,"max_ms":2112.4,"p50_ms":2072.15,"p95_ms":2100.17,"requests":300}
```

Readiness after the drill:

```json
{"status":"ready","checked":{"postgres":true,"redis":true,"object_storage":true},"environment":"production"}
```

## Dependency failure

```text
redis-down=503
redis-up=200
postgres-down=503
postgres-up=200
```

## Reproduction

```bash
docker compose -f deploy/scaling/stack.yml build backend-1
docker compose -f deploy/scaling/stack.yml up -d
cd backend
python scripts/scaling_load_test.py \
  --url https://localhost:8443/api/health \
  --requests 300 --concurrency 30 --insecure
```

## Scope

This is local evidence on Docker Desktop. It does not claim production
availability, trusted public TLS, managed data services, or independent review.
