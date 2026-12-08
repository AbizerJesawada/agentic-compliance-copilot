# December 2026 hardening and recovery

This change set prioritizes correctness and operational safety, not new AI claims.
It retains the single-organization workspace boundary and existing public routes.

## Delivered

- Citation verification now evaluates individual source sentences, preserves
  numeric values and equivalent time units, vetoes polarity/modality/qualifier
  mismatches, and rejects an answer containing any unsupported factual sentence.
  Optional NLI cannot override a deterministic critical-fact veto. Exact
  extractive quotations still pass. This remains a conservative heuristic,
  **not** a legal entailment guarantee; false abstentions are possible.
- Dense retrieval and persistent FTS5 retrieval obtain independent bounded
  candidates before fusion. Current indexed registry versions are authoritative;
  superseded, uploaded and deleting sources do not silently enter current answers.
  `/documents/search` and `/documents/search-hybrid` accept `include_history:true`;
  historical matches carry a historical flag and version metadata. See
  [retrieval details/repair](../retrieval-hardening.md).
- Agent evidence is verified passage by passage. Filename words cannot grant
  source authority. Real registry matches remain unclassified; no administrator
  provenance-classification workflow is claimed. Sufficiency is labelled a
  heuristic, not a calibrated probability. Lexical-only affirmative conclusions
  stay `needs_review` in both the agent and baseline; word overlap is not semantic
  proof. Baseline comparison is opt-in.
- Tool calls respect request wait budgets and a four-slot bounded pool. Timed-out
  read-only Python calls may finish in the background: threads cannot be forcibly
  killed. Permanent hangs can exhaust slots; they cannot create unbounded workers.
- Settings load the backend environment before construction and validate limits.
  Production/staging reject weak/missing secrets, demo accounts and HTTP browser
  origins. Docker API and workers share an explicit writable `/workspace/data`.
- Browser authentication uses HttpOnly SameSite cookies, allowed-Origin CSRF
  checks and persisted hashed, revocable sessions. Logout/password replacement
  revoke sessions. Bearer login responses remain for API/MCP compatibility.
  Rate-limit windows are atomic and shared in SQLite, including separate failed
  login IP/account budgets. See [security notes](security-hardening.md).
- Frontend API calls include cookie credentials, deadline/caller cancellation,
  merged headers, and safe errors. A reactive display-only session store avoids
  stale login/401 races and SSR role mismatches. Navigation logout contacts the
  server and reports unconfirmed failures. Loading/error boundaries and clearer
  investigation workflow guidance are included.
- Next.js/React and compatible transitive dependencies were updated. Frontend
  unit, mocked-browser and genuine browser/backend session tests were added to
  CI, alongside existing backend and offline evaluation checks.

## Document operation recovery

Synchronous upload remains the default. The upload UI also offers queued mode:

1. Start `python -m app.document_worker` alongside the native API. Compose starts
   its document worker automatically. Keep frontend/API on the same hostname.
2. POST `/documents/upload?defer_processing=true` returns HTTP 202 and a job ID.
3. GET `/documents/jobs/{id}` reports queued/running/completed/failed status and
   stage. GET `/documents/jobs` lists the most recent 50 visible operations.
4. POST `/documents/jobs/{id}/retry` explicitly retries owner/admin work and
   returns the compatible upload/delete result. The upload UI can reload/retry
   its current job. The list endpoint supports recovering a job after navigation.

The journal persists intent and stages. Raw failed uploads are retained. Text and
chunk artifacts are replaced atomically. Registration is idempotent by saved
upload identity, so a crash after registry commit does not create another version.
A deletion marks its source `deleting` before touching indexes/files; a failed
cleanup remains hidden from retrieval until retry finishes. Manual reindexing
also becomes unsearchable before replacing indexes and can be retried after failure.

Attempt fencing rejects stale worker updates. Per-job SQLite OS locks prevent a
slow old worker and a reclaimed job writing simultaneously; index SQLite locks
serialize API/worker operations across processes. Crash-released locks are on the
same local workspace volume. Timestamp leases recover abandoned running jobs;
automatic recovery stops after three abandoned attempts and exposes an actionable
failure. Failed parser/index operations require explicit retry rather than loops.

There is no distributed transaction across files, SQLite and Chroma. Retry or
index rebuild is the recovery mechanism, not an atomic-commit claim. A crash in
the tiny interval between raw-file save and journal creation can still leave an
orphan. Never indiscriminately delete workspace files: stop API and both workers,
back up the full volume, compare artifacts against registry **and job payloads**,
then inspect suspected orphans. No automatic retention/purge is provided. Job lock
files are intentionally retained; deleting active lock files could split waiters.

## Verification and boundaries

The implementation was checked with the existing Python 3.11 environment and
Node tooling in an isolated Git worktree. Detailed final outcomes are recorded
in the completion report. Tests include real SQLite, FTS5, offline Chroma with
supplied embeddings, process-lock/crash-release tests, replay after registry
commit, failed deletion/index recovery, grounding adversarial cases, cookie CSRF,
revocation and shared throttling. Browser tests distinguish mocked UI transport
from a disposable real FastAPI/Chromium HttpOnly-cookie login/logout scenario.

### Recorded validation (5 December 2026)

- Backend: 158 passed, 3 optional trained-model-artifact tests skipped; 13 subtests passed.
- Frontend: 12 unit tests passed; ESLint and TypeScript/production build passed.
- Chromium: 4 browser tests passed, including a real disposable FastAPI cookie
  session, hidden HttpOnly token, rejected foreign Origin and revoked-token replay.
- npm audit: zero reported vulnerabilities in the final installed lockfile.
- Offline investigation retrieval fixture: adaptive 6/6 expected links, no extra
  links; the direct baseline found 5/6. These are authored development examples.
- The existing standalone lexical semantic classifier still scored only 7/24 on
  its authored held-out split. This is not a score for the new answer verifier;
  it is evidence against treating lexical overlap as semantic proof. Agent and
  baseline lexical-only affirmative conclusions now remain behind human review.
- Concurrent native health/readiness smoke: 200 requests, 8 workers, zero errors,
  p95 63 ms on this host. This is not an ingestion/model workload benchmark.
- Compose configuration validation passed. Docker runtime/build was not tested:
  the Docker Desktop Linux engine pipe was absent (daemon not running).

### Re-verified (8 December 2026)

- Backend: 262 unittest tests passed (4 skipped on Linux CI where trained
  artifacts are absent) and 19 retention/backup pytest tests passed.
- Frontend: 20 unit tests passed; ESLint and production build clean (18 routes).
- CI: jobs pin `ubuntu-24.04`; the moving `ubuntu-latest` tag now resolves to
  Ubuntu 26.04, which Playwright 1.58 does not support. The retention pytest
  suite is installed from `requirements-dev.txt` and runs as a separate step.
- Chromium: 17 browser scenarios passed against a disposable real FastAPI
  backend, including cookie login/logout revocation, all five assurance tabs,
  public fragment handling and request races.
- Docker assurance smoke: 9 checks passed on a fresh disposable Compose project
  (API 2.1.0); its containers and volume were removed afterwards. The same
  manual workflow passed 9/9 on a clean GitHub-hosted Ubuntu 24.04 runner
  (run `48099138103`).
- Local HTTPS pilot: passed scoped-CA verification, security headers, production
  docs suppression, secure cookies, Origin CSRF and logout.
- Recovery rehearsal: 12 files in a 472,126-byte encrypted archive; wrong key
  rejected; fresh-volume restore; audited session/grant reset; retention dry run
  and confirmed apply; 16.98 s restore/restart observation.
- npm audit: zero production vulnerabilities; `pip check` clean.

These are records from this Windows host. No live provider, credential-backed
GitHub integration, or independent model-quality evaluation was performed.

The Docker configuration can be statically validated without starting a stack:

```powershell
$env:COMPLIANCE_BACKEND_ENV_FILE="backend/.env.example"
docker compose config --quiet
```

A successful container build/runtime smoke still requires a running Docker
engine; the manual `Docker runtime smoke` workflow runs it, including on a
clean GitHub-hosted Ubuntu 24.04 runner. No public HTTPS installation, real OCR
deployment, load certification, independent legal review, or live Gemini/Ollama
quality evaluation is claimed by these changes. Held-out
semantic/model quality and confidence calibration remain research work, not
something more unit tests alone can establish. Python transitive dependencies
remain resolved from pinned direct requirements rather than a universal lock.
SQLite is a local-volume solution, not a cross-host database/limiter. Upstream
body limits, HTTPS termination, backups, retention, encryption at rest and an
organization-specific threat review remain deployment responsibilities.
