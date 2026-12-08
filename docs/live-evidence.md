# Live Evidence Verification (read-only GitHub MVP)

API router: `app.api.live_evidence:router`, prefix `/live-evidence`. Authentication uses the existing session/bearer dependency. GET is owner-scoped (reviewer/admin can inspect all). POST requires reviewer/admin and is throttled. No provider writes exist.

## Draft/final contract

- `GET /runs?limit=50&offset=0` → `{ "records": [envelope] }`.
- `GET /runs/{id}` → envelope.
- `POST /collect` → 201 envelope. Body: `{ "repository":"owner/name", "branch":"main", "period_start":"2025-01-01T00:00:00Z", "period_end":"2025-02-01T00:00:00Z", "required_approvals":2 }`.
- `POST /import` → 201 envelope. Same body plus `fixture` as below. Never performs network access. Source is always `imported_unverified`, not verified GitHub.

Envelope: `{id,kind:"live_run",owner,created_at,updated_at,revision,data}`. Data includes server `collected_at`, `scope:{repository,branch}`, `period_start`, `period_end`, `required_approvals`, `source_type` (`github_api` or `imported_unverified`), `coverage_complete`, `checks:[{control_key,status:"pass"|"fail"|"unknown",explanation,evidence_ids:[]}]`, and `evidence:[{id,kind,url,observed_at,...typed facts}]`. Check keys: `branch_required_approvals`, `branch_force_pushes_disabled`, `merged_pr_approvals`. No raw provider payloads or credentials are retained. Records and audit snapshots persist atomically through the shared assurance store.

Fixture schema (all keys typed, unknown keys rejected):

```json
{"observed_at":"2025-02-02T00:00:00Z","coverage_complete":true,"branch":{"required_approving_review_count":2,"allow_force_pushes":false},"pull_requests":[{"number":1,"author":"alice","base_branch":"main","merged_at":"2025-01-15T00:00:00Z","reviews_complete":true,"reviews":[{"id":10,"reviewer":"bob","state":"APPROVED","submitted_at":"2025-01-14T00:00:00Z"}]}]}
```

`branch` may be null; either branch fact may be null (unknown). Reviews states: APPROVED, CHANGES_REQUESTED, COMMENTED, DISMISSED, PENDING. Review submitted_at and PR merged_at may be null (unknown). Missing required fields are rejected on import; missing provider fields yield unknown. `coverage_complete` explicitly attests fixture completeness but cannot establish authenticity.

Limits: repository owner/name only (no URL); branch 1–100 safe ref characters; required approvals integer 1–10; UTC timestamps with explicit Z/+00:00 only, start < end <= server now, period at most 366 days; import at most 100 PRs / 100 reviews per PR, unique PR/review IDs. GitHub uses only fixed HTTPS api.github.com URLs, escaped validated path components, no redirects, no environment proxy use, 3 second socket timeout, 20 second collection deadline checked between reads (an in-flight socket read can add at most 3 seconds), 20 HTTP requests total, 5 pages/list, 30 items/page, 512 KiB/response. Server token only `COMPLIANCE_GITHUB_TOKEN`; never accepted in a request or returned. Absent token records unknown without a network call. All provider failures use generic error categories, not response text.

Period is half-open [start,end). Branch checks are point-in-time observations at collected_at, NOT historical period compliance. Historical merged PR evaluation uses the latest decisive APPROVED or CHANGES_REQUESTED review per reviewer at or before merge, excludes author reviews and reviews after merge/future observations; conflicting duplicate IDs and ambiguous timestamps are unknown. COMMENTED does not revoke an earlier approval or clear a change request, and is not itself approval. DISMISSED/PENDING observations are unknown because the historical decision or dismissal time cannot be established; incomplete review histories also yield unknown, not confident pass/fail. Empty PR coverage is unknown, not a vacuous pass. Any incomplete pagination/permissions/provider coverage yields unknown (including branch checks), with already-collected safe partial evidence retained. Even complete GitHub review lists reflect current provider records: dismissed/deleted/edited review histories and repository visibility cannot be reconstructed. Results verify available point-in-time API evidence, not an attestation of immutable historical events.

Local demo: POST the sample fixture to `/live-evidence/import`; no credentials or network are needed. Imported statuses are deterministic assessments of unverified supplied assertions, never verified GitHub evidence.
