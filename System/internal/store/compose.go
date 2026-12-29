package store

import (
	"context"
	"database/sql"
	"encoding/hex"
	"errors"
	"strings"
	"time"

	"dotger.local/os/internal/domain"
	"dotger.local/os/internal/maintenance"
)

type ComposeRevision struct {
	ID             string    `json:"id"`
	ProjectID      string    `json:"projectId"`
	Sequence       int64     `json:"sequence"`
	JobID          string    `json:"jobId"`
	Definition     []byte    `json:"-"`
	DefinitionHash string    `json:"definitionHash"`
	Operation      string    `json:"operation"`
	State          string    `json:"state"`
	ErrorCode      string    `json:"errorCode,omitempty"`
	CreatedAt      time.Time `json:"createdAt"`
}

const composeIdentity = "c.id,c.project_id,c.sequence,c.job_id,"
const composeStatus = ",c.definition_hash,c.operation,j.state,j.error_code,c.created_at"
const composeColumns = composeIdentity + "c.definition" + composeStatus
const composeMetadata = composeIdentity + "NULL" + composeStatus

func scanCompose(row scanner) (ComposeRevision, error) {
	var v ComposeRevision
	var created int64
	err := row.Scan(&v.ID, &v.ProjectID, &v.Sequence, &v.JobID, &v.Definition, &v.DefinitionHash, &v.Operation, &v.State, &v.ErrorCode, &created)
	if errors.Is(err, sql.ErrNoRows) {
		err = ErrNotFound
	}
	v.CreatedAt = time.Unix(created, 0).UTC()
	return v, err
}
func (s *Store) ComposeRevisions(ctx context.Context, actor domain.User, project string, limit, offset int) ([]ComposeRevision, error) {
	if _, err := s.Project(ctx, actor, project); err != nil {
		return nil, err
	}
	// Polling history must not copy up to 500 encrypted 48 KiB definitions.
	rows, err := s.db.QueryContext(ctx, "SELECT "+composeMetadata+" FROM compose_revisions c JOIN jobs j ON j.id=c.job_id WHERE c.project_id=? ORDER BY c.sequence DESC LIMIT ? OFFSET ?", project, limit, offset)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	out := []ComposeRevision{}
	for rows.Next() {
		v, err := scanCompose(rows)
		if err != nil {
			return nil, err
		}
		out = append(out, v)
	}
	return out, rows.Err()
}

// LastAppliedCompose returns only metadata, bounded by the caller's observed
// head. Failed attempts and stop jobs are not a baseline for a service diff.
func (s *Store) LastAppliedCompose(ctx context.Context, actor domain.User, project string, head int64) (*ComposeRevision, error) {
	if !domain.CanAdmin(actor.Role) {
		return nil, ErrForbidden
	}
	if _, err := s.Project(ctx, actor, project); err != nil {
		return nil, err
	}
	v, err := scanCompose(s.db.QueryRowContext(ctx, "SELECT "+composeMetadata+`
		FROM compose_revisions c JOIN jobs j ON j.id=c.job_id
		WHERE c.project_id=? AND c.sequence<=? AND c.operation='compose.apply' AND j.state='succeeded'
		ORDER BY c.sequence DESC LIMIT 1`, project, head))
	if errors.Is(err, ErrNotFound) {
		return nil, nil
	}
	if err != nil {
		return nil, err
	}
	return &v, nil
}
func (s *Store) ComposeRevision(ctx context.Context, actor domain.User, project, id string) (ComposeRevision, error) {
	if !domain.CanAdmin(actor.Role) {
		return ComposeRevision{}, ErrForbidden
	}
	if _, err := s.Project(ctx, actor, project); err != nil {
		return ComposeRevision{}, err
	}
	return scanCompose(s.db.QueryRowContext(ctx, "SELECT "+composeColumns+" FROM compose_revisions c JOIN jobs j ON j.id=c.job_id WHERE c.project_id=? AND c.id=?", project, id))
}

// QueueCompose commits the encrypted desired revision and its durable job together.
// Idempotency replay precedes CAS so a retried accepted request remains replayable.
func (s *Store) QueueCompose(ctx context.Context, actor domain.User, v ComposeRevision, job domain.Job, expected int64, key, requestHash string, now time.Time) (ComposeRevision, domain.Job, bool, error) {
	return s.queueCompose(ctx, actor, v, job, expected, nil, key, requestHash, now)
}

// QueueComposeBoundSource also fences the exact source definition under the
// same writer transaction as sequence CAS. Existing web callers retain their
// original QueueCompose contract.
func (s *Store) QueueComposeBoundSource(ctx context.Context, actor domain.User, v ComposeRevision, job domain.Job, expected int64, sourceSHA256, key, requestHash string, now time.Time) (ComposeRevision, domain.Job, bool, error) {
	decoded, err := hex.DecodeString(sourceSHA256)
	if (expected == 0 && sourceSHA256 != "") || (expected > 0 && (err != nil || len(decoded) != 32 || strings.ToLower(sourceSHA256) != sourceSHA256)) {
		return v, job, false, ErrConflict
	}
	return s.queueCompose(ctx, actor, v, job, expected, &sourceSHA256, key, requestHash, now)
}
func (s *Store) queueCompose(ctx context.Context, actor domain.User, v ComposeRevision, job domain.Job, expected int64, sourceSHA256 *string, key, requestHash string, now time.Time) (ComposeRevision, domain.Job, bool, error) {
	releaseAdmission, gateErr := maintenance.Acquire()
	if gateErr != nil {
		return v, job, false, gateErr
	}
	defer releaseAdmission()

	now = now.UTC().Truncate(time.Second)
	if !domain.CanAdmin(actor.Role) {
		return v, job, false, ErrForbidden
	}
	if expected < 0 || v.Operation != job.Operation || job.TargetID != v.ProjectID || (v.Operation != "compose.apply" && v.Operation != "compose.stop") {
		return v, job, false, ErrConflict
	}
	tx, err := s.db.BeginTx(ctx, nil)
	if err != nil {
		return v, job, false, err
	}
	defer tx.Rollback()
	if _, err = tx.ExecContext(ctx, "UPDATE projects SET updated_at=updated_at WHERE id=?", v.ProjectID); err != nil {
		return v, job, false, err
	}
	// Session checks can predate a concurrent demotion. Recheck every admission
	// while holding the same writer transaction as the sequence comparison.
	var persistedRole domain.Role
	if err = tx.QueryRowContext(ctx, "SELECT role FROM users WHERE id=?", actor.ID).Scan(&persistedRole); err != nil || !domain.CanAdmin(persistedRole) {
		return v, job, false, ErrForbidden
	}
	var exists int
	if err = tx.QueryRowContext(ctx, "SELECT count(*) FROM projects WHERE id=?", v.ProjectID).Scan(&exists); err != nil {
		return v, job, false, err
	}
	if exists != 1 {
		return v, job, false, ErrNotFound
	}
	var oldHash string
	err = tx.QueryRowContext(ctx, "SELECT request_hash FROM jobs WHERE actor_id=? AND idempotency_key=?", actor.ID, key).Scan(&oldHash)
	if err == nil {
		if oldHash != requestHash {
			return v, job, false, ErrConflict
		}
		job, err = scanJob(tx.QueryRowContext(ctx, "SELECT "+jobColumns+" FROM jobs WHERE actor_id=? AND idempotency_key=?", actor.ID, key))
		if err != nil {
			return v, job, false, err
		}
		v, err = scanCompose(tx.QueryRowContext(ctx, "SELECT "+composeColumns+" FROM compose_revisions c JOIN jobs j ON j.id=c.job_id WHERE c.job_id=?", job.ID))
		return v, job, false, err
	}
	if !errors.Is(err, sql.ErrNoRows) {
		return v, job, false, err
	}
	var current int64
	if err = tx.QueryRowContext(ctx, "SELECT COALESCE(max(sequence),0) FROM compose_revisions WHERE project_id=?", v.ProjectID).Scan(&current); err != nil {
		return v, job, false, err
	}
	if current != expected {
		return v, job, false, ErrConflict
	}
	if sourceSHA256 != nil && current > 0 {
		var currentHash string
		if err = tx.QueryRowContext(ctx, "SELECT definition_hash FROM compose_revisions WHERE project_id=? AND sequence=?", v.ProjectID, current).Scan(&currentHash); err != nil {
			return v, job, false, err
		}
		if currentHash != *sourceSHA256 {
			return v, job, false, ErrConflict
		}
	}
	// Do this after accepted idempotency replay and inside the same CAS
	// transaction; a retried old stop remains replayable after a later deploy.
	if v.Operation == "compose.stop" {
		var latestHash string
		if current == 0 {
			return v, job, false, ErrConflict
		}
		if err = tx.QueryRowContext(ctx, "SELECT definition_hash FROM compose_revisions WHERE project_id=? AND sequence=?", v.ProjectID, current).Scan(&latestHash); err != nil {
			return v, job, false, err
		}
		if latestHash != v.DefinitionHash {
			return v, job, false, ErrConflict
		}
	}
	var busy int
	if err = tx.QueryRowContext(ctx, "SELECT count(*) FROM jobs WHERE resource_key=? AND state IN ('queued','running','needs_attention')", "compose:"+v.ProjectID).Scan(&busy); err != nil {
		return v, job, false, err
	}
	if busy > 0 {
		return v, job, false, ErrConflict
	}
	if _, err = tx.ExecContext(ctx, "INSERT INTO jobs(id,actor_id,operation,target_id,resource_key,payload,idempotency_key,request_hash,state,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?, 'queued',?,?)", job.ID, actor.ID, job.Operation, job.TargetID, "compose:"+v.ProjectID, job.Payload, key, requestHash, now.Unix(), now.Unix()); err != nil {
		return v, job, false, err
	}
	v.Sequence = current + 1
	v.JobID = job.ID
	v.State = "queued"
	v.CreatedAt = now
	if _, err = tx.ExecContext(ctx, "INSERT INTO compose_revisions(id,project_id,sequence,job_id,definition,definition_hash,operation,created_at) VALUES(?,?,?,?,?,?,?,?)", v.ID, v.ProjectID, v.Sequence, job.ID, v.Definition, v.DefinitionHash, v.Operation, now.Unix()); err != nil {
		return v, job, false, err
	}
	if err = audit(ctx, tx, actor.ID, "compose.queue", v.ProjectID, "queued", now); err != nil {
		return v, job, false, err
	}
	job.ActorID = actor.ID
	job.State = "queued"
	job.CreatedAt = now
	job.UpdatedAt = now
	return v, job, true, tx.Commit()
}
