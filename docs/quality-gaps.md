# Evidence review of the original 15 categories

> Historical gap analysis from the original 113/150 baseline. See
> [implementation-progress](implementation-progress.md) for the current record.

The prior equal-weight assessment totals 113/150. It is an engineering
judgment, with two categories already provisionally at 9. Neither of those
has independent evidence sufficient to verify the overall target. This table
records observable gaps without changing the original category weights.

| Category | Prior score | Evidence on hand | Evidence needed to substantiate 9 |
|---|---:|---|---|
| System architecture | 8 | Workflow APIs, scoped storage and a separately runnable monitor | Fault and recovery tests across API, worker, vector and model boundaries in a reproducible deployment |
| Agentic AI | 7 | Evidence shortlist, targeted exception search and review escalation | Controlled task-completion, evidence recall and cost comparison against a single-step workflow |
| LLM engineering | 8 | Schema-constrained output, input screening and provider admission | Validated multi-provider behavior, independently labeled error analysis and calibrated abstention |
| Code quality | 7 | Separated workflows and regression tests | Smaller ingestion surface, stricter shared interfaces and sustained static analysis |
| Project organization | 8 | Workflow-specific modules, samples and reproducible commands | Deployment and evaluation instructions that reproduce on a fresh host without implicit local state |
| Performance | 7 | 1,800 mixed operations with short documents and real cached embeddings | Tail latency, memory and throughput under long documents and realistic concurrent model traffic |
| Reliability | 8 | Atomic reviews, workload tests and workspace restore | Deployed fault injection, worker restart recovery, and measured restore point and restore time |
| Security | 7 | Role checks, workspace-isolated deployment configuration and scoped model consent | Independent threat-model review, recovery access controls and deployed isolation retest |
| Scalability | 5 | SQLite and process-local model gates | Concurrent deployment tests including worker contention and defined scale limits |
| Testing and evaluation | 9 (provisional) | Automated regression suite, authored fixtures and official ContractNLI adapter | Independent multi-domain cases, full-model comparisons and integration tests using realistic evidence |
| Documentation | 8 | Reproduction steps, operational notes and workflows | Fresh-host walkthrough plus versioned system and evaluation records |
| Innovation | 8 | Evidence drift, regulator links and read-only policy simulation | Comparative evidence that verification and audit workflows improve outcomes over simpler alternatives |
| Real-world usefulness | 9 (provisional) | Monitoring and review-gated remediation linked to source evidence | Practitioner task completion, reviewer agreement and audit-case evidence |
| Portfolio relevance | 8 | Working frontend, demo cases and benchmark outputs | Reproducible deployment plus a concise end-to-end demo with independently checkable results |
| Production readiness | 6 | Local builds and load checks, Compose configuration and manual smoke workflow | Successful clean container run, monitored deploy, backup recovery and availability evidence |

The immediate work targets the AI-evaluation and agentic gaps before adding
more surface features. ContractNLI supplies official train, development and
test splits with independent document-level labels and annotated evidence
spans. It is an NDA benchmark, so applicability to broader compliance
workflows requires separate evaluation.
[ContractNLI paper](https://aclanthology.org/2021.findings-emnlp.164/)
