package store

import (
	"context"
	"database/sql"
	"dotger.local/os/internal/maintenance"
	"errors"
	"time"

	"dotger.local/os/internal/domain"
)

const jobColumns = "id,actor_id,operation,target_id,state,fence,created_at,updated_at,error_code,payload"

type scanner interface{ Scan(...any) error }

func scanJob(row scanner) (domain.Job, error) {
	var j domain.Job
	var created, updated int64
	err := row.Scan(&j.ID, &j.ActorID, &j.Operation, &j.TargetID, &j.State, &j.Fence, &created, &updated, &j.ErrorCode, &j.Payload)
	j.CreatedAt = time.Unix(created, 0).UTC()
	j.UpdatedAt = time.Unix(updated, 0).UTC()
	if errors.Is(err, sql.ErrNoRows) {
		err = ErrNotFound
	}
	return j, err
}

func (s *Store) CreateJob(ctx context.Context, actor domain.User, job domain.Job, resource, key, requestHash string, now time.Time) (domain.Job, bool, error) {
	releaseAdmission, gateErr := maintenance.Acquire()
	if gateErr != nil {
		return domain.Job{}, false, gateErr
	}
	defer releaseAdmission()

	if !domain.CanAdmin(actor.Role) {
		return domain.Job{}, false, ErrForbidden
	}
	tx, err := s.db.BeginTx(ctx, nil)
	if err != nil {
		return domain.Job{}, false, err
	}
	defer tx.Rollback()
	result, err := tx.ExecContext(ctx, "INSERT INTO jobs(id,actor_id,operation,target_id,resource_key,payload,idempotency_key,request_hash,state,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?, 'queued',?,?) ON CONFLICT(actor_id,idempotency_key) DO NOTHING", job.ID, actor.ID, job.Operation, job.TargetID, resource, job.Payload, key, requestHash, now.Unix(), now.Unix())
	if err != nil {
		return domain.Job{}, false, err
	}
	inserted, _ := result.RowsAffected()
	var existingHash string
	if err = tx.QueryRowContext(ctx, "SELECT request_hash FROM jobs WHERE actor_id=? AND idempotency_key=?", actor.ID, key).Scan(&existingHash); err != nil {
		return domain.Job{}, false, err
	}
	if existingHash != requestHash {
		return domain.Job{}, false, ErrConflict
	}
	job, err = scanJob(tx.QueryRowContext(ctx, "SELECT "+jobColumns+" FROM jobs WHERE actor_id=? AND idempotency_key=?", actor.ID, key))
	if err != nil {
		return domain.Job{}, false, err
	}
	if inserted == 1 {
		if err = audit(ctx, tx, actor.ID, "job.queue", job.ID, "queued", now); err != nil {
			return domain.Job{}, false, err
		}
	}
	return job, inserted == 1, tx.Commit()
}

func (s *Store) Jobs(ctx context.Context, actor domain.User, limit, offset int) ([]domain.Job, error) {
	return s.SearchJobs(ctx, actor, limit, offset, "")
}

func (s *Store) SearchJobs(ctx context.Context, actor domain.User, limit, offset int, search string) ([]domain.Job, error) {
	// History and the dashboard never execute jobs. Keep encrypted payloads out of the result set.
	query := "SELECT id,actor_id,operation,target_id,state,fence,created_at,updated_at,error_code,NULL FROM jobs WHERE 1=1"
	var args []any
	if !domain.CanAdmin(actor.Role) {
		query += " AND actor_id=?"
		args = append(args, actor.ID)
	}
	if search != "" {
		query += " AND instr(lower(id||' '||operation||' '||target_id||' '||state||' '||coalesce(error_code,'')),lower(?))>0"
		args = append(args, search)
	}
	query += " ORDER BY created_at DESC,id DESC LIMIT ? OFFSET ?"
	args = append(args, limit, offset)
	rows, err := s.db.QueryContext(ctx, query, args...)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	items := []domain.Job{}
	for rows.Next() {
		job, err := scanJob(rows)
		if err != nil {
			return nil, err
		}
		items = append(items, job)
	}
	return items, rows.Err()
}

func (s *Store) Job(ctx context.Context, actor domain.User, id string) (domain.Job, error) {
	j, err := scanJob(s.db.QueryRowContext(ctx, "SELECT "+jobColumns+" FROM jobs WHERE id=?", id))
	if err != nil {
		return j, err
	}
	if actor.ID != j.ActorID && !domain.CanAdmin(actor.Role) {
		return domain.Job{}, ErrNotFound
	}
	return j, nil
}

// Claim never retries a previous running operation. Its external outcome may be unknown.
func (s *Store) Claim(ctx context.Context, now time.Time) (domain.Job, error) {
	tx, err := s.db.BeginTx(ctx, nil)
	if err != nil {
		return domain.Job{}, err
	}
	defer tx.Rollback()
	// The first write acquires the SQLite writer lock before inspecting the queue.
	if _, err = tx.ExecContext(ctx, "INSERT INTO audit_events(id,actor_id,operation,target_id,outcome,created_at) SELECT lower(hex(randomblob(16))),actor_id,'job.lease_expired',id,'needs_attention',? FROM jobs WHERE state='running' AND lease_until<=?", now.Unix(), now.Unix()); err != nil {
		return domain.Job{}, err
	}
	if _, err = tx.ExecContext(ctx, "UPDATE jobs SET state='needs_attention',error_code='WORKER_LEASE_EXPIRED',updated_at=? WHERE state='running' AND lease_until<=?", now.Unix(), now.Unix()); err != nil {
		return domain.Job{}, err
	}
	j, err := scanJob(tx.QueryRowContext(ctx, "SELECT "+jobColumns+" FROM jobs j WHERE j.state='queued' AND NOT EXISTS(SELECT 1 FROM jobs active WHERE active.resource_key=j.resource_key AND active.state IN ('running','needs_attention')) ORDER BY j.created_at,j.id LIMIT 1"))
	if err != nil {
		if errors.Is(err, ErrNotFound) {
			if commitErr := tx.Commit(); commitErr != nil {
				return j, commitErr
			}
		}
		return j, err
	}
	result, err := tx.ExecContext(ctx, "UPDATE jobs SET state='running',fence=fence+1,lease_until=?,updated_at=? WHERE id=? AND state='queued'", now.Add(5*time.Minute).Unix(), now.Unix(), j.ID)
	if err != nil {
		return j, err
	}
	if count, _ := result.RowsAffected(); count != 1 {
		return j, ErrConflict
	}
	j.State = "running"
	j.Fence++
	j.UpdatedAt = now
	if err = audit(ctx, tx, j.ActorID, "job.claim", j.ID, "running", now); err != nil {
		return j, err
	}
	return j, tx.Commit()
}

func (s *Store) Finish(ctx context.Context, j domain.Job, state, code string, now time.Time) error {
	if state != "succeeded" && state != "failed" && state != "needs_attention" {
		return ErrConflict
	}
	tx, err := s.db.BeginTx(ctx, nil)
	if err != nil {
		return err
	}
	defer tx.Rollback()
	result, err := tx.ExecContext(ctx, "UPDATE jobs SET state=?,error_code=?,updated_at=?,lease_until=NULL WHERE id=? AND state='running' AND fence=?", state, code, now.Unix(), j.ID, j.Fence)
	if err != nil {
		return err
	}
	if count, _ := result.RowsAffected(); count != 1 {
		return ErrConflict
	}
	if err = audit(ctx, tx, j.ActorID, "job.complete", j.ID, state, now); err != nil {
		return err
	}
	return tx.Commit()
}

func (s *Store) CancelJob(ctx context.Context, actor domain.User, id string, now time.Time) error {
	if !domain.CanAdmin(actor.Role) {
		return ErrForbidden
	}
	j, err := s.Job(ctx, actor, id)
	if err != nil {
		return err
	}
	if j.State != "queued" {
		return ErrConflict
	}
	tx, err := s.db.BeginTx(ctx, nil)
	if err != nil {
		return err
	}
	defer tx.Rollback()
	result, err := tx.ExecContext(ctx, "UPDATE jobs SET state='cancelled',updated_at=? WHERE id=? AND state='queued'", now.Unix(), id)
	if err != nil {
		return err
	}
	if n, _ := result.RowsAffected(); n != 1 {
		return ErrConflict
	}
	if err = audit(ctx, tx, actor.ID, "job.cancel", id, "cancelled", now); err != nil {
		return err
	}
	return tx.Commit()
}
