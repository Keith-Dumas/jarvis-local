"""Reviewed page extractions are additive evidence; original rows are unchanged."""

from .project_schema import PROJECT_SCHEMA

OCR_SCHEMA = """
CREATE TABLE ocr_pages (
 id TEXT PRIMARY KEY, job_id TEXT NOT NULL REFERENCES background_jobs(id),
 parent_record_id TEXT NOT NULL REFERENCES import_records(id),
 import_id TEXT NOT NULL REFERENCES imports(id), member TEXT NOT NULL,
 page INTEGER NOT NULL, language TEXT NOT NULL, layout INTEGER NOT NULL,
 method TEXT NOT NULL, raw_text TEXT NOT NULL, text TEXT NOT NULL,
 confidence REAL, preview BLOB NOT NULL, status TEXT NOT NULL DEFAULT 'pending',
 revision INTEGER NOT NULL DEFAULT 1, record_id TEXT REFERENCES import_records(id),
 created_at TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE INDEX ocr_pages_parent ON ocr_pages(parent_record_id,page);
CREATE INDEX ocr_pages_review ON ocr_pages(status,created_at,id);
CREATE TABLE ocr_events (
 id INTEGER PRIMARY KEY, page_id TEXT NOT NULL REFERENCES ocr_pages(id),
 action TEXT NOT NULL, detail TEXT NOT NULL, created_at TEXT NOT NULL
);
DROP VIEW project_members;
"""
# Keep the original membership rules in one place. Reviewed pages follow a pinned
# parent as well as an import/repository link, without recursively copying pins.
OCR_SCHEMA += (
    "CREATE VIEW project_members_direct AS"
    + PROJECT_SCHEMA.split("CREATE VIEW project_members AS", 1)[1].split("PRAGMA user_version", 1)[
        0
    ]
)
OCR_SCHEMA += """
CREATE VIEW project_members AS
 SELECT project_id,record_id FROM project_members_direct
 UNION SELECT m.project_id,p.record_id FROM project_members_direct m JOIN ocr_pages p
 ON p.parent_record_id=m.record_id WHERE p.status='indexed';
PRAGMA user_version=6;
"""
