"""Additive v0.3 schema; existing JARVIS tables remain intact."""

IMPORT_SCHEMA = """
CREATE TABLE imports (
    id TEXT PRIMARY KEY,
    filename TEXT NOT NULL,
    blob_path TEXT NOT NULL,
    size INTEGER NOT NULL,
    status TEXT NOT NULL,
    report TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE import_records (
    id TEXT PRIMARY KEY,
    platform TEXT NOT NULL,
    kind TEXT NOT NULL,
    native_id TEXT NOT NULL,
    thread_id TEXT NOT NULL,
    title TEXT NOT NULL,
    author TEXT NOT NULL,
    role TEXT NOT NULL,
    occurred_at TEXT,
    content TEXT NOT NULL,
    metadata TEXT NOT NULL DEFAULT '{}',
    document_id INTEGER REFERENCES documents(id),
    created_at TEXT NOT NULL
);
CREATE INDEX import_records_kind ON import_records(platform,kind);
CREATE TABLE record_origins (
    import_id TEXT NOT NULL REFERENCES imports(id),
    record_id TEXT NOT NULL REFERENCES import_records(id),
    member TEXT NOT NULL,
    locator TEXT NOT NULL,
    PRIMARY KEY(import_id,record_id,member,locator)
);
CREATE TABLE import_identities (
    platform TEXT NOT NULL,
    author TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY(platform,author)
);
CREATE TABLE memory_proposals (
    id TEXT PRIMARY KEY,
    key TEXT NOT NULL,
    value TEXT NOT NULL,
    record_id TEXT NOT NULL REFERENCES import_records(id),
    quote TEXT NOT NULL,
    method TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending' CHECK(status IN ('pending','approved','rejected')),
    created_at TEXT NOT NULL,
    reviewed_at TEXT
);
CREATE INDEX memory_proposals_status ON memory_proposals(status,created_at);
CREATE TABLE import_events (
    id INTEGER PRIMARY KEY,
    import_id TEXT REFERENCES imports(id),
    action TEXT NOT NULL,
    detail TEXT NOT NULL,
    created_at TEXT NOT NULL
);
"""

IMPORT_SCALE_SCHEMA = """
CREATE INDEX IF NOT EXISTS record_origins_record ON record_origins(record_id);
CREATE INDEX IF NOT EXISTS import_records_document ON import_records(document_id);
CREATE INDEX IF NOT EXISTS import_records_author ON import_records(platform,author);
CREATE INDEX IF NOT EXISTS import_records_recent ON import_records(created_at DESC,id);
CREATE TABLE IF NOT EXISTS import_inputs (
    path TEXT PRIMARY KEY,
    signature TEXT NOT NULL,
    import_id TEXT NOT NULL REFERENCES imports(id)
);
PRAGMA user_version=3;
"""

IMPORT_SCHEMA += IMPORT_SCALE_SCHEMA
