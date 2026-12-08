# Privacy-Safe Auditor Room

Explicit expiring links are bearer access: anyone holding the secret can read the approved material. Revocation cannot recall copies. Labels mean **manual redaction approved**, not an automatic PII/privacy guarantee. No remote fetching, automatic sharing, or external export occurs.

## API contract

All routes are under `/auditor-room`. Authenticated routes use existing session/bearer authentication. Analysts may create drafts; owners and reviewer/admin may read; only reviewer/admin may publish or revoke. A creator cannot publish their own draft, even as admin.

- `GET ""` -> `{ "records": [Record] }` (bounded to 50, owner-scoped except reviewer/admin).
- `POST ""` -> `Record` (201). Body `{ "items": [{ "document_id": "registered-id", "quote": "exact selected excerpt", "redactions": ["literal text"], "suggest_emails": false }] }`. 1–8 items, combined quotes at most 20,000 characters. Redactions mask all exact literal occurrences (including overlaps), never regex. Each redaction must occur in its selected quote. At most 100 literals per item; deduplicated literal selections are bounded to 20,000 characters per item. Redacted output also totals at most 20,000 characters. Optional email suggestions are advisory only, not automatically applied.
- `GET /{id}` -> `Record`.
- `POST /{id}/publish` body `{ "expected_revision": 1, "note": "I reviewed each redacted excerpt", "expires_in_hours": 24, "max_views": 100 }` -> `{ "record": Record, "token": "one-time-secret" }`. Integer hours 1–168, views 1–1000. Published records cannot be republished or modified. A distinct reviewer approves and freezes the redacted text. No URL is generated/stored by the backend.
- `POST /{id}/revoke` body `{ "expected_revision": 2, "note": "Reason" }` -> `Record`. Reviewer/admin only. Revision increments; cannot undo revocation.
- `GET /public/{id}` is anonymous and accepts only `Authorization: Bearer <secret>` (no current-user dependency, no session required). Invalid/missing/expired/revoked/exhausted credentials return 404. Shared IP and room rate limits return 429. Every response has `Cache-Control: no-store`, `Referrer-Policy: no-referrer`, `X-Content-Type-Options: nosniff`, `X-Robots-Tag: noindex`.

`Record` is `{id, kind:"audit_room", owner, created_at, updated_at, revision, data:{status:"draft"|"published"|"revoked", items:[{document_id, original_text, redacted_text, source_sha256, redactions, email_suggestions}], reviewer?, reviewer_note?, reviewed_at?, expires_at?, max_views?, revoked_by?, revoked_at?, revoke_note?}}`. It is authenticated/private. `source_sha256` hashes the exact UTF-8 selected quote, not an evolving source file. Public titles are generated neutral `Evidence 1`, etc., not document filenames.

Public success payload has ONLY `{ "label": "Manual redaction approved", "items": [{ "title": "Evidence 1", "text": "approved redacted plain text", "source_sha256": "hex SHA-256 of exact selected quote" }] }`. Render text as plain text, never HTML. It contains no originals, document IDs, paths, names, owners, reviewer notes, tokens, URLs, or draft redaction inputs. Reviewers must inspect all remaining text before publishing: neither literal replacements nor email suggestions guarantee PII removal.

Frontend constructs `/auditor-room/access#id=<id>&token=<secret>` locally from the one-time publish response, never query/path tokens. Remove fragment from browser history immediately after capture. Public fetch uses `credentials: "omit"`, the Bearer header, and `cache: "no-store"`; do not persist or log tokens or full sharing URLs. Never send sharing links into analytics. Token is not retrievable again; losing it requires a new independently reviewed draft.

## Persistence and limits

Private drafts and revision snapshots use shared assurance records/events (`audit_room` kind). A dedicated SQLite table holds only the token SHA-256, approved public snapshot, expiry, revocation state, view cap, and counter. Publish/revoke and private revisions commit atomically. Public token hashes are compared in constant time; valid views atomically consume the cap in a serialized transaction. Raw secrets never enter records, events, audit details, or SQL. Shared persistent rate windows bound attempts by IP and room; do not trust forwarded-IP headers.
