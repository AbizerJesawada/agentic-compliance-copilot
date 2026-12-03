# Agentic Compliance Copilot

A private workspace for compliance evidence. Upload policies and contracts, ask
grounded questions with citations, extract a typed obligation graph, compile the
evidence tests an auditor would run, and investigate claims with an agent that
shows every step it took.

## What it does

| Capability | Behaviour |
|---|---|
| Grounded Q&A | Hybrid retrieval (dense + BM25 + IDF-weighted lexical, fused with weighted RRF) feeds a citation-enforced answer. Sentences without a valid citation are flagged, and an unsupported answer is replaced with an extractive fallback or an explicit abstention. |
| Obligation graph | Deterministic deontic extraction produces typed obligations (actor, action, object, modality, deadline, condition, exception, scope) with a source quote, line range, and confidence. |
| Conflicts | Deadline, modality, and scope conflicts are detected across documents; an optional cross-encoder NLI pass adds semantic contradictions. |
| Evidence tests | Every obligation compiles to a test procedure, the evidence to request, acceptance criteria, frequency, sample size, and priority. |
| Evidence agent | Plans compliance sub-questions, selects tools, verifies passages, searches for exceptions after a contradiction, and stops on sufficiency, no-progress, or budget. Runs are persisted and compared against a single-shot baseline. |
| Reviews | Obligation reports and agent runs are owner-scoped, require a reviewer or admin to decide, and write the decision and audit entry in one transaction. |
| Existing workflows | Document comparison, gap analysis, change impact, evidence investigations, control monitoring, evaluation, and the audit trail remain available. |

Everything runs locally. Gemini is optional and only receives text when you
enable a model-backed workflow.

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
for sessions to survive a restart; otherwise an ephemeral secret is generated.

In a second terminal, from `frontend`:

```bash
npm ci
npm run dev
```

Open http://localhost:3000. API documentation is at
http://127.0.0.1:8000/docs, and `GET /health` / `GET /ready` are the liveness and
readiness probes used by the UI status pill.

## Configuration

All settings live in `backend/.env.example` with comments. The important ones:

- `TOKEN_SECRET`, `COMPLIANCE_ENV`, `COMPLIANCE_CORS_ORIGINS`
- `COMPLIANCE_DATA_DIR` (uploads, extracted text, chunks, Chroma, SQLite)
- `COMPLIANCE_RERANK=1` to add cross-encoder reranking (off by default; see the
  evaluation notes)
- `COMPLIANCE_NLI=1` to enable NLI conflict detection and NLI grounding
- `GOOGLE_API_KEY` and `GEMINI_MODEL` for generative answers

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

- SQLite (WAL, foreign keys, `BEGIN IMMEDIATE`) holds all state; schema versions
  1–8 are applied idempotently and legacy JSON files are imported once.
- Chroma stores dense embeddings; the fused lexical scorers run over the dense
  candidate pool so retrieval cost stays bounded.
- LangGraph orchestrates the RAG and risk graphs; the evidence agent uses an
  explicit, inspectable policy loop instead of an opaque LLM planner.

## Checks

```powershell
# backend (from backend/)
$env:PYTHONPATH="."; python -m unittest discover -s tests -t .   # 109 tests, 1 skipped
# frontend (from frontend/)
npm run lint
npm run build
```

The research harnesses under `backend/research/` reproduce the retrieval and
NLI measurements on ContractNLI. See [evaluation](docs/evaluation.md) for
numbers and methodology.

## Deployment boundary

The document corpus belongs to one trusted workspace. Chats, feedback,
obligation reports, and agent runs are account-scoped. Keep separate
organizations on separate deployments. Prompt screening and quote validation do
not eliminate prompt injection or establish semantic correctness; reviewer
decisions remain the control of record.

## Further reading

- [Architecture](docs/architecture.md) and [workflow diagram](docs/workflow.md)
- [Obligation graph and evidence tests](docs/obligations.md)
- [Evidence agent](docs/agent.md)
- [Evaluation methodology and results](docs/evaluation.md)
- [Operations, migration, and backup guide](docs/operations.md)
- [Hardening review and benchmarks](docs/quality-review.md)
- [Implementation progress log](docs/implementation-progress.md)
