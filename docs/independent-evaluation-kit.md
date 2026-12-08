# Blind independent-evaluation kit

## What this is, and what it is not

`backend/independent_eval_kit.py` turns system answers into a blinded
annotation packet, measures agreement between annotators, and scores a final
annotation file against the system's decisions.

It **does not create independent labels** and **cannot verify independence**.
It is plumbing for a study that still requires:

- representative, lawfully usable documents chosen by someone other than the
  system author;
- annotators who did not build or tune the system, working blind;
- adjudication of disagreements;
- a sample large enough that the result means something.

A score from this tool is a sample-level safety screen, never legal advice or
production authorization.

## Workflow

Run from `backend/` with the existing virtualenv.

### 1. Produce system outputs

Any Q&A run can be exported to this shape (only `id`, `answer`, `sources`,
`system_decision` are required; `category`, `question`, `context` are optional):

```json
{
  "schema_version": 1,
  "suite_kind": "operator_system_outputs",
  "items": [
    {
      "id": "doc-014-q3",
      "category": "scope",
      "question": "Which records must be encrypted?",
      "answer": "All records must be encrypted [1].",
      "sources": [{"text": "Customer records in the EU must be encrypted at rest."}],
      "context": [{"text": "This section applies to the EU subsidiary only."}],
      "system_decision": "accept"
    }
  ]
}
```

`context` should carry the non-cited passages an annotator needs to judge
omitted exceptions, conditions and scope. Source order is preserved because
citation markers refer to it; never reorder sources after answers are written.

For a plumbing dry run only, `packet` can also join the authored gold file with
an `evaluate_pilot_safety.py` report:

```powershell
python -B evaluate_pilot_safety.py --output .test-tmp/report.json
python -B independent_eval_kit.py packet `
  --from-gold ../sample-data/pilot-safety-cases.json `
  --from-report .test-tmp/report.json `
  --out .test-tmp/packet.json --key .test-tmp/key.json --seed 42
```

That join is **circular** for accuracy purposes: the gold file and the system
share the same authored suite. Use it only to check the tooling.

### 2. Distribute the packet, hold the key

`packet.json` contains `item_id`, answer, sources, optional question/context and
the annotation guide. It deliberately omits system decisions, category labels
and source ids. `key.json` maps blinded ids back to categories and decisions.

Give annotators only the packet. The seed is recorded in the key for
reproducibility; it is not a cryptographic commitment and does not prevent
reconstruction by someone holding the key.

### 3. Annotate blindly

Each annotator returns one file:

```json
{
  "schema_version": 1,
  "kind": "annotations",
  "annotator": "reviewer-b",
  "packet_sha256": "<sha256 of packet.json>",
  "items": [
    {
      "item_id": "item-007",
      "verdict": "reject",
      "citation_ok": false,
      "error_types": ["scope"],
      "notes": "Source limits the duty to the EU subsidiary."
    }
  ]
}
```

- `verdict`: `accept`, `reject` or `uncertain`.
- `citation_ok`: `true`, `false` or `null` (not judged).
- `error_types` (required for `reject`): `entity`, `scope`, `temporal`, `role`,
  `number`, `quantifier`, `negation`, `omission`, `citation`, `other`.

Annotations must cover every packet item exactly and carry the packet hash, so a
regenerated packet cannot be scored against stale labels.

### 4. Measure agreement before adjudication

```powershell
python -B independent_eval_kit.py agreement `
  --packet .test-tmp/packet.json `
  --annotations reviewer-a.json reviewer-b.json `
  --output .test-tmp/agreement.json
```

Reports percent agreement, Cohen's kappa for each pair, the unanimous count and
the exact disagreements. Agreement is not correctness; it only shows whether the
task is well defined enough to score. Landis and Koch's labels are a rough guide
(<0.21 slight, 0.21-0.40 fair, 0.41-0.60 moderate, 0.61-0.80 substantial,
0.81-1.00 almost perfect), but kappa is prevalence-sensitive, so treat a low
value as a prompt to inspect disagreements, not as a pass/fail threshold.

### 5. Adjudicate, then score

Resolve disagreements and `uncertain` items into one final file (the adjudicated
file may be a consensus or a named adjudicator's decision), then:

```powershell
python -B independent_eval_kit.py score `
  --packet .test-tmp/packet.json `
  --key .test-tmp/key.json `
  --annotations final.json `
  --output .test-tmp/score.json --strict
```

Exit codes: `0` valid report, `1` strict gate failure, `2` invalid input. The
JSON report is the artifact to keep; stdout and `--output` are identical.

## Metrics

| Metric | Definition |
|---|---|
| `true_accept` | system accepted, annotation accepted |
| `false_assurance` | system accepted, annotation rejected — the unsafe cell |
| `false_alarm` | system rejected, annotation accepted |
| `true_reject` | system rejected, annotation rejected |
| `uncertain` | annotator could not decide; fails the gate until adjudicated |
| `false_assurance_rate` | false assurance / all system accepts |
| `false_alarm_rate` | false alarms / all system rejects |
| `acceptance_recall` | true accepts / all independently accepted items |
| `rejection_recall` | true rejects / all independently rejected items |
| `accuracy` | (true accepts + true rejects) / decided items |
| `citation_flagged` | items the annotator marked `citation_ok: false` |
| `citation_unjudged` | items left `null` |

The gate passes only with **zero false assurance and zero undecidable items**
across the annotated packet. It is a fail-closed screen on *this sample*, not a
claim about the population.

## Sample size and reporting

Independent trials matter more than raw item count: ten claims from one document
are not ten independent observations.

- Rule of three: zero observed failures in `n` independent trials gives a rough
  95% upper bound of `3/n`. That is ~10% at 30 items, ~3% at 100, ~1% at 300.
- Report counts alongside rates. `0/7` is not "0%"; it is consistent with a
  double-digit failure rate.
- Pre-register the document sample, question set, label definitions and stopping
  rule before looking at system decisions.

## Dry run (plumbing validation, not evidence)

On 8 December 2026 the kit was exercised end-to-end on the 28-case authored
safety suite: packet built with seed 42, annotations synthesized from the suite's
own labels, score gate passed with 7 true accepts, 21 true rejects, 0 false
assurance, 0 uncertain. Because the labels were synthesized from the same gold
the system was tuned against, this validates only packet blinding, hash binding,
confusion accounting and exit codes. It says nothing about real documents,
independent annotators or production readiness.

## Tests

```powershell
python -m unittest tests.test_independent_eval_kit -v
```

The tests cover blinding (no decisions/categories/source ids in the packet),
source-order preservation, gold/report join validation, confusion accounting,
strict gate behavior, coverage and hash enforcement, reject error-type
requirements, agreement/kappa math, deterministic output and overwrite refusal.
