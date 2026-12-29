ALTER TABLE fleet_commands ADD COLUMN result_proof_json TEXT NOT NULL DEFAULT '';
ALTER TABLE fleet_commands ADD COLUMN authorization_json TEXT NOT NULL DEFAULT '';
