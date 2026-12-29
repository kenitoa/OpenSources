package fleet

import "context"

func (a *Agent) deliverResults(ctx context.Context) error {
	pending, err := a.Ledger.pending(ctx, a.Identity.DeviceID, a.Identity.Generation)
	if err != nil {
		return err
	}
	for _, p := range pending {
		if err = a.Client.request(ctx, "POST", "/fleet/v1/commands/"+p.ID+"/result", p.Result, nil); err != nil {
			return err
		}
		if _, err = a.Ledger.db.ExecContext(ctx, "UPDATE agent_commands SET acknowledged=1 WHERE id=?", p.ID); err != nil {
			return err
		}
	}
	return nil
}
