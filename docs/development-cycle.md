# Development cycle and quality reassessment

> Historical reassessment from the 7.5/10 phase. Scores and gaps below are kept
> as recorded; see [implementation-progress](implementation-progress.md) for the
> current 8.2/10 scorecard and [hardening-2026-12](hardening-2026-12.md) for the
> December validation results.

## Delivered

1. Evidence investigations combine period-aware discovery, counterevidence
   ranking, optional structured Gemini assessment, abstention, source hashes,
   reviewer dispositions, audited persistence and JSON export.
2. The audit path migrates historical events and appends individual rows.
   Report review and audit writes stay atomic. Compose now supports distinct
   ports, credentials files and data volumes for per-organization deployments.
3. Gemini workflows share a process-local concurrency and cooldown gate.
   Authentication, assistant and RAG evaluation have separate API modules.
   Successful assistant turns persist both messages together. Cleanup removed
   unused dependencies, starter assets, and a local UUID package that shadowed
   the installed implementation.

## Verification boundary

- The synthetic investigation benchmark returned five of six expected
  document links with direct retrieval and six of six with adaptive retrieval.
  Both returned zero unexpected links. This measures document selection on a
  development fixture. Semantic classifications in the unit tests are simulated.
- SQLite exercises cover a legacy migration, 40 concurrent audit appends,
  12 competing dispositions, a simulated audit write failure, and a SQLite
  backup reopened from a separate file. A second recovery fixture copies a
  stopped workspace's SQLite records, user file, documents and persistent
  Chroma directory. It reopens the copy and checks login, extracted content
  and hybrid search. The fixture supplies deterministic embeddings.
- Compose resolution confirmed independent project volume names, host ports,
  browser API URLs and CORS origins. The Docker engine socket was unavailable.
  WSL access was denied. A local HTTP integration fixture rejects cross-workspace
  tokens and document IDs and returns only local Chroma passages. It uses
  separate storage roots and signing secrets in one test process.
- The Windows API integration trace stalled in Python's proactor socket pair
  initialization before the route ran. The full suite passed on a subsequent
  Windows run, including authenticated investigation creation, reviewer
  authorization, disposition and export. The original host failure did not
  reproduce.
- Turbopack failed to connect to a CSS worker. A separate Webpack build compiled
  and type-checked, then failed with EPERM creating a prerender output
  directory. The standard Turbopack build subsequently passed. The production
  Next.js server returned HTTP 200 with the investigations page.
  Local verification used the default single-backend deployment topology.
- All 38 backend tests passed on the final run. The live Uvicorn smoke command
  `python verify_local_runtime.py` ran 200 mixed health and readiness requests
  with eight workers and zero errors. Observed p95 was 94 ms. This short probe
  covers HTTP and SQLite readiness. Ingestion, embeddings and Gemini were
  outside that workload.

## Original equal-weight rubric

These are provisional engineering judgments based on the prior hardening
review and this cycle. The 9/10 target requires reproducible deployment,
live semantic quality evidence, broader load and recovery tests, and approved
security verification.

| Category | Prior | Provisional | Evidence or remaining constraint |
|---|---:|---:|---|
| System architecture | 7 | 8 | Explicit investigation stages and separate auth and evaluation APIs |
| Agentic AI | 6 | 7 | Bounded evidence search, exception prioritization and human disposition |
| LLM engineering | 7 | 8 | Structured evidence relations, strict passage ID validation and provider admission |
| Code quality | 6 | 7 | Route decomposition and narrower dependencies. Large document and assistant routes remain |
| Project organization | 7 | 8 | Workflow-specific modules, test fixtures and runnable benchmark |
| Performance | 6 | 6 | Bounded investigation context and single-row audit inserts. No system load benchmark |
| Reliability | 6 | 8 | Provider fallback, atomic dispositions and assistant turns, and workspace snapshot recovery |
| Security | 6 | 7 | Explicit provider consent, scoped report access and separate organization deployments in Compose configuration |
| Scalability | 4 | 5 | Row-based audit writes. SQLite and a single backend replica still constrain throughput |
| Testing and evaluation | 7 | 8 | Retrieval comparison, failure-path coverage, migration, concurrency and restore tests |
| Documentation | 8 | 8 | Reproducible demo, isolation setup and verification limits |
| Innovation | 6 | 7 | Temporal assessment of claims and collection of support and counterevidence in one investigation |
| Real-world usefulness | 7 | 8 | Review-period evidence assessment, durable dispositions and export |
| Portfolio relevance | 8 | 8 | Demonstrable workflow, benchmark and local production frontend |
| Production readiness | 5 | 6 | Local production build and snapshot recovery. Container and hosted checks remain open |
| Total and mean | 96/150, 6.4/10 | 109/150, 7.3/10 | Equal-weight average across 15 categories |

## Control monitoring cycle

Added linked control monitoring, expiry forecasts and review-gated
remediation. Added corpus-version alerts, selective prompt screening,
authenticated workflow quotas and index recovery from retained chunks.
See [Control monitoring](control-monitoring.md) for model confusion results,
load conditions and reproduction steps.

The same rubric moves performance from 6 to 7 based on the 1,800-operation
mixed test, testing and evaluation from 8 to 9 based on the expanded labeled
fixture and comparative experiments, innovation from 7 to 8 based on evidence
drift forecasts, and usefulness from 8 to 9 based on the linked remediation
lifecycle. Other category scores carry forward. The provisional total is
**113/150, or 7.5/10**. Independent domain annotations, live Gemini verification,
the container run and production-sized evidence remain open.

The Windows Docker CLI could not start Desktop because its installation
registry key and engine socket are unavailable. Compose configuration passed
validation, and the manual Docker runtime smoke workflow is ready to run on a
Linux runner. Windows Next.js builds intermittently returned EPERM during
prerender directory creation, including after removing generated output.
The final frontend build passed with `UV_THREADPOOL_SIZE=1` set for the
Windows build process. The final backend suite passed all 42 tests.

## Applicability and simulation cycle

The next cycle delivered persistent background scans, reviewer alerts, an
integrated monitor audit export, and a declared-applicability gate before
semantic classification. The linked workflow is covered by an API integration
test from regulatory impact through remediation verification and export.
The existing 15-category score remains provisional. The scope gate fixture
measures known declarations, so independent semantic validation and
production deployment still constrain reassessment.

The investigation now runs a targeted exception search when ordinary
retrieval finds no current counter-signal. It can retain one additional
candidate from the selected documents when the excerpt contains an
exception marker and a shared substantive term. This follows the idea
of selecting a retrieval action after inspecting available evidence.
[Corrective RAG](https://arxiv.org/abs/2401.15884) · [ContractNLI](https://aclanthology.org/2021.findings-emnlp.164/)

The default investigation checks for explicit mismatches between exclusive
jurisdiction declarations on the claim and evidence. For example, two
clauses restricted to different listed jurisdictions do not contribute
polarity. The source document and the cited excerpt must agree on the
restriction. Mixed and undeclared scope remain with the model or reviewer.
Explicit user declarations take precedence.

From `backend`, run the following evaluations using installed local models.

```powershell
python evaluate_semantics.py --split jurisdiction --ollama-model qwen3.5:4b
python evaluate_semantics.py --ollama-model qwen3.5:4b --verify
python evaluate_semantics.py --ollama-model qwen3.5:4b --verify --verifier-model granite4.2:8b
```

| Test | Configuration | Exact labels | False contradictions | True contradictions |
|---|---|---:|---:|---:|
| Fresh jurisdiction fixture | Qwen alone | 5/12 | 4 | 2/2 |
| Fresh jurisdiction fixture | Qwen with explicit scope gate | 8/12 | 1 | 2/2 |
| Previously used holdout | Qwen alone | 17/24 | 1 | 5/5 |
| Previously used holdout | Qwen with Qwen proof pass | 10/24 | 0 | 0/5 |
| Previously used holdout | Qwen with Granite proof pass | 8/24 | 0 | 0/5 |

The new jurisdiction fixture is project-authored and intentionally targets
explicit scope phrasing. It uses live Qwen classifications, then compares
the deterministic gate against the same outputs. The gate fired on four
cases. These results do not establish accuracy on inferred or conditional
scope in open-ended documents. The two model verifiers were tested on
the previously used holdout. Both lost all true contradictions, so proof
verification stays experimental and opt-in. It checks that the model cites
an exact passage span, agrees on direction and reports matching scope.
The external Gemini proof path was not benchmarked in this run.

Reviewers also have a read-only evidence-policy simulation for a proposed
effective date, age limit, or cited document retirement. An integration
test confirms simulated retirement introduces a projected missing-evidence
signal while the stored monitor retains its evidence. Backend suite passed
47 tests and the frontend lint and production build passed. The original
15-category assessment remains provisional at 7.5/10.

## Independent evidence and investigation routing

The [15-category gap review](quality-gaps.md) records the evidence required
to substantiate each score. The evaluation and real-world usefulness
categories were already scored 9 provisionally. The overall assessment
remains 113/150.

Qwen reclassified all five true contradictions in the earlier authored
holdout as scope exceptions, while Granite withheld them as ambiguous.
The citation check can reject a fabricated excerpt. Agreement on scope
and direction still depended on a second model judgment, and treating it
as a veto removed genuine contradictions. A structured-deadline
experiment separated extraction from numeric comparison. Direct Qwen
scored 6/8 and extraction plus comparison scored 2/8 on eight authored
cases. In the four inspected records, Qwen captured the observed elapsed
time but returned an empty deadline quote and uncertain scope.

### Public benchmark

The official ContractNLI splits contain 7,191 training, 1,037 development,
and 2,091 test document–hypothesis pairs. Classification uses retrieved
passages. Annotated evidence is used for evaluation. [ContractNLI paper](https://aclanthology.org/2021.findings-emnlp.164/)

| Official test measure | Result |
|---|---:|
| Majority-label macro-F1 | 21.1% |
| Trained hypothesis-only macro-F1 | 59.4% |
| Trained hypothesis plus overlap-retrieved evidence macro-F1 | 61.0% |
| Trained hypothesis plus weighted evidence macro-F1 | 61.9% |
| Annotated span recall at four, overlap ranking | 35.9% |
| Annotated span recall at four, document-local term weighting | 43.4% |
| At least one annotated span retrieved, overlap vs weighting | 63.8% vs 75.3% |

Term weighting improved development span recall from 37.4% to 43.5%.
Investigations now use it in adaptive retrieval. This comparison measures
within-document ranking. Production multi-source ranking still needs
independent end-to-end evaluation.

A fixed stratified subset of 24 official test cases used live local
Qwen. Its macro-F1 was 59.5%, compared with 53.3% for the trained
overlap-evidence model on the same subset. Qwen found four of eight true
contradictions and produced zero false contradictions. The balanced
sample is too small to infer a full-test gain. Of the four misses, three
already had at least one annotated span in the context. Better retrieval
addresses part of the error. Correct entailment and contradiction
reasoning still limit the pipeline.

Download the official archive from the dataset site and run the commands
from `backend`. The benchmark reads the ZIP in place.
[ContractNLI dataset](https://stanfordnlp.github.io/contract-nli/)

```powershell
python evaluate_contract_nli.py path/to/contract-nli.zip
python evaluate_contract_nli.py path/to/contract-nli.zip --local-model qwen3.5:4b
python evaluate_obligation_records.py
python evaluate_investigation_plans.py
```

### Runtime decision

Investigations offer loopback Ollama and an explicit Gemini-to-Ollama
fallback. Provider and stage choices are preserved in the report.
The initial live adapter returned empty decisions because it passed the
external SDK role name `human` through unchanged. The local adapter
now sends `user`, and both the public local-model sample and end-to-end
planner run completed. The adapter regression test checks the outbound role.

The optional adaptive plan starts with four excerpts, then chooses one
follow-up of at most two based on whether it sees support, contradiction,
or neither. If both already appear, it stops for reviewer resolution.
On five authored investigations, adaptive and single-shot plans each
scored 2/5. They used nine and five calls, respectively, so the adaptive
plan remains opt-in.

Backend regression passed 51 tests, and frontend lint and build passed.
Compose configuration validates. The Docker engine remains unavailable,
WSL access was denied, and no alternative container CLI was installed.

## Next sequence

1. Run Linux CI and a container-based isolation smoke test with distinct
   users, documents and vector search terms.
2. Score semantic accuracy on independent, passage-labeled claims that include
   conflicting scope, multiple documents, exceptions and adversarial content.
3. Repeat ingestion, retrieval and recovery with deployment-sized documents,
   network transport, resource measurements and a long-running workload.
4. Decompose the remaining document ingestion routes and evolve
   metadata persistence according to the measured contention.
