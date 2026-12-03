# Control monitoring and semantic evaluation

## Review workflow

The workflow follows the relationship between assessment findings and
remediation milestones described by the [NIST OSCAL Assessment Layer](https://pages.nist.gov/OSCAL/documentation/schema/assessment-results-layer/).

1. Review an Evidence Investigation. Then open **Control monitoring** as a
   reviewer or administrator, name the control, and set a maximum evidence age.
   Link a Regulatory Change Impact report when relevant.
2. Choose a 7-, 30- or 90-day forecast. The page checks cited sources for missing
   records, supersession, changed text hashes, unreadable content and
   inconsistent dates. It projects when otherwise current evidence will cross
   the configured age limit. Checks run when the page requests its data.
3. Open remediation with a plan and due date. Use **Start a follow-up
   investigation** to carry the exact claim forward. Select fresh evidence,
   set the observation period and have a reviewer record a disposition.
4. Close remediation with that supported investigation and a verification
   note. Verification requires a report created after remediation opened and a
   new cited excerpt from a current document whose content hash differs from
   the baseline. The declared observation date must be on or after the UTC
   opening date. The follow-up becomes the active baseline. The originating
   investigation, regulatory change link and audit history are retained.

The monitoring rules verify source state and workflow prerequisites. Semantic
judgment and closure require a reviewer. Observation dates are user-declared.
The forecast projects expiration from evidence age. It does not predict
control failure or execute remediation.

## Background worker and audit package

Compose starts a separate monitor worker on the workspace volume. For a
local non-Compose deployment, run `python -m app.monitor_worker` from the
same backend working directory as the API. Use `--once` to process a due
scan and exit. Scan timing and the lease persist in SQLite. Successful scans
schedule the next run in five minutes. Failures release the lease and retry
after one minute. Another worker can reclaim an expired lease after ten
minutes. Repeated observations update one active alert per monitor, subject,
and signal. When the signal clears, the alert is marked resolved. Recurrence
reopens that record. Alerts are visible to reviewers and administrators in
the workspace. The worker makes no external notifications or model calls.

The monitor audit package includes the linked regulatory impact report, the
original and active investigation snapshots, remediation history and alert
records. Reviewers can export it as JSON from the monitor. Access is checked
on the server. The export can contain retained source excerpts.

## Evidence policy simulation

In Control Monitoring, choose **Simulate an evidence policy change**.
Set a proposed effective date and evidence age limit. Optionally retire
cited source documents in the scenario. The API compares risks under
the existing and proposed policies on the same date and returns the
newly introduced signals with their evidence names. This is a read-only
projection anchored to the active investigation. It covers evidence
availability and age. A reviewer must assess the actual control impact.
The design follows the practice of assessing proposed changes before
implementation. [NIST SP 800-128](https://nvlpubs.nist.gov/nistpubs/SpecialPublications/NIST.SP.800-128.pdf)

## Declared applicability experiment

Investigators may declare a source applicable, excluded or unresolved.
Excluded and unresolved evidence remains inspectable but does not enter the
classifier or contribute to a polar finding. Undeclared sources retain the
existing classifier path. Dates continue to determine whether a candidate
can contribute to the aggregate finding. The model does not independently
verify source declarations, and no declarations are inferred from prose.

Run `python evaluate_scope_guard.py` from the backend directory. This
scenario matrix uses project-authored declarations and fixed classifier
outputs, including erroneous polarity. Across 35 scenarios, the baseline
produced 20 expected findings and 10 false contradiction findings. The gate
produced 35 expected findings and zero false contradictions. Simulated model
calls dropped from 35 to 25. This checks how given declarations constrain the
pipeline. It does not measure automatic extraction, live model accuracy or
generalization on independent labels.

## Semantic experiment

The investigation classifier distinguishes support, contradiction,
insufficiency, irrelevance, ambiguity and scope exceptions. Applicability to
the audit period is tracked separately. The [ContractNLI paper](https://aclanthology.org/2021.findings-emnlp.164/)
documents challenges with exceptions and evidence identification in contracts.

The two fixture files contain eight development items and 24 separate
holdout items. These are project-authored synthetic evidence pairs. They have
no independent domain annotation. The holdout contains a screened injection
fixture, counted in the total and shown separately as an abstention from model
input. Run the following commands from the backend directory.

```powershell
python evaluate_semantics.py --split dev --ollama-model qwen3.5:4b
python evaluate_semantics.py --ollama-model qwen3.5:4b
python evaluate_semantics.py --ollama-model granite4.2:8b
```

| Holdout method | Exact labels | Contradiction precision | Contradiction recall | Prompt / output tokens | Batch wall time |
|---|---:|---:|---:|---:|---|
| Keyword baseline | 7/24 | 1/3 | 1/5 | 0 / 0 | Local deterministic |
| Qwen 3.5 4B via Ollama | 17/24 | 5/6 | 5/5 | 1,290 / 337 | 58.29 s, 1.82 s, 1.69 s |
| Granite 4.2 8B via Ollama | 12/24 | 4/7 | 4/5 | 1,303 / 620 | 16.22 s, 4.26 s, 3.78 s |

Both local models classified 23 pairs, and both missed all four scope
exceptions. Qwen also mislabeled one insufficient passage as support. Model
requests used the local Ollama service, so there were no external API calls
or API charges for this experiment. GPU usage and electricity were not
measured. A dataset service request for independent ContractNLI data failed
at the environment's proxy dependency. Live Gemini and generalization remain
unverified. The local models are experimental and are not enabled as automatic
fallbacks.

A scope-first prompt was tested after inspecting the initial holdout results,
so the retest is exploratory. It recognized two of four scope exceptions,
kept 17/24 exact labels and reduced contradiction precision from 5/6 to 5/9.
It was not adopted in the live workflow.

## Runtime checks

The backend integration suite runs 36 concurrent mixed HTTP operations across
eight workers using persistent Chroma and fixture embeddings. It tests actual
upload, indexing, hybrid retrieval, and investigation persistence code paths.
An extended local run used the cached `all-MiniLM-L6-v2` snapshot on CPU
with 30 fixture accounts. It completed 600 uploads, 600 retrieval requests and
600 investigations in 31.72 seconds with eight workers and no assertion
failures. The test checked persisted document and investigation totals and
real Chroma indexing. The workload used short synthetic text and in-process
HTTP, so it provides no production capacity estimate.
Upload, investigation creation and change analysis each have a process-local
per-account limit of 30 requests per minute. Use deployment-level rate limits
when running multiple API processes.

If initial indexing fails, an owner or administrator can use **Retry
indexing** in the document library. The backend uses the retained chunk file,
updates metadata and audit together, and treats a retry of an already indexed
document as a no-op.
