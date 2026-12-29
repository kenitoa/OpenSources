-- Backup policy and evidence are additive. Restores remain detached and require review.
CREATE TABLE backup_policies (
  repository_id TEXT PRIMARY KEY,
  actor_id TEXT NOT NULL REFERENCES users(id),
  enabled INTEGER NOT NULL CHECK(enabled IN (0,1)),
  interval_seconds INTEGER NOT NULL CHECK(interval_seconds BETWEEN 60 AND 2678400),
  keep_count INTEGER NOT NULL CHECK(keep_count BETWEEN 1 AND 1000),
  version INTEGER NOT NULL CHECK(version > 0),
  next_due INTEGER NOT NULL,
  updated_at INTEGER NOT NULL
);
CREATE TABLE backup_runs (
  job_id TEXT PRIMARY KEY REFERENCES jobs(id),
  repository_id TEXT NOT NULL,
  action TEXT NOT NULL CHECK(action IN ('create','verify','restore','upload')),
  archive_name TEXT NOT NULL DEFAULT '',
  result_json BLOB,
  created_at INTEGER NOT NULL
);
CREATE INDEX backup_runs_repository ON backup_runs(repository_id, created_at DESC);
