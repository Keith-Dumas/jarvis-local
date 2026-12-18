"""Additive project organization; imported evidence is never copied or rewritten."""

PROJECT_SCHEMA = """
CREATE TABLE projects (
 id TEXT PRIMARY KEY, name TEXT NOT NULL, description TEXT NOT NULL,
 status TEXT NOT NULL DEFAULT 'active', revision INTEGER NOT NULL DEFAULT 1,
 created_at TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE TABLE project_links (
 id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES projects(id),
 kind TEXT NOT NULL, platform TEXT NOT NULL, value TEXT NOT NULL, label TEXT NOT NULL,
 created_at TEXT NOT NULL, UNIQUE(project_id,kind,platform,value)
);
CREATE TABLE project_records (
 project_id TEXT NOT NULL REFERENCES projects(id), record_id TEXT NOT NULL REFERENCES import_records(id),
 created_at TEXT NOT NULL, PRIMARY KEY(project_id,record_id)
);
CREATE TABLE project_items (
 id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES projects(id), kind TEXT NOT NULL,
 note TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'open',
 record_id TEXT REFERENCES import_records(id), quote TEXT NOT NULL,
 revision INTEGER NOT NULL DEFAULT 1, created_at TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE INDEX project_items_project ON project_items(project_id,status,updated_at);
CREATE TABLE project_events (
 id INTEGER PRIMARY KEY, project_id TEXT NOT NULL REFERENCES projects(id),
 action TEXT NOT NULL, detail TEXT NOT NULL, created_at TEXT NOT NULL
);
CREATE INDEX project_events_project ON project_events(project_id,id);
CREATE TABLE conversation_projects (
 conversation_id INTEGER PRIMARY KEY REFERENCES conversations(id) ON DELETE CASCADE,
 project_id TEXT NOT NULL REFERENCES projects(id)
);
CREATE INDEX conversation_projects_project ON conversation_projects(project_id,conversation_id);
CREATE VIEW project_members AS
 SELECT project_id,record_id FROM project_records
 UNION SELECT project_id,record_id FROM project_items WHERE record_id IS NOT NULL AND status!='archived'
 UNION SELECT p.project_id,r.id FROM project_links p JOIN import_records r
 ON p.platform=r.platform AND p.value=r.thread_id WHERE p.kind='thread'
 UNION SELECT p.project_id,r.id FROM project_links p JOIN import_records r
 ON p.value=json_extract(r.metadata,'$.repository') AND p.platform=r.platform WHERE p.kind='repository'
 UNION SELECT p.project_id,o.record_id FROM project_links p JOIN record_origins o
 ON p.value=o.import_id WHERE p.kind='import';
PRAGMA user_version=5;
"""
