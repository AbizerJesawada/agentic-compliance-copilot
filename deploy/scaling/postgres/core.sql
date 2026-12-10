-- Core relational schema for the multi-replica branch.
-- This is a foundation, not a wired adapter: the application still uses SQLite.
-- Timestamps are TIMESTAMPTZ and JSON payloads are JSONB so decisions and their
-- audit entries can commit in one PostgreSQL transaction.

CREATE TABLE IF NOT EXISTS documents (
    id TEXT PRIMARY KEY,
    owner TEXT NOT NULL,
    original_filename TEXT NOT NULL,
    saved_filename TEXT,
    file_path TEXT NOT NULL,
    extracted_text_path TEXT NOT NULL,
    chunks_path TEXT,
    size_bytes INTEGER NOT NULL DEFAULT 0,
    character_count INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'uploaded',
    version INTEGER NOT NULL DEFAULT 1,
    created_at TIMESTAMPTZ NOT NULL,
    superseded_by TEXT
);
CREATE INDEX IF NOT EXISTS documents_owner
    ON documents (owner, created_at DESC);
CREATE INDEX IF NOT EXISTS documents_filename
    ON documents (owner, original_filename, version DESC);

CREATE TABLE IF NOT EXISTS worker_tasks (
    id TEXT PRIMARY KEY,
    queue TEXT NOT NULL,
    payload JSONB NOT NULL,
    status TEXT NOT NULL DEFAULT 'queued'
        CHECK (status IN ('queued', 'running', 'failed')),
    attempts INTEGER NOT NULL DEFAULT 0,
    available_at TIMESTAMPTZ NOT NULL,
    lease_until TIMESTAMPTZ,
    last_error TEXT,
    created_at TIMESTAMPTZ NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL
);
CREATE INDEX IF NOT EXISTS worker_tasks_claim
    ON worker_tasks (queue, status, available_at, created_at);

CREATE TABLE IF NOT EXISTS document_chunks (
    chunk_id TEXT PRIMARY KEY,
    source TEXT NOT NULL,
    chunks_file TEXT NOT NULL,
    metadata JSONB NOT NULL,
    text TEXT NOT NULL,
    tsv TSVECTOR GENERATED ALWAYS AS (to_tsvector('english', text)) STORED
);
CREATE INDEX IF NOT EXISTS document_chunks_tsv
    ON document_chunks USING GIN (tsv);
CREATE INDEX IF NOT EXISTS document_chunks_file
    ON document_chunks (chunks_file);
CREATE INDEX IF NOT EXISTS document_chunks_source
    ON document_chunks (source);

CREATE TABLE IF NOT EXISTS document_jobs (
    id TEXT PRIMARY KEY,
    owner TEXT NOT NULL,
    kind TEXT NOT NULL,
    status TEXT NOT NULL,
    stage TEXT NOT NULL,
    payload JSONB NOT NULL,
    result JSONB,
    error TEXT,
    attempts INTEGER NOT NULL DEFAULT 0,
    lease_until TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL
);
CREATE INDEX IF NOT EXISTS document_jobs_pending
    ON document_jobs (status, created_at);
CREATE INDEX IF NOT EXISTS document_jobs_owner
    ON document_jobs (owner, created_at);

CREATE TABLE IF NOT EXISTS risk_reports (
    id TEXT PRIMARY KEY,
    owner TEXT NOT NULL,
    analyzed_at TIMESTAMPTZ NOT NULL,
    data JSONB NOT NULL
);
CREATE INDEX IF NOT EXISTS risk_reports_owner
    ON risk_reports (owner, analyzed_at DESC);

CREATE TABLE IF NOT EXISTS assurance_records (
    id TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    owner TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL,
    revision INTEGER NOT NULL,
    data JSONB NOT NULL
);
CREATE INDEX IF NOT EXISTS assurance_records_kind_owner
    ON assurance_records (kind, owner, created_at DESC, id);

CREATE TABLE IF NOT EXISTS assurance_events (
    sequence BIGSERIAL PRIMARY KEY,
    record_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    owner TEXT NOT NULL,
    recorded_at TIMESTAMPTZ NOT NULL,
    revision INTEGER NOT NULL,
    action TEXT NOT NULL,
    actor TEXT NOT NULL,
    data JSONB NOT NULL
);
CREATE INDEX IF NOT EXISTS assurance_events_time
    ON assurance_events (kind, recorded_at, sequence);
CREATE INDEX IF NOT EXISTS assurance_events_record
    ON assurance_events (record_id, revision);

CREATE TABLE IF NOT EXISTS conversation_messages (
    sequence BIGSERIAL PRIMARY KEY,
    owner TEXT NOT NULL,
    session_id TEXT NOT NULL,
    role TEXT NOT NULL,
    content TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL
);
CREATE INDEX IF NOT EXISTS conversation_messages_session
    ON conversation_messages (owner, session_id, sequence);

CREATE TABLE IF NOT EXISTS answer_feedback (
    id TEXT PRIMARY KEY,
    owner TEXT NOT NULL,
    session_id TEXT,
    query TEXT NOT NULL,
    helpful BOOLEAN NOT NULL,
    comment TEXT,
    created_at TIMESTAMPTZ NOT NULL
);
CREATE INDEX IF NOT EXISTS answer_feedback_owner
    ON answer_feedback (owner, created_at DESC);

CREATE TABLE IF NOT EXISTS audit_events (
    sequence BIGSERIAL PRIMARY KEY,
    id TEXT NOT NULL UNIQUE,
    "timestamp" TIMESTAMPTZ NOT NULL,
    action TEXT NOT NULL,
    username TEXT NOT NULL,
    details JSONB NOT NULL
);
CREATE INDEX IF NOT EXISTS audit_events_recent
    ON audit_events ("timestamp" DESC, sequence DESC);

CREATE TABLE IF NOT EXISTS control_reviews (
    id TEXT PRIMARY KEY,
    control_name TEXT NOT NULL,
    evidence TEXT NOT NULL,
    recommendation TEXT,
    status TEXT NOT NULL DEFAULT 'pending_review'
        CHECK (status IN ('pending_review', 'approved', 'rejected')),
    discovered_from_query TEXT,
    created_at TIMESTAMPTZ NOT NULL,
    reviewed_at TIMESTAMPTZ,
    reviewer TEXT,
    review_note TEXT,
    source JSONB
);
CREATE INDEX IF NOT EXISTS control_reviews_status
    ON control_reviews (status, created_at DESC);

CREATE TABLE IF NOT EXISTS obligation_reports (
    id TEXT PRIMARY KEY,
    owner TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending_review'
        CHECK (status IN ('pending_review', 'accepted', 'changes_requested')),
    document_count INTEGER NOT NULL,
    obligation_count INTEGER NOT NULL,
    conflict_count INTEGER NOT NULL,
    high_priority_test_count INTEGER NOT NULL,
    data JSONB NOT NULL,
    reviewer TEXT,
    reviewed_at TIMESTAMPTZ,
    note TEXT
);
CREATE INDEX IF NOT EXISTS obligation_reports_recent
    ON obligation_reports (created_at DESC, id);
CREATE INDEX IF NOT EXISTS obligation_reports_owner
    ON obligation_reports (owner, created_at DESC);

CREATE TABLE IF NOT EXISTS impact_reports (
    id TEXT PRIMARY KEY,
    owner TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending_review'
        CHECK (status IN ('pending_review', 'reviewed', 'changes_requested')),
    data JSONB NOT NULL,
    reviewer TEXT,
    reviewed_at TIMESTAMPTZ,
    note TEXT
);
CREATE INDEX IF NOT EXISTS impact_reports_owner
    ON impact_reports (owner, created_at DESC);
CREATE INDEX IF NOT EXISTS impact_reports_recent
    ON impact_reports (created_at DESC);

CREATE TABLE IF NOT EXISTS evidence_investigations (
    id TEXT PRIMARY KEY,
    owner TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL,
    claim TEXT NOT NULL,
    finding TEXT NOT NULL,
    data JSONB NOT NULL,
    decision TEXT CHECK (decision IN ('supported', 'contradicted', 'more_evidence_needed')),
    reviewer TEXT,
    reviewed_at TIMESTAMPTZ,
    note TEXT
);
CREATE INDEX IF NOT EXISTS investigations_by_owner
    ON evidence_investigations (owner, created_at DESC, id);
CREATE INDEX IF NOT EXISTS investigations_recent
    ON evidence_investigations (created_at DESC, id);

CREATE TABLE IF NOT EXISTS control_monitors (
    id TEXT PRIMARY KEY,
    control_name TEXT NOT NULL,
    baseline_id TEXT NOT NULL UNIQUE,
    impact_id TEXT,
    max_age_days INTEGER NOT NULL,
    created_at TIMESTAMPTZ NOT NULL
);
CREATE INDEX IF NOT EXISTS control_monitors_recent
    ON control_monitors (created_at DESC, id);

CREATE TABLE IF NOT EXISTS control_remediations (
    id TEXT PRIMARY KEY,
    monitor_id TEXT NOT NULL,
    opened_at TIMESTAMPTZ NOT NULL,
    plan TEXT NOT NULL,
    due_on DATE NOT NULL,
    verification_id TEXT UNIQUE,
    closed_at TIMESTAMPTZ,
    note TEXT,
    reviewer TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS one_open_remediation
    ON control_remediations (monitor_id) WHERE closed_at IS NULL;
CREATE INDEX IF NOT EXISTS monitor_remediations
    ON control_remediations (monitor_id, opened_at DESC);

CREATE TABLE IF NOT EXISTS monitor_alerts (
    monitor_id TEXT NOT NULL,
    subject TEXT NOT NULL,
    kind TEXT NOT NULL,
    opened TIMESTAMPTZ NOT NULL,
    resolved TIMESTAMPTZ,
    PRIMARY KEY (monitor_id, subject, kind)
);
CREATE INDEX IF NOT EXISTS monitor_alerts_open
    ON monitor_alerts (resolved, opened DESC, monitor_id);

CREATE TABLE IF NOT EXISTS monitor_scan (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    due TIMESTAMPTZ NOT NULL DEFAULT now(),
    lease TEXT,
    lease_until TIMESTAMPTZ,
    failures INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS auditor_room_access (
    room_id TEXT PRIMARY KEY,
    token_sha256 TEXT NOT NULL,
    snapshot JSONB NOT NULL,
    expires_at DOUBLE PRECISION NOT NULL,
    max_views INTEGER NOT NULL CHECK (max_views BETWEEN 1 AND 1000),
    views INTEGER NOT NULL DEFAULT 0,
    revoked BOOLEAN NOT NULL DEFAULT FALSE
);

CREATE TABLE IF NOT EXISTS agent_runs (
    id TEXT PRIMARY KEY,
    owner TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL,
    goal TEXT NOT NULL,
    verdict TEXT NOT NULL,
    sufficiency DOUBLE PRECISION NOT NULL,
    requires_review BOOLEAN NOT NULL,
    steps INTEGER NOT NULL,
    termination TEXT NOT NULL,
    elapsed_ms DOUBLE PRECISION NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending_review'
        CHECK (status IN ('pending_review', 'accepted', 'changes_requested')),
    reviewer TEXT,
    reviewed_at TIMESTAMPTZ,
    note TEXT,
    data JSONB NOT NULL
);
CREATE INDEX IF NOT EXISTS agent_runs_recent
    ON agent_runs (created_at DESC, id);
CREATE INDEX IF NOT EXISTS agent_runs_owner
    ON agent_runs (owner, created_at DESC);
