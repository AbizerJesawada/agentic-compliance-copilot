# Evidence investigations

An audit team may have a policy that requires offboarding within 24 hours, an
export that appears to confirm timely offboarding, and a ticket that records a
late case. The investigation assembles those sources around one claim and a
specific review period. NIST OSCAL distinguishes observations, findings, and
risk dispositions. Vanta's audit workflow tracks evidence review and notes that
the audit period affects eligibility. ContractNLI and ALCE motivate measuring
semantic support and citation quality separately from retrieval.

- [NIST OSCAL assessment results](https://pages.nist.gov/OSCAL/documentation/schema/assessment-results-layer/assessment-results/)
- [Vanta audit evidence](https://help.vanta.com/en/articles/11345427-audit-evidence)
- [ContractNLI](https://aclanthology.org/2021.findings-emnlp.164/)
- [ALCE](https://aclanthology.org/2023.emnlp-main.398/)

## Demo

1. Upload the three files below in **Upload**.
2. Open **Investigations** and enter “All terminated accounts were disabled within 24 hours.”
3. Set April 1 through June 30, 2026 as the review period. Select the files
   and enter their observation dates from this table.

| File | Observation date |
|---|---|
| offboarding-export.txt | 2026-06-30 |
| offboarding-exception.txt | 2026-06-16 |
| offboarding-policy.txt | 2026-04-01 |

4. Run locally to inspect the exact passages. Enable Gemini for a second run if
   source sharing is approved and a model key is configured. The synthetic
   fixture expects conflicting evidence, and the automated test simulates those
   semantic labels. Compare this expectation with the result of a live run.
5. Reopen the saved investigation as a reviewer and record a decision with a
   note. Download its JSON and check the corresponding audit event.

## Engineering and limits

- Each run searches up to eight explicitly selected extracted documents of up
  to 120,000 UTF-8 bytes each. Ranking combines literal terms and bounded
  vocabulary expansion, reserves room for relevant exception language and
  evidence outside the period, and caps the model context at eight excerpts.
- Observation dates are supplied by a person. Undated and out-of-period
  excerpts are displayed separately and excluded from the aggregate semantic
  finding. Provide the actual observation date when known.
- The model receives the claim, review period, observation dates and shortlisted excerpts after explicit
  opt-in. The service requires one structured relation for every supplied ID.
  It assembles excerpts and line ranges from the source, with JSON input
  delimiters, input screening, and no model-accessible execution tools.
  Invalid or unavailable assessments leave the excerpts available for review.
- Policy text and claim scope are addressed in the assessment instructions.
  The classifier can still misjudge scope, exceptions, or proof of execution.
  The finding is preliminary. The reviewer determines the disposition.
- The creator and workspace reviewers can reopen and export snapshots. Source
  text hashes refer to extracted text. Review and audit persistence share a
  transaction. The retained excerpts remain readable after a source is deleted.

## Evaluation

From the backend directory, run `python evaluate_investigations.py`. This
compares direct and adaptive retrieval on six synthetic cases and reports
precision, recall, and specific misses. Add `--live` to send the synthetic
cases to Gemini and collect finding accuracy, response status and relation
confusion. Treat the bundled set as a development fixture. It is too small
to estimate generalization or assert live semantic accuracy.
