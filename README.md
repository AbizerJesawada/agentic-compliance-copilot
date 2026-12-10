# Agentic Compliance Copilot

[![Checks](https://github.com/AbizerJesawada/agentic-compliance-copilot/actions/workflows/checks.yml/badge.svg)](https://github.com/AbizerJesawada/agentic-compliance-copilot/actions/workflows/checks.yml)
[![Docker runtime smoke](https://github.com/AbizerJesawada/agentic-compliance-copilot/actions/workflows/docker-smoke.yml/badge.svg)](https://github.com/AbizerJesawada/agentic-compliance-copilot/actions/workflows/docker-smoke.yml)
[![CodeQL](https://github.com/AbizerJesawada/agentic-compliance-copilot/actions/workflows/codeql.yml/badge.svg)](https://github.com/AbizerJesawada/agentic-compliance-copilot/actions/workflows/codeql.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

A private workspace for compliance evidence. Upload policies and contracts, ask
grounded questions with citations, extract a typed obligation graph, compile the
evidence tests an auditor would run, and investigate claims with an agent that
shows every step it took.

**Stack:** Python 3.11 · FastAPI · SQLite (WAL) · Chroma · Next.js 16 · React 19 ·
TypeScript · Tailwind · Docker Compose · Playwright

**Verified:** 281 backend tests (262 unittest plus 19 retention/pytest),
20 frontend unit tests and 17 Chromium browser scenarios are green, with
platform-dependent skips documented. A 9-check synthetic Docker Compose smoke
covers the five assurance workflows on local Docker Desktop and a clean
GitHub-hosted Ubuntu 24.04 runner. CI runs the backend, frontend and browser
jobs on Ubuntu 24.04 for every push; container-related changes also trigger the
runtime smoke. Counts and reproduction commands are in
[Evaluation](docs/evaluation.md); the scope boundary is in
[pilot readiness](docs/pilot-readiness.md).

The multi-replica migration is documented in the
[case study](docs/case-study.md), including architecture, verification evidence
and explicit non-production limitations.

## What it does

| Capability | Behaviour |
|---|---|
| Grounded Q&A | Hybrid retrieval (dense + BM25 + IDF-weighted lexical, fused with weighted RRF) feeds a citation-enforced answer. Sentences without a valid citation are flagged, and an unsupported answer is replaced with an extractive fallback or an explicit abstention. |
| Obligation graph | Deterministic deontic extraction produces typed obligations (actor, action, object, modality, deadline, condition, exception, scope) with a source quote, line range, and confidence. |
| Conflicts | Deadline, modality, and scope conflicts are detected across documents; an optional cross-encoder NLI pass adds semantic contradictions. |
| Evidence tests | Every obligation compiles to a test procedure, the evidence to request, acceptance criteria, frequency, sample size, and priority. |
| Evidence agent | Plans compliance sub-questions, selects tools, verifies passages, searches for exceptions after a contradiction, and stops on sufficiency, no-progress, or budget. Runs are persisted and compared against a single-shot baseline. |
| Reviews | Obligation reports and agent runs are owner-scoped, require a reviewer or admin to decide, and write the decision and audit entry in one transaction. |
| Live evidence verification | Read-only GitHub observations check approval configuration, force pushes and available pre-merge reviews; incomplete coverage remains unknown. Strict imported fixtures provide an explicitly unverified offline demo. |
| Exception expiry | Scoped, time-limited risk exceptions require compensating evidence and an independent reviewer; expiry, renewal and revocation preserve history. |
| Historical replay | Reconstruct explicitly effective policy versions and known evidence/exception states at a separate knowledge cutoff; overlaps and missing historical proof remain ambiguous/unknown. |
| Auditor rooms | A separate reviewer freezes manually redacted excerpts behind expiring, view-capped and revocable bearer access; raw source and credentials are never in the public response. |
| Vendor promises | Independently approve typed contractual deadlines, then check dated CSV observations with per-event evidence and explicit population-completeness limits. |
| Existing workflows | Document comparison, gap analysis, change impact, evidence investigations, control monitoring, evaluation, and the audit trail remain available. |

Everything runs locally. Gemini is optional and only receives text when you
enable a model-backed workflow.

## Screenshots

Captured from the local app using only the bundled synthetic sample documents.

![Grounded answer with citation-enforced sources](docs/screenshots/assistant.png)

![22-second synthetic-data walkthrough](docs/screenshots/demo.gif)

*22-second walkthrough: grounded answer, typed obligations, assurance workspace and dashboard, captured from the local app with the bundled synthetic documents.*

| Obligation graph and evidence tests | Evidence assurance workspace |
|---|---|
| ![Typed obligations and compiled evidence tests](docs/screenshots/obligations.png) | ![Evidence assurance workspace](docs/screenshots/assurance.png) |

| Workspace dashboard | Document library |
|---|---|
| ![Workspace dashboard](docs/screenshots/dashboard.png) | ![Document library](docs/screenshots/documents.png) |

## Run locally

Use Python 3.11 and Node 24. From `backend` on Windows:

```powershell
./setup_local.ps1
.\.venv\Scripts\Activate.ps1
Copy-Item .env.example .env      # then edit it
python -m app.create_user yourname reviewer
python -m uvicorn app.main:app --reload --reload-dir app
```

There are no built-in credentials. `TOKEN_SECRET` must be at least 32 characters
for sessions to survive a restart; development can use an ephemeral secret.
Production/staging reject missing secrets, demo accounts and non-HTTPS origins.
Browser sessions use HttpOnly cookies; bearer tokens remain supported for MCP/API
clients. Existing browser users must sign in again after this upgrade.

For optional queued uploads, run `python -m app.document_worker` in another
backend terminal. Compose starts this worker automatically. Synchronous uploads
remain the default; failed jobs retain their source for owner/admin retry.

In a second terminal, from `frontend`:

```bash
npm ci
npm run dev
```

Open http://127.0.0.1:3000 (use the same hostname as the API for cookie sessions).
API documentation is at
http://127.0.0.1:8000/docs, and `GET /health` / `GET /ready` are the liveness and
readiness probes used by the UI status pill.

## Assurance workspace

Open `/assurance` for all five operational workflows. Use separate analyst and
reviewer accounts: the creator cannot approve their own exception/vendor promise
or publish their own auditor package (even as admin). Create a second account
with the existing backend user CLI; no demo credentials are built in.

- [Read-only GitHub verification and offline fixture](docs/live-evidence.md)
- [Exception expiry and bitemporal historical replay](docs/exceptions-replay.md)
- [Manually redacted, expiring auditor access](docs/auditor-room.md)
- [Vendor deadlines and synthetic CSV walkthrough](docs/vendor-promises.md)
- [Feature overview and verification record](docs/assurance-features.md)

Unknown means insufficient evidence, not compliance. Imported assertions are
explicitly unverified; a shared bearer link is not recipient identity verification.
Keep sensitive deployments private and use HTTPS before sharing externally.

## Configuration

All settings live in `backend/.env.example` with comments. The important ones:

- `TOKEN_SECRET`, `COMPLIANCE_ENV`, `COMPLIANCE_CORS_ORIGINS`
- `COMPLIANCE_DATA_DIR` (uploads, extracted text, chunks, Chroma, SQLite)
- `COMPLIANCE_RERANK=1` to add cross-encoder reranking (off by default; see the
  evaluation notes)
- `COMPLIANCE_NLI=1` to enable NLI conflict detection and NLI grounding
- `GOOGLE_API_KEY` and `GEMINI_MODEL` for generative answers
- `COMPLIANCE_GITHUB_TOKEN` for read-only live verification (server-side only;
  restrict the credential to explicitly approved repositories and minimum read permissions)

## Private local pilot readiness

The feature set is frozen. A separate **synthetic-only local HTTPS pilot** now
exercises encrypted offline backups, fresh-volume recovery, restored-access
invalidation and dry-run-first retention. It never upgrades or stops your normal
stack, uses no live provider credentials, and installs no system certificates.

See the [pilot runbook and readiness gates](docs/pilot-readiness.md),
[HTTPS setup](docs/pilot-https.md), [encrypted recovery](docs/pilot-backup.md),
[retention/legal holds](docs/pilot-retention.md), and
[authored safety evaluation](docs/pilot-evaluation.md).

Passing a local synthetic rehearsal is **not approval for sensitive customer
production data**. Real-world model accuracy, authorized GitHub access, domain TLS,
organization-specific retention and operational ownership still need validation.

## Architecture

```
frontend (Next.js)  ──HTTP──▶  FastAPI
                                ├── api/            routers, auth, ownership checks
                                ├── retrieval/      hybrid retrieval + RRF + rerank
                                ├── obligations/    extraction, conflicts, evidence tests
                                ├── agent/          planner, tools, state, termination
                                ├── nli/            optional cross-encoder verification
                                ├── services/       domain services, grounding, audit
                                └── core/           settings, logging, migrations, SQLite
```

- SQLite (WAL, foreign keys, `BEGIN IMMEDIATE`) holds workspace state and
  revocable sessions; schema migrations are idempotent and legacy JSON imports once.
- Chroma supplies dense candidates and persisted FTS5 supplies independent lexical
  candidates. Their bounded union is fused/reranked; only current indexed versions
  are searched by default. Historical search is an explicit option.
- Document operations are journaled with fenced leases and crash-released locks;
  retries reconcile partial file/index/registry failures.
- LangGraph orchestrates the RAG and risk graphs; the evidence agent uses an
  explicit, inspectable policy loop instead of an opaque LLM planner.

See [architecture](docs/architecture.md) for the component diagram, request
paths, trust boundary and optional-model failure behaviour.

## Checks

```powershell
# backend (from backend/)
python -m pip install -r requirements-dev.txt
python -m ruff check app tests
$env:PYTHONPATH="."; python -m unittest discover -s tests -t .
$env:PYTHONPATH="."; python -m pytest -q tests/test_retention_ops.py
# frontend (from frontend/)
npm ci
npm test
npm run lint
npm run build
# Optional browser suite (isolated loopback ports 3019/8019 must be free):
npx playwright install chromium
$env:COMPLIANCE_REAL_BROWSER_TESTS="1"
# Set COMPLIANCE_TEST_PYTHON to your backend venv Python if not on PATH.
npm run test:e2e
# Optional Docker runtime smoke (from repo root; requires a running engine)
python -B backend/scripts/docker_assurance_smoke.py
# Optional multi-worker HTTP probe (disposable; 4 workers by default)
python -B backend/research/multiworker_probe.py
```

The research harnesses under `backend/research/` reproduce the retrieval and
NLI measurements on ContractNLI. See [evaluation](docs/evaluation.md) for
numbers and methodology.

CodeQL analyzes Python and TypeScript on every main push and weekly; Dependabot
groups monthly minor/patch updates and leaves major bumps for manual review.
CodeQL is currently clean (0 open alerts); this is static analysis, not an
independent security review.

## Deployment boundary

The document corpus belongs to one trusted workspace. Chats, feedback,
obligation reports, and agent runs are account-scoped. Keep separate
organizations on separate deployments. Prompt screening and quote validation do
not eliminate prompt injection or establish semantic correctness; reviewer
decisions remain the control of record.

## Further reading

- [Hardening changes, recovery and validation](docs/hardening-2026-12.md)
- [Session security and deployment requirements](docs/security-hardening.md)
- [Security policy and private reporting](SECURITY.md)
- [Current-version hybrid retrieval and repair](retrieval-hardening.md)
- [Architecture](docs/architecture.md) and [workflow diagram](docs/workflow.md)
- [End-to-end system design](docs/system-design.md)
- [Scaling beyond one host (migration plan)](docs/scaling.md)
- [Obligation graph and evidence tests](docs/obligations.md)
- [Evidence agent](docs/agent.md)
- [Evaluation methodology and results](docs/evaluation.md)
- [Blind independent-evaluation kit](docs/independent-evaluation-kit.md)
- [Operations, migration, and backup guide](docs/operations.md)
- [Hardening review (historical)](docs/quality-review.md)
- [Implementation progress log](docs/implementation-progress.md)

## License

MIT. See [LICENSE](LICENSE).
