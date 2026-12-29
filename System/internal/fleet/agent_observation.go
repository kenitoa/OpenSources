package fleet

import (
	"context"
	"encoding/json"
	"strings"
	"time"
)

func (a *Agent) refreshDeploymentObservations(ctx context.Context) error {
	if !a.lastDeploymentObservation.IsZero() && time.Since(a.lastDeploymentObservation) < 15*time.Second {
		return nil
	}
	var watches DeploymentWatches
	if err := a.Client.request(ctx, "GET", "/fleet/v1/deployment-watches", nil, &watches); err != nil {
		return err
	}
	if watches.Truncated || len(watches.CommandIDs) > 1000 {
		return ErrConflict
	}
	// Recent standalone commands are bounded; active rollout commands remain
	// observable across long pauses, without receiving any mutation to replay.
	params := []any{a.Identity.DeviceID, a.Identity.Generation, a.Identity.DeviceID, a.Identity.Generation, time.Now().Add(-24 * time.Hour).Unix()}
	placeholders := []string{}
	watched := map[string]bool{}
	for _, id := range watches.CommandIDs {
		if !idPattern.MatchString(id) || watched[id] {
			return ErrInvalid
		}
		watched[id] = true
		placeholders = append(placeholders, "?")
		params = append(params, id)
	}
	activeClause := ""
	if len(placeholders) > 0 {
		activeClause = " OR c.id IN(" + strings.Join(placeholders, ",") + ")"
	}
	query := `SELECT d.command_json,d.receipt_json,c.result_proof_json,c.id,c.request_hash FROM agent_delegations d JOIN agent_commands c ON c.id=d.command_id WHERE c.device_id=? AND c.generation=? AND c.state='succeeded' AND c.acknowledged=1 AND (c.id IN(SELECT id FROM agent_commands WHERE device_id=? AND generation=? AND state='succeeded' AND acknowledged=1 AND created_at>? ORDER BY created_at DESC,id DESC LIMIT 100)` + activeClause + `) ORDER BY c.created_at DESC,c.id DESC`
	rows, err := a.Ledger.db.QueryContext(ctx, query, params...)
	if err != nil {
		for _, id := range watches.CommandIDs {
			_ = a.invalidateDeploymentWatch(ctx, id)
		}
		return err
	}
	pending := []pendingDelegation{}
	for rows.Next() {
		var command, receipt, proof, id, hash string
		var p pendingDelegation
		var prior DeploymentEvidence
		if err = rows.Scan(&command, &receipt, &proof, &id, &hash); err != nil {
			break
		}
		if json.Unmarshal([]byte(command), &p.command) != nil || json.Unmarshal([]byte(receipt), &p.receipt) != nil || json.Unmarshal([]byte(proof), &prior) != nil {
			err = ErrInvalid
			break
		}
		// A lost Start ACK leaves an empty reference; the committed terminal proof
		// supplies the only reference that may subsequently be observed.
		if p.receipt.ReferenceID == "" {
			p.receipt.ReferenceID = prior.ReferenceID
		}
		if !validDelegation(p.command, p.receipt, false) || p.command.ID != id || p.command.DeviceID != a.Identity.DeviceID || p.command.Generation != a.Identity.Generation || CommandDigest(p.command) != hash || !validDeploymentResult(p.command, Result{State: "succeeded", Evidence: &prior}, time.Now().UTC()) {
			err = ErrInvalid
			break
		}
		delete(watched, id)
		pending = append(pending, p)
	}
	rowErr := rows.Err()
	_ = rows.Close()
	if err != nil {
		// Preserve the primary journal error while attempting to invalidate all
		// active watches; a failed transport can only let old proof expire.
		for _, id := range watches.CommandIDs {
			_ = a.invalidateDeploymentWatch(ctx, id)
		}
		return err
	}
	if rowErr != nil {
		for _, id := range watches.CommandIDs {
			_ = a.invalidateDeploymentWatch(ctx, id)
		}
		return rowErr
	}
	if len(watched) > 0 {
		for id := range watched {
			if err = a.invalidateDeploymentWatch(ctx, id); err != nil {
				return err
			}
		}
		return ErrConflict
	}
	if len(pending) == 0 {
		a.lastDeploymentObservation = time.Now()
		return nil
	}
	executor, ok := a.Executor.(DeploymentExecutor)
	if !ok {
		for _, id := range watches.CommandIDs {
			_ = a.invalidateDeploymentWatch(ctx, id)
		}
		return ErrInvalid
	}
	for _, p := range pending {
		observeCtx, cancel := context.WithTimeout(ctx, 12*time.Second)
		result := executor.Observe(observeCtx, p.command, p.receipt)
		cancel()
		if !validResult(result) || !validDeploymentResult(p.command, result, time.Now().UTC()) || result.State == "in_progress" {
			result = Result{State: "needs_attention", ErrorCode: "DEPLOYMENT_CURRENT_STATE_UNPROVEN"}
		}
		if err = a.Client.request(ctx, "POST", "/fleet/v1/commands/"+p.command.ID+"/observations", result, nil); err != nil {
			return err
		}
	}
	a.lastDeploymentObservation = time.Now()
	return nil
}

func (a *Agent) invalidateDeploymentWatch(ctx context.Context, id string) error {
	return a.Client.request(ctx, "POST", "/fleet/v1/commands/"+id+"/observations", Result{State: "needs_attention", ErrorCode: "DEPLOYMENT_LOCAL_JOURNAL_UNPROVEN"}, nil)
}
