package fleet

import (
	"context"
	"database/sql"
	"dotger.local/os/internal/maintenance"
	"encoding/json"
	"strings"
	"time"

	"dotger.local/os/internal/domain"
	"dotger.local/os/internal/security"
)

const commandColumns = "id,device_id,generation,operation,target_id,state,lease_until,created_at,updated_at,error_code,actor_id,result_proof_json,authorization_json"

type scanner interface{ Scan(...any) error }

func scanCommand(row scanner) (Command, error) {
	var c Command
	var lease, created, updated int64
	var proof, authorization string
	err := row.Scan(&c.ID, &c.DeviceID, &c.Generation, &c.Operation, &c.TargetID, &c.State, &lease, &created, &updated, &c.ErrorCode, &c.ActorID, &proof, &authorization)
	if err == nil && proof != "" {
		err = json.Unmarshal([]byte(proof), &c.Evidence)
	}
	if err == nil && authorization != "" {
		err = json.Unmarshal([]byte(authorization), &c.Authorization)
	}
	if lease > 0 {
		v := time.Unix(lease, 0).UTC()
		c.LeaseUntil = &v
	}
	c.CreatedAt = time.Unix(created, 0).UTC()
	c.UpdatedAt = time.Unix(updated, 0).UTC()
	return c, err
}
func quarantine(ctx context.Context, tx *sql.Tx, id string, now time.Time) error {
	_, err := tx.ExecContext(ctx, "UPDATE fleet_commands SET state='needs_attention',error_code='HANDOFF_OUTCOME_UNKNOWN',updated_at=? WHERE device_id=? AND state='leased' AND lease_until<=?", now.Unix(), id, now.Unix())
	return err
}
func (s *Store) Enqueue(ctx context.Context, actor domain.User, id string, input CommandInput, now time.Time) (Command, error) {
	if IsDeployment(input.Operation) && !administrative(actor) {
		return Command{}, ErrForbidden
	}
	releaseAdmission, gateErr := maintenance.Acquire()
	if gateErr != nil {
		return Command{}, gateErr
	}
	defer releaseAdmission()

	if !idPattern.MatchString(id) || !validCommand(input) {
		return Command{}, ErrInvalid
	}
	tx, err := s.transaction(ctx)
	if err != nil {
		return Command{}, err
	}
	defer tx.Rollback()
	if !allowed(ctx, tx, actor, id, true) {
		return Command{}, ErrForbidden
	}
	request, _ := json.Marshal(struct {
		DeviceID string
		Input    CommandInput
	}{id, input})
	hash := security.Digest(string(request))
	var existingID, existingHash string
	err = tx.QueryRowContext(ctx, "SELECT id,request_hash FROM fleet_commands WHERE actor_id=? AND idempotency_key=?", actor.ID, input.IdempotencyKey).Scan(&existingID, &existingHash)
	if err == nil {
		if !security.Equal(existingHash, hash) {
			return Command{}, ErrConflict
		}
		return scanCommand(tx.QueryRowContext(ctx, "SELECT "+commandColumns+" FROM fleet_commands WHERE id=?", existingID))
	}
	if err != sql.ErrNoRows {
		return Command{}, err
	}
	var generation, seen, expires int64
	var status string
	err = tx.QueryRowContext(ctx, "SELECT generation,status,last_seen,certificate_expires FROM fleet_devices WHERE id=?", id).Scan(&generation, &status, &seen, &expires)
	if err == sql.ErrNoRows {
		return Command{}, ErrNotFound
	}
	if err != nil {
		return Command{}, err
	}
	if err = quarantine(ctx, tx, id, now); err != nil {
		return Command{}, err
	}
	if _, err = tx.ExecContext(ctx, "UPDATE fleet_commands SET state='failed',error_code='COMMAND_EXPIRED_BEFORE_HANDOFF',updated_at=? WHERE device_id=? AND state='queued' AND created_at<=?", now.Unix(), id, now.Add(-2*time.Minute).Unix()); err != nil {
		return Command{}, err
	}
	var blocked int
	if err = tx.QueryRowContext(ctx, "SELECT count(*) FROM fleet_commands WHERE device_id=? AND state='needs_attention'", id).Scan(&blocked); err != nil {
		return Command{}, err
	}
	if status != "active" || seen <= now.Add(-OnlineWindow).Unix() || expires <= now.Unix() || blocked > 0 {
		// Persist quarantine even when rejecting a new operation.
		if err = tx.Commit(); err != nil {
			return Command{}, err
		}
		return Command{}, ErrOffline
	}
	commandID := security.ID()
	_, err = tx.ExecContext(ctx, "INSERT INTO fleet_commands(id,device_id,generation,actor_id,operation,target_id,idempotency_key,request_hash,state,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,'queued',?,?)", commandID, id, generation, actor.ID, input.Operation, input.TargetID, input.IdempotencyKey, hash, now.Unix(), now.Unix())
	if err != nil {
		return Command{}, err
	}
	if err = audit(ctx, tx, actor.ID, "fleet.command.enqueue", commandID, "queued", now); err != nil {
		return Command{}, err
	}
	c, err := scanCommand(tx.QueryRowContext(ctx, "SELECT "+commandColumns+" FROM fleet_commands WHERE id=?", commandID))
	if err != nil {
		return Command{}, err
	}
	if err = tx.Commit(); err != nil {
		return Command{}, err
	}
	return c, nil
}
func (s *Store) Commands(ctx context.Context, actor domain.User, id string, now time.Time) ([]Command, error) {
	if !idPattern.MatchString(id) {
		return nil, ErrInvalid
	}
	tx, err := s.transaction(ctx)
	if err != nil {
		return nil, err
	}
	defer tx.Rollback()
	if !allowed(ctx, tx, actor, id, false) {
		return nil, ErrForbidden
	}
	if err = quarantine(ctx, tx, id, now); err != nil {
		return nil, err
	}
	rows, err := tx.QueryContext(ctx, "SELECT "+commandColumns+" FROM fleet_commands WHERE device_id=? ORDER BY created_at DESC,id DESC LIMIT 200", id)
	if err != nil {
		return nil, err
	}
	out := []Command{}
	for rows.Next() {
		c, err := scanCommand(rows)
		if err != nil {
			_ = rows.Close()
			return nil, err
		}
		out = append(out, c)
	}
	err = rows.Err()
	_ = rows.Close()
	if err != nil {
		return nil, err
	}
	if err = tx.Commit(); err != nil {
		return nil, err
	}
	return out, nil
}

// Claim commits the handoff before returning it. The same command is NEVER
// leased again, even if the response was lost or the server restarts.
func (s *Store) Claim(ctx context.Context, id string, generation int64, now time.Time) (Command, error) {
	releaseAdmission, gateErr := maintenance.Acquire()
	if gateErr != nil {
		return Command{}, gateErr
	}
	defer releaseAdmission()

	tx, err := s.transaction(ctx)
	if err != nil {
		return Command{}, err
	}
	defer tx.Rollback()
	var status string
	var actual int64
	err = tx.QueryRowContext(ctx, "SELECT status,generation FROM fleet_devices WHERE id=?", id).Scan(&status, &actual)
	if err == sql.ErrNoRows {
		return Command{}, ErrForbidden
	}
	if err != nil {
		return Command{}, err
	}
	if status != "active" || actual != generation {
		return Command{}, ErrForbidden
	}
	if err = quarantine(ctx, tx, id, now); err != nil {
		return Command{}, err
	}
	if _, err = tx.ExecContext(ctx, "UPDATE fleet_commands SET state='failed',error_code='COMMAND_EXPIRED_BEFORE_HANDOFF',updated_at=? WHERE device_id=? AND state='queued' AND created_at<=?", now.Unix(), id, now.Add(-2*time.Minute).Unix()); err != nil {
		return Command{}, err
	}
	var blocked int
	if err = tx.QueryRowContext(ctx, "SELECT count(*) FROM fleet_commands WHERE device_id=? AND state IN ('leased','needs_attention')", id).Scan(&blocked); err != nil {
		return Command{}, err
	}
	if blocked > 0 {
		if err = tx.Commit(); err != nil {
			return Command{}, err
		}
		return Command{}, ErrNotFound
	}
	c, err := scanCommand(tx.QueryRowContext(ctx, "SELECT "+commandColumns+" FROM fleet_commands WHERE device_id=? AND generation=? AND state='queued' AND NOT EXISTS(SELECT 1 FROM fleet_rollout_targets t JOIN fleet_rollouts r ON r.id=t.rollout_id WHERE t.command_id=fleet_commands.id AND r.state IN('paused','aborted')) ORDER BY created_at,id LIMIT 1", id, generation))
	if err == sql.ErrNoRows {
		if err = tx.Commit(); err != nil {
			return Command{}, err
		}
		return Command{}, ErrNotFound
	}
	if err != nil {
		return Command{}, err
	}
	until := now.Add(CommandLease)
	c.State = "leased"
	c.LeaseUntil = &until
	c.UpdatedAt = now
	if _, err = tx.ExecContext(ctx, "UPDATE fleet_commands SET state='leased',lease_until=?,updated_at=? WHERE id=? AND state='queued'", until.Unix(), now.Unix(), c.ID); err != nil {
		return Command{}, err
	}
	if err = audit(ctx, tx, "device:"+id, "fleet.command.handoff", c.ID, "leased", now); err != nil {
		return Command{}, err
	}
	if err = tx.Commit(); err != nil {
		return Command{}, err
	}
	return c, nil
}
func (s *Store) Complete(ctx context.Context, id string, generation int64, commandID string, result Result, now time.Time) error {
	if !idPattern.MatchString(commandID) || !validResult(result) {
		return ErrInvalid
	}
	tx, err := s.transaction(ctx)
	if err != nil {
		return err
	}
	defer tx.Rollback()
	var active int
	if err = tx.QueryRowContext(ctx, "SELECT count(*) FROM fleet_devices WHERE id=? AND generation=? AND status='active'", id, generation).Scan(&active); err != nil {
		return err
	}
	if active != 1 {
		return ErrForbidden
	}
	command, readErr := scanCommand(tx.QueryRowContext(ctx, "SELECT "+commandColumns+" FROM fleet_commands WHERE id=? AND device_id=? AND generation=?", commandID, id, generation))
	err = readErr
	if err == sql.ErrNoRows {
		return ErrNotFound
	}
	if err != nil {
		return err
	}
	if !validDeploymentResult(command, result, now) {
		return ErrInvalid
	}
	proof := ""
	if result.Evidence != nil {
		raw, _ := json.Marshal(result.Evidence)
		proof = string(raw)
	}
	oldProof := ""
	if command.Evidence != nil {
		raw, _ := json.Marshal(command.Evidence)
		oldProof = string(raw)
	}
	if command.State == result.State && command.ErrorCode == result.ErrorCode && oldProof == proof {
		return nil
	}
	// A durable agent result can resolve an expired lease; it never causes a
	// second execution. Revoked generations are rejected by the HTTP identity gate.
	if command.State != "leased" && command.State != "needs_attention" {
		return ErrConflict
	}
	if result.State == "in_progress" {
		if command.State != "leased" || now.After(command.CreatedAt.Add(24*time.Hour)) {
			return ErrConflict
		}
		until := now.Add(10 * time.Minute)
		if cap := command.CreatedAt.Add(24 * time.Hour); until.After(cap) {
			until = cap
		}
		if _, err = tx.ExecContext(ctx, "UPDATE fleet_commands SET lease_until=?,updated_at=? WHERE id=? AND state='leased'", until.Unix(), now.Unix(), commandID); err != nil {
			return err
		}
		return tx.Commit()
	}
	if IsDeployment(command.Operation) && command.State == "needs_attention" && result.Evidence == nil {
		return ErrConflict
	}
	if _, err = tx.ExecContext(ctx, "UPDATE fleet_commands SET state=?,error_code=?,result_proof_json=?,updated_at=? WHERE id=?", result.State, result.ErrorCode, proof, now.Unix(), commandID); err != nil {
		return err
	}
	if err = audit(ctx, tx, "device:"+id, "fleet.command.result", commandID, result.State, now); err != nil {
		return err
	}
	return tx.Commit()
}
func (s *Store) Resolve(ctx context.Context, actor domain.User, commandID, state, evidence string, now time.Time) error {
	if !administrative(actor) {
		return ErrForbidden
	}
	evidence = strings.TrimSpace(evidence)
	if !idPattern.MatchString(commandID) || (state != "succeeded" && state != "failed") || len(evidence) < 16 || len(evidence) > 512 || strings.ContainsAny(evidence, "\r\n\x00") {
		return ErrInvalid
	}
	tx, err := s.transaction(ctx)
	if err != nil {
		return err
	}
	defer tx.Rollback()
	res, err := tx.ExecContext(ctx, "UPDATE fleet_commands SET state=?,error_code='MANUALLY_RECONCILED',resolution_evidence=?,updated_at=? WHERE id=? AND state='needs_attention'", state, evidence, now.Unix(), commandID)
	if err != nil {
		return err
	}
	n, _ := res.RowsAffected()
	if n != 1 {
		return ErrConflict
	}
	if err = audit(ctx, tx, actor.ID, "fleet.command.reconcile", commandID, state, now); err != nil {
		return err
	}
	return tx.Commit()
}
