CREATE TABLE fleet_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
INSERT INTO fleet_meta VALUES ('write_lock','1');
CREATE TABLE fleet_devices (
 id TEXT PRIMARY KEY CHECK(length(id)=32), name TEXT NOT NULL,
 generation INTEGER NOT NULL DEFAULT 0 CHECK(generation>=0),
 status TEXT NOT NULL CHECK(status IN ('pending','active','revoked')),
 certificate_sha256 TEXT NOT NULL DEFAULT '', certificate_expires INTEGER NOT NULL DEFAULT 0,
 certificate_pem TEXT NOT NULL DEFAULT '', previous_certificate_sha256 TEXT NOT NULL DEFAULT '', previous_certificate_until INTEGER NOT NULL DEFAULT 0,
 last_seen INTEGER NOT NULL DEFAULT 0, agent_version TEXT NOT NULL DEFAULT '',
 inventory_json TEXT NOT NULL DEFAULT '{"engineConnected":false,"engineVersion":"","containers":[]}'
);
CREATE TABLE fleet_pairings (
 device_id TEXT PRIMARY KEY REFERENCES fleet_devices(id), generation INTEGER NOT NULL,
 token_hash TEXT NOT NULL UNIQUE, public_key_sha256 TEXT NOT NULL, expires_at INTEGER NOT NULL
);
CREATE TABLE fleet_grants (
 device_id TEXT NOT NULL REFERENCES fleet_devices(id), user_id TEXT NOT NULL,
 role TEXT NOT NULL CHECK(role IN ('viewer','operator')), PRIMARY KEY(device_id,user_id)
);
CREATE TABLE fleet_commands (
 id TEXT PRIMARY KEY, device_id TEXT NOT NULL REFERENCES fleet_devices(id), generation INTEGER NOT NULL,
 actor_id TEXT NOT NULL, operation TEXT NOT NULL, target_id TEXT NOT NULL,
 idempotency_key TEXT NOT NULL, request_hash TEXT NOT NULL,
 state TEXT NOT NULL CHECK(state IN ('queued','leased','succeeded','failed','needs_attention')),
 lease_until INTEGER NOT NULL DEFAULT 0, created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL,
 error_code TEXT NOT NULL DEFAULT '', resolution_evidence TEXT NOT NULL DEFAULT '',
 UNIQUE(actor_id,idempotency_key)
);
CREATE INDEX fleet_commands_device_state ON fleet_commands(device_id,state,created_at);
CREATE TABLE fleet_audit (
 id TEXT PRIMARY KEY, actor_id TEXT NOT NULL, operation TEXT NOT NULL,
 target_id TEXT NOT NULL, outcome TEXT NOT NULL, created_at INTEGER NOT NULL
);
CREATE INDEX fleet_audit_time ON fleet_audit(created_at DESC);
