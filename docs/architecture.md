# Architecture

The system is a local-first compliance workspace. Its design goal is not to
automate judgement; it is to make every answer, obligation and assurance result
inspectable, source-bound and honest about what it could not establish. The
deterministic paths do not require a model provider.

See [system design](system-design.md) for the full context, data, sequence,
threat-model, failure-mode and capacity views.

## Component map

```mermaid
flowchart LR
  B[Browser] -->|HTTPS + session cookie| F[Next.js frontend]
  M[API or MCP client] -->|Bearer token| A[FastAPI]
  F -->|same-origin JSON| A
  A --> AUTH[Auth, ownership, quotas]
  A --> RAG[Hybrid retrieval and grounding]
  A --> OBL[Obligation graph]
  A --> AGENT[Evidence agent]
  A --> ASSURE[Assurance workflows]
  RAG --> IDX[(Chroma dense + SQLite FTS5)]
  OBL --> IDX
  AGENT --> RAG
  A --> DB[(SQLite WAL: registry, sessions, reviews, audit)]
  A --> FILES[(Uploads, extracted text, chunks)]
  A -. optional model calls .-> LLM[Gemini or local Ollama]
```

The backend is organised by responsibility rather than by framework:

| Path | Responsibility |
|---|---|
| `app/api/` | HTTP routers for documents, assistant, obligations, agent, evaluation, assurance, replay, auditor rooms and vendor promises |
| `app/retrieval/` | Dense and lexical retrieval, fusion, optional reranking |
| `app/obligations/` | Typed extraction, conflict detection, evidence-test compilation |
| `app/agent/` | Bounded tool loop, persisted runs, termination policy |
| `app/nli/` | Optional cross-encoder contradiction and grounding checks |
| `app/services/` | Grounding, audit, live evidence, exceptions, replay, auditor rooms, vendor promises, document pipeline |
| `app/core/` | Settings, logging, SQLite workspace, migrations, workflow limits |
| `app/ops/` | Backup, restore access reset, retention |

## Request paths

**Upload.** The API validates the file, extracts text, chooses a chunking
strategy, writes chunks and updates the registry before indexing. Queued uploads
use the same pipeline through `document_worker`; a failed job retains its source
for owner/admin retry. Re-uploading a filename creates a new version.

**Question answering.** Retrieval produces a bounded candidate union from dense
and lexical indexes, fused and optionally reranked. Only current indexed
versions are searched by default; historical search is explicit. The answer
path enforces citations sentence by sentence. An answer with invalid or missing
citations is flagged; if grounding still fails, the system uses an extractive
fallback or abstains instead of returning unsupported prose.

**Obligations.** Deterministic deontic extraction produces typed obligations
(actor, action, object, modality, deadline, condition, exception, scope) with a
verbatim quote, line range and confidence. Deadline, modality and scope
conflicts are detected across documents; an optional NLI pass can add semantic
contradictions. Every obligation compiles to an evidence test with the evidence
to request, acceptance criteria, frequency, sample size and priority. Review is
owner-scoped and requires a reviewer or admin.

**Evidence agent.** The agent plans compliance sub-questions, selects tools,
verifies retrieved passages, looks for exceptions after a contradiction and
stops on sufficiency, no-progress or budget. Runs are persisted with their
steps and can be compared with a single-shot baseline. The loop is explicit and
inspectable; there is no opaque planner.

**Assurance workflows.** Live GitHub evidence, expiring exceptions, historical
replay, auditor rooms and vendor-promise checks share one rule: missing
coverage, ambiguous history or unverified populations remain `unknown`, never a
pass. Externally imported assessments are labelled unverified. See
[assurance features](assurance-features.md).

## State, concurrency and recovery

- SQLite in WAL mode holds workspace state: the document registry, sessions,
  reviews, audit entries, leases, quotas and assurance records. Writes that must
  be atomic (for example a review decision and its audit entry) commit in one
  transaction with `BEGIN IMMEDIATE`.
- Schema migrations are idempotent, and a legacy JSON workspace is imported once.
- Chroma supplies dense candidates; SQLite FTS5 supplies independent lexical
  candidates. Both are derived indexes. Registry identity and current-version
  checks are re-applied before passages are returned, so a stale cache cannot
  grant evidentiary authority.
- Document operations are journaled with fenced leases and crash-released
  locks. Retries reconcile partial file, index and registry state.
- The API and document worker open the embedded Chroma client only while holding
  the shared SQLite index lease, then close it before releasing the lease. Uploads
  warm the embedding model before taking that lease so cold model loading does
  not serialise across workers.
- Encrypted backups restore into a fresh volume and invalidate restored access;
  retention supports dry-run-first deletion. See [operations](operations.md).

## Security boundary

- Passwords use `scrypt`. Issued sessions have random identifiers; only their
  SHA-256 digests are stored, so logout and expiry can revoke them server-side.
- Browsers receive an HttpOnly, SameSite=Lax, host-only session cookie; staging
  and production also set Secure. API and MCP clients may use an explicit bearer
  token, which takes precedence. Tokens are never stored in browser storage.
- Unsafe cookie-authenticated requests require an exact allowed `Origin`.
  Missing, `null` and foreign origins are rejected. Login and workflow quotas
  are shared through SQLite and atomic across processes.
- Gemini and GitHub credentials are server-side settings. The browser never
  receives them. Live GitHub checks are read-only and incomplete coverage is
  reported as unknown.
- This is a single trusted workspace with owner-scoped resources, not a
  multi-tenant identity platform. It has no MFA, password-reset flow or
  revoke-all-devices UI.

## Optional models and failure behaviour

Deterministic extraction, retrieval, grounding checks, obligations, conflicts
and evidence-test compilation work without a provider. Gemini is optional;
local Ollama calls are used by some investigation flows against the loopback
service. Cross-encoder reranking and NLI are off by default. The trained NLI
contradiction artifact is deliberately not enabled because its measured
precision was too low to override deterministic verdicts. A generation failure
does not become a silent success: the path falls back to extractive output or
abstains, and the outcome is recorded.

## Deployment

Docker Compose runs the API, frontend, monitor worker and document worker against
a shared single-host volume. Containers run as non-root UID 10001. A nine-check
synthetic smoke passes on local Docker Desktop and a clean GitHub-hosted Ubuntu
24.04 runner. TLS is terminated at a trusted reverse proxy; staging and
production reject short or placeholder secrets, missing HTTPS origins and demo
accounts. The validated target is a supervised local Docker pilot on synthetic
data, not a multi-node or high-availability deployment.

## Known limits

- No independent accuracy evaluation has been completed; the blind kit exists,
  but no unaffiliated annotators or representative real documents have been used.
- No independent security or threat-model review has been performed.
- Performance is measured, not optimised; retrieval scans candidates per query.
- Deployment-specific host ACL behaviour, other orchestrators and multi-node
  deployment are unverified. Multi-host requires the separate migration in
  [scaling](scaling.md); the shipped system is single-host.
- Sensitive customer production requires the external gates in
  [pilot readiness](pilot-readiness.md).

## Further reading

- [Workflow detail](workflow.md)
- [Evaluation methodology](evaluation.md)
- [Blind independent-evaluation kit](independent-evaluation-kit.md)
- [Authentication and deployment security](security-hardening.md)
- [Operations, migration and backup](operations.md)
