package fleet

import (
	"context"
	"database/sql"
	"encoding/json"
	"time"
)

// ObserveDeployment records current runtime evidence without changing the
// immutable terminal command result. Old proof cannot satisfy a new window.
func (s *Store) ObserveDeployment(ctx context.Context, device string, generation int64, commandID string, result Result, now time.Time) error {
	if !idPattern.MatchString(commandID) || !validResult(result) {
		return ErrInvalid
	}
	tx, err := s.transaction(ctx)
	if err != nil {
		return err
	}
	defer tx.Rollback()
	c, err := scanCommand(tx.QueryRowContext(ctx, "SELECT "+commandColumns+" FROM fleet_commands WHERE id=? AND device_id=? AND generation=?", commandID, device, generation))
	if err == sql.ErrNoRows {
		return ErrNotFound
	}
	if err != nil {
		return err
	}
	if !IsDeployment(c.Operation) || c.State != "succeeded" || c.Evidence == nil {
		return ErrConflict
	}
	var active int
	if err = tx.QueryRowContext(ctx, "SELECT count(*) FROM fleet_devices WHERE id=? AND generation=? AND status='active'", device, generation).Scan(&active); err != nil {
		return err
	}
	if active != 1 {
		return ErrForbidden
	}
	healthy := 0
	observed := now.Unix()
	evidence := ""
	if result.State == "succeeded" {
		if !validDeploymentResult(c, result, now) || result.Evidence == nil || result.Evidence.ReferenceID != c.Evidence.ReferenceID || result.Evidence.ObservedAt < now.Add(-OnlineWindow).Unix() || result.Evidence.ObservedAt > now.Add(time.Minute).Unix() {
			return ErrInvalid
		}
		raw, _ := json.Marshal(result.Evidence)
		evidence = string(raw)
		observed = result.Evidence.ObservedAt
		healthy = 1
	} else if result.State != "needs_attention" && result.State != "failed" {
		return ErrInvalid
	}
	if healthy == 0 {
		// A received failure invalidates good proof immediately, including proof
		// from a device clock ahead of ours. Its timestamp becomes a replay barrier.
		var prior int64
		lookupErr := tx.QueryRowContext(ctx, "SELECT observed_at FROM fleet_deployment_observations WHERE command_id=?", commandID).Scan(&prior)
		if lookupErr != nil && lookupErr != sql.ErrNoRows {
			return lookupErr
		}
		if prior > observed {
			observed = prior
		}
	}
	_, err = tx.ExecContext(ctx, `INSERT INTO fleet_deployment_observations(command_id,healthy,evidence_json,observed_at,received_at) VALUES(?,?,?,?,?)
 ON CONFLICT(command_id) DO UPDATE SET healthy=excluded.healthy,evidence_json=excluded.evidence_json,observed_at=excluded.observed_at,received_at=excluded.received_at
 WHERE excluded.healthy=0 OR excluded.observed_at>fleet_deployment_observations.observed_at
 OR (excluded.observed_at=fleet_deployment_observations.observed_at AND fleet_deployment_observations.healthy=1)`, commandID, healthy, evidence, observed, now.Unix())
	if err != nil {
		return err
	}
	return tx.Commit()
}

func deploymentObservedHealthy(ctx context.Context, tx *sql.Tx, c Command, now time.Time, minimumSeen int64) bool {
	var healthy int
	var raw string
	var observed, received int64
	if tx.QueryRowContext(ctx, "SELECT healthy,evidence_json,observed_at,received_at FROM fleet_deployment_observations WHERE command_id=?", c.ID).Scan(&healthy, &raw, &observed, &received) != nil || healthy != 1 || observed < minimumSeen || received < minimumSeen || observed <= now.Add(-OnlineWindow).Unix() || received <= now.Add(-OnlineWindow).Unix() {
		return false
	}
	var p DeploymentEvidence
	if json.Unmarshal([]byte(raw), &p) != nil || c.Evidence == nil || p.ReferenceID != c.Evidence.ReferenceID {
		return false
	}
	return validDeploymentResult(c, Result{State: "succeeded", Evidence: &p}, now)
}
