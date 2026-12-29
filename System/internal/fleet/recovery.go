package fleet

import (
	"context"
	"time"
)

// QuarantineRestored invalidates every resurrected pairing and device identity
// before the restored manager listener is started. The original CA is retained;
// every device must be explicitly re-enrolled at a strictly newer generation.
// Callers must hold the offline service boundary; this is never an HTTP route.
func (s *Store) QuarantineRestored(ctx context.Context, evidenceSHA256 string, now time.Time) (int64, error) {
	if !digestPattern.MatchString(evidenceSHA256) {
		return 0, ErrInvalid
	}
	tx, err := s.transaction(ctx)
	if err != nil {
		return 0, err
	}
	defer tx.Rollback()
	if _, err = tx.ExecContext(ctx, "DELETE FROM fleet_pairings"); err != nil {
		return 0, err
	}
	result, err := tx.ExecContext(ctx, "UPDATE fleet_devices SET status='revoked',generation=generation+1,certificate_sha256='',certificate_expires=0,certificate_pem='',previous_certificate_sha256='',previous_certificate_until=0,last_seen=0")
	if err != nil {
		return 0, err
	}
	count, err := result.RowsAffected()
	if err != nil {
		return 0, err
	}
	if _, err = tx.ExecContext(ctx, "UPDATE fleet_commands SET state=CASE state WHEN 'queued' THEN 'failed' ELSE 'needs_attention' END,error_code='MANAGER_RESTORED_NO_REPLAY',updated_at=? WHERE state IN('queued','leased')", now.Unix()); err != nil {
		return 0, err
	}
	if _, err = tx.ExecContext(ctx, "UPDATE fleet_rollouts SET state='aborted',revision=revision+1,error_code='MANAGER_RESTORED_NO_REPLAY',updated_at=? WHERE state NOT IN('complete','aborted')", now.Unix()); err != nil {
		return 0, err
	}
	if err = audit(ctx, tx, "offline-owner", "fleet.restore.quarantine", evidenceSHA256, "all_identities_revoked", now); err != nil {
		return 0, err
	}
	if err = tx.Commit(); err != nil {
		return 0, err
	}
	return count, nil
}
