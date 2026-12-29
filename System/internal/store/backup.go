package store

import (
	"context"
	"database/sql"
	"encoding/json"
	"errors"
	"time"

	"dotger.local/os/internal/domain"
	"dotger.local/os/internal/maintenance"
)

type BackupPolicy struct {
	RepositoryID    string    `json:"repositoryId"`
	ActorID         string    `json:"-"`
	Enabled         bool      `json:"enabled"`
	IntervalSeconds int       `json:"intervalSeconds"`
	Keep            int       `json:"keep"`
	Version         int64     `json:"version"`
	NextDue         time.Time `json:"nextDue"`
	UpdatedAt       time.Time `json:"updatedAt"`
}
type BackupRun struct {
	JobID        string          `json:"jobId"`
	RepositoryID string          `json:"repositoryId"`
	Action       string          `json:"action"`
	Archive      string          `json:"archive,omitempty"`
	State        string          `json:"state"`
	ErrorCode    string          `json:"errorCode,omitempty"`
	Result       json.RawMessage `json:"result,omitempty"`
	CreatedAt    time.Time       `json:"createdAt"`
}

func scanPolicy(row scanner) (BackupPolicy, error) {
	var p BackupPolicy
	var due, updated int64
	err := row.Scan(&p.RepositoryID, &p.ActorID, &p.Enabled, &p.IntervalSeconds, &p.Keep, &p.Version, &due, &updated)
	p.NextDue = time.Unix(due, 0).UTC()
	p.UpdatedAt = time.Unix(updated, 0).UTC()
	if errors.Is(err, sql.ErrNoRows) {
		err = ErrNotFound
	}
	return p, err
}

const policyColumns = "repository_id,actor_id,enabled,interval_seconds,keep_count,version,next_due,updated_at"

func (s *Store) BackupPolicies(ctx context.Context) ([]BackupPolicy, error) {
	rows, err := s.db.QueryContext(ctx, "SELECT "+policyColumns+" FROM backup_policies ORDER BY repository_id")
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	out := []BackupPolicy{}
	for rows.Next() {
		p, err := scanPolicy(rows)
		if err != nil {
			return nil, err
		}
		out = append(out, p)
	}
	return out, rows.Err()
}

// SaveBackupPolicy uses a version comparison so stale browser tabs cannot
// silently replace retention or scheduling. First creation expects version 0.
func (s *Store) SaveBackupPolicy(ctx context.Context, u domain.User, p BackupPolicy, expected int64, now time.Time) (BackupPolicy, error) {
	release, err := maintenance.Acquire()
	if err != nil {
		return p, err
	}
	defer release()
	if !domain.CanAdmin(u.Role) {
		return p, ErrForbidden
	}
	if expected < 0 || p.IntervalSeconds < 60 || p.IntervalSeconds > 2678400 || p.Keep < 1 || p.Keep > 1000 {
		return p, ErrConflict
	}
	tx, err := s.db.BeginTx(ctx, nil)
	if err != nil {
		return p, err
	}
	defer tx.Rollback()
	if _, err = tx.ExecContext(ctx, "UPDATE backup_policies SET version=version WHERE repository_id=?", p.RepositoryID); err != nil {
		return p, err
	}
	var role domain.Role
	if err = tx.QueryRowContext(ctx, "SELECT role FROM users WHERE id=?", u.ID).Scan(&role); err != nil {
		return p, err
	}
	if !domain.CanAdmin(role) {
		return p, ErrForbidden
	}
	var version int64
	err = tx.QueryRowContext(ctx, "SELECT version FROM backup_policies WHERE repository_id=?", p.RepositoryID).Scan(&version)
	if errors.Is(err, sql.ErrNoRows) {
		version = 0
	} else if err != nil {
		return p, err
	}
	if expected != version {
		return p, ErrConflict
	}
	p.Version = version + 1
	p.ActorID = u.ID
	p.NextDue = now.Add(time.Duration(p.IntervalSeconds) * time.Second)
	p.UpdatedAt = now
	_, err = tx.ExecContext(ctx, "INSERT INTO backup_policies(repository_id,actor_id,enabled,interval_seconds,keep_count,version,next_due,updated_at) VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(repository_id) DO UPDATE SET actor_id=excluded.actor_id,enabled=excluded.enabled,interval_seconds=excluded.interval_seconds,keep_count=excluded.keep_count,version=excluded.version,next_due=excluded.next_due,updated_at=excluded.updated_at", p.RepositoryID, u.ID, p.Enabled, p.IntervalSeconds, p.Keep, p.Version, p.NextDue.Unix(), now.Unix())
	if err != nil {
		return p, err
	}
	if err = audit(ctx, tx, u.ID, "backup.policy", p.RepositoryID, "updated", now); err != nil {
		return p, err
	}
	return p, tx.Commit()
}

// QueueBackup saves both request evidence and encrypted job in one transaction.
// scheduled != nil additionally consumes exactly the due policy version/time.
func (s *Store) QueueBackup(ctx context.Context, u domain.User, j domain.Job, repository, action, archive, key, hash string, scheduled *BackupPolicy, now time.Time) (domain.Job, bool, error) {
	return s.queueBackup(ctx, u, j, repository, action, archive, key, hash, scheduled, nil, now)
}

type manualPolicy struct {
	loaded   int64
	reviewed *int64
}

// A replay is resolved before comparing versions. This lets a browser recover
// an already accepted job even if another administrator has changed retention.
func (s *Store) QueueManualBackup(ctx context.Context, u domain.User, j domain.Job, repository, action, archive, key, hash string, loaded int64, reviewed *int64, now time.Time) (domain.Job, bool, error) {
	return s.queueBackup(ctx, u, j, repository, action, archive, key, hash, nil, &manualPolicy{loaded, reviewed}, now)
}

func (s *Store) queueBackup(ctx context.Context, u domain.User, j domain.Job, repository, action, archive, key, hash string, scheduled *BackupPolicy, manual *manualPolicy, now time.Time) (domain.Job, bool, error) {
	release, err := maintenance.Acquire()
	if err != nil {
		return j, false, err
	}
	defer release()
	now = now.UTC().Truncate(time.Second)
	if !domain.CanAdmin(u.Role) {
		return j, false, ErrForbidden
	}
	if j.Operation != "backup."+action || j.TargetID != repository {
		return j, false, ErrConflict
	}
	tx, err := s.db.BeginTx(ctx, nil)
	if err != nil {
		return j, false, err
	}
	defer tx.Rollback()
	if _, err = tx.ExecContext(ctx, "UPDATE users SET created_at=created_at WHERE id=?", u.ID); err != nil {
		return j, false, err
	}
	var role string
	if err = tx.QueryRowContext(ctx, "SELECT role FROM users WHERE id=?", u.ID).Scan(&role); err != nil {
		return j, false, err
	}
	if !domain.CanAdmin(domain.Role(role)) || action == "restore" && (u.Role != domain.Owner || domain.Role(role) != domain.Owner) {
		return j, false, ErrForbidden
	}
	var old string
	err = tx.QueryRowContext(ctx, "SELECT request_hash FROM jobs WHERE actor_id=? AND idempotency_key=?", u.ID, key).Scan(&old)
	if err == nil {
		if old != hash {
			return j, false, ErrConflict
		}
		j, err = scanJob(tx.QueryRowContext(ctx, "SELECT "+jobColumns+" FROM jobs WHERE actor_id=? AND idempotency_key=?", u.ID, key))
		if err != nil {
			return j, false, err
		}
		return j, false, tx.Commit()
	}
	if !errors.Is(err, sql.ErrNoRows) {
		return j, false, err
	}
	if manual != nil && action == "create" {
		var version int64
		if err = tx.QueryRowContext(ctx, "SELECT COALESCE((SELECT version FROM backup_policies WHERE repository_id=?),0)", repository).Scan(&version); err != nil {
			return j, false, err
		}
		if version != manual.loaded || manual.reviewed != nil && version != *manual.reviewed {
			return j, false, ErrConflict
		}
	}
	var active int
	if err = tx.QueryRowContext(ctx, "SELECT count(*) FROM jobs WHERE resource_key=? AND state IN ('queued','running','needs_attention')", "backup:"+repository).Scan(&active); err != nil {
		return j, false, err
	}
	if active != 0 {
		return j, false, ErrConflict
	}
	if scheduled != nil {
		result, err := tx.ExecContext(ctx, "UPDATE backup_policies SET next_due=?,updated_at=? WHERE repository_id=? AND enabled=1 AND version=? AND next_due=? AND next_due<=?", now.Add(time.Duration(scheduled.IntervalSeconds)*time.Second).Unix(), now.Unix(), repository, scheduled.Version, scheduled.NextDue.Unix(), now.Unix())
		if err != nil {
			return j, false, err
		}
		count, _ := result.RowsAffected()
		if count != 1 {
			return j, false, ErrConflict
		}
	}
	_, err = tx.ExecContext(ctx, "INSERT INTO jobs(id,actor_id,operation,target_id,resource_key,payload,idempotency_key,request_hash,state,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?, 'queued',?,?)", j.ID, u.ID, j.Operation, repository, "backup:"+repository, j.Payload, key, hash, now.Unix(), now.Unix())
	if err != nil {
		return j, false, err
	}
	if _, err = tx.ExecContext(ctx, "INSERT INTO backup_runs(job_id,repository_id,action,archive_name,created_at) VALUES(?,?,?,?,?)", j.ID, repository, action, archive, now.Unix()); err != nil {
		return j, false, err
	}
	if err = audit(ctx, tx, u.ID, "backup.queue", j.ID, "queued", now); err != nil {
		return j, false, err
	}
	j.ActorID = u.ID
	j.State = "queued"
	j.CreatedAt = now
	j.UpdatedAt = now
	return j, true, tx.Commit()
}

func (s *Store) BackupRuns(ctx context.Context, limit, offset int) ([]BackupRun, error) {
	return s.BackupRunsFor(ctx, "", limit, offset)
}

func (s *Store) BackupRunsFor(ctx context.Context, repository string, limit, offset int) ([]BackupRun, error) {
	query := "SELECT b.job_id,b.repository_id,b.action,b.archive_name,j.state,j.error_code,b.result_json,b.created_at FROM backup_runs b JOIN jobs j ON j.id=b.job_id"
	var args []any
	if repository != "" {
		query += " WHERE b.repository_id=?"
		args = append(args, repository)
	}
	query += " ORDER BY b.created_at DESC,b.job_id DESC LIMIT ? OFFSET ?"
	rows, err := s.db.QueryContext(ctx, query, append(args, limit, offset)...)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	out := []BackupRun{}
	for rows.Next() {
		var r BackupRun
		var raw []byte
		var created int64
		if err = rows.Scan(&r.JobID, &r.RepositoryID, &r.Action, &r.Archive, &r.State, &r.ErrorCode, &raw, &created); err != nil {
			return nil, err
		}
		if raw != nil {
			r.Result = json.RawMessage(raw)
		}
		r.CreatedAt = time.Unix(created, 0).UTC()
		out = append(out, r)
	}
	return out, rows.Err()
}

// FinishBackup atomically binds the authenticated evidence to the fenced result.
func (s *Store) FinishBackup(ctx context.Context, j domain.Job, state, code string, evidence []byte, now time.Time) error {
	if state != "succeeded" && state != "failed" && state != "needs_attention" {
		return ErrConflict
	}
	if len(evidence) > 1<<20 {
		return ErrConflict
	}
	tx, err := s.db.BeginTx(ctx, nil)
	if err != nil {
		return err
	}
	defer tx.Rollback()
	r, err := tx.ExecContext(ctx, "UPDATE jobs SET state=?,error_code=?,updated_at=?,lease_until=NULL WHERE id=? AND state='running' AND fence=?", state, code, now.Unix(), j.ID, j.Fence)
	if err != nil {
		return err
	}
	n, _ := r.RowsAffected()
	if n != 1 {
		return ErrConflict
	}
	if _, err = tx.ExecContext(ctx, "UPDATE backup_runs SET result_json=? WHERE job_id=?", evidence, j.ID); err != nil {
		return err
	}
	if err = audit(ctx, tx, j.ActorID, "backup.complete", j.ID, state, now); err != nil {
		return err
	}
	return tx.Commit()
}

func (s *Store) ReconcileBackup(ctx context.Context, u domain.User, id string, fence int64, state string, evidence []byte, reasonHash string, now time.Time) error {
	if u.Role != domain.Owner {
		return ErrForbidden
	}
	if len(evidence) == 0 || len(evidence) > 1<<20 {
		return ErrConflict
	}
	if state != "succeeded" && state != "failed" {
		return ErrConflict
	}
	code := ""
	if state == "failed" {
		code = "OWNER_REVIEWED_FAILURE"
	}
	release, err := maintenance.Acquire()
	if err != nil {
		return err
	}
	defer release()
	tx, err := s.db.BeginTx(ctx, nil)
	if err != nil {
		return err
	}
	defer tx.Rollback()
	r, err := tx.ExecContext(ctx, "UPDATE jobs SET state=?,error_code=?,fence=fence+1,lease_until=NULL,updated_at=? WHERE id=? AND state='needs_attention' AND fence=? AND operation LIKE 'backup.%' AND EXISTS (SELECT 1 FROM users WHERE id=? AND role='owner')", state, code, now.Unix(), id, fence, u.ID)
	if err != nil {
		return err
	}
	n, _ := r.RowsAffected()
	if n != 1 {
		return ErrConflict
	}
	if _, err = tx.ExecContext(ctx, "UPDATE backup_runs SET result_json=? WHERE job_id=?", evidence, id); err != nil {
		return err
	}
	if err = audit(ctx, tx, u.ID, "backup.reconcile", id, state+":"+reasonHash, now); err != nil {
		return err
	}
	return tx.Commit()
}
