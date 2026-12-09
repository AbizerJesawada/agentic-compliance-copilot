# Implementation progress

Persistent engineering log for the 9/10 upgrade. Every claim here is reproducible
from the repository; commands and raw numbers live in
[Evaluation](evaluation.md).

Last updated: 2026-12-08

## Baseline (before changes)

- 51 backend tests passing, 1 skipped.
- Retrieval: dense search over 10–15 candidates plus keyword overlap.
- "NLI": TF-IDF character n-grams + logistic regression (`evaluate_contract_nli.py`).
- Persistence: JSON blobs in a single SQLite key/value table, plus loose JSON files.
- Security: committed `.env` with a live-looking OpenAI key, committed demo users,
  demo credentials printed in the login UI, no login throttling.
- Frontend: 12 flat nav links, no design system, fake "Backend connected" badge,
  no route guard, no obligations surface.
- Provisional equal-weight score: **113/150, 7.5/10**.

## Landed (round 1)

| Area | Change | Verification |
|---|---|---|
| Cleanup | Removed runtime data dirs, duplicate `backend/app/.env`, committed `users.json`, `.venv-backup`, `tsconfig.tsbuildinfo`. Backup zip stored outside the repo. | tree inspected; tests pass |
| Config | `app/core/config.py`: typed settings, data-dir rooted paths, explicit env flags | imported by app + tests |
| Logging | `app/core/logging.py`: JSON logs, request IDs, security headers | every request logs `request_id` |
| Storage | `app/core/workspace_store.py`: WAL, foreign keys, busy timeout, migrations | `schema_migrations` table; tests pass |
| Migrations | `app/core/migrations.py`: versions 1–8, dependency-aware `ensure_schema_objects`, one-time legacy import flags | `test_agent_and_obligations.MigrationTests` |
| Audit | `app/services/audit_trail.py`: normalized `audit_events` table with lazy one-time legacy import | existing audit tests pass |
| Auth | `app/services/auth.py`: no built-in credentials, scrypt, dummy-hash timing equalisation, explicit demo bootstrap | suite passes |
| Login | Failed-attempt throttling (10/min/client+user), failed logins audited, successes clear the window | `test_security_and_resilience` |
| Limiter | `app/core/workflow_limits.py`: fixed empty-deque crash, check-only and record APIs | `test_local_services` passes |
| Registry | `app/services/document_registry.py`: normalized `documents` table, per-owner versioning, delete + superseded cleanup | integration tests pass |
| Control review | `app/services/control_review.py`: normalized queue, dedupe, atomic review + audit | integration tests pass |
| Conversations | `app/services/conversation_memory.py`: normalized messages, bounded history, SQL session listing | integration tests pass |
| Feedback | `app/services/user_feedback.py`: normalized `answer_feedback`, per-owner filtering | integration tests pass |
| Obligations | `app/obligations/*`: typed extraction, conflict detection, evidence-test compiler, orchestration | unit + held-out tests |
| Obligations API | `app/api/obligations.py`: analyze, list, get, review, CSV/JSON export, ownership + reviewer gating | API tests |
| Retrieval | `app/retrieval/service.py`: BM25 + IDF-weighted lexical + dense fused with weighted RRF, optional rerank, per-match explanations | `RetrievalTests`; live search smoke |
| Grounding | `app/services/answer_grounding.py`: citation enforcement, sentence support, numeric/polarity/deontic contradiction, abstention; wired into `rag_graph` | `GroundingTests` |
| NLI | `app/nli/*`: zero-shot, trained TF-IDF+LR, and `auto` selection with graceful `NLIUnavailable` | research harness; optional at runtime |
| Agent | `app/agent/*`: plan, tool registry, adaptive policy, sufficiency/provenance metrics, budget/step termination, single-shot baseline | unit + benchmark |
| Agent API | `app/api/agent.py`: investigate (with comparison), list, get, review, export | API test |
| Frontend | Design-system primitives, grouped nav, real `/health` + `/ready` pill, Obligations page, Evidence agent page, demo credentials removed | `tsc`, `eslint`, `next build` clean |

## Landed (round 2 — measured AI and graph work)

| Area | Change | Verification |
|---|---|---|
| Learned reranker | `app/retrieval/learned_rerank.py`: 18 deterministic features, HistGradientBoosting artifact, opt-in `COMPLIANCE_LEARNED_RERANK` | dev span recall@4 **0.5236** vs 0.4349 weighted |
| Trained NLI | `app/nli/trained.py`: TF-IDF word+char logistic model, saved artifact | dev accuracy **0.6933**, macro-F1 **0.6523**; contradiction precision 0.4074 |
| NLI backends | `app/nli/model.py`: `trained` / `cross_encoder` / `auto`, `NLIUnavailable` degradation | `test_learned_retrieval_and_nli` |
| Obligation graph | `app/obligations/graph.py`: exception, condition, dependency edges with IDF overlap, verb/action and numeric matching, verbatim provenance | v2 edges P/R/F1 **1.0** by kind |
| Extraction hardening | bullet-list inherited deontic context, expanded actions, `without undue delay`, `for at least`, `at least every` | v2 field accuracy **1.0** |
| Conflict hardening | same-document conflicts, action families, mandatory-vs-permissive, tighter cross-document pairing (superseded by round 3) | v2 conflicts P 0.60 / R 1.00 / F1 0.75 at the time |
| Documents refactor | `app/services/document_pipeline.py` and `app/api/documents_reports.py` extracted; `documents.py` reduced from 916 to ~699 lines | 105 tests pass; routes verified |
| Held-out benchmark | `sample-data/obligation-benchmark-v2/`: 5 new documents, 32 obligations, 3 conflicts, 8 edges; labels written before the run (superseded by round 3) | extraction 1.0; edges 1.0; conflicts 0.75 at the time |
| Agent benchmark | `research/agent_benchmark.py` + `sample-data/agent-benchmark/`: 14 multi-document questions, both workflows | safe accuracy **1.0 vs 0.9286**; contradictions **1/1 vs 0/1** |
| Locked test split | ContractNLI `test` run once (2091 cases) after dev selection | weighted 0.4364; shipped fusion 0.4293 |
| Resilience tests | headers/request IDs, readiness fail-closed, throttling, path traversal, 600-doc retrieval, NLI degradation | `test_security_and_resilience` (6 tests) |
| Frontend graph | Obligation page renders graph edges per obligation and in an aggregate relationships card | `tsc`, `eslint`, `next build` clean (17 routes) |

## Landed (round 3 — held-out discipline, conflict precision, operations)

| Area | Change | Verification |
|---|---|---|
| Conflict precision | `app/obligations/conflicts.py`: same-subject requirement, restrictive-qualifier carve-outs, substantial object containment (≥75%) for prohibition versus duty/permission | v5 held-out conflicts **1.0/1.0** (3/3, 0 FP) |
| Extractor fixes | negation no longer consumed as the verb; `every month/week/quarter`, `for N years`, `after N days`; plain `where`; `close`/`archive`/`release` fallback | v3 first run deadline 0.70 → **1.0**; v5 fields 1.0 |
| Dependency targeting | object-overlap boost when the clause verb differs; prohibitions demoted as prerequisite targets | v4 first run 0.86 → **1.0**; v5 dependency 1.0 |
| Edge de-duplication | an `unless` cue emits an exception edge only, not a duplicate condition edge | v5 first run edge P 0.857 → **1.0**; regression test added |
| Held-out v5 | `sample-data/obligation-benchmark-v5/`: 3 new documents (university records, municipal permits, cold chain), 25 obligations, 3 conflicts, 6 edges, 5 near-miss pairs; labels verbatim-checked before the run | first run: extraction 1.0, fields 1.0, conflicts 1.0, edges P 0.857 / R 1.0 |
| Operational benchmark | `research/system_benchmark.py`: p50/p95 retrieval and fusion, 200-clause obligation analysis, 3-run median write throughput, lossless SQLite backup/restore; runs in a temp dir and leaves no artifacts | p95 262 ms / 31.4 ms; 71.5 writes/s median; restore integrity ok |
| Report path fix | `app/services/rag_evaluator.py` writes runtime reports under `COMPLIANCE_DATA_DIR` instead of the source tree | new containment test |
| Artifact cleanup | removed `workspace_data`, `.venv-backup`, `.bench-data`, `.next`, `tsconfig.tsbuildinfo`, and the 62 MB dataset ZIP; `.gitignore` updated | tree inspected; tests pass |
| Regression tests | three obligation tests (recipient near-miss, narrower-permission conflict, no duplicate `unless` edge) plus report-path containment | 109 tests pass, 1 skipped |
| Test isolation | `tests/__init__.py` points `COMPLIANCE_DATA_DIR` at a throwaway directory before app import; suite no longer writes uploads or SQLite state into the tree | 109 tests pass with `discover -s tests -t .`; no `workspace_data` created |

## Landed (round 4 — independent-evaluation tooling)

| Area | Change | Verification |
|---|---|---|
| Blind packet | `backend/independent_eval_kit.py`: joins exported answers into a packet that omits system decisions, categories and source ids; keeps a separate key and records the blinding seed | 13 unit tests; 28-case dry run |
| Agreement | pre-adjudication percent agreement, pairwise Cohen's kappa, unanimous count and explicit disagreement list | known-matrix kappa test |
| Scoring | true-accept / false-assurance / false-alarm / true-reject cells, error-type breakdown, citation flags, fail-closed gate on false assurance and undecidable items | confusion and strict-exit tests |
| Binding | annotations carry the packet SHA-256 and must cover every item exactly; reject decisions require an error type | hash, coverage and validation tests |
| Honesty boundary | report states `independence_verified: false`, never production-ready; dry run uses labels synthesized from the same authored gold, so it validates plumbing only | [kit guide](independent-evaluation-kit.md) |

## Landed (round 5 — demo, documentation and presentation)

| Area | Change | Verification |
|---|---|---|
| Screenshots | `docs/screenshots/`: grounded answer with sources, obligation graph, assurance workspace, dashboard and document library, captured from the local app with the bundled synthetic documents | images resolve from `main`; no customer data |
| Source labels | Answer details show the original document name (`document_name`) instead of the extracted-text UUID | 20 frontend unit tests, ESLint, production build |
| Chat layout | Chat page height is bounded below the sticky 3.5rem nav so the message input is not clipped on desktop | same checks; CI browser job |
| Architecture | `docs/architecture.md` refreshed with a component map, request paths, state/lease model, trust boundary and optional-model failure behaviour | Mermaid rendered externally; all relative links resolve |
| Repository presentation | CI and Docker badges, stack/verification summary, MIT license, GitHub description and topics | clean tree; raw image URLs return 200 |
| Linux container smoke | Manual `Docker runtime smoke` workflow dispatched on a clean GitHub-hosted Ubuntu 24.04 runner | 9/9 checks passed, API 2.1.0, run `48099138103`; artifacts retained 7 days |

## Landed (round 6 — backend correctness gate)

| Area | Change | Verification |
|---|---|---|
| Backend lint | `backend/pyproject.toml` adds a focused Ruff E4/E7/E9/F gate; 18 unused imports, locals and dead assignments removed; CI installs Ruff from `requirements-dev.txt` and runs it before the suites | `ruff check app tests` clean; 262 unittest and 18 retention tests pass |
| Vulnerability reporting | GitHub private vulnerability reporting enabled; `SECURITY.md` states the reporting channel, scope and the absence of an independent review | API state `enabled: true`; policy links checked |

## Landed (round 7 — demo and responsive polish)

| Area | Change | Verification |
|---|---|---|
| Walkthrough | `docs/screenshots/demo.gif`: 22-second screen capture of the grounded answer, obligations, assurance workspace and dashboard using only the bundled synthetic documents | 1.74 MB, 6 fps, no provider or customer data |
| Navigation | The health pill is hidden below 1440 px because it collided with the desktop "More" menu at 1280 px; the chat header still shows health | 20 unit tests, ESLint and production build clean |
| Static analysis | CodeQL for Python and TypeScript on push, PR and weekly; Dependabot grouped monthly minor/patch updates with majors left for review. Fixed legacy SHA-256 password verification and a polynomial-ReDoS scope regex; ten path-injection findings dismissed as documented false positives under `require_data_path`/registry containment | CodeQL green; 0 open alerts; 262 backend tests |
| Multi-worker probe | `backend/research/multiworker_probe.py`: one-host Uvicorn with 4 workers and shared SQLite; 6 users, 6 uploads, 60 searches, 100 health checks and a reviewer decision. Found cold-upload contention from lazy model loading inside the index lock; `warm_embedding_model()` now loads before the lock | three consecutive runs passed, no log warnings |
| System design | `docs/system-design.md`: context, deployment, logical data model, upload/Q&A/review/recovery sequences, API surface, threat model, failure modes, performance, decisions and roadmap | seven Mermaid diagrams render; all relative links resolve |

## Verified end-to-end

Live uvicorn smoke test (`httpx`, temp data dir, two real accounts):

1. `/health` and `/ready` report storage healthy.
2. Upload two policy documents; both indexed.
3. Hybrid search returns scored matches with explanations.
4. Obligation analysis produces obligations, conflicts, and graph edges.
5. Reviewer accepts the report; CSV export succeeds.
6. Agent investigates a breach-notification claim and records a comparison
   against the single-shot baseline.
7. Assistant returns a grounded extractive answer with valid citations.
8. Audit trail contains `obligations.analyzed`, `obligations.reviewed`,
   `agent.investigated`, `auth.login`, `document.uploaded`.
9. Dashboard stats return 200 with correct counts.

## Current verification

- Backend: **262 unittest tests plus 19 retention pytest tests** pass; skips are
  platform/model-artifact dependent (4 skipped in Linux CI). The focused Ruff
  E4/E7/E9/F gate is clean.
- Static analysis: CodeQL Python and TypeScript are green with **0 open alerts**;
  two real findings were fixed and ten path-injection false positives were
  dismissed with a recorded containment rationale.
- Multi-worker HTTP probe: **4 workers / 6 users passed three consecutive
  runs** (6/6 uploads, 60/60 searches, 100/100 health, reviewer accept, no
  warnings) after moving model warm-up outside the cross-process index lock.
- Frontend: **20 unit tests** and **17 Chromium scenarios** pass; `tsc` clean,
  `eslint` clean, production build **18 routes**.
- Docker assurance smoke: **9/9 checks** pass on local Docker Desktop and a clean
  GitHub-hosted Ubuntu 24.04 runner.
- Local HTTPS pilot and recovery rehearsal: pass. Encrypted recovery used 12
  files / 472,126 bytes; observed restore/restart **16.98 s**.
- Obligation benchmarks: v5 held-out first run extraction **1.0**, fields **1.0**,
  conflicts **1.0 / 1.0**, edges **P 0.857 / R 1.0**; post-fix (development) all
  sets **1.0**. Full first-run → fix history in [Evaluation](evaluation.md).
- System benchmark: retrieval p95 **262 ms** over 500 docs; fusion p95 **31.4 ms**;
  obligation analysis **61 ms / 200 clauses**; **71.5 writes/s** median at 8
  workers; exact-scorer peak **14.04 MB**, fusion peak **1.15 MB**; backup/restore
  **lossless**, integrity `ok`.
- Agent benchmark: safe verdict accuracy **1.0 vs 0.9286**; contradiction
  detection **1/1 vs 0/1**; exact accuracy 0.8571 vs 0.9286.
- ContractNLI test: weighted **0.4364** span recall@4; shipped fusion **0.4293**.

## Equal-weight 15-category scorecard

Scores are engineering judgments, not measurements. They use the original
categories and equal weights from [Quality review](quality-review.md) and
[Quality gaps](quality-gaps.md). Evidence is linked; nothing is rounded up to
reach a target.

| # | Category | Prior | Now | Evidence and remaining constraint |
|---:|---|---:|---:|---|
| 1 | System architecture | 8 | 8 | Modular APIs, obligation graph, learned/NLI backends, recovery tests. No deployed fault injection; Linux-host ACLs and multi-node deployment unverified. |
| 2 | Agentic AI | 7 | 8 | Measured agent-vs-single-shot run: safe accuracy 1.0 vs 0.9286, contradiction 1/1 vs 0/1. Exact accuracy is lower; sample is 14 questions. |
| 3 | LLM engineering | 8 | 8 | Trained NLI macro-F1 0.6523; zero-shot below majority; provider fallback and input screening. Contradiction precision 0.41; no independent error annotation. |
| 4 | Code quality | 7 | 8 | `documents.py` 916 → ~699 lines, pipeline/report modules extracted; frontend static analysis clean; backend Ruff E4/E7/E9/F correctness gate added. No backend type checker; router still large. |
| 5 | Project organization | 8 | 8 | Workflow modules, sample-data benchmarks, reproducible commands, honest docs. Fresh Ubuntu 24.04 CI smoke passes; no manual production-like deployment walkthrough. |
| 6 | Performance | 7 | 8 | Measured p50/p95 for the exact research scorer (254/262 ms over 500 docs), fusion (30.0/31.4 ms), and 200-clause analysis (61 ms); peaks 14.04 MB/1.15 MB. Production queries use FTS5 + Chroma candidate bounds, not a corpus scan. No sustained multi-worker search load test. |
| 7 | Reliability | 8 | 9 | Atomic reviews, audit rollback, monitor retry, index recovery, readiness fail-closed, NLI degradation, and a measured lossless SQLite backup/restore with integrity check. No deployed fault injection. |
| 8 | Security | 7 | 8 | scrypt + dummy hash, throttling, audited logins, role/owner checks, security headers, path containment tests. No independent threat-model review or deployed isolation retest. |
| 9 | Scalability | 5 | 7 | 600-document retrieval test, measured 8-worker write throughput (71.5/s median, 0 errors), bounded fusion, and a 4-worker HTTP probe passing at 6 concurrent uploads after the model-warm fix. SQLite single-writer and the in-process limiter still cap multi-replica scaling. |
| 10 | Testing and evaluation | 9 | 9 | 262 unittest plus 19 retention tests, 20 frontend unit and 17 Chromium scenarios; official ContractNLI test split run once; five obligation sets with a disclosed first-run history and a clean v5 held-out run; agent benchmark; performance/recovery benchmark. v5 is author-written; no independent annotation. |
| 11 | Documentation | 8 | 8 | Evaluation, obligations, agent, authentication, operations, architecture map and README. No manual production-like deployment walkthrough. |
| 12 | Innovation | 8 | 9 | Typed obligation graph with verbatim edges, evidence-test compiler, contradiction provenance (primary record vs summary), learned reranker. Comparative agent evidence is mixed. |
| 13 | Real-world usefulness | 9 | 9 | Obligations, evidence tests, review gates, exports, graph UI, held-out results. Still no practitioner task-completion or reviewer-agreement study. |
| 14 | Portfolio relevance | 8 | 9 | 17-route frontend, README screenshots and a 22-second walkthrough, demo data, official benchmark outputs, reproducible commands, honest limitations. Compose smoke passes on local Docker Desktop and Ubuntu 24.04 CI; no hosted demo. |
| 15 | Production readiness | 6 | 7 | Health/readiness, WAL, migrations, graceful degradation, security headers. Compose smoke passes locally and on Ubuntu 24.04 CI; recovery rehearsals pass; no monitored deploy or availability evidence. |
| | **Total and mean** | **113/150, 7.5** | **123/150, 8.2** | Equal-weight average across the original 15 categories |

## Honest gap to 9.0

The evidence supports **8.2/10**, not 9.0. The remaining points are specific and
testable:

1. **Production readiness (+2 to 9):** deploy the Compose stack to a long-lived
   monitored host, capture startup, health, backup and restore logs there, and
   measure availability. The clean Ubuntu CI smoke validates build/runtime on a
   fresh runner, but it is not a monitored deployment. This also lifts project
   organization and documentation.
2. **Scalability (+2 to 9):** run concurrent uploads, searches, and reviewer
   actions against a multi-worker deployment; replace or shard the SQLite writer
   and move the limiter out of process. The concrete migration sequence and
   acceptance criteria are in [scaling](scaling.md); the 4-worker probe only
   validates one host.
3. **Performance (+1 to 9):** add an inverted index and measure tail latency plus
   memory under sustained load.
4. **Testing and evaluation (+1 to 10):** run a study with the
   [blind annotation kit](independent-evaluation-kit.md) on independently
   annotated multi-domain obligation/conflict sets with inter-annotator agreement;
   the tooling exists, the study does not.
5. **LLM engineering (+1 to 9):** independent error annotation and calibrated
   contradiction thresholds; trained NLI contradiction precision is 0.41.
6. **Agentic AI (+1 to 9):** expand the benchmark beyond 14 questions and show a
   significant exact-accuracy gain, not only safe escalation.
7. **Security (+1 to 9):** independent threat-model review and deployed isolation
   retest.

## Known gaps (honest)

- Only v5 is a clean unseen obligation set, and it is small; earlier sets were
  consumed as development data after their first run (disclosed in Evaluation).
- Conflict detection now reaches 1.0 precision on v5, but the rule set is
  deterministic and the corpus is synthetic; treat output as review candidates.
- `without …` carve-outs are not emitted as exception fields or edges.
- Weighted lexical slightly beat the shipped fusion on the locked test split; the
  default was not re-tuned on test data.
- Trained NLI contradiction precision is 0.41; NLI is off by default.
- The agent is safer but not always more label-accurate than single-shot.
- Performance is measured, not optimised; the exact research scorer is O(corpus),
  while production retrieval uses FTS5 and Chroma candidate bounds. There is no
  sustained multi-worker search load test.
- Container validation is a synthetic Compose smoke on local Docker Desktop and
  a clean GitHub-hosted Ubuntu 24.04 runner; deployment-specific host ACLs,
  other orchestrators and multi-node deployment are unverified.
- No independent security or threat-model review has been performed.
