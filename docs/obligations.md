# Obligation graph and evidence test compiler

The obligation graph turns policy and contract text into a register an auditor
can work from. It is deterministic: the same input always produces the same
obligations, conflicts, and tests, which is what makes the output reviewable.

## Pipeline

```
documents ──▶ extract_obligations ──▶ detect_conflicts ──▶ compile_evidence_tests ──▶ report
                    │                        │                        │
              typed obligations        typed conflicts          test per obligation
```

1. **Extraction** (`app/obligations/extract.py`) splits text into sentences,
   finds deontic cues, and fills a typed `Obligation`:

   - `modality`: `mandatory` ("shall", "must"), `prohibited` ("must not",
     "shall not"), `permissive` ("may"), `recommended` ("should").
   - `actor`: the noun phrase before the modal verb.
   - `action` and `object`: the verb phrase and its object, with the object
     cleaned of trailing conditions.
   - `deadline`, `deadline_value`, `deadline_unit`, `deadline_hours`: parsed
     durations normalised to hours.
   - `condition`, `exception`, `scope`: explicit clauses such as "unless",
     "except", "only in the EU".
   - `quote`, `start_line`, `end_line`: provenance back to the source.
   - `confidence`: cue strength, phrase completeness, and parse ambiguity.
   - `needs_review`: set when the parse is structurally weak.

2. **Conflicts** (`app/obligations/conflicts.py`) block candidate pairs by
   canonical action and object overlap, then apply:

   - **deadline**: same action, different normalised time limits.
   - **modality**: one obligation prohibits what another requires or permits.
   - **scope**: incompatible jurisdiction or applicability statements.
   - **semantic** (optional): cross-encoder NLI contradiction in either
     direction, enabled with `use_nli=true` or `COMPLIANCE_NLI=1`.

   Severity and confidence are explicit; semantic conflicts carry the NLI
   probabilities that produced them.

3. **Evidence tests** (`app/obligations/evidence_tests.py`) choose a test type
   from the obligation shape (document inspection, configuration review, sample
   testing, observation, attestation, reperformance), then write the procedure,
   the evidence to request, and acceptance criteria. Priority follows modality
   and deadline tightness; frequency follows whether the obligation is
   recurring.

## API

| Method | Path | Notes |
|---|---|---|
| `POST` | `/obligations/analyze` | `{document_ids, use_nli}` → `201` report |
| `GET` | `/obligations` | Owner-scoped list; reviewers and admins see all |
| `GET` | `/obligations/{id}` | Full report with analysis |
| `POST` | `/obligations/{id}/review` | Reviewer/admin only; `accepted` or `changes_requested` |
| `GET` | `/obligations/{id}/export?format=csv\|json` | Audit export |

Reports persist in `obligation_reports`. Review decisions are idempotent per
report: a second decision returns `409`, and every analysis and review writes an
audit event in the same transaction.

## Frontend

`/obligations` lets you select up to 12 documents, optionally enable NLI, then
inspect summary statistics, conflicts with both source quotes, a filterable
obligation register with per-obligation evidence tests, and the reviewer form.
CSV and JSON exports are one click away.

## Known limits

- Extraction is rule-based. Unusual syntax, long enumerations, or implicit
  actors can produce `needs_review` obligations rather than confident ones.
- Conflict precision is benchmarked on five labelled sets; the clean unseen v5
  run found 3/3 conflicts with no false positives. The rules are still
  deterministic, so treat the conflict list as candidates for review, not as a
  verdict. See [Evaluation](evaluation.md).
- Deadlines are normalised to hours; calendar expressions ("end of quarter")
  are captured as text without a numeric value.
