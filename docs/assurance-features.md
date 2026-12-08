# Operational assurance workspace — five features

Version 2.1 adds `/assurance`, a guided workspace for five evidence-driven
workflows. It extends the existing document/review platform rather than adding
another unconstrained AI chat. Each workflow uses explicit inputs, permissions,
recorded snapshots and conservative unknown states. No live credentials are
required to try the synthetic examples.

## Features and real-world use

| Workflow | Problem addressed | Implemented scope |
|---|---|---|
| Live evidence verification | Written policies do not prove operational controls work. | Read-only GitHub connector plus explicit unverified import; required approval configuration, force-push configuration and available pre-merge review checks. |
| Exception expiry manager | Temporary risk exceptions get forgotten. | Compensation evidence, exact scope/control, independent approval, expiry warnings, fresh renewal proposals and irreversible recorded revocation. |
| Historical compliance replay | Today's policy/evidence can misrepresent the past. | Explicit effective policy timeline, separate knowledge cutoff, append-only fact revisions, conflict detection and unknown historical gaps. |
| Privacy-safe auditor room | Evidence sharing reveals unrelated sensitive material. | Exact excerpt selection, manual literal redactions/preview, independent publication, frozen public whitelist, expiring/revocable/view-capped access. |
| Vendor promise tracker | Contractual commitments are not checked against delivery records. | Independently approved elapsed-hour or fixed-date metrics, strict dated CSV observations, per-event decisions and provenance. |

Provider coverage is a **GitHub MVP**, not Jira/AWS/Azure connectors. Vendor events
are uploaded CSVs, not an automatic ticket-system integration. Neither imported
fixtures nor CSVs are independently authenticated. Exception expiry is flagged
in the UI/API; external email/push notifications are not claimed.

## Start and roles

Use the existing native startup or Compose deployment. Visit `/assurance` through
**Assurance workspace** in navigation. Keep browser/API on the same hostname for
cookie sessions. A production Internet-facing installation still needs HTTPS,
private storage, retention controls and an organization-specific threat review.

Use separate analyst and reviewer accounts, created through the existing CLI:

```powershell
# From backend with the existing virtualenv activated; each command prompts.
python -m app.create_user analyst_user analyst
python -m app.create_user reviewer_user reviewer
```

There are no built-in accounts. The maker cannot approve their own exception or
vendor commitment, nor publish their own auditor package—even as admin. Reviewers
can inspect workspace records; analysts see only their own operational records.
Uploaded documents retain the existing shared-workspace corpus boundary. Public
room recipients receive only approved redacted items, never workspace access.

## Try each workflow

1. **Live evidence:** select Demo/imported unverified fixture. Use repository
   `example/demo`, branch `main`, period `2025-01-01T00:00:00Z` to
   `2025-02-01T00:00:00Z`, approvals 2; paste only the `fixture` member from
   `sample-data/live-evidence-demo.json` into the fixture textarea. To collect
   actual GitHub evidence, configure `COMPLIANCE_GITHUB_TOKEN` server-side with
   minimum read permissions for explicitly approved repositories. Never paste
   credentials into the browser or chat. Missing/forbidden/truncated evidence is
   unknown. No GitHub write method or arbitrary remote-host fetch exists.
2. **Exceptions:** upload a source containing the compensation procedure, then
   propose a control key, exact scope, reason, compensation quote and UTC dates.
   A different reviewer approves/rejects; expired requests cannot be approved.
   Renewal is a new independently reviewed proposal, not a quiet date change.
3. **Historical replay:** a reviewer registers a document/version with explicit
   policy series and effective dates. Choose an as-of date and optional aware
   known-at timestamp. Exact scope matching supports either strings or a GitHub
   repository/branch mapping. Later knowledge cannot leak into an earlier cutoff.
   Overlaps are ambiguous. Whole-window failures are not projected onto arbitrary
   contained days; the UI uses normalized day checks, not raw source aggregates.
4. **Auditor room:** choose an exact source quote and literal redactions; inspect
   the preview. A different reviewer freezes/publishes it for 1–168 hours and
   1–1000 views. Copy the generated link intentionally; its secret is returned
   only once and uses a URL fragment, never query parameters. The recipient page
   removes the fragment before fetching with cookie-free bearer authorization.
   Revocation stops future access but cannot recall copies. The label is
   **manual redaction approved**, not automatic PII/privacy certification.
5. **Vendor promises:** upload `sample-data/vendor-contract-demo.txt` and
   `sample-data/vendor-events-demo.csv`. Propose the exact first quote as a
   four-hour response commitment; a different reviewer approves. Evaluate
   2026-11-01 through 2026-11-30. Expect one supplied-event pass and two failures.
   If all supplied rows pass, the overall result still remains unknown because
   completeness/authenticity is not independently proven. UTC elapsed hours are
   not business hours, holidays or severity-dependent clocks.

Detailed schemas and limits: [live evidence](live-evidence.md),
[exceptions/replay](exceptions-replay.md), [auditor room](auditor-room.md),
[vendor promises](vendor-promises.md).

## Data and security design

The shared assurance store records owner, kind, revision and immutable event
snapshots in SQLite. Accepted mutations and audit entries share a transaction.
Expected revisions reject stale decisions. Document snapshots validate exact
quotes and carry SHA-256 provenance without returning filesystem paths. Historical
replay uses recorded events, not mutable current documents. Deleted sources do
not change existing snapshots. Existing data is not replaced or reimported.

Auditor secrets are cryptographically random, returned once, and stored only as
hashes in dedicated access state. The public response is a strict whitelist of
neutral evidence titles, approved redacted plain text and quote digests. View caps
are consumed atomically; expiry, revocation and anonymous throttling are enforced
server-side. Hashes identify inputs, not the truthfulness or legal sufficiency of
those inputs. No external sharing is performed automatically.

## Verification recorded on 5 December 2026

- Isolated native backend suite: **198 passed**, three optional trained-artifact
  tests skipped, 17 subtests passed. The existing artifacts remain in the original
  project and are not copied into the isolated worktree.
- Frontend: **19 unit tests passed**; ESLint and TypeScript checks passed.
- Chromium: **13 browser scenarios passed**, including all five tabs, role and
  revision handling, cancellation, redacted previews, inert public text,
  fragment removal/no token persistence and real backend cookie revocation.
- Docker: fresh CPU-based Python/Node images built successfully; non-root backend,
  monitor/document workers and frontend started in a separate disposable project.
  Nine smoke checks passed: readiness/cookie auth, registered source upload,
  independently approved vendor evaluation, exception approval, policy/replay,
  unverified live fixture checks, public room redaction/revocation, frontend
  routes and logout. The temporary containers/volume were removed afterwards.
- Docker smoke deliberately used offline model mode with no downloaded weights;
  it validates the application/new workflows, **not fresh-container embedding
  indexing or model quality**. No Gemini/Ollama calls or credential-backed GitHub
  requests were made. Real provider access remains a separate authorized check.

Reproduce the isolated Docker test from the repository root with Docker running
and the backend virtualenv interpreter (it needs HTTPX):

```powershell
backend/.venv/Scripts/python.exe -B backend/scripts/docker_assurance_smoke.py
```

It uses loopback ports 8037/3037, synthetic inputs, temporary credentials and a
random Compose project/volume; it refuses an existing project collision, never
loads the original environment, and removes only its own resources. Logs and
safe results are under ignored `.docker-smoke-*` directories. Do not share their
environment files. Public base images/build caches remain. The manual Docker
runtime smoke GitHub workflow now runs this same synthetic test and uploads only
logs/results, never environment files. Local browser tests use separate default
ports 3019/8019 so an existing application on 3000/8000 is not touched.

Rebuild/restart an existing deployment after integrating source changes to see
`/assurance`; the disposable smoke stack does not upgrade a running user stack.
These features remain human-supervised operational aids, not certification,
automated legal advice, identity-verified external sharing or a public multi-tenant
customer-data service.
