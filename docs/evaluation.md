# Evaluation methodology and results

All measurements are reproducible from the repository. The numbers below are the
actual outputs of the commands shown. Development (`dev`) data selected the
configuration; the ContractNLI `test` split was run **once**, after that choice
was locked, and is reported separately.

## ContractNLI retrieval

The dataset is the public [ContractNLI](https://stanfordnlp.github.io/contract-nli/)
archive. It is **not** committed (the ZIP is ~62 MB); download it and pass its path.

```bash
cd backend
python -m research.contract_nli_retrieval path/to/contract-nli-public.zip --split dev --sweep
python -m research.contract_nli_retrieval path/to/contract-nli-public.zip --split test
```

### Development split (configuration selection)

| Method | Span recall@4 | Any-gold@4 | MRR@4 | Notes |
|---|---|---|---|---|
| Learned reranker (HistGradientBoosting, 18 features) | **0.5236** | **0.4812** | **0.3888** | Best dev result; opt-in via `COMPLIANCE_LEARNED_RERANK=1` |
| `weighted` (IDF-weighted lexical) | 0.4349 | 0.4465 | 0.3369 | Strongest single deterministic signal |
| `fusion_balanced` (0.34/0.33/0.33) | 0.4308 | 0.4484 | 0.3321 | **Default fusion** (`DEFAULT_SEMANTIC_WEIGHT=0.34`, `DEFAULT_KEYWORD_WEIGHT=0.66`) |
| `fusion_lexical50` (0.20/0.30/0.50) | 0.4292 | 0.4446 | 0.3352 | |
| `rrf_all` | 0.4235 | 0.4436 | 0.3297 | |
| `production_fusion` (0.70/0.15/0.15, legacy) | 0.3941 | 0.4176 | 0.2919 | Dense-dominant, worse |
| `rrf_lexical_bm25` | 0.3876 | 0.4031 | 0.2862 | |
| `lexical` | 0.3713 | 0.3915 | 0.2850 | |
| `bm25` | 0.3689 | 0.3819 | 0.2848 | |
| `dense` (MiniLM-L6-v2) | 0.3436 | 0.3674 | 0.2510 | |

**Dev conclusion.** Weighted lexical is the deterministic ceiling. Balanced
fusion recovers ~99% of it while retaining dense recall for paraphrased queries.
The learned reranker is a genuine +8.9-point span-recall improvement on dev, but
it is opt-in because it depends on a saved artifact and adds scoring cost.

### Test split (single locked evaluation, 2091 cases)

| Method | Span recall@4 | Any-gold@4 | MRR@4 |
|---|---|---|---|
| `weighted` | **0.4364** | **0.4295** | **0.3257** |
| `hybrid_v2` | 0.4351 | 0.4223 | 0.3244 |
| `production_fusion` (shipped default) | 0.4293 | 0.4189 | 0.3030 |
| `weighted_decompose_sum` | 0.4255 | 0.4228 | 0.3201 |
| `rrf_all` | 0.4147 | 0.4075 | 0.2980 |
| `bm25` | 0.3894 | 0.3735 | 0.2727 |
| `rrf_lexical_bm25` | 0.3873 | 0.3840 | 0.2757 |
| `weighted_context` | 0.3827 | 0.3467 | 0.2094 |
| `lexical` | 0.3586 | 0.3659 | 0.2648 |
| `dense` | 0.3502 | 0.3525 | 0.2418 |

**Test conclusion (honest).** Weighted lexical alone generalised slightly better
than the dev-selected balanced fusion (+0.0071 span recall, +0.0227 MRR). The
difference is small, and the test split is now consumed, so the shipped default
was **not** re-tuned on it. The fusion remains the default because it keeps dense
recall for paraphrase-heavy queries; deployments that only need deterministic
scoring can use the weighted scorer directly. Full report:
`backend/evaluation_reports/contract-nli-test.json`.

## ContractNLI NLI classification

### Zero-shot cross-encoder (development, 300 cases)

| Metric | Value |
|---|---|
| Model | `cross-encoder/nli-deberta-v3-xsmall` |
| Accuracy | 0.4567 |
| Macro-F1 | 0.4136 |
| Contradiction F1 | 0.2449 (precision 0.16, recall 0.55) |
| Majority-label accuracy | 0.5133 |

Zero-shot NLI is **below the majority baseline**, so it is not used as a default
decision maker.

### Trained TF-IDF word+char logistic model (development)

```bash
python -m research.contract_nli_train_nli path/to/contract-nli-public.zip \
  --save models/contract_nli_nli.joblib
```

| Metric | Value |
|---|---|
| Accuracy | 0.6933 |
| Macro-F1 | 0.6523 |
| Selected C | 1.0 |
| Decision threshold | 0.0 |
| Contradiction precision | 0.4074 |

The trained model is a large improvement over zero-shot, but contradiction
precision is still only ~0.41. It is therefore available for experiments and
semantic-conflict suggestions, not for silently overriding deterministic
verdicts.

## Obligation graph benchmarks

Five labelled sets are used. For every set, the **first run is the held-out
measurement**; any defect that run exposed was fixed afterwards, which turns that
set into development data. Only v5 was authored after the final rule change, so
its first run is the cleanest unseen result. All first-run reports are kept
alongside the post-fix reports.

| Set | Documents | Obligations | Conflicts | Edges | Role |
|---|---:|---:|---:|---:|---|
| v1 | 4 | 19 | 3 | 5 | development (rules iterated) |
| v2 | 5 | 32 | 3 | 8 | held out, then development |
| v3 | 5 | 36 | 4 | 13 | held out, then development |
| v4 | 3 | 24 | 3 | 7 | held out, then development |
| v5 | 3 | 25 | 3 | 6 | **final held out** |

### First runs (held out)

| Set | Extraction P/R/F1 | Field accuracy | Conflicts P/R | Edges P/R |
|---|---|---|---|---|
| v2 | 1.0 / 1.0 / 1.0 | 1.0 | **0.60 / 1.00** | 1.0 / 1.0 |
| v3 | 1.0 / 1.0 / 1.0 | action 0.944, deadline 0.700 | 1.0 / 1.0 | **0.82 / 0.69** |
| v4 | 1.0 / 1.0 / 1.0 | 1.0 | **0.60 / 1.00** | **0.86 / 0.86** |
| v5 | 1.0 / 1.0 / 1.0 | 1.0 | **1.00 / 1.00** | **0.86 / 1.00** |

What each first run exposed, and what changed:

- **v2** — two false-positive conflicts: a same-actor/different-object deadline
  pair and a conditional prohibition. Conflicts now require the same subject
  matter (≥2 shared object tokens, identical object sets, or ≥2 shared quote
  tokens), and a prohibition scoped by a restrictive qualifier no longer
  contradicts a general mandate.
- **v3** — four extractor/graph defects: negation consumed as the action verb
  ("must not close" → action `not`), `every month/week/quarter` and `for N
  years` / `after N days` deadlines, plain `where` conditions, and a dependency
  whose clause verb differed from the candidate's verb.
- **v4** — a carve-out prohibition counted as a conflict, and a prerequisite
  attached to the prohibition instead of the duty. Prohibitions now need
  substantial object containment (≥75% of the prohibition's content words) and
  are demoted as dependency targets.
- **v5** — one duplicate edge: an `unless` clause produced both an exception
  edge and a condition edge for the same phrase. The condition cue is now
  suppressed when it *is* the exception cue.

### Post-fix (development) results

| Set | Extraction | Fields | Conflicts P/R/F1 | Edges P/R/F1 |
|---|---|---|---|---|
| v1 | 1.0 | 1.0 | 1.0 / 0.667 / 0.80 | 1.0 / 1.0 / 1.0 |
| v2 | 1.0 | 1.0 | 1.0 / 1.0 / 1.0 | 1.0 / 1.0 / 1.0 |
| v3 | 1.0 | 1.0 | 1.0 / 1.0 / 1.0 | 1.0 / 1.0 / 1.0 |
| v4 | 1.0 | 1.0 | 1.0 / 1.0 / 1.0 | 1.0 / 1.0 / 1.0 |
| v5 | 1.0 | 1.0 | 1.0 / 1.0 / 1.0 | 1.0 / 1.0 / 1.0 |

v1's single conflict miss is the label error described below; it is not a
detector failure. Reports: `backend/evaluation_reports/obligation-benchmark*.json`
(the unsuffixed file is the first run, `-final` is post-fix).

### Near-miss pairs (precision stress)

The sets deliberately include pairs that share an actor and action but must not
be reported as conflicts:

- a prohibition scoped to a subset (`without a transfer agreement`,
  `that is subject to a regulatory hold`) against a general duty;
- a permission for one recipient against a prohibition for a different one
  (emergency services versus mailing lists);
- different objects under the same verb (`publish results within 20 days` versus
  `publish results within 10 days` is a conflict; `review the retention schedule`
  versus `review the inspection report` is not);
- a permission that is the documented exception to a duty.

v5 contains five such pairs and produced zero false positives on its first run.

### v1 label error

v1's frozen gold contains one pair that is not a conflict: an Incident Commander
notifying a supervisory authority within 72 hours versus a Processor notifying a
Controller within 24 hours. Different actors and different recipients, so it was
recorded as a label error rather than changed. v1 conflicts are therefore reported
as precision 1.0 / recall 0.667.

### Label conventions (disclosed)

Two conventions were applied consistently across sets:

1. `unless`/`except` clauses produce an **exception** edge, not an additional
   condition edge. Earlier v2/v3 gold had a condition label for two such clauses;
   those labels were removed when the duplicate-edge defect was fixed. The change
   lowers gold counts, it does not inflate predictions.
2. `without …` carve-outs are not labelled as extracted exceptions, matching the
   v4 convention. This is a known extraction gap, listed under limitations.

## Agent vs. single-shot baseline

```bash
python -m research.agent_benchmark --root ../sample-data/agent-benchmark --top-k 3 \
  --save evaluation_reports/agent-benchmark.json
```

Fourteen multi-document questions with gold verdicts, governing documents, and
verbatim evidence phrases. Both workflows use the same retrieval tool and the
same deterministic verifier; only the control policy differs.

| Metric | Adaptive agent | Single-shot baseline | Delta |
|---|---|---|---|
| Exact verdict accuracy | 0.8571 | 0.9286 | −0.0715 |
| Safe verdict accuracy (abstention counts as safe) | **1.0000** | 0.9286 | **+0.0714** |
| Document recall | 1.0 | 1.0 | 0.0 |
| Phrase hit rate | 1.0 | 1.0 | 0.0 |
| Mean steps / tool calls | 5.43 | 2.00 | — |
| Contradiction cases detected | **1 / 1** | 0 / 1 | **+1** |
| Abstention cases flagged | 2 / 2 | 2 / 2 | 0 |

**Agent conclusion.** On this set the single-shot baseline is slightly more
accurate on exact labels, because two supported questions land in
`needs_review`. The agent is strictly safer (never returns an unsupported
"supported" verdict) and is the only workflow that resolves the multi-document
contradiction by finding the exception. The agentic benefit is therefore
**evidence completeness and safe escalation**, not raw label accuracy.

## Grounding and citation enforcement

```bash
python -m unittest tests.test_rag_grounding -v
```

- Every generated sentence must carry a valid `[n]` citation.
- Extractive fallback is self-citing and passes the same verifier.
- Unsupported sentences set `should_abstain=true`; the answer is replaced with an
  extractive fallback or an explicit abstention.
- Numeric, polarity, and deontic contradictions are scored separately from
  support, including on interrogative claims.

## Security, concurrency, and resilience

```bash
python -m unittest tests.test_security_and_resilience -v
```

Six tests cover security headers and request correlation, readiness failing
closed when storage is unavailable, failed-login throttling with a cleared
window on success, data-path traversal rejection, rare-signal retrieval over a
600-document corpus, and graceful degradation when NLI is unavailable.

Existing integration tests additionally cover concurrent review (one winner, one
audit entry), concurrent audit appends, rollback when audit fails, oversized
upload rejection, owner-scoped reports, and token/role enforcement.

## System performance and recovery

```bash
cd backend
$env:PYTHONPATH="."; python -m research.system_benchmark
```

Synthetic corpus: 500 documents × 60 clauses. Measured on Python 3.11.9,
Windows, single process, warm caches.

| Path | Measurement |
|---|---|
| IDF index build (500 docs) | 116 ms |
| Lexical query over 500 docs (exact research scorer) | p50 **254 ms**, p95 **262 ms**, mean 255 ms |
| Exact-scorer peak memory, 500 docs | **14.04 MB** |
| Fusion peak memory, 40 candidates | **1.15 MB** |
| Lexical throughput | 1,963 document-scores/second |
| Fusion of 40 candidates (`fuse_matches`) | p50 **30.0 ms**, p95 **31.4 ms** |
| Obligation analysis, 200 clauses | 61 ms (0.307 ms/clause), 197 obligations, 41 edges |
| Concurrent audit writes, 8 workers | 200 writes × 3 runs, median **71.5 writes/s** (range 69.6–83.8), 0 errors |
| SQLite backup | 19.1 ms |
| Backup verify (`PRAGMA integrity_check` + row count) | 13.3 ms, **ok**, 600/600 rows, lossless |

Reading the numbers: the benchmark's exact lexical scorer is linear in corpus
size because it scores every document; ~254 ms at 500 documents is the
research-path cost, not the indexed production query. Production retrieval uses
FTS5 and Chroma to bound candidates before fusion. A 9 December rerun measured
14.04 MB exact-scorer peak, 1.15 MB fusion peak, 262 ms lexical p50 / 281 ms p95
and 111.6 median writes/s, showing normal host variance rather than a
regression. Fusion and obligation analysis are comfortably interactive.
Concurrent writes serialise on SQLite's single writer, which is why throughput is
tens per second rather than thousands; the median of three runs is reported
because a single run varies by ~20%. Report:
`backend/evaluation_reports/system-benchmark.json`.

## Multi-worker HTTP probe

`backend/research/multiworker_probe.py` starts a disposable one-host Uvicorn
deployment with shared SQLite state, logs in distinct users, uploads synthetic
text files, runs concurrent searches and health checks, and records a reviewer
decision. It is not a multi-host deployment test.

Measured on 9 December 2026, Windows, 4 workers, 6 analysts, three consecutive
runs after the warm-up fix:

| Path | Result |
|---|---|
| Worker startup | 31.4–36.0 s |
| Uploads | **6/6**, p50 1.56–2.07 s, p95 2.11–2.57 s |
| Searches | **60/60**, p50 313–342 ms, p95 1.98–3.29 s |
| Health checks | **100/100**, p95 22.5–26.5 ms |
| Reviewer decision | accepted |
| Worker-log warnings | none |

Boundary: before the fix, 6 simultaneous cold uploads passed twice and timed out
twice. The probe identified the cause: the embedding model was loaded lazily
inside the cross-process index lock, so cold uploads serialised on a slow model
load. `warm_embedding_model()` now loads it before the lock; three consecutive
runs then passed without warnings. This is still a one-host, multi-process test;
it does not cover multiple hosts, a shared external database or a distributed
limiter.

## Full backend test suite

```bash
cd backend
python -m pip install -r requirements-dev.txt
$env:PYTHONPATH="."; python -m unittest discover -s tests -t .
$env:PYTHONPATH="."; python -m pytest -q tests/test_retention_ops.py
```

**262 unittest tests plus 19 retention-and-backup tests pass.** Skips depend on
the host: trained-model artifacts are absent on CI, and Windows may withhold
symlink-creation privilege. The suite runs
against a throwaway data directory (see `tests/__init__.py`) so it never writes
into the source tree. It covers
obligation extraction and edges, conflict detection, evidence tests, grounding,
retrieval fusion, learned reranking, NLI backends, agent policy and budgets,
migrations, API integration, security/resilience, workspace concurrency, report
directory containment, and the conflict/edge conventions above.

## Frontend verification

```bash
cd frontend
npx tsc --noEmit
npx eslint src
npm run build
```

- TypeScript: clean
- ESLint: clean
- Production build: 18 routes (17 pages plus `_not-found`)

## Blind independent-evaluation tooling

`backend/independent_eval_kit.py` builds a blinded packet from exported answers,
reports inter-annotator agreement (percent agreement and Cohen's kappa) and
scores final annotations against system decisions, including the false-assurance
cell, citation flags and an error-type breakdown.

```bash
cd backend
python -B independent_eval_kit.py packet --from-outputs ./answers.json \
  --out ./packet.json --key ./key.json --seed 42
python -B independent_eval_kit.py agreement --packet ./packet.json \
  --annotations ./reviewer-a.json ./reviewer-b.json
python -B independent_eval_kit.py score --packet ./packet.json --key ./key.json \
  --annotations ./final.json --strict
```

The kit removes decisions, categories and source ids from the packet and binds
annotations to the packet hash. It **cannot** make labels independent or verify
that annotators are unaffiliated; those remain organizational requirements. A
tooling dry run on the 28 authored cases (labels synthesized from the same gold,
so circular) exercised packet blinding, hash binding, confusion accounting and
exit codes; it is not evidence of accuracy. The query schema, metrics, kappa
caveats and sample-size guidance (rule of three) are in the
[blind independent-evaluation kit](independent-evaluation-kit.md).

## Known limitations (honest)

1. **Only v5 is a clean unseen obligation set, and it is small** (3 documents,
   25 obligations, 3 conflicts, 6 edges). Its first run was extraction 1.0,
   conflicts 1.0, edges P 0.857 / R 1.0. Earlier sets were consumed as
   development data after their first run; that history is shown above rather
   than hidden.
2. **The obligation sets are author-written.** They are verbatim-checked against
   the source text, but there is no independent annotation or inter-annotator
   agreement study. The [blind annotation kit](independent-evaluation-kit.md)
   makes such a study reproducible; none has been run.
3. **`without …` carve-outs are not extracted as exceptions.** They are handled
   as restrictive qualifiers for conflict detection but not emitted as exception
   fields or edges.
4. **Weighted lexical slightly beat the shipped fusion on the locked test split.**
   The default was not re-tuned on test data. The learned reranker improves dev
   recall substantially but remains opt-in.
5. **Trained NLI contradiction precision is 0.41.** NLI is off by default in
   consequential paths and cannot silently override deterministic verdicts.
6. **The agent is safer but not always more label-accurate than single-shot.**
   Its measured benefit is contradiction resolution and abstention, at the cost
   of more steps.
7. **Performance is measured, not optimised.** The exact lexical scorer used in
   research is O(corpus); the production query uses FTS5 and Chroma to bound
   candidates and fuses only that union. There is no sustained multi-worker
   search load test; exact-scorer and fusion peaks are 14.04 MB and 1.15 MB on
   the 500-document benchmark.
8. **Container validation is the synthetic Compose smoke** on local Docker
   Desktop (Windows host) and a clean GitHub-hosted Ubuntu 24.04 runner.
   Deployment-specific host ACLs, other orchestrators and multi-node deployment
   are unverified.
9. **No independent security or threat-model review** has been performed.

## Rotated credentials

The previous `backend/.env` contained a live-looking `OPENAI_API_KEY`. It was
removed from the working tree and survives only in the backup zip at
`C:\Users\Abizer\AppData\Local\Temp\opencode\agentic-compliance-copilot-backup-20261124-173428.zip`.
Rotate that key if it was ever valid.
