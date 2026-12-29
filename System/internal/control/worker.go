package control

import (
	"context"
	"encoding/json"
	"errors"
	"log/slog"
	"strings"
	"time"

	"dotger.local/os/internal/backup"
	"dotger.local/os/internal/domain"
	"dotger.local/os/internal/maintenance"
	"dotger.local/os/internal/security"
	"dotger.local/os/internal/store"
)

type Worker struct {
	Backup *backup.Manager
	Store  *store.Store
	Vault  *security.Vault
	Broker *Broker
	Logger *slog.Logger
}

func (w *Worker) Run(ctx context.Context) {
	ticker := time.NewTicker(time.Second)
	defer ticker.Stop()
	for {
		if err := w.Once(ctx); err != nil && !errors.Is(err, store.ErrNotFound) && !errors.Is(err, maintenance.ErrActive) && ctx.Err() == nil {
			w.Logger.Error("worker iteration failed", "service", "dotger-worker", "errorCode", "WORKER_STORE_ERROR")
		}
		select {
		case <-ctx.Done():
			return
		case <-ticker.C:
		}
	}
}
func (w *Worker) Once(ctx context.Context) error {
	release, err := maintenance.Acquire()
	if err != nil {
		return err
	}
	defer release()
	if err := w.scheduleBackups(ctx); err != nil {
		return err
	}
	j, err := w.Store.Claim(ctx, time.Now().UTC())
	if err != nil {
		return err
	}
	payload, err := w.Vault.Decrypt(j.Payload, j.ID)
	if strings.HasPrefix(j.Operation, "backup.") {
		return w.executeBackup(ctx, j, payload, err)
	}
	state, code := "succeeded", ""
	if err != nil {
		state, code = "failed", "PAYLOAD_DECRYPTION_FAILED"
	} else {
		opCtx, cancel := context.WithTimeout(ctx, 4*time.Minute)
		err = w.Broker.Operate(opCtx, j.ID, j.Fence, j.Operation, j.TargetID, payload)
		cancel()
		if err != nil {
			state, code = "failed", "BROKER_OPERATION_FAILED"
			var be *BrokerError
			if errors.As(err, &be) {
				code = be.Code
				if be.Uncertain {
					state = "needs_attention"
				}
			}
		}
	}
	// Shutdown cannot discard the result transition; a bounded cleanup context persists it.
	finishCtx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
	defer cancel()
	err = w.Store.Finish(finishCtx, j, state, code, time.Now().UTC())
	w.Logger.Info("operation completed", "service", "dotger-worker", "operation", j.Operation, "jobId", j.ID, "status", state, "errorCode", code)
	return err
}

func (w *Worker) scheduleBackups(ctx context.Context) error {
	if w.Backup == nil {
		return nil
	}
	items, err := w.Store.BackupPolicies(ctx)
	if err != nil {
		return err
	}
	now := time.Now().UTC()
	for _, p := range items {
		if !p.Enabled || p.NextDue.After(now) || !w.Backup.Has(p.RepositoryID) {
			continue
		}
		id := security.ID()
		q := backup.Request{RunID: id, RepositoryID: p.RepositoryID, Action: "create", Keep: p.Keep}
		raw, err := json.Marshal(q)
		if err != nil {
			return err
		}
		sealed, err := w.Vault.Encrypt(raw, id)
		if err != nil {
			return err
		}
		key := "backup-schedule:" + p.RepositoryID + ":" + jsonNumber(p.Version) + ":" + jsonNumber(p.NextDue.Unix())
		_, _, err = w.Store.QueueBackup(ctx, domain.User{ID: p.ActorID, Role: domain.Admin}, domain.Job{ID: id, Operation: "backup.create", TargetID: p.RepositoryID, Payload: sealed}, p.RepositoryID, "create", "", key, security.Digest(string(raw)), &p, now)
		if err != nil && !errors.Is(err, store.ErrConflict) && !errors.Is(err, store.ErrForbidden) {
			return err
		}
	}
	return nil
}
func (w *Worker) executeBackup(ctx context.Context, j domain.Job, payload []byte, decryptErr error) error {
	state, code := "succeeded", ""
	var evidence []byte
	if decryptErr != nil {
		state, code = "failed", "PAYLOAD_DECRYPTION_FAILED"
	} else if w.Backup == nil {
		state, code = "failed", "BACKUP_DISABLED"
	} else {
		var req backup.Request
		if err := json.Unmarshal(payload, &req); err != nil || req.RunID != j.ID || j.Operation != "backup."+req.Action || j.TargetID != req.RepositoryID {
			state, code = "failed", "BACKUP_PAYLOAD_INVALID"
		} else {
			// The inherited durable lease is five minutes; finish before it expires.
			opCtx, cancel := context.WithTimeout(ctx, 4*time.Minute)
			result, err := w.Backup.Execute(opCtx, req)
			cancel()
			if err != nil {
				state, code = "needs_attention", "BACKUP_OUTCOME_REVIEW_REQUIRED"
				if req.Action == "verify" {
					state, code = "failed", "BACKUP_VERIFICATION_FAILED"
				}
			} else {
				evidence, err = json.Marshal(result)
				if err != nil {
					state, code = "needs_attention", "BACKUP_EVIDENCE_FAILED"
				}
			}
		}
	}
	finish, cancel := context.WithTimeout(context.Background(), 10*time.Second)
	defer cancel()
	err := w.Store.FinishBackup(finish, j, state, code, evidence, time.Now().UTC())
	w.Logger.Info("backup operation completed", "service", "dotger-worker", "operation", j.Operation, "jobId", j.ID, "status", state, "errorCode", code)
	return err
}
