# Agentic Compliance Copilot | ChatGPT Work handoff

> Historical handoff snapshot from 24 November 2026. Its 6.4/10 score and open
> items predate the December work; the current record is
> [implementation-progress](docs/implementation-progress.md).

Prepared 24 November 2026. Start with this file, then run the clean snapshot against the bundled synthetic documents.

## Mission and ownership

The Copilot is a private review workspace for vendor policies, contracts, SOPs, audit reports, and related evidence. Analysts ingest documents, ask questions with source passages, compare requirements, identify risk signals, and queue candidate controls. Reviewers make dispositions with recorded provenance. Regulatory Change Impact adds a repeatable path from a change between regulatory versions to specific internal policies a reviewer should check.

ChatGPT Work owns independent research, redesign, implementation, and verification after this handoff. Target a demonstrable **9.0/10 or higher** using the original rubric for continuity, with reproducible evidence for each category. The latest recorded score is **6.4/10** and predates Change Impact. There is no post-feature score. Treat this snapshot as a single trusted workspace prototype and use synthetic data for initial work.

## Evidence labels

| Label | Meaning |
|---|---|
| Current direct check | Reproduced during handoff and scoped to the exact check described |
| Historical check | Recorded by a previous development phase |
| Mocked or fixture | Invokes real code with injected dependencies, artificial inputs, or synthetic failures |
| Live provider | Called Gemini with real retrieved context in the historical smoke run |
| Implemented | Source exists. Independent runtime coverage varies |
| Partial | Working path with a known functional or operational gap |
| Unverified or blocked | No successful check available for that claim, or environment prevented completion |

## Stack and system boundaries

| Layer | Implementation |
|---|---|
| Web | Node 24 recommended, Next.js 16.2.10 App Router, React 19.2.4, TypeScript, Tailwind 4, Lucide, ESLint, npm lockfile |
| API | Python 3.11, FastAPI 0.139.0, Uvicorn, Pydantic, multipart upload, python-dotenv |
| Parsing | PyMuPDF, python-docx, text and CSV handling, optional Tesseract through pytesseract and Pillow |
| Retrieval | ChromaDB 1.5.9 with Sentence Transformers all-MiniLM-L6-v2. Optional LlamaIndex in-memory comparison index using the same model family |
| Models and orchestration | LangChain Gemini client, gemini-3.1-flash-lite, temperature 0, configured 60-second timeout and max_retries=2. LangGraph runs bounded Q&A and risk graphs |
| Persistence | SQLite at backend/workspace_data/state.sqlite3 when started from backend. Most migrated records remain JSON payloads. Impact has a dedicated table. Local files hold credentials as hashes, raw uploads, extracted text, chunks, Chroma index, and evaluation reports |
| Integration and delivery | MCP 1.28.1 via FastMCP stdio, HTTPX adapter, CSV/PDF export with ReportLab, GitHub Actions definition and two Dockerfiles with Compose |

The browser calls the backend directly through frontend/src/lib/api.ts. The login API issues a signed bearer token, stored in browser localStorage. API dependencies validate identity and use the current account role. The API parses and indexes files in the request path. File, registry, and vector updates cross persistence boundaries. SQLite commits review decisions and audit entries together. The corpus and review queue are shared across authenticated accounts in one workspace. Conversations, new risk reports and feedback are account-scoped. Document deletion is restricted to its uploader or an admin. Change Impact adds separate report visibility rules.

## Feature and workflow inventory

| Feature | Path and implementation | Evidence and status |
|---|---|---|
| Login and workspace roles | POST /documents/auth/login, /login, analyst/reviewer/admin, local user CLI, scrypt and legacy hash verification | Implemented. Historical local API checks. Identity lifecycle and production auth are open |
| Document ingestion and browsing | /upload and /documents UI. Upload, list, extracted content preview, delete, explicit chunk/index endpoints. PDF, DOCX, TXT, CSV with document-aware chunking and optional OCR | Implemented. Fixture coverage for overlap, CSV rows, OCR trigger and upload cap. OCR runtime and large real files unverified |
| Retrieval and comparison tooling | /documents/search, /search-hybrid, /llamaindex/index, /llamaindex/search, /retrieval-compare under /documents | Core retrieval exercised in prior live and simulated outage runs. Optional LlamaIndex path remains a comparison tool with limited verification |
| Assistant Q&A | /, POST /documents/assistant/query and /documents/ask. Cited chunks, route reason, outcome, duration and tokens when provided | Implemented. Historical UI smoke and live/simulated provider smoke |
| Memory and feedback | Assistant sessions, details, feedback submission and filtering. Sidebar lazily reopens saved sessions | Implemented. Historical multi-turn UI check and account-scope integration with stubbed generation |
| Risk | /documents/analyze-risk and assistant routing. Rule-based signals, conditional summary, account-scoped new reports and /documents/export/risk-report | Partial. Rule and generation path exist. Broad calibration and export behavior remain to verify |
| Candidate controls | /documents/discover-controls, /controls, /documents/controls/review and /documents/export/controls | Partial. Source-backed proposals and human review exist. Fixture coverage for deduplication, quote traceability, role enforcement, transaction contention and rollback |
| Document comparison and gap analysis | /compare and /gap-analysis call matching endpoints under /documents | Partial. Model output validated, quotes must match appropriate source, unsupported gap marked for review. Semantic quality remains unverified |
| Audit and dashboard | /audit and /dashboard, /documents/audit-log and /documents/stats/dashboard | Implemented. Transaction/audit integration evidence. Complete UX, audit immutability and operational monitoring are open |
| RAG evaluation | /evaluation, POST /documents/evaluate-rag and GET /documents/evaluation-reports | Partial. Four-case keyword smoke and mocked telemetry test. Larger independently labeled evaluation is open |
| Regulatory Change Impact | /change-impact page and API, saved analyses, reviewer disposition | Implemented. Deterministic fixture, backend tests listed below, and prior local demo report |
| MCP | mcp-server/server.py, five stdio tools forwarding bearer-authenticated REST calls | Implemented. One in-process integration uses mocked HTTP transport and retrieval. External client/stdio session is unverified |
| Health and deployment | /health, /ready, loopback Compose, persistent volume, CI workflow | Implemented configuration. Container, hosted CI and restore rehearsal unverified |

### Agentic, RAG, LLM and MCP flow

1. The upload API extracts text, chooses a chunking strategy (including fixed overlap and CSV row-aware handling), and stores source metadata. Chroma retrieves semantic candidates. Hybrid search combines semantic and lexical scores (default 0.7/0.3) and removes duplicate text. Lexical reranking operates on the semantic candidate pool.
2. The unified assistant uses keyword intent rules to choose question answering, risk analysis, or control discovery. Session context helps resolve follow-ups. Q&A LangGraph uses retrieval/confidence branching and a bounded Gemini prompt. Weak or unavailable evidence can lead to abstention. Provider failure can yield an extractive answer with adjacent source evidence.
3. Risk LangGraph scores evidence with rules first and uses Gemini for a summary when signals exist. Control discovery proposes structured candidates from retrieved text, checks the proposed quote against a chunk, and queues unique evidenced candidates for human review. Comparison validates quoted evidence against both documents. Gap analysis flags unsupported findings for review. Quote matching provides provenance. Semantic entailment remains a separate review task.
4. The shared model client and input policy bound model calls and input size. Context may be sent to Gemini. Timestamp, duration, tokens when available, retrieval count, and outcome support diagnosis. Routing and confidence thresholds are heuristic. The bounded graphs support explicit branching without general-purpose planning.
5. MCP clients run mcp-server/server.py over stdio and call run_compliance_assistant, search_compliance_documents, ask_compliance_question, analyze_compliance_risk or discover_additional_compliance_controls. These reuse FastAPI authorization and workflows. Change Impact currently has REST and web entry points.

## Development history and quality scores

Historical references are [development history](docs/history.md), [hardening review](docs/quality-review.md), and [Change Impact design](docs/change-impact.md). This checkout has no Git metadata. The available records support feature and phase reconstruction, with no commit-by-commit or earlier score worksheet provenance beyond the recorded rubric.

- Initial build established parsing/OCR, chunking strategies, Chroma retrieval, optional LlamaIndex comparison, cited Q&A, risk, control review, document comparison, gap analysis, exports and MCP.
- Day 15 unified Q&A, risk, and discovery behind an intent router and added the unified MCP tool.
- Day 16 added conversation context and feedback. Day 17 added the Next.js chat, route/evidence details, feedback controls and CORS. Day 18 added recent-first saved chats, lazy reopening and follow-up continuity. Historical UI checks included Beta Ltd quarterly audits, an encryption follow-up, and reopening a chat to recover audit frequency.
- Hardening migrated registry, review queue, audit, conversations and feedback to SQLite-backed transactions, preserving legacy JSON. It introduced scoped account data, uploader/admin delete, atomic reviews, stronger extractive fallback, typed and source-checked outputs, chunk provenance for controls, prompt/input limits and telemetry. Extraction moved off the async event loop while remaining synchronous within the request. Two empty stubs and duplicate frontend API wrappers were removed. The unused PostgreSQL Compose configuration was replaced. Setup, architecture, operations, workflow and review documentation were updated and CI was defined.
- The hardening baseline had 12 passing backend tests, frontend lint with 22 errors and one warning, and a successful build. The subsequent recorded results were 20 passing tests, clean lint and successful build. The Change Impact phase adds six tests, a dedicated API/service/UI, audit integration, synthetic demo documents and a direct-versus-expanded retrieval evaluator.

| Equal-weight category | Original | Hardening |
|---|---:|---:|
| System architecture | 7 | 7 |
| Agentic AI | 6 | 6 |
| LLM engineering | 5 | 7 |
| Code quality | 5 | 6 |
| Project organization | 6 | 7 |
| Performance | 5 | 6 |
| Reliability | 4 | 6 |
| Security | 4 | 6 |
| Scalability | 3 | 4 |
| Testing and evaluation | 6 | 7 |
| Documentation | 6 | 8 |
| Innovation | 5 | 6 |
| Real-world usefulness | 7 | 7 |
| Portfolio relevance | 7 | 8 |
| Production readiness | 3 | 5 |
| Total and mean | 79/150, 5.3/10 | 96/150, 6.4/10 |

## Regulatory Change Impact

Start with backend/app/services/change_impact.py, backend/app/api/change_impact.py, frontend/src/app/change-impact/page.tsx and docs/change-impact.md. Upload all three files under sample-data/impact-demo. Select regulation-v1.txt as previous, regulation-v2.txt as updated, and internal-policy.txt as the target. Inspect the passage and stale 72-hour policy against the new 24-hour requirement. Save and reopen the report. A reviewer can record a decision and verify its audit entry.

- Passages are segmented by blank lines with extracted-text line spans. Normalized identical passages cancel independent of order. Edited passages are paired only when mutual lexical best matches clear the ambiguity checks. Remaining passages are added or removed.
- Evidence ranking searches only selected internal policies. When direct evidence is empty for a change, a single bounded alias expansion can recover alternate wording. Literal overlap must still corroborate the result. Excerpts and line ranges are preserved. Numerical time-limit differences are review signals. There are zero external model calls.
- POST /change-impact validates distinct document IDs and readable UTF-8 extracted text and saves a pending report. GET /change-impact lists up to 30 visible reports, GET /change-impact/{id} opens a snapshot, and POST /change-impact/{id}/review records reviewed or changes_requested with a required note. The creator can see their own reports. Reviewers/admins can view workspace reports and make decisions. A conditional status update prevents duplicate dispositions. Creation and review each commit with their audit entries.
- Reports contain document IDs, extracted-text SHA-256 digests, passages and policy excerpts. Copies survive deletion of an original document. Hashes identify the analyzed extracted text. Original file authenticity and source version lineage require additional controls.
- Limits include eight policies, 120,000 UTF-8 bytes and 160 passages per document, and 40 changes per report. Lexical pairing can misread moved sections, splits, exceptions, jurisdiction, scope or cross-references. Simple number/unit matching can conflate distinct obligations. Empty matches mean insufficient evidence in selected policies. Line numbers refer to extracted text, which may differ from the original document's rendered structure. A report can be decided once and has no follow-up task assignment, supersession, or remediation verification. Feed monitoring, notifications, report export, retention and redaction remain open.

## Datasets and live provider evidence

| Dataset | Run and results | Limits |
|---|---|---|
| sample-data/rag_evaluation_cases.json | Four questions covering 72-hour breach reporting, 30-day retention, encryption and annual security audits. Load chunking_comparison_policy.txt for the starter corpus | Keyword coverage. Does not measure entailment, passage relevance, citation completeness, abstention quality, or generalization |
| RAG live baseline | 2/4 overall. One Gemini success on retention, 49.8 s, 386 reported tokens. Three HTTP 503 failures | Historical live smoke, small N |
| RAG live after hardening | 3/4 overall. One Gemini success on the audit question, 17.5 s, 335 reported tokens. Three provider server errors. Run preceded the final fallback-excerpt change | Overall score includes fallback behavior. Different successful prompts and variable provider conditions prevent a latency/token comparison. No live rerun in this handoff |
| Simulated provider outage | Historical 3/4 baseline then 4/4 after hardening. After run used real Chroma and cached embeddings, simulated model exception, warm median 11.6 ms | Outage fixture. No comparable baseline latency, cold-start benchmark, or sustained load measurement |
| sample-data/impact_cases.json | Six synthetic cases. Handoff rerun direct precision 1.00, recall 0.80 (4/5 expected policy links). Expanded precision 1.00, recall 1.00 (5/5). Neither returned unexpected policy IDs. Expansion recovered the supplier-notification case | Scores document selection on a development fixture. Cases include deadlines and distractors, wording variation, no selected match, formatting-only changes, and paired removal/addition. No passage-level, legal, blind, cross-jurisdiction, concurrency, or end-to-end latency evidence |
| sample-data/impact-demo and other sample policies/vendor CSV | Reproducible synthetic demo corpus and retrieval examples | No production representativeness, governance metadata, or third-party annotation |


