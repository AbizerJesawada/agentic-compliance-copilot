# Operations

## Private local deployment

The Compose configuration builds FastAPI and Next.js from the repository root
and binds them to loopback. Docker must be installed locally. Before running
`docker compose up --build -d`, configure `backend/.env` with a random
`TOKEN_SECRET`, leave demo accounts disabled, and supply `GOOGLE_API_KEY`
only for approved data. Create an account with
`docker compose exec backend python -m app.create_user yourname admin`.

The backend volume stores SQLite, the vector store, documents, and account
files. Compose starts with a fresh volume and does not import your local
backend directory. Set the frontend build argument for the browser-reachable
API URL and `COMPLIANCE_CORS_ORIGINS` for any non-local frontend origin.
`/health` checks the process and `/ready` checks SQLite access. Readiness does
not certify ChromaDB, the embedding model, or Gemini.

If a Windows build compiles and then fails with EPERM creating a prerender
directory, try setting `$env:UV_THREADPOOL_SIZE = '1'` before running
`npm run build`. This limits filesystem concurrency in the build process.
A Linux runner can execute the manual **Docker runtime smoke** workflow
against disposable credentials and storage.

### Browser sessions and document processing

Use the same hostname for frontend and API (for example 127.0.0.1 for both,
not localhost for one and 127.0.0.1 for the other). Production/staging require
HTTPS origins and a persistent signing secret; use a same-site reverse proxy.
Browser sessions are HttpOnly, revocable cookies. MCP/API bearer tokens remain
supported. All old stateless tokens must be replaced by signing in after upgrade.

The native queued-upload option requires `python -m app.document_worker` in a
separate backend terminal. Compose includes this worker and shares the explicit
`/workspace/data` storage root and environment with the API. Synchronous upload
remains compatible. GET `/documents/jobs` lists recent owner/admin operations;
GET `/documents/jobs/{id}` reports progress; POST `/documents/jobs/{id}/retry`
replays a failed operation. Failed uploads retain raw files. Partial deletions
leave an unsearchable tombstone until retry finishes cleanup. See the
[hardening/recovery notes](hardening-2026-12.md) before deleting any artifacts.

### Local investigation models

For a native backend deployment, run Ollama on the API host and install
the model selected in Investigations. The API uses loopback port 11434.
Select **Local Ollama** to keep inference on that host. The combined route
explicitly permits Gemini and falls back locally on unavailable
configuration or a retryable provider failure. The provider trace records
which calls ran. The stock Compose API container has separate loopback.
Host Ollama is reachable from the native API configuration.

### One deployment per organization

Give each organization a distinct Compose project name, backend environment
file, signing secret, API port, and web port. From the repository root, configure
`COMPLIANCE_BACKEND_ENV_FILE`, `COMPLIANCE_API_PORT`, and
`COMPLIANCE_WEB_PORT` in the shell and use `docker compose -p <organization>`.
The frontend API URL and backend CORS defaults follow the selected ports.
Provision accounts in that deployment. Each project receives a separate
named volume for its document registry, raw and extracted files, retrieval
index, user records, and audit state. Keep the backend volume private and
include the project name when backing up or restoring it.

## Existing data and backups

1. Stop the backend, document-worker and monitor-worker before copying the
   persistent workspace directory or volume. Back up SQLite, legacy data,
   ChromaDB (including retrieval.sqlite3), uploads, extracted text, chunks,
   job locks/journal and account data together. Store secrets separately.
2. Run the application from its existing backend working directory. The
   first access imports the legacy registry, control queue, audit, and
   feedback into SQLite. The source JSON remains in place.
3. Legacy documents have no owner. An admin can delete them. Older chat
   files have no trustworthy owner and are not listed automatically. After
   confirming ownership, import a specific file using
   `python -m app.import_conversation conversation_data/example.json username`.
4. Restore into an isolated directory or volume and verify the account, a
   sample document search, and a review decision before switching traffic.
   The backup procedure requires rehearsal for a real installation.

## Limits

- Keep deployments to a single trusted workspace and backend replica.
  SQLite serializes writes and stores JSON payloads inside transactions.
  This avoids lost writes for migrated state, with whole-payload updates
  still limiting throughput. Audit writes append an individual row. The first
  audit access copies historical rows from the SQLite payload or legacy JSON
  in one transaction. Preserve the old source during migration and back up
  the current database for rollback and recovery. The optional LlamaIndex
  index is in memory.
- Current application limits include a 10 MiB upload, 100 PDF pages, a
  40 MiB declared DOCX expanded size, and 60,000 UTF-8 model input bytes.
  OCR processes at most ten pages per document and needs Tesseract on the host.
  Add upstream request-body limits, rate limits, HTTPS, and monitoring before
  exposing the API beyond localhost.
- Verify policy corpus access and whether selected source text may be sent
  to Gemini. Do not mix different organizations in one instance.
- Review findings against the source. A matched quote is provenance, not
  proof that a conclusion is correct.
