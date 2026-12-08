# Vendor Promise Tracker

A reviewer-approved typed commitment is checked deterministically against an
explicit uploaded CSV event export. AI does not infer or approve the deadline.
Results describe supplied records, not independently certified vendor compliance.

## Workflow and API

All routes require the existing cookie/bearer authentication. Analysts see their
own promises/evaluations; reviewers/admins can inspect the workspace. Mutations
are throttled. Every write commits its audit entry and immutable event snapshot
in the same SQLite transaction. Envelopes contain id, kind, owner, revision,
created_at, updated_at, data; lists return `{ "records": [...] }`.

1. Upload a contract/policy and a CSV through Documents/Upload.
2. POST `/vendor-promises` with `vendor_name`, `title`, exact `scope`,
   `contract_document_id`, `contract_quote`, and either:
   - `metric:"response_hours"`, positive finite `threshold_hours` (at most 8760),
   - `metric:"resolution_hours"`, positive finite `threshold_hours`, or
   - `metric:"delivery_date"`, timezone-aware ISO `due_at` and no threshold.
3. The exact source quote and source version/SHA-256 are frozen. The encoded
   metric remains a human interpretation; matching a quote is not entailment.
4. A **different** reviewer/admin POSTs `/{id}/review` with `decision` approved
   or rejected, a note, and `expected_revision`. Selfapproval (even admin) and
   stale/duplicate decisions are rejected. No silent approved-promise edits.
5. POST `/{id}/evaluate` with `evidence_document_id`, `period_start`, `period_end`.
   The ordered, non-future review period is at most 367 calendar days, inclusive
   UTC dates. Evaluations persist as `vendor_evaluation` records.
6. GET `/vendor-promises`, `/vendor-promises/{id}`, `/vendor-promises/evaluations`
   and `/vendor-promises/evaluations/{id}` reopen records. Assurance UI exposes
   creation, review and evaluation forms.

`scope` is an exact label (for example `vendor:synthetic/support`), not a wildcard.
Its control reference is `vendor:<promise UUID>`, also usable by the exception
manager. A historical replay preserves the original evaluation period and does
not pretend a whole-window aggregate proves any arbitrary day inside it.

## CSV contract and decisions

UTF-8/UTF-8-BOM CSV, at most 256,000 raw bytes and 500 events. Unique headers
include `event_id`, `opened_at` and the metric column (`responded_at`,
`resolved_at`, or `delivered_at`). Only these five header names are accepted.
Event IDs are unique ASCII letters/numbers with ._:/-; no notes/secrets columns.
Times require an explicit timezone and are normalized to UTC. Future events,
responses preceding opening, duplicate IDs, malformed rows and oversized exports
are rejected, not discarded. Readable extracted source also has a 120,000-byte
assurance limit.

Events enter the period by their `opened_at`. An observed completion at/before
the encoded deadline passes that row; later completion fails it. Missing
completion fails the supplied row only once its deadline has elapsed within the
review cutoff; otherwise it is unknown. A later completion outside the requested
period cannot retrospectively satisfy the period. Boundaries use [start 00:00,
end+1 day 00:00), and only UTC **elapsed hours** are supported—not business hours,
holidays, paused ticket clocks, severity-dependent SLAs or penalty calculations.

Per-row decisions and totals are visible. A supplied breach yields overall
`fail` in that export. Otherwise overall remains `unknown`, even when every
observed row passes: the application cannot verify the export's completeness or
authenticity. `coverage_complete:false` and `source_type:imported_unverified`
remain explicit. Empty/out-of-period populations cannot produce a blanket pass.
Raw CSV and extracted-text SHA-256 identify the exact inputs; they are not a
cryptographic attestation that the supplier provided truthful records.

## Reproducible synthetic demo

Upload `sample-data/vendor-contract-demo.txt` and
`sample-data/vendor-events-demo.csv`. Propose a four-hour response promise using
its exact first obligation quote; have a separate reviewer approve it. Evaluate
2026-11-01 through 2026-11-30. Expect one observed pass and two observed failures
(one seven-hour response, one missing response after the elapsed deadline).
No provider credentials or external model calls are needed.
