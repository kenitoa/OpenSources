CREATE TABLE fleet_rollouts (
 id TEXT PRIMARY KEY CHECK(length(id)=32), actor_id TEXT NOT NULL,
 name TEXT NOT NULL, operation TEXT NOT NULL,
 state TEXT NOT NULL CHECK(state IN ('planned','running','observing','paused','complete','aborted')),
 revision INTEGER NOT NULL CHECK(revision>0), canary INTEGER NOT NULL,
 batch_size INTEGER NOT NULL, observe_seconds INTEGER NOT NULL,
 timeout_seconds INTEGER NOT NULL, batch INTEGER NOT NULL DEFAULT 0,
 observe_until INTEGER NOT NULL DEFAULT 0, created_at INTEGER NOT NULL,
 updated_at INTEGER NOT NULL, error_code TEXT NOT NULL DEFAULT '',
 idempotency_key TEXT NOT NULL, request_hash TEXT NOT NULL,
 UNIQUE(actor_id,idempotency_key)
);
CREATE TABLE fleet_rollout_targets (
 rollout_id TEXT NOT NULL REFERENCES fleet_rollouts(id), position INTEGER NOT NULL,
 device_id TEXT NOT NULL REFERENCES fleet_devices(id), generation INTEGER NOT NULL,
 target_id TEXT NOT NULL, command_id TEXT UNIQUE REFERENCES fleet_commands(id),
 batch INTEGER NOT NULL DEFAULT 0,
 PRIMARY KEY(rollout_id,device_id), UNIQUE(rollout_id,position)
);
CREATE INDEX fleet_rollout_state ON fleet_rollouts(state,updated_at);
CREATE INDEX fleet_rollout_command ON fleet_rollout_targets(command_id);
CREATE INDEX fleet_devices_id_status ON fleet_devices(id,status);
CREATE INDEX fleet_commands_history ON fleet_commands(device_id,created_at DESC,id DESC);
CREATE INDEX fleet_audit_history ON fleet_audit(created_at DESC,id DESC);
