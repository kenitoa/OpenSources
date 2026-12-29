-- Additive: older binaries can still read their original tables. Do not drop
-- this history on application rollback; an OS rollback is not a data rollback.
CREATE TABLE compose_revisions (
  id TEXT PRIMARY KEY,
  project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE RESTRICT,
  sequence INTEGER NOT NULL CHECK(sequence > 0),
  job_id TEXT NOT NULL UNIQUE REFERENCES jobs(id),
  definition BLOB NOT NULL,
  definition_hash TEXT NOT NULL,
  operation TEXT NOT NULL CHECK(operation IN ('compose.apply','compose.stop')),
  created_at INTEGER NOT NULL,
  UNIQUE(project_id, sequence)
);
CREATE INDEX compose_project_history ON compose_revisions(project_id, sequence DESC);
