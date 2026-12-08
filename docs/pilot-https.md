# LOCAL synthetic HTTPS pilot

This is a **local-only, synthetic-data rehearsal**, not a production deployment,
customer-data environment, or feature expansion. The standalone
[Compose file](../deploy/pilot/compose.yml) does not extend the development
stack. Each run chooses a fresh `compliance-pilot-…` project and refuses resource
collisions or an occupied `127.0.0.1:8443`. Existing stacks are not stopped.

## Run

Prerequisites: Docker Desktop with Linux containers, Compose v2, Git, and a host
Python environment with the backend dependencies (including HTTPX). Ensure
`.pilot-state-*/` is ignored by Git before running. From the repository root:

```powershell
python backend/scripts/pilot_https_smoke.py
```

The [host helper](../backend/scripts/pilot_https_smoke.py) generates a fresh
production token secret, backup key and synthetic account passwords. Environment
and key files live only in an ignored `.pilot-state-…` directory. They are not
printed; the local `smoke.log` records checks without credential values. Treat
that entire directory as sensitive: POSIX permissions are restricted, but Windows
operators must also use a private user directory/ACL. Do not commit or share it.
On native Linux, grant container UID 10001 narrowly scoped access to the archive
bind directory and read access to the key file (for example, file ACLs), while
keeping the parent state directory private. Compose file-backed secrets do not
reliably remap host file ownership; do not make the key globally readable as a
workaround. Docker Desktop's host bind permission mapping differs. The helper
is targeted at this Windows/Docker Desktop rehearsal.
The script does not install dependencies automatically or alter host trust.

The helper builds only this project's backend/frontend images, starts the stack,
copies Caddy's local root certificate with `docker compose cp`, then checks:

- TLS fails with default/unmodified trust, but succeeds with a **per-client**
  `ssl.create_default_context(cafile=…)` and HTTPX `trust_env=False`;
- HTTPS proxy `/healthz`, backend `/api/health` and `/api/ready`;
- compatible security headers and absence of localhost HSTS;
- production API docs/OpenAPI return 404;
- representative frontend routes serve HTML;
- synthetic login sets Secure, HttpOnly, SameSite=Lax cookies;
- missing, null and foreign Origin cannot perform cookie logout; correct Origin
  succeeds and the session is revoked.

Passwords are generated in memory and seeded using the existing `create_user`
authentication service via `docker compose exec -T backend python`, with JSON on
stdin rather than shell arguments. No built-in/demo accounts are enabled.

Default cleanup runs project-scoped `docker compose down --volumes` in `finally`,
including on a failed check. Generated state/key/log files remain private for
inspection; remove them manually when no longer needed. There is **no** global
prune, image deletion, global CA installation or browser TLS bypass. `--keep`
explicitly retains the generated project for inspection; record the printed
project and state directory and clean it up afterward. The script does not print
account passwords even in keep mode.

## Isolation and TLS boundary

Only `127.0.0.1:8443 -> proxy:8443` is published. Backend, workers and frontend
have no published ports. Their private `internal: true` application network prevents
runtime external provider/model downloads. Only Caddy additionally joins a gateway
ingress bridge so Docker Desktop can deliver loopback TLS traffic; builds still require package registry
access. Provider keys are blank and Hugging Face/Transformers offline mode is
enabled. Do not introduce customer data, provider credentials, public bind
addresses or shared production volumes.

[Caddy configuration](../deploy/pilot/Caddyfile) uses pinned
`caddy:2.10.2-alpine`, local certificates, disabled admin API, disabled automatic
redirect listener, and `skip_install_trust`. There is deliberately **no HSTS**:
localhost HSTS would affect unrelated native applications. Caddy strips `/api/`
before forwarding to `backend:8000`; Uvicorn receives `--root-path /api`. All
other paths go to `frontend:3000`. The frontend is built with
`NEXT_PUBLIC_API_BASE_URL=https://localhost:8443/api`. Request bodies are limited
to 12 MiB; the backend's default upload limit remains 10 MiB.

Caddy runs as UID 10001 on the high port, with dedicated data/config volumes. A
short root init service, without networking and with only CHOWN capability,
changes ownership of those two volume roots only. App services retain their
existing image non-root users. All long-lived services use read-only root
filesystems, bounded tmpfs, dropped capabilities, no-new-privileges and
conservative PID/memory limits. The official Caddy executable has a file
capability: the proxy retains only `NET_BIND_SERVICE` in its capability bounding
set to permit execution; all other capabilities remain dropped. Frontend cache has its own bounded tmpfs. Backend
and workers share the separate `workspace_data` volume at `/workspace/data`.

No proxy or image validation is implied by static checks alone. To verify image
availability and Caddy syntax where Docker daemon access is authorized:

```powershell
docker pull caddy:2.10.2-alpine
docker run --rm --network none --cap-drop ALL --cap-add NET_BIND_SERVICE --security-opt no-new-privileges --mount "type=bind,source=$PWD/deploy/pilot/Caddyfile,target=/etc/caddy/Caddyfile,readonly" caddy:2.10.2-alpine caddy adapt --config /etc/caddy/Caddyfile --adapter caddyfile --validate
```

Do not substitute a different tag silently if the pinned image is unavailable.

## Offline maintenance and recovery integration

The `ops` profile contains a maintenance service using the same backend image,
`network_mode: none`, the same logical `workspace_data:/workspace/data`, and no
API production environment file/provider credentials/token. Archives are bound
from required `PILOT_ARCHIVE_DIR`; the required `PILOT_BACKUP_KEY_FILE` is mounted
as `/run/secrets/backup_key`. Required `PILOT_ENV_FILE` is only for API/workers.
`PILOT_WORKSPACE_VOLUME` selects a dedicated project-owned volume, allowing
restore rehearsals without touching existing data. Never run writers during a
backup/restore operation that requires a stopped workspace; stop backend and
both workers first. Consult [backup operations](pilot-backup.md) and
[retention operations](pilot-retention.md) for the frozen CLI flags.

The maintenance `/tmp` tmpfs is 256 MiB, suitable only for this small synthetic
rehearsal. Larger archive restore staging requires a separately planned writable,
disk-backed staging mount and appropriate limits; do not enlarge production
scope or make the container root filesystem writable as a shortcut.

The host helper is importable by recovery orchestration:

```python
from pilot_https_smoke import PilotStack, WRITERS

with PilotStack() as pilot:
    pilot.start()
    accounts = pilot.seed_accounts()  # Never print this mapping.
    pilot.stop_writers()
    # pilot.compose('--profile', 'ops', 'run', '--rm', 'maintenance', ...)
    original = pilot.workspace_volume
    restored = pilot.create_workspace_volume('restore')  # Selects empty volume.
    # Run offline restore into the selected volume with the documented CLI.
    pilot.compose('up', '-d', '--force-recreate', *WRITERS)
    with pilot.client() as client:
        assert client.get('/api/ready').status_code == 200
```

Add `backend/scripts` to the importing script's Python path. Exposed members are
`ROOT`, `state`, `project`, `environment`, `compose()`, `compose_json()`, `cert()`,
`client()`, `start(build=True)`, `seed_accounts()`, `stop_writers()`,
`workspace_volume`, `create_workspace_volume()` and `use_workspace_volume()`.
`compose()` returns a `CompletedProcess[str]`; its stdout is not logged by
default. `compose_json()` handles JSON arrays/NDJSON without printing values.
Never print secret-bearing `compose config` output. Cleanup removes only the
current generated project plus explicitly tracked, ownership-labelled recovery
volumes. Retained volumes under `--keep` must be cleaned up explicitly.

For manual cleanup of a kept run, set the **same** generated paths/project first:

```powershell
$env:COMPOSE_PROJECT_NAME = 'compliance-pilot-<printed-id>'
$state = "$PWD/.pilot-state-<printed-id>"
$env:PILOT_ENV_FILE = "$state/.env"
$env:PILOT_ARCHIVE_DIR = "$state/archives"
$env:PILOT_BACKUP_KEY_FILE = "$state/backup.key"
$env:PILOT_WORKSPACE_VOLUME = "$env:COMPOSE_PROJECT_NAME`_workspace_data"
docker compose --project-name $env:COMPOSE_PROJECT_NAME --file deploy/pilot/compose.yml down --volumes
```

A recovery orchestration that selected additional volumes must record and remove
those exact owned volumes separately if `--keep` was used. Never use broad prune
commands for this rehearsal.
