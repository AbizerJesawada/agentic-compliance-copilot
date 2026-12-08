# Authentication and deployment security

## Browser sessions and API compatibility

- `POST /documents/auth/login` accepts `{username,password}`, returns `{token,user}` for existing API/MCP clients, and sets `compliance_session`: HttpOnly, SameSite=Lax, host-only, path `/`, bounded by `TOKEN_TTL_HOURS`. Staging/production additionally sets Secure.
- Browsers should use `credentials: 'include'`, restore with `GET /documents/auth/me` (`{user:{username,role}}`), and never persist the bearer token in localStorage. Explicit `Authorization: Bearer ...` remains supported and takes precedence over cookies.
- `POST /documents/auth/logout` deletes the cookie and revokes the presented cookie and bearer sessions server-side. It is idempotent. Expired/revoked sessions return 401. Current user existence/role is rechecked on every authenticated request.
- Every issued token has a random session identifier and a corresponding SQLite session record, storing only its SHA-256 digest. Sessions persist across restarts/workers when the same data directory and secret are used. Pre-upgrade stateless tokens are intentionally invalidated. A missing development secret is ephemeral and thus invalidates sessions on restart; configure a stable strong secret even in development when using multiple workers.
- Unsafe cookie-authenticated requests (including logout) require an exact allowed `Origin`. Missing, `null`, and foreign origins return 403. Login rejects a supplied foreign Origin; missing Origin remains supported for non-browser clients. Explicit bearer API requests do not need browser CSRF protection.
- CORS permits credentials only for the configured explicit origins. CORS alone is not the CSRF control. Keep browser and API same-site: SameSite=Lax deliberately does not support unrelated cross-site frontend/API hosting. Use consistently `localhost` or consistently `127.0.0.1` in local URLs.

## Shared throttles

SQLite rate-limit events live in the same database as workspace state. `BEGIN IMMEDIATE` makes window checks and reservations atomic across processes. Workflow quotas are shared per username/operation. Login reserves independent IP and case-folded account budgets (10 attempts each per 60 seconds) before password verification. Failed attempts consume both budgets; successful attempts release only their own reservations, never erase other clients' failures. Concurrent outstanding checks count toward the bound. IP buckets use the transport peer, not untrusted forwarding headers. Set up trusted proxy routing carefully: behind a proxy all requests may share one peer IP (safe but restrictive). Account throttling remains active regardless.

## Configuration and deployment

Backend `.env` loads before settings construction, without overriding explicit environment values. Invalid numeric limits fail startup rather than silently falling back; TTL, upload size, monitor interval and conversation retention have positive upper bounds. Production and staging require a non-placeholder 32+ character secret, explicit HTTPS browser origins, and disabled demo accounts. Generate a random secret, for example `python -c "import secrets; print(secrets.token_hex(32))"`; store it outside version control. Terminate TLS at a trusted reverse proxy and expose both web and API over HTTPS. Compose's default development HTTP origins must be overridden for production.

Docker explicitly sets `COMPLIANCE_DATA_DIR=/workspace/data`, owned by non-root UID 10001. Compose pins this same path and shares its named volume between API and monitor-worker; both receive the same backend env file and origins. If mounting an existing host volume, make it writable only by the intended service UID. Back up SQLite state and users together; session/rate-limit state is security-sensitive. WAL SQLite sharing is intended for workers on one host/local volume, not multiple hosts over unreliable network filesystems.

## Static analysis and path-injection triage

CodeQL runs for Python and TypeScript on main pushes, pull requests and a weekly
schedule. Two findings were fixed rather than suppressed: legacy SHA-256
password verification was removed, and the exclusive-scope matcher was rewritten
as a linear pattern.

Ten `py/path-injection` findings are dismissed as false positives, with the
reason recorded on each alert rather than hidden. Every file read is either
validated by `require_data_path` — which rejects NUL and `..` components before
resolving, then checks containment inside a fixed directory — or uses a
server-owned registry/chunk path. CodeQL does not model `Path.is_relative_to()`
as a sanitizer. This is static analysis, not an independent security review.

## Boundaries

This is minimal first-party authentication, not an identity provider. There is no password-reset workflow, administrative session list/revoke-all UI, multi-factor login, or distributed Redis quota service. Logout revokes the presented sessions, not every device. Rotating `TOKEN_SECRET` invalidates all existing signatures. Replacing an account's password/role with the supported `app.create_user` CLI revokes all of that account's sessions. Direct manual edits to the users file are not a supported credential-reset workflow and do not trigger this revocation; rotate the secret for emergency global revocation. Protect filesystem access, backups and reverse-proxy configuration accordingly. Model/network service installation and Docker runtime execution are outside the focused Python regression tests.
