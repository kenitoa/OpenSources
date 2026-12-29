CREATE TABLE fleet_deployment_observations (
 command_id TEXT PRIMARY KEY REFERENCES fleet_commands(id),
 healthy INTEGER NOT NULL CHECK(healthy IN(0,1)),
 evidence_json TEXT NOT NULL,
 observed_at INTEGER NOT NULL,
 received_at INTEGER NOT NULL
);
