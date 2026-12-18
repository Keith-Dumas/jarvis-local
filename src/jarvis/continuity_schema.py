"""Additive v0.4 migration. Original records and approved memories are untouched."""

CONTINUITY_SCHEMA = """
CREATE TABLE semantic_vectors (
 chunk_id INTEGER NOT NULL REFERENCES chunks(id) ON DELETE CASCADE,
 model TEXT NOT NULL, dimensions INTEGER NOT NULL, vector BLOB NOT NULL,
 PRIMARY KEY(chunk_id, model)
);
CREATE INDEX semantic_model ON semantic_vectors(model);
CREATE TRIGGER semantic_text_changed AFTER UPDATE OF text ON chunks BEGIN
 DELETE FROM semantic_vectors WHERE chunk_id=new.id;
END;
CREATE INDEX records_thread_time ON import_records(platform, thread_id, julianday(occurred_at), id);
CREATE INDEX records_repository ON import_records(json_extract(metadata, '$.repository'));
CREATE TABLE background_jobs (
 id TEXT PRIMARY KEY, kind TEXT NOT NULL, status TEXT NOT NULL,
 scope TEXT NOT NULL, options TEXT NOT NULL, progress TEXT NOT NULL DEFAULT '{}',
 error TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE TABLE app_settings (name TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE profile_events (
 id INTEGER PRIMARY KEY, action TEXT NOT NULL, detail TEXT NOT NULL, created_at TEXT NOT NULL
);
CREATE TABLE summaries (
 id TEXT PRIMARY KEY, title TEXT NOT NULL, body TEXT NOT NULL, scope TEXT NOT NULL,
 sources TEXT NOT NULL, coverage TEXT NOT NULL, model TEXT NOT NULL,
 status TEXT NOT NULL DEFAULT 'draft', created_at TEXT NOT NULL, updated_at TEXT NOT NULL
);
PRAGMA user_version=4;
"""
