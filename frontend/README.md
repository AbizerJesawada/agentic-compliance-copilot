# Compliance Copilot frontend

Run the backend and configure the frontend API URL as described in the
[root quick start](../README.md). In this directory, install the pinned
dependencies with `npm ci` and start local development with `npm run dev`.

Use Node.js 24+. After a fresh `npm ci`, run `npm test`, `npm run lint` and
`npm run build` before shipping changes. Unit and real local-HTTP transport tests
use Node's built-in test runner plus the existing TypeScript compiler; no test
framework is needed. `--test-isolation=none` avoids subprocess-pipe restrictions
in confined Windows environments.

## Session and request behavior

The browser authenticates using the API's HttpOnly session cookie. All requests
include credentials; returned legacy bearer tokens are never stored or sent.
Legacy `cc_token` storage is cleared on login/logout. `cc_user` is a validated,
reactive display hint only, not an authorization decision. `/documents/auth/me`
refreshes it on app mount; the API enforces all permissions. A failed logout
clears display hints but explicitly warns that server revocation was not confirmed.

Use the same hostname for the frontend and API (for example `127.0.0.1` for both,
not `localhost` for one). Configure the backend CORS/allowed origins to match the
frontend origin exactly. Cross-site deployments need an appropriate cookie and
CSRF deployment design; the default SameSite=Lax cookie is intended for same-site
hosting. Unsafe requests rely on browser Origin validation on the backend.

Requests accept `signal` and optional `timeoutMs` (default 120 seconds; health
checks 10 seconds). Navigation and explicit cancellation abort agent request
waiting; this is **not** rollback of server work already started. Check saved
runs before retrying. Network/deadline errors remain visible and retryable.

Evidence agent is exploratory corpus-wide, adaptive research. Evidence
investigations use selected sources and a review period for human decisions and
control monitoring. Agent baseline comparison is opt-in because it adds work;
sufficiency scores are heuristics, not calibrated probabilities.

## Background document processing

Upload processing is synchronous by default. The optional queue checkbox returns
a durable job immediately, displays its stage/errors, and polls with cancellation
on navigation. Failed jobs can be retried without re-uploading. Reload status
recovers from a transient polling failure. Native deployments need
`python -m app.document_worker`; Compose starts the worker automatically. Leaving
the page does not cancel durable work. Keep the displayed job ID to recover status
through the API; recently owned jobs are also available from `GET /documents/jobs`.

## Browser tests

`npm run test:e2e` uses Playwright Chromium and starts the frontend on
`http://127.0.0.1:3000`. First install the browser with
`npx playwright install chromium` (Linux CI: `npx playwright install --with-deps chromium`).
The tests mock API responses to exercise browser login, reactive session restore,
logout, accessible failure messages, workflow links, and no bearer persistence.
These are frontend integration tests, not proof of the backend cookie flags or
server revocation; backend tests cover those contracts. No live model is needed.
Do not reuse an unrelated running frontend with a different API URL.

Suggested frontend CI sequence: `npm ci`, `npm test`, `npm run lint`,
`npm run build`; browser job additionally installs Chromium and runs
`npm run test:e2e`. For deployment configuration and Windows build
troubleshooting, see the [operations guide](../docs/operations.md).
