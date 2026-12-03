# Regulatory change impact

An analyst comparing new and old text often has to answer two questions:
what changed, and where should someone check the internal policy response?
Commercial workflow products already support impact assessment and change tasks.
The focus here is isolating candidate impacts with reproducible excerpts and
leaving the disposition to an authorized reviewer.

Research behind the design:

- [ServiceNow change tasks](https://www.servicenow.com/docs/r/xanadu/governance-risk-compliance/regulatory-change-management-service-portal/regulatory-change-tasks.html) shows how changing requirements become action items across policies and teams.
- [NIST baseline reviewer](https://pages.nist.gov/oscal-tools/demos/csx/baseline-reviewer/) illustrates change monitoring within continuous assessment.
- [ContractNLI](https://aclanthology.org/2021.findings-emnlp.164/) distinguishes contradiction, entailment, and missing evidence. A text match is therefore displayed separately from a human decision.
- [RAGChecker](https://arxiv.org/abs/2408.08067) motivates measuring retrieval separately from generated conclusions.

## Workflow

1. Upload the three synthetic documents from `sample-data/impact-demo/`.
2. In **Change impact**, choose the previous and updated versions and select
   the internal policy. Save the analysis. Reopen it from **Saved reports**.
3. Inspect added, removed, and modified passages. Matching excerpts show
   the extracted line range. Different time limits are review signals.
4. A reviewer or admin records **Mark reviewed** or **Request changes** with
   a note. The decision and audit entry commit together.

## Engineering choices

The service first cancels matching passages independent of order. It pairs a
change only when two passages are each other's clear best match. Ambiguous
pairs remain separate additions and removals. Reranking looks only at the
selected policy texts. When a direct pass returns no results, one bounded
search expands a small vocabulary of policy synonyms. It requires literal
overlap as corroboration, and the interface labels the expanded pass.

This workflow makes zero external model calls, so it is reproducible and
available during a provider outage. A general agent, legal contradiction
classifier, or graph database would need broader labeled evidence to justify
its complexity. Continuous monitoring would also require version feeds and
notification ownership, which this manually initiated workflow does not have.

Reports retain source IDs, extracted text SHA-256 hashes, and cited excerpts.
These snapshots remain after a document is deleted, like audit evidence.
The creator can see their own reports, and reviewers and admins can see the
reports in the trusted workspace. This does not make the shared document
library multi-tenant. Export, retention, and redaction should be addressed
before using confidential policies.

## Limits and evaluation

Maximum eight selected internal policies, 120,000 UTF-8 bytes per document,
160 passages per document, and 40 changed passages. Use blank lines between
clauses. Pairing is lexical, and overlapping wording can still describe
different scopes or exceptions. An empty evidence list means no match was
found in the chosen policy texts.

Deadline checks compare decimal values and convert hours to minutes. Other
units are compared within the same unit because policies may define days,
weeks, months, or years differently.

Run from `backend`:

```bash
python evaluate_impact.py
```

The six synthetic cases measure policy-document selection. On this fixture,
direct matching recovered four of five expected policy links. Bounded expansion
recovered five of five; neither mode returned an unexpected policy. This is a
small development fixture and does not estimate semantic or legal accuracy.
