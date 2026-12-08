# Exception expiry manager and historical compliance replay

## Contracts and permissions

Both APIs require the existing authenticated current user. Objects use the shared envelope:

```json
{"id":"uuid","kind":"exception","owner":"alice","revision":1,"created_at":"UTC timestamp","updated_at":"UTC timestamp","data":{}}
```

List endpoints return `{ "records": [...] }`; `limit` (1–100, default 50) and `offset` paginate them. Owners see only their own objects; reviewer/admin users see workspace objects. Policy timeline listing and creation require reviewer/admin. Replay event visibility uses the same owner/reviewer rule, **not** the privileges of the source creator or report creator. An analyst lacking permission to a policy gets unknown policy state, not a leaked policy.

`scope` is either a nonblank exact string or a nonempty mapping of string keys to string values (at most 12 entries). No wildcard, hierarchical, case-folded, substring, or partial mapping matching is performed. For GitHub evidence use the exact mapping `{"repository":"org/repo","branch":"main"}`. A string `"org/repo"` does not match that mapping.

All timestamps normalize to UTC. Dates are explicit UTC calendar dates; no effective dates are inferred from document upload times.

## Exceptions

- `GET /exceptions` and `GET /exceptions/{id}`.
- `POST /exceptions` creates a proposal (201):

```json
{
  "control_key": "merged_pr_approvals",
  "scope": {"repository":"org/repo","branch":"main"},
  "reason": "Time-limited migration",
  "compensating_control": "Independent daily review",
  "source_document_id": "registered-document-id",
  "source_quote": "Independent daily review is required.",
  "valid_from": "2026-12-05",
  "expires_on": "2026-12-20",
  "renews_exception_id": null
}
```

`valid_from` and `expires_on` are inclusive. Lifetime is 1–365 UTC calendar days, including both endpoints. An already expired proposal is rejected. Compensation quotes must match registered extracted document text exactly. The immutable `source` snapshot contains document identity/version, exact quote text, and SHA-256 of the complete extracted document bytes. Missing/empty/oversized sources and mismatching quotes fail closed.

- `POST /exceptions/{id}/approve`, `/reject`, `/revoke` accept `{ "expected_revision": 1, "note": "Independent review rationale" }`.
- Only reviewer/admin can decide. The maker **cannot approve, reject, or revoke their own proposal**, including an admin. Empty notes are rejected.
- Approval/rejection requires `pending_review`; revocation requires `approved`. Stale revisions and invalid transitions return 409. Expired proposals cannot be approved.
- Stored status is `pending_review`, `approved`, `rejected`, or `revoked`. Responses additionally derive `data.derived_state`: approved records become `scheduled` before their start, `expiring` within 30 days of their inclusive expiry, and `expired` after expiry. Reading never mutates a record or invents an expiry revision.
- No date-edit/update route exists. Renew by creating a fresh proposal with `renews_exception_id`, preserving the old record. A renewal must link the caller's previously approved/revoked exception with the exact same control and scope; it requires fresh independent approval.
- Data preserves `approved_at`, `revoked_at`, reviewer notes, compensation and source snapshots. Every accepted mutation writes record, append-only revision event, and audit entry in one transaction. Audit failure rolls back all three.

An exception is scoped risk acceptance, **not proof of compliance**. Historical coverage is labeled `covered_by_exception` only for its exact control/scope and approved effective days. Approval never retrospectively covers days preceding its UTC approval date. Revocation terminates coverage on its UTC date. Date-granularity intentionally cannot certify a partial-day interval; exception expiry ends after its inclusive expiry date.

## Policy timeline

- Reviewer/admin `GET /compliance-replay/policies`.
- Reviewer/admin `POST /compliance-replay/policies` (201):

```json
{
  "document_id": "registered-document-id",
  "document_version": 2,
  "series_key": "security-policy",
  "scope": {"repository":"org/repo","branch":"main"},
  "valid_from": "2026-01-01",
  "valid_until": "2027-01-01"
}
```

The effective interval is `[valid_from, valid_until)`; omitted/null end means open-ended. Version must match the registered document. The complete bounded extracted text (not a silently truncated excerpt), identity/version and content SHA-256 are snapshotted. Timeline records are immutable. Overlaps within one policy series and exact scope are allowed to be recorded but make replay **ambiguous**, never select a convenient winner. Distinct series represent separate policies, not competing versions. Registration is an explicit reviewer assertion of dates, not an inferred legal effective-date determination.

## Historical replay

- `POST /compliance-replay` (201):

```json
{
  "as_of": "2026-12-05",
  "known_at": "2026-12-05T12:00:00Z",
  "scope": {"repository":"org/repo","branch":"main"}
}
```

- `GET /compliance-replay` lists saved reports; `GET /compliance-replay/{id}` reads a saved report with owner/reviewer access.
- `as_of` is a historical UTC date, not future. Optional `known_at` must be timezone-aware and no later than server now; omission uses server now. Offset timestamps normalize to UTC.
- Bitemporal reconstruction selects the latest event revision **recorded at or before `known_at`**, then evaluates effective intervals against `as_of`. It never joins mutable current records or reopens source documents. Later approvals, revocations, policy registrations, or other revisions cannot leak across the cutoff. A backdated policy registered later is unknown at an earlier knowledge cutoff. Facts without historical events are unknown.
- Snapshots survive source document deletion. Saved reports are immutable shared `replay_report` records with their own atomic audit/event and immutable copied fact snapshots.

Report `data` contains `as_of`, normalized `known_at`, exact `scope`, `status`, `policy_state`, `policies`, `policy_conflicts`, `exceptions`, `source_states`, and `limitations`. Historical fact entries include `id`, `kind`, `owner`, `revision`, `sequence`, `recorded_at`, action/actor and snapshotted `data`. Exception entries additionally contain `coverage_state: covered_by_exception|not_covered`. Compensation and original source remain in each exception snapshot.

Overall `status` is `ambiguous` for overlapping policy versions, otherwise conservatively `unknown`: the API does not silently certify compliance from policy presence or an exception. `policy_state` distinguishes `known`, `unknown`, and `ambiguous`. Missing policy, evidence, known historical record, scope match, or explicit time coverage remains unknown.

### Live run and vendor observation limits

Replay includes latest known events of kinds `live_run` and `vendor_evaluation`, only for exact scope. A replay date requires the source interval to cover the **whole UTC day**. Live intervals are aware timestamp half-open `[period_start, period_end)`; vendor date intervals are explicitly inclusive calendar dates.

Source aggregate intervals must equal the requested day before any aggregate pass/fail is projected onto that day: a January-wide failure caused on January 30 is not attributed to January 2. Broader matching intervals return normalized `state` and `checks` as unknown. The `data` field remains the original immutable source snapshot for provenance, explicitly marked `data_semantics: original_source_snapshot_not_day_verdict`; consumers must use top-level normalized `checks` and `state` for the requested date, never raw aggregate fields or rows. Live `github_api` runs require `coverage_complete=true` before period PR check states are retained. `merged_pr_approvals` may retain its historical source state; branch configuration checks (`branch_required_approvals`, `branch_force_pushes_disabled`) always become unknown historically because a point-in-time observation cannot prove a whole period. Imported/unverified live runs remain unknown. Vendor imported passing rows never establish period completeness: preserve observational source data and checks without certifying the entire period. Missing kinds get explicit unknown placeholders. `source_states_only` denotes preserved observations, **not compliant**.

## Verification

Run from the backend directory using the existing virtualenv interpreter:

```powershell
& 'C:\Projects\agentic-compliance-copilot\backend\.venv\Scripts\python.exe' -B -m unittest tests.test_exceptions_replay -v
```

The isolated suite covers anonymous access, owner/reviewer visibility, maker-checker including admin, expired approvals, expiry derivation, renewal, rejection/revocation, optimistic conflicts, transaction rollback on audit failure, revision history, timezone cutoff validation, hindsight prevention, late backdated policies, overlapping policies, deleted source snapshots, exact scope, and point-in-time versus period evidence. A regression uses the real SQLite-backed document registry to verify that source snapshot acquisition occurs before the assurance write transaction, avoiding nested `BEGIN IMMEDIATE` locks. No provider, model, live network, or package installation is required.
