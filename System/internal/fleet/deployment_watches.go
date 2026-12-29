package fleet

import (
	"context"
)

type DeploymentWatches struct {
	CommandIDs []string `json:"commandIds"`
	Truncated  bool     `json:"truncated"`
}

// Active rollout watches outlive a single observation window and its pauses.
// This endpoint is read-only and can never supply an executable command.
func (s *Store) DeploymentWatches(ctx context.Context, device string, generation int64) (DeploymentWatches, error) {
	result := DeploymentWatches{CommandIDs: []string{}}
	rows, err := s.db.QueryContext(ctx, `SELECT DISTINCT c.id FROM fleet_commands c
 JOIN fleet_devices d ON d.id=c.device_id AND d.generation=c.generation
 JOIN fleet_rollout_targets t ON t.command_id=c.id JOIN fleet_rollouts r ON r.id=t.rollout_id
 WHERE c.device_id=? AND c.generation=? AND d.status='active' AND c.state='succeeded'
 AND c.operation IN('compose.apply','os.update') AND c.result_proof_json<>''
 AND r.state NOT IN('complete','aborted') ORDER BY c.id LIMIT 1001`, device, generation)
	if err != nil {
		return result, err
	}
	defer rows.Close()
	for rows.Next() {
		var id string
		if err = rows.Scan(&id); err != nil {
			return result, err
		}
		if len(result.CommandIDs) == 1000 {
			result.Truncated = true
			break
		}
		result.CommandIDs = append(result.CommandIDs, id)
	}
	return result, rows.Err()
}
