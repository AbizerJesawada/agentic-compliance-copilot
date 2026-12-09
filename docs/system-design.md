# System design

This is the end-to-end design of the shipped system. It describes what exists,
the invariants it protects, and where the design deliberately stops. It is not a
claim of production readiness; the boundaries are explicit in
[pilot readiness](pilot-readiness.md) and [scaling](scaling.md).

## 1. Purpose and scope

The system is a local-first compliance workspace. It lets a small trusted team
upload policies, contracts and vendor documents, ask citation-grounded questions,
extract typed obligations, compile auditor evidence tests, investigate claims
with a bounded agent, and record assurance decisions with an audit trail.

The design goal is **inspectable behaviour**, not autonomous judgement:

- every answer is tied to retrieved passages and citations;
- every obligation carries a verbatim quote and provenance;
- every review/exception/replay decision is owner-scoped and audited;
- missing evidence stays `unknown`, never a false pass;
- model providers are optional and never the source of truth.

### Non-goals

- Multi-tenant SaaS or an identity provider.
- Multi-host high availability on the current branch.
- Autonomous compliance approval.
- Certified physical erasure or a legally approved retention policy.
- Independent accuracy, legal or security certification.

## 2. Actors and use cases

| Actor | Primary use cases |
|---|---|
| Analyst | upload documents, ask grounded questions, analyze obligations, investigate claims, draft exceptions/vendor promises |
| Reviewer / admin | review obligation reports, approve exceptions, publish auditor rooms, replay decisions |
| Auditor / external viewer | consume a redacted, expiring auditor room; no raw source or credentials |
| API / MCP client | call the same FastAPI operations with an explicit bearer token |
| Operator | run backup/restore, retention, access reset, deployment and monitoring |

## 3. Context and container view

```mermaid
flowchart LR
  B[Browser] -->|HTTPS| P[Reverse proxy - TLS]
  C[API or MCP client] -->|HTTPS + bearer| P
  P --> F[Next.js frontend]
  P --> A[FastAPI backend]
  A --> DB[(SQLite WAL)]
  A --> IX[(Chroma + FTS5)]
  A --> FS[(Uploads, text, chunks)]
  A -. optional model .-> LLM[Gemini or Ollama]
  A -. read-only .-> GH[GitHub API]
```

The browser and API are same-site behind one TLS proxy. Session cookies are
host-only and SameSite=Lax; bearer tokens remain available for non-browser
clients. Model and GitHub credentials exist only in server settings.

```mermaid
flowchart TB
  subgraph host["Single host - Docker Compose"]
    P[Reverse proxy - TLS]
    F[Next.js]
    A[FastAPI API]
    DW[Document worker]
    MW[Monitor worker]
    V[(Named volume /workspace/data)]
    P --> F
    P --> A
    A --> V
    DW --> V
    MW --> V
  end
  B[Browser] --> P
```

Containers run as non-root UID 10001 and share one named volume. The API and
workers coordinate through SQLite leases; there is no external database or
message broker in the shipped topology.

## 4. Component responsibilities

| Component | Responsibility |
|---|---|
| Next.js frontend | Routes for chat, dashboard, documents, obligations, agent, assurance, evaluation, audit and supporting workflows; no secrets or tokens in browser storage |
| FastAPI routers | Authentication, documents, assistant, obligations, agent, evaluation, assurance, replay, auditor rooms, vendor promises, health/readiness |
| `app/retrieval` | Dense + FTS5 candidate retrieval, weighted RRF fusion, optional reranking |
| `app/obligations` | Deterministic extraction, conflict detection, graph edges, evidence-test compilation |
| `app/agent` | Bounded plan/tool/verify loop with persisted runs and a single-shot baseline |
| `app/nli` | Optional cross-encoder contradiction/grounding checks; off by default |
| `app/services` | Grounding, audit, registry, document pipeline, assurance workflows, live evidence |
| `app/core` | Settings, JSON logging/request IDs, SQLite workspace, migrations, workflow limits |
| `app/ops` | Encrypted backup, restore access reset, dry-run-first retention |
| Workers | Queued document processing and periodic control monitoring |
| Reverse proxy | TLS termination, request size limits, same-origin routing |

## 5. Data design

### Logical model

```mermaid
erDiagram
    USER ||--o{ SESSION : has
    USER ||--o{ DOCUMENT : owns
    DOCUMENT ||--o{ CHUNK : "split into"
    DOCUMENT ||--o{ OBLIGATION : "extracts"
    OBLIGATION ||--o{ EVIDENCE_TEST : "compiles to"
    DOCUMENT ||--o{ OBLIGATION_REPORT : "analyzed by"
    ASSURANCE_RECORD }o--|| DOCUMENT : references
    AUDIT_EVENT }o--|| USER : "actor"
```

### Storage map

| Data | Home | Notes |
|---|---|---|
| Users and password hashes | users file (`scrypt`) | No built-in credentials; role per account |
| Sessions, quotas, leases, registry, reviews, assurance records, audit | SQLite in WAL mode | Shared by API and workers on one host |
| Chunks | JSON files + SQLite FTS5 (`chunk_fts`) + Chroma | Registry is authoritative; indexes are derived |
| Uploads, extracted text | Local volume | Server-generated filenames; owner-scoped registry |
| Backups | Encrypted archives outside the live volume | Key held separately; restore only into an empty volume |
| Configuration | Environment / backend env file | Production rejects placeholder secrets and non-HTTPS origins |

The registry is the source of truth for identity, owner, version and current
status. FTS5 and Chroma are rebuilt/verified against it; a stale index cannot
grant evidentiary authority.

## 6. End-to-end flows

### 6.1 Upload and indexing

```mermaid
sequenceDiagram
    autonumber
    participant U as Analyst
    participant A as FastAPI
    participant J as Document job
    participant I as FTS5 + Chroma
    participant R as Registry
    U->>A: POST /documents/upload
    A->>A: validate type and 10 MiB limit, save file
    A->>J: create job, claim fenced lease
    A->>A: extract text, choose chunking, write chunks
    A->>A: warm embedding model before index lease
    A->>I: write under cross-process index lease
    A->>R: register current version
    A-->>U: 201 document
```

A failed index write still records the source and an `index_error`, so an owner
or admin can retry. Queued uploads use the same pipeline through the document
worker; a worker crash releases or fences the job.

### 6.2 Grounded question answering

```mermaid
sequenceDiagram
    autonumber
    participant U as Analyst
    participant A as FastAPI
    participant R as Retrieval
    participant G as Grounding
    participant M as Model (optional)
    U->>A: POST /documents/assistant/query
    A->>R: dense + FTS5 candidates, bounded union
    R-->>A: matches + provenance
    A->>G: draft answer + citations
    G->>G: sentence support, numeric/polarity/deontic checks
    alt unsupported
        G-->>A: extractive fallback or abstention
    else supported
        G-->>A: grounded answer
    end
    A-->>U: answer, citations, execution metadata
```

The production query is bounded by FTS5 and Chroma candidate limits. The exact
corpus scorer used in research is O(corpus) and is not the primary indexed path.
A generation failure never becomes a silent success.

### 6.3 Obligations and review

```mermaid
sequenceDiagram
    autonumber
    participant U as Analyst
    participant A as FastAPI
    participant O as Obligation engine
    participant DB as SQLite
    participant R as Reviewer
    U->>A: POST /obligations/analyze
    A->>O: typed extraction, conflicts, edges, evidence tests
    O-->>A: report
    A->>DB: store pending_review report
    R->>A: POST /obligations/{id}/review
    A->>DB: decision + audit entry in one transaction
    A-->>R: updated report
```

The report is owner-scoped. A reviewer or admin must decide; the decision and
audit entry commit atomically. Exported CSV/JSON preserve the reviewed state.

### 6.4 Assurance workflows

Live evidence, exceptions, historical replay, auditor rooms and vendor promises
share one rule: unknown coverage is `unknown`, never a pass. Imported
assessments are labelled unverified. Auditor rooms expose only manually
redacted excerpts behind expiring, view-capped, revocable bearer access.

### 6.5 Backup and recovery

```mermaid
sequenceDiagram
    autonumber
    participant O as Operator
    participant S as Compose stack
    participant C as Maintenance CLI
    participant V as Fresh volume
    O->>S: stop all writers
    O->>C: create encrypted archive
    C->>C: inspect and authenticate
    O->>V: create empty volume
    C->>V: restore and verify
    C->>C: revoke sessions/grants, remove reset marker
    O->>S: restart and verify fresh sign-in
```

A `.restore-access-pending` marker makes SQLite operations/startup refuse
access until the reset completes. The old volume remains intact for rollback.

## 7. API surface

Representative endpoints; the OpenAPI document is authoritative.

| Area | Endpoints |
|---|---|
| Auth | `POST /documents/auth/login`, `GET /documents/auth/me`, `POST /documents/auth/logout` |
| Documents | `POST /documents/upload`, `GET /documents`, `POST /documents/search`, `POST /documents/search-hybrid` |
| Assistant | `POST /documents/assistant/query` |
| Obligations | `POST /obligations/analyze`, `GET /obligations/{id}`, `POST /obligations/{id}/review` |
| Agent | `POST /agent/investigate`, run list/get/review/export |
| Assurance | `/live-evidence/runs`, `/exceptions`, `/compliance-replay`, `/auditor-room`, `/vendor-promises` |
| Operations | `GET /health`, `GET /ready`, MCP server operations |

Unsafe cookie-authenticated requests require an exact allowed `Origin`; bearer
requests bypass browser CSRF checks. Responses use consistent HTTP status codes
and request IDs.

## 8. Security design

| Threat | Control |
|---|---|
| Credential stuffing | scrypt hashes, dummy-hash timing, shared IP and account login budgets |
| Session theft | HttpOnly, SameSite=Lax, host-only cookie; Secure in staging/production; SHA-256 session digests; server-side revocation |
| CSRF | Exact Origin check on unsafe cookie requests; CORS is not the CSRF control |
| Broken access control | Owner scoping, reviewer/admin gates, no self-approval, per-record visibility checks |
| Path traversal | `require_data_path` rejects NUL/`..` before resolving and checks containment; registry-owned paths |
| Malicious upload | Extension allow-list, 10 MiB limit, extraction failure retains source for retry |
| Data exfiltration | No secrets in browser; server-only provider/GitHub credentials; redacted auditor rooms |
| Repudiation | Audit events record actor, action, timestamp and details; request logs carry request IDs; decisions and audit commit atomically |
| DoS | Workflow quotas, login throttles, bounded candidates, index lease timeout |
| Supply chain | Pinned direct dependencies, Ruff gate, CodeQL, grouped Dependabot |
| Prompt injection | Documents are data, not instructions; citation enforcement and bounded agent; residual risk is documented |
| SSRF | Fixed provider endpoints; Ollama loopback; read-only GitHub API |

CodeQL path-injection findings are triaged in
[security hardening](security-hardening.md): the realpath-then-verify sanitizer is
real, but CodeQL does not model `Path.is_relative_to()`.

## 9. Reliability and consistency

- **Atomic decisions.** A review decision and its audit entry commit in one
  `BEGIN IMMEDIATE` transaction.
- **Job leases.** Document jobs use fenced leases and per-job operation locks;
  attempts are compared on every write.
- **Index lease.** A cross-process SQLite lease protects Chroma/FTS writes. The
  embedding model is warmed before the lease so cold uploads do not serialise.
- **Registry authority.** Current-version filtering is re-applied at read time;
  superseded or unverified identities are excluded.
- **Migrations.** Idempotent schema migrations and a one-time legacy import.
- **Fail-closed readiness.** `/ready` fails when storage is unavailable; restore
  markers block SQLite operations until access reset completes.
- **Recovery.** Encrypted archives, wrong-key rejection, fresh-volume restore,
  audited session/grant reset, retention dry run and confirmed apply.
- **Degradation.** NLI is optional; missing model artifacts degrade to lexical
  grounding. A generation failure falls back to extractive output or abstains.

### Failure modes

| Failure | Behaviour |
|---|---|
| API worker crash | Job lease/operation lock is released or fenced; retry reconciles partial state |
| Index write failure | Source retained; `index_error` recorded; owner/admin retry |
| Model unavailable | Lexical grounding/extractive fallback; no silent unsupported answer |
| Storage unavailable | Readiness fails closed; writes stop |
| Restore interrupted | Access-reset marker blocks access until explicit reset |
| Stale derived index | Registry identity/version check excludes it |
| Cold concurrent uploads | Model warm-up outside the index lease; measured 6 concurrent uploads on one host |

## 10. Observability

- JSON logs with request IDs, method/path/status/duration and security headers.
- `/health` for liveness and `/ready` for storage/readiness.
- Audit trail for authentication, uploads, analyses, reviews, agent runs and
  assurance decisions.
- Persisted agent traces and obligation reports for inspection.
- No external telemetry or hosted monitoring in the shipped design.

## 11. Deployment

Current topology: one host, Docker Compose, TLS at a trusted reverse proxy,
non-root containers, one named volume. A separate synthetic HTTPS pilot and
recovery rehearsal validate TLS, cookies, CSRF, backup and restore.

The target multi-host topology is **not implemented**; the migration sequence,
invariants and acceptance criteria are in [scaling](scaling.md). Do not interpret
the single-host design as highly available.

## 12. Performance and capacity

| Path | Measured |
|---|---|
| Exact research scorer, 500 docs | p50 254 ms, p95 262 ms; peak 14.04 MB |
| Fusion, 40 candidates | p50 30.0 ms, p95 31.4 ms; peak 1.15 MB |
| Obligation analysis, 200 clauses | 61 ms |
| Concurrent SQLite writes, 8 workers | 71.5 writes/s median, 0 errors |
| 4-worker / 6-user HTTP probe | 6/6 uploads, 60/60 searches, 100/100 health; p95 2.28 s / 2.40 s / 24.5 ms |
| Recovery rehearsal | 12 files / 472 KB, 18.58 s latest restore+restart (not an RTO) |

Production retrieval uses FTS5 and Chroma to bound candidates; the exact scorer
is a research/evaluation path. There is no sustained multi-worker search load
test, no multi-host benchmark and no production RTO.

## 13. Testing and evaluation strategy

| Layer | Evidence |
|---|---|
| Backend unit/integration | 262 unittest, 1 platform skip |
| Retention/backup | 19 pytest tests (18 passed, 1 skip) |
| Frontend | 20 unit tests, ESLint, production build |
| Browser | 17 Chromium scenarios against a disposable real backend |
| Container | 9-check Docker Compose assurance smoke, local and Ubuntu 24.04 CI |
| Static analysis | Ruff E/F gate, CodeQL Python + TypeScript, 0 open alerts |
| Safety gate | Authored 28-case regression, strict pass; not independent validation |
| Operations | HTTPS pilot, encrypted recovery, retention rehearsal |
| Scale probe | One-host 4-worker/6-user HTTP probe |
| Independent evaluation | Blind packet/agreement/scoring kit exists; study not run |

Synthetic benchmarks are regression evidence, not real-world accuracy. The
independent study remains the external gate.

## 14. Key design decisions

| Decision | Rationale | Cost |
|---|---|---|
| SQLite WAL + local files | Local-first, transactional audit, simple recovery | Single-host; single writer |
| FTS5 + Chroma + weighted RRF | Independent lexical/dense signals; bounded candidates | Derived-index coherence requires leases |
| Citation enforcement + abstention | Prevents unsupported answers | Lower answer coverage; extractive fallback |
| Deterministic obligations first | Auditable, reproducible extraction | Rule coverage gaps; NLI optional |
| NLI off by default | Contradiction precision 0.41 | Misses some semantic conflicts |
| Bounded agent | Inspectable termination and budget | Not a general autonomous planner |
| Server-side sessions | Revocable, no browser token storage | Requires shared state on one host |
| Model warm-up before index lease | Prevents cold-upload serialisation | First upload per worker pays model load |
| Single trusted workspace | Matches supervised pilot scope | Not multi-tenant isolation |

## 15. Known limits and roadmap

**Limits:** no independent accuracy study; no live provider/credential validation;
no multi-host deployment; no production RTO; no independent security review;
SQLite single-writer and in-process limiter cap multi-replica scaling; scanned
OCR is not validated; the `without â€¦` carve-out is not emitted as an exception
edge.

**Roadmap, in order of credibility gain:**

1. Independent evaluation with real documents and unaffiliated annotators.
2. Live provider validation with least-privilege credentials.
3. Clean Linux host deployment with monitoring and a real restore drill.
4. Multi-replica migration per [scaling](scaling.md).
5. Larger recovery rehearsal and sustained multi-worker search load.

## 16. Related documents

- [Architecture](architecture.md) â€” concise component map and trust boundary.
- [Security hardening](security-hardening.md) â€” sessions, throttles, deployment, CodeQL triage.
- [Operations](operations.md) â€” backup, restore, retention, migration.
- [Evaluation](evaluation.md) â€” benchmarks, test counts, multi-worker probe.
- [Independent evaluation kit](independent-evaluation-kit.md) â€” blind study tooling.
- [Pilot readiness](pilot-readiness.md) â€” verified scope and external gates.
- [Scaling](scaling.md) â€” multi-replica migration plan.
