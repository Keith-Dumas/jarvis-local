"""Keep the original suggestion and append each user wording revision."""

PROPOSAL_SCHEMA = """
CREATE TABLE memory_proposal_revisions (
 id INTEGER PRIMARY KEY,
 proposal_id TEXT NOT NULL REFERENCES memory_proposals(id),
 key TEXT NOT NULL,
 value TEXT NOT NULL,
 created_at TEXT NOT NULL
);
CREATE INDEX memory_proposal_revisions_proposal
 ON memory_proposal_revisions(proposal_id,id);
CREATE VIEW effective_memory_proposals AS
 SELECT p.id,coalesce(v.key,p.key) AS key,coalesce(v.value,p.value) AS value,
 p.record_id,p.quote,p.method,p.status,p.created_at,p.reviewed_at,
 p.key AS original_key,p.value AS original_value,coalesce(v.id,0) AS revision,
 CASE WHEN v.id IS NULL THEN 0 ELSE 1 END AS edited
 FROM memory_proposals p LEFT JOIN memory_proposal_revisions v
 ON v.id=(SELECT max(id) FROM memory_proposal_revisions WHERE proposal_id=p.id);
PRAGMA user_version=7;
"""
