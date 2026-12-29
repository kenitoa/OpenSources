package fleet

import (
	"context"
	"database/sql"
	"encoding/json"
	"time"
)

func initializeDelegations(db *sql.DB) error {
	rows, err := db.Query("PRAGMA table_info(agent_commands)")
	if err != nil {
		return err
	}
	hasProof := false
	for rows.Next() {
		var cid, notNull, pk int
		var name, kind string
		var defaultValue any
		if err = rows.Scan(&cid, &name, &kind, &notNull, &defaultValue, &pk); err != nil {
			_ = rows.Close()
			return err
		}
		if name == "result_proof_json" {
			hasProof = true
		}
	}
	err = rows.Err()
	_ = rows.Close()
	if err != nil {
		return err
	}
	if !hasProof {
		if _, err = db.Exec("ALTER TABLE agent_commands ADD COLUMN result_proof_json TEXT NOT NULL DEFAULT ''"); err != nil {
			return err
		}
	}
	_, err = db.Exec(`CREATE TABLE IF NOT EXISTS agent_delegations(command_id TEXT PRIMARY KEY REFERENCES agent_commands(id),command_json TEXT NOT NULL,receipt_json TEXT NOT NULL,created_at INTEGER NOT NULL)`)
	return err
}

type pendingDelegation struct {
	command Command
	receipt Delegation
}

func (l *Ledger) beginDeployment(ctx context.Context, c Command) (bool, Delegation, error) {
	d := Delegation{CommandID: c.ID, DeviceID: c.DeviceID, Generation: c.Generation, RequestSHA256: CommandDigest(c), ArtifactSHA256: c.TargetID}
	if !idPattern.MatchString(c.ID) || !idPattern.MatchString(c.DeviceID) || c.Generation < 1 || !digestPattern.MatchString(c.TargetID) || !validDelegation(c, d, true) {
		return false, d, ErrInvalid
	}
	tx, err := l.db.BeginTx(ctx, nil)
	if err != nil {
		return false, d, err
	}
	defer tx.Rollback()
	raw, _ := json.Marshal(c)
	receipt, _ := json.Marshal(d)
	res, err := tx.ExecContext(ctx, "INSERT INTO agent_commands(id,device_id,generation,request_hash,state,created_at) VALUES(?,?,?,?,'delegating',?) ON CONFLICT(id) DO NOTHING", c.ID, c.DeviceID, c.Generation, CommandDigest(c), time.Now().UTC().Unix())
	if err != nil {
		return false, d, err
	}
	n, err := res.RowsAffected()
	if err != nil {
		return false, d, err
	}
	if n == 0 {
		return false, d, ErrConflict
	}
	if _, err = tx.ExecContext(ctx, "INSERT INTO agent_delegations(command_id,command_json,receipt_json,created_at) VALUES(?,?,?,?)", c.ID, string(raw), string(receipt), time.Now().UTC().Unix()); err != nil {
		return false, d, err
	}
	if err = tx.Commit(); err != nil {
		return false, d, err
	}
	return true, d, nil
}

func (l *Ledger) acknowledgeDelegation(ctx context.Context, c Command, d Delegation) error {
	if !validDelegation(c, d, false) {
		return ErrInvalid
	}
	raw, _ := json.Marshal(d)
	tx, err := l.db.BeginTx(ctx, nil)
	if err != nil {
		return err
	}
	defer tx.Rollback()
	var state, hash string
	if err = tx.QueryRowContext(ctx, "SELECT state,request_hash FROM agent_commands WHERE id=?", c.ID).Scan(&state, &hash); err != nil {
		return err
	}
	if state != "delegating" || hash != CommandDigest(c) {
		return ErrConflict
	}
	if _, err = tx.ExecContext(ctx, "UPDATE agent_delegations SET receipt_json=? WHERE command_id=?", string(raw), c.ID); err != nil {
		return err
	}
	if _, err = tx.ExecContext(ctx, "UPDATE agent_commands SET state='delegated' WHERE id=?", c.ID); err != nil {
		return err
	}
	return tx.Commit()
}

func (l *Ledger) delegated(ctx context.Context, deviceID string, generation int64) ([]pendingDelegation, error) {
	rows, err := l.db.QueryContext(ctx, "SELECT d.command_json,d.receipt_json,c.request_hash FROM agent_delegations d JOIN agent_commands c ON c.id=d.command_id WHERE c.device_id=? AND c.generation=? AND c.state IN('delegating','delegated') ORDER BY c.created_at,c.id LIMIT 100", deviceID, generation)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	out := []pendingDelegation{}
	for rows.Next() {
		var command, receipt, hash string
		var p pendingDelegation
		if err = rows.Scan(&command, &receipt, &hash); err != nil {
			return nil, err
		}
		if json.Unmarshal([]byte(command), &p.command) != nil || json.Unmarshal([]byte(receipt), &p.receipt) != nil || hash != CommandDigest(p.command) || !validDelegation(p.command, p.receipt, true) {
			return nil, ErrInvalid
		}
		out = append(out, p)
	}
	return out, rows.Err()
}

func (a *Agent) observeDeployments(ctx context.Context) (bool, error) {
	rows, err := a.Ledger.delegated(ctx, a.Identity.DeviceID, a.Identity.Generation)
	if err != nil {
		return false, err
	}
	if len(rows) == 0 {
		return false, nil
	}
	executor, ok := a.Executor.(DeploymentExecutor)
	if !ok {
		return true, ErrInvalid
	}
	for _, pending := range rows {
		observeCtx, cancel := context.WithTimeout(ctx, 12*time.Second)
		result := executor.Observe(observeCtx, pending.command, pending.receipt)
		cancel()
		if !validResult(result) || !validDeploymentResult(pending.command, result, time.Now().UTC()) {
			return true, ErrInvalid
		}
		if result.State == "in_progress" {
			if err = a.Client.request(ctx, "POST", "/fleet/v1/commands/"+pending.command.ID+"/result", result, nil); err != nil {
				return true, err
			}
			continue
		}
		if err = a.Ledger.finish(ctx, pending.command.ID, result); err != nil {
			return true, err
		}
	}
	return true, nil
}
