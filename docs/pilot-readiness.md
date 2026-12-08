# Local pilot runbook and readiness gates

## Scope and current decision

**Ready for a supervised, synthetic-data-only local Docker pilot. Not cleared for
sensitive customer production data.** Existing product features remain frozen.
No original corpus, provider credential or running user stack is used by these
rehearsals. No global certificate store changes or scheduled deletions are made.

The distinction is deliberate: working TLS/recovery mechanics and a small authored
safety suite do not validate real-world semantic accuracy, legal compliance,
recipient identity, deployment security or an organization's retention duties.

## What was verified

Recorded on 5 December 2026 and re-checked on 8 December 2026 using Windows
Docker Desktop/Linux containers; counts and timings below are from the latest run:

| Check | Observed outcome |
|---|---|
| Private TLS gateway | PASS: localhost:8443 only; scoped CA verification, Secure/HttpOnly/SameSite cookies, Origin CSRF, disabled production API docs, compatible headers. No machine CA installation or TLS verification bypass. |
| Application network | PASS: application/worker/frontend ports unpublished; isolated app network; only the gateway also has ingress. Non-root long-lived services, read-only root filesystems, bounded resources. |
| Encrypted recovery | PASS: 12 synthetic files, 472,126-byte AES-256-GCM archive; inspected authentic archive and rejected a different key. |
| Restore isolation | PASS: original test volume retained while restoring a newly owned volume at the same logical `/workspace/data`; verified before publishing. |
| Credential rollback safety | PASS: restored sessions invalidated and auditor grants revoked/audited; old cookie/bearer and public link failed even with the same application signing secret. |
| Retention | PASS: explicit dry run, wrong confirmation rejected, matching plan applied/audited, expired synthetic excerpts tombstoned in current records and history, protected records retained. |
| Post-restore functionality | PASS: existing accounts could sign in again; restored contract and CSV source files supported a real deterministic vendor evaluation. |
| Measured rehearsal interval | 16.98 seconds from starting restore through retention checks, controlled restart and source-backed evaluation. This small-case observation is **not an RTO/SLA**. |
| Backend isolated suite | 261 unittest tests and 19 retention pytest tests passed; 4 skips on Linux CI (absent trained artifacts) and 2 on Windows (symlink privilege). |
| Frontend regression | 20 unit tests, ESLint and TypeScript passed; 17 Chromium scenarios passed, including the real cookie-session test. The API transport now normalizes reverse-proxy prefixes for session handling. |
| Safety challenge suite | 28 authored synthetic cases; five initial false accepts exposed and fixed with conservative entity/scope/actor/temporal vetoes; zero remaining false accepts/rejects/errors on this suite. Real-world/provider accuracy remains not assessed. |

The recovery report is generated under the script's private ignored state directory,
not committed. Counts, duration and archive size will differ on subsequent runs.
Model cache is deliberately excluded from archives; fresh-container embedding
indexing/model provisioning was **not** validated by the offline rehearsal.

## Reproduce without touching the normal deployment

From the repository root, use the existing backend Python virtualenv and Docker
Desktop with Linux containers. Port 8443 must be free. For example on Windows:

```powershell
backend/.venv/Scripts/python.exe -B backend/scripts/pilot_https_smoke.py
backend/.venv/Scripts/python.exe -B backend/scripts/pilot_recovery_smoke.py
# Run from backend/ for the authored, offline safety regression gate:
.venv/Scripts/python.exe -B evaluate_pilot_safety.py --strict
```

The two Docker scripts choose separate fresh `compliance-pilot-*` project names,
refuse collisions and generate temporary credentials in ignored `.pilot-state-*`
directories. They clean up only their own labelled containers/networks/volumes,
including their original and recovery volumes. Public images/build cache and
private local state files remain. Never commit, upload or share state environment
files/keys. Their backup payloads are synthetic, but the signing keys still deserve
private OS permissions. See the Linux ACL caveat in the HTTPS guide before using
that host platform; the successful runtime rehearsal was on Docker Desktop Windows.

## Operator sequence: backup and recovery

1. Record the exact project, logical data root, deployed code/schema version,
   separately held environment/signing secret and required model artifacts.
2. Stop **all** API and document/monitor worker writers. The offline acknowledgement
   is an operator assertion, not a mechanism that magically quiesces live services.
3. Use the maintenance service, which has no networking/provider credentials. It
   mounts the workspace, private archive directory and read-only backup-key secret.
4. Create a new immutable encrypted archive; inspect/authenticate it. Keep its key
   in a separate approved secret store, with protected recovery access. Losing the
   key makes the archive unrecoverable. No rotation/escrow service is implied.
5. Restore only into a fresh empty volume. Keep the original volume intact for
   rollback; use the **same logical root** `/workspace/data` to preserve stored
   document/chunk paths. This tool does not silently rebase native paths.
6. Use `python -m app.ops backup-restore`, not only the low-level library function.
   A fail-closed marker is staged before publication and written first on mounted
   destinations, closing the interruption window before access reset. Only after
   complete archive verification/restoration does the CLI revoke all restored
   sessions and public auditor grants, update current room state, append review
   history and an audit entry, and remove the access-reset marker.
7. On access-reset failure keep writers stopped. The `.restore-access-pending`
   marker makes application SQLite operations/startup refuse access. After resolving
   schema/permissions, explicitly run `access-reset --data-dir ... --offline-confirmed`.
   Do not delete the marker to bypass the reset.
8. Restart in a controlled way. Require fresh sign-in, reject old sharing links,
   verify source reads and a representative workflow, and inspect operational logs.
   Issue new sharing packages only after fresh independent review.
9. Measure full-size recovery separately before agreeing RPO/RTO. Verify model
   provisioning/search, authorization, quotas and external integration configuration.

Never restore over a nonempty destination. Never run a global Docker prune or
broadly remove volumes. The maintained original volume is the rollback point;
choose it explicitly and repeat any required access invalidation before restart.

## Retention safeguards

Only synthetic data is supported by this example policy. Optional content cleanup
is disabled by default; there is no timer, scheduler or automatic apply. Create a
plan, inspect its counts and policy/legal holds, then explicitly confirm its SHA
while writers remain stopped. Apply rebuilds/checks the plan inside one transaction;
changes to rows, events, grants, policy or root cause refusal. Audit and evidence
metadata/digests are retained; room content payloads are explicitly tombstoned,
not falsely described as unchangeable after a retention action.

Do not interpret tombstoning/SQLite secure deletion as certified physical erasure:
old encrypted backups, filesystem snapshots, WAL history and copied material need
separate retention/key-lifecycle decisions. Documents, policy/exception/vendor/
replay records and audit history are **not** bulk-deleted by this pilot. Legal,
privacy and records owners must approve real retention rules and deletion coverage.

## Gates before sensitive customer use

- **Authorized integrations:** operator-approved repository and least-privilege
  server credential; real GitHub read/error/coverage tests. No live credential was
  read or tested here.
- **Independent AI evaluation:** approved representative documents, independent
  gold annotations and fixed held-out splits; false-assurance, citation, abstention
  and entity/scope/temporal error analysis. The authored synthetic suite is a
  regression gate, not a benchmark of Gemini/Ollama or real legal correctness.
  The [blind annotation kit](independent-evaluation-kit.md) makes packet
  generation, agreement and scoring reproducible, but it does not itself make
  labels independent or documents representative.
- **Actual infrastructure:** owned domain, publicly/enterprise trusted HTTPS,
  domain-specific HSTS after review, ingress/firewall policy, patching/vulnerability
  management, trusted proxy/IP policy, secret management/rotation, storage encryption.
- **Data governance:** classification, lawful basis, retention/deletion matrix,
  legal holds, backup copies, sharing recipients, incident and access-review process.
- **Operations:** named owner, monitoring/alerts, tested full-size restores,
  approved RPO/RTO, capacity/disk exhaustion checks, recovery-key custody and
  incident drills. No unattended scheduler or managed operations service is installed.

Detailed references: [HTTPS](pilot-https.md), [backup CLI](pilot-backup.md),
[retention](pilot-retention.md), [evaluation methodology](pilot-evaluation.md).
