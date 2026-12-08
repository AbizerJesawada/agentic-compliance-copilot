# Hardening review

> Historical snapshot from the pre-December hardening review. It is retained for
> continuity; see [implementation-progress](implementation-progress.md) for the
> current verification record and scores.

## Scope and outcome

- [x] Reviewed the prior findings and used the existing 15-category baseline.
- [x] Hardened evidence validation, authorization, local transactions, and input bounds.
- [x] Added source traceability to control candidates and execution visibility to Q&A.
- [x] Resolved frontend lint findings and updated setup, architecture, migration, and operations docs.
- [x] Ran local tests and separate live and simulated-outage evaluations.
- [ ] Validate container startup, hosted CI, operational recovery, and sustained performance.
- [ ] Establish storage and policy access boundaries for separate organizations.
- [ ] Expand the evaluation beyond the four bundled keyword checks and establish provider reliability.

## Changes and layout

| Before | After |
|---|---|
| API routes, JSON stores, and prompts in backend modules | Existing API contracts remain. Shared transaction and input policy code live in `backend/app/core/`. Evidence checks and risk report persistence live in `backend/app/services/`. |
| JSON read-modify-write for review decisions, audit, registry, chat, and feedback | A local SQLite store serializes those state updates. Decisions and audit entries commit together. Legacy JSON is preserved. Chats require a verified account assignment for import. |
| Shared chat and report access, any analyst could delete documents | New chat, risk report, and feedback data are scoped by account. Only the owner or admin may delete a document. The retrieval corpus and review queue are still shared. |
| Single-sentence fallback and weak comparison/gap output checks | Extractive fallback includes adjacent evidence. Comparison requires matching quotes in both documents. Unsupported gap results are marked for review. |
| Hidden execution outcome and absent control provenance | Q&A displays measured duration, retrieval result count, outcome, and tokens when reported. New control candidates retain their matched chunk reference. |
| Unused PostgreSQL Compose and long README with a development diary | Compose defines private frontend and backend containers with a persistent volume. CI defines test/build checks. The README links to the moved development history and an operations guide. |

Removed the two empty unreferenced backend stubs and unused duplicate frontend
API wrappers. Replaced the unused PostgreSQL service configuration. The
LlamaIndex comparison workflow and legacy data were retained. The documented
[workflow diagram](workflow.md) was schema-validated and generated as Mermaid
source. Its rendering in a particular viewer has not been verified.

## Measurements

| Check | Baseline | After |
|---|---|---|
| Local backend suite | 12 passing | 20 passing, including transaction contention, rollback, ownership, input limits, evidence, and traceability |
| Frontend lint | 22 errors, 1 warning | Clean |
| Frontend build | Passed | Passed |
| Forced-outage API smoke, four bundled questions | 3/4 | 4/4 using real ChromaDB and cached embeddings. Warm median 11.6 ms, provider call replaced by a simulated exception |
| Live smoke, four bundled questions | 2/4 overall, one Gemini answer, three HTTP 503 failures | 3/4 overall, one Gemini answer and three provider server errors. Measured before the final fallback excerpt change |
| One successful live call in each run | 49.8 s, 386 reported tokens, retention question | 17.5 s, 335 reported tokens, audit question |

The live measurements cover different successful questions and variable provider
conditions. They do not establish a latency or token savings trend. There is
no comparable pre-change fallback latency, load-test result, or broad accuracy
measurement. The smoke suite scores keyword coverage and does not establish that
claims logically follow from evidence.

## Same-method quality score

The score is the equal-weight mean across the original 15 categories.

| Category | Before | After | Evidence and ceiling |
|---|---:|---:|---|
| System architecture | 7 | 7 | Clear service boundaries. API routing remains concentrated in one large file and indexing is synchronous. |
| Agentic AI | 6 | 6 | Bounded workflows now expose execution details. Intent remains heuristic and adaptive retrieval is unevaluated. |
| LLM engineering | 5 | 7 | Added typed output checks, quote verification and bounded context. Semantic verification and reliable provider execution remain open. |
| Code quality | 5 | 6 | Lint is clean and repeated frontend helpers were removed. API decomposition is unfinished. |
| Project organization | 6 | 7 | Removed empty stubs, separated configuration and persistence, and archived development notes. Some optional tooling remains coupled to setup. |
| Performance | 5 | 6 | Synchronous extraction moved off the async event loop and input sizes are bounded. No sustained-load or comparative latency benchmark. |
| Reliability | 4 | 6 | Atomic decisions, rollback, and stronger fallbacks passed. Provider server errors recur, and filesystem/index updates are not one transaction. |
| Security | 4 | 6 | Private account state, owner checks, and a prompt heuristic reduce exposure. Shared corpus, login rate limiting, data residency, and adversarial validation are unresolved. |
| Scalability | 3 | 4 | SQLite handles tested concurrent writes. State snapshots, local index, and uploads still suit one replica. |
| Testing and evaluation | 6 | 7 | Targeted regression and concurrency checks passed. Browser, load, and broad adversarial/semantic coverage remain thin. |
| Documentation | 6 | 8 | Main setup, workflow, limits, migration, and backup instructions align with the code. Hosted and restore procedures need rehearsal. |
| Innovation | 5 | 6 | Adds source traceability and operator-facing execution evidence. No evaluated autonomous investigation or change-impact workflow. |
| Real-world usefulness | 7 | 7 | More credible for trusted review teams. Outcomes still require human confirmation and governed data handling. |
| Portfolio relevance | 7 | 8 | Defensible demo of retrieval, guardrails, failure handling, and concurrency with measured limits. |
| Production readiness | 3 | 5 | Private deployment recipe and CI configuration exist. Neither Docker runtime nor hosted CI was exercised here, and external security boundaries are unfinished. |

Overall: **79/15 (5.3) to 96/15 (6.4)**. The **9.0** target is not met.

## Release verdict

- **GitHub:** Suitable as a clearly labeled prototype once the actual checkout
  is checked for tracked secrets and private material. The local copy lacks Git metadata.
- **Portfolio and interviews:** Suitable for a private demo with sample documents.
  Demonstrate a cited passage, an uncertain gap, a review decision, and the fallback.
- **Real deployment:** Keep the current application private. Next priorities are
  document and retrieval isolation if multiple organizations will use it,
  semantic evidence checks on a larger labeled suite, and runtime verification
  under large uploads, concurrent users, provider outages, and backup recovery.
