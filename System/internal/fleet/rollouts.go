package fleet

import (
	"context"
	"database/sql"
	"encoding/json"
	"strconv"
	"strings"
	"time"

	"dotger.local/os/internal/domain"
	"dotger.local/os/internal/maintenance"
	"dotger.local/os/internal/security"
)

type RolloutTarget struct {
	DeviceID   string `json:"deviceId"`
	Generation int64  `json:"generation"`
	TargetID   string `json:"targetId,omitempty"`
	CommandID  string `json:"commandId,omitempty"`
	State      string `json:"state"`
	ErrorCode  string `json:"errorCode,omitempty"`
	Batch      int    `json:"batch"`
}
type RolloutInput struct {
	Name           string          `json:"name"`
	Operation      string          `json:"operation"`
	Targets        []RolloutTarget `json:"targets"`
	Canary         int             `json:"canary"`
	BatchSize      int             `json:"batchSize"`
	ObserveSeconds int             `json:"observeSeconds"`
	TimeoutSeconds int             `json:"timeoutSeconds"`
	IdempotencyKey string          `json:"idempotencyKey"`
}
type Rollout struct {
	ID             string          `json:"id"`
	Name           string          `json:"name"`
	Operation      string          `json:"operation"`
	State          string          `json:"state"`
	Revision       int64           `json:"revision"`
	Canary         int             `json:"canary"`
	BatchSize      int             `json:"batchSize"`
	ObserveSeconds int             `json:"observeSeconds"`
	TimeoutSeconds int             `json:"timeoutSeconds"`
	Batch          int             `json:"batch"`
	ObserveUntil   time.Time       `json:"observeUntil"`
	CreatedAt      time.Time       `json:"createdAt"`
	UpdatedAt      time.Time       `json:"updatedAt"`
	ErrorCode      string          `json:"errorCode,omitempty"`
	Targets        []RolloutTarget `json:"targets"`
}

func (s *Store) CreateRollout(ctx context.Context, actor domain.User, in RolloutInput, now time.Time) (Rollout, error) {
	if !administrative(actor) {
		return Rollout{}, ErrForbidden
	}
	if strings.TrimSpace(in.Name) == "" || len(in.Name) > 80 || strings.ContainsAny(in.Name, "\r\n\x00") || !idemPattern.MatchString(in.IdempotencyKey) || len(in.Targets) < 1 || len(in.Targets) > 1000 || in.Canary < 1 || in.Canary > 10 || in.Canary > len(in.Targets) || in.BatchSize < 1 || in.BatchSize > 100 || in.ObserveSeconds < 30 || in.ObserveSeconds > 3600 || in.TimeoutSeconds < 60 || in.TimeoutSeconds > 86400 {
		return Rollout{}, ErrInvalid
	}
	seen := map[string]bool{}
	for _, target := range in.Targets {
		if !idPattern.MatchString(target.DeviceID) || target.Generation < 1 || seen[target.DeviceID] || target.CommandID != "" || target.State != "" || target.ErrorCode != "" || target.Batch != 0 || !validCommand(CommandInput{Operation: in.Operation, TargetID: target.TargetID, IdempotencyKey: in.IdempotencyKey}) {
			return Rollout{}, ErrInvalid
		}
		seen[target.DeviceID] = true
	}
	release, err := maintenance.Acquire()
	if err != nil {
		return Rollout{}, err
	}
	defer release()
	tx, err := s.transaction(ctx)
	if err != nil {
		return Rollout{}, err
	}
	defer tx.Rollback()
	raw, _ := json.Marshal(in)
	hash := security.Digest(string(raw))
	var existing, oldHash string
	err = tx.QueryRowContext(ctx, "SELECT id,request_hash FROM fleet_rollouts WHERE actor_id=? AND idempotency_key=?", actor.ID, in.IdempotencyKey).Scan(&existing, &oldHash)
	if err == nil {
		if oldHash != hash {
			return Rollout{}, ErrConflict
		}
		return readRollout(ctx, tx, existing)
	}
	if err != sql.ErrNoRows {
		return Rollout{}, err
	}
	id := security.ID()
	_, err = tx.ExecContext(ctx, "INSERT INTO fleet_rollouts(id,actor_id,name,operation,state,revision,canary,batch_size,observe_seconds,timeout_seconds,created_at,updated_at,idempotency_key,request_hash) VALUES(?,?,?,?,'planned',1,?,?,?,?,?,?,?,?)", id, actor.ID, in.Name, in.Operation, in.Canary, in.BatchSize, in.ObserveSeconds, in.TimeoutSeconds, now.Unix(), now.Unix(), in.IdempotencyKey, hash)
	if err != nil {
		return Rollout{}, err
	}
	for position, target := range in.Targets {
		var generation int64
		var status string
		if err = tx.QueryRowContext(ctx, "SELECT generation,status FROM fleet_devices WHERE id=?", target.DeviceID).Scan(&generation, &status); err == sql.ErrNoRows {
			return Rollout{}, ErrNotFound
		} else if err != nil {
			return Rollout{}, err
		}
		if generation != target.Generation || status != "active" {
			return Rollout{}, ErrConflict
		}
		if _, err = tx.ExecContext(ctx, "INSERT INTO fleet_rollout_targets(rollout_id,position,device_id,generation,target_id) VALUES(?,?,?,?,?)", id, position, target.DeviceID, generation, target.TargetID); err != nil {
			return Rollout{}, err
		}
	}
	if err = audit(ctx, tx, actor.ID, "fleet.rollout.create", id, "planned", now); err != nil {
		return Rollout{}, err
	}
	out, err := readRollout(ctx, tx, id)
	if err != nil {
		return Rollout{}, err
	}
	if err = tx.Commit(); err != nil {
		return Rollout{}, err
	}
	return out, nil
}

func readRollout(ctx context.Context, tx *sql.Tx, id string) (Rollout, error) {
	var r Rollout
	var observe, created, updated int64
	err := tx.QueryRowContext(ctx, "SELECT id,name,operation,state,revision,canary,batch_size,observe_seconds,timeout_seconds,batch,observe_until,created_at,updated_at,error_code FROM fleet_rollouts WHERE id=?", id).Scan(&r.ID, &r.Name, &r.Operation, &r.State, &r.Revision, &r.Canary, &r.BatchSize, &r.ObserveSeconds, &r.TimeoutSeconds, &r.Batch, &observe, &created, &updated, &r.ErrorCode)
	if err == sql.ErrNoRows {
		return r, ErrNotFound
	}
	if err != nil {
		return r, err
	}
	r.ObserveUntil = time.Unix(observe, 0).UTC()
	r.CreatedAt = time.Unix(created, 0).UTC()
	r.UpdatedAt = time.Unix(updated, 0).UTC()
	r.Targets = []RolloutTarget{}
	rows, err := tx.QueryContext(ctx, "SELECT t.device_id,t.generation,t.target_id,coalesce(t.command_id,''),coalesce(c.state,'pending'),coalesce(c.error_code,''),t.batch FROM fleet_rollout_targets t LEFT JOIN fleet_commands c ON c.id=t.command_id WHERE t.rollout_id=? ORDER BY t.position", id)
	if err != nil {
		return r, err
	}
	defer rows.Close()
	for rows.Next() {
		var t RolloutTarget
		if err = rows.Scan(&t.DeviceID, &t.Generation, &t.TargetID, &t.CommandID, &t.State, &t.ErrorCode, &t.Batch); err != nil {
			return r, err
		}
		r.Targets = append(r.Targets, t)
	}
	return r, rows.Err()
}

func (s *Store) Rollout(ctx context.Context, actor domain.User, id string) (Rollout, error) {
	if !administrative(actor) {
		return Rollout{}, ErrForbidden
	}
	if !idPattern.MatchString(id) {
		return Rollout{}, ErrInvalid
	}
	tx, err := s.db.BeginTx(ctx, &sql.TxOptions{ReadOnly: true})
	if err != nil {
		return Rollout{}, err
	}
	defer tx.Rollback()
	return readRollout(ctx, tx, id)
}

// Advance is an explicit, revision-bound approval of one batch. It never
// retries a failed/unknown command and never derives permission from old actor data.
func (s *Store) RolloutAction(ctx context.Context, actor domain.User, id, action string, revision int64, now time.Time) (Rollout, error) {
	if !administrative(actor) {
		return Rollout{}, ErrForbidden
	}
	if !idPattern.MatchString(id) || revision < 1 {
		return Rollout{}, ErrInvalid
	}
	if action != "advance" && action != "pause" && action != "resume" && action != "abort" {
		return Rollout{}, ErrInvalid
	}
	release, err := maintenance.Acquire()
	if err != nil {
		return Rollout{}, err
	}
	defer release()
	tx, err := s.transaction(ctx)
	if err != nil {
		return Rollout{}, err
	}
	defer tx.Rollback()
	r, err := readRollout(ctx, tx, id)
	if err != nil {
		return r, err
	}
	if r.Revision != revision || r.State == "complete" || r.State == "aborted" {
		return r, ErrConflict
	}
	newState, code := r.State, ""
	observe := r.ObserveUntil.Unix()
	switch action {
	case "abort":
		newState = "aborted"
		if _, err = tx.ExecContext(ctx, "UPDATE fleet_commands SET state=CASE state WHEN 'queued' THEN 'failed' ELSE 'needs_attention' END,error_code='ROLLOUT_ABORTED',updated_at=? WHERE id IN(SELECT command_id FROM fleet_rollout_targets WHERE rollout_id=?) AND state IN('queued','leased')", now.Unix(), id); err != nil {
			return r, err
		}
	case "pause":
		newState = "paused"
	case "resume":
		if r.State != "paused" {
			return r, ErrConflict
		}
		newState = "running"
	case "advance":
		if r.State == "paused" {
			return r, ErrConflict
		}
		pending := []RolloutTarget{}
		waiting := false
		completed := 0
		for _, target := range r.Targets {
			if target.CommandID == "" {
				pending = append(pending, target)
				continue
			}
			if target.State == "failed" || target.State == "needs_attention" {
				newState = "paused"
				code = "BATCH_FAILED_OR_UNKNOWN"
				break
			}
			if target.State != "succeeded" {
				waiting = true
				continue
			}
			completed++
			minimumSeen := int64(0)
			if r.State == "observing" && now.Unix() >= observe {
				minimumSeen = observe
			}
			if !reportedTargetHealthy(ctx, tx, target, r.Operation, now, minimumSeen) {
				newState = "paused"
				code = "BATCH_HEALTH_NOT_CONFIRMED"
				break
			}
		}
		if code != "" {
			break
		}
		if waiting {
			if now.Sub(r.UpdatedAt) > time.Duration(r.TimeoutSeconds)*time.Second {
				newState = "paused"
				code = "BATCH_TIMED_OUT"
			} else {
				return r, ErrConflict
			}
			break
		}
		if completed > 0 && r.State != "observing" {
			newState = "observing"
			observe = now.Add(time.Duration(r.ObserveSeconds) * time.Second).Unix()
			break
		}
		if r.State == "observing" && now.Unix() < observe {
			return r, ErrConflict
		}
		if len(pending) == 0 {
			newState = "complete"
			break
		}
		count := r.BatchSize
		if r.Batch == 0 {
			count = r.Canary
		}
		if count > len(pending) {
			count = len(pending)
		}
		// Preflight the entire batch before inserting any command.
		for _, target := range pending[:count] {
			if !rolloutDeviceReady(ctx, tx, target, now) {
				newState = "paused"
				code = "TARGET_OFFLINE_CHANGED_OR_BUSY"
				break
			}
		}
		if code != "" {
			break
		}
		r.Batch++
		for _, target := range pending[:count] {
			commandID := security.ID()
			key := "rollout_" + id + "_" + strconv.Itoa(r.Batch) + "_" + target.DeviceID
			payload, _ := json.Marshal(target)
			_, err = tx.ExecContext(ctx, "INSERT INTO fleet_commands(id,device_id,generation,actor_id,operation,target_id,idempotency_key,request_hash,state,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,'queued',?,?)", commandID, target.DeviceID, target.Generation, actor.ID, r.Operation, target.TargetID, key, security.Digest(string(payload)), now.Unix(), now.Unix())
			if err != nil {
				return r, err
			}
			if _, err = tx.ExecContext(ctx, "UPDATE fleet_rollout_targets SET command_id=?,batch=? WHERE rollout_id=? AND device_id=? AND command_id IS NULL", commandID, r.Batch, id, target.DeviceID); err != nil {
				return r, err
			}
		}
		newState = "running"
		observe = 0
	}
	if _, err = tx.ExecContext(ctx, "UPDATE fleet_rollouts SET state=?,revision=revision+1,batch=?,observe_until=?,updated_at=?,error_code=? WHERE id=? AND revision=?", newState, r.Batch, observe, now.Unix(), code, id, revision); err != nil {
		return r, err
	}
	if err = audit(ctx, tx, actor.ID, "fleet.rollout."+action, id, newState, now); err != nil {
		return r, err
	}
	out, err := readRollout(ctx, tx, id)
	if err != nil {
		return r, err
	}
	if err = tx.Commit(); err != nil {
		return r, err
	}
	return out, nil
}

func rolloutDeviceReady(ctx context.Context, tx *sql.Tx, target RolloutTarget, now time.Time) bool {
	var count int
	err := tx.QueryRowContext(ctx, "SELECT count(*) FROM fleet_devices d WHERE id=? AND generation=? AND status='active' AND last_seen>? AND certificate_expires>? AND NOT EXISTS(SELECT 1 FROM fleet_commands c WHERE c.device_id=d.id AND c.state IN('queued','leased','needs_attention'))", target.DeviceID, target.Generation, now.Add(-OnlineWindow).Unix(), now.Unix()).Scan(&count)
	return err == nil && count == 1
}

func reportedTargetHealthy(ctx context.Context, tx *sql.Tx, target RolloutTarget, operation string, now time.Time, minimumSeen int64) bool {
	var inventory string
	var seen, completed, generation, expires int64
	var status string
	err := tx.QueryRowContext(ctx, "SELECT d.inventory_json,d.last_seen,c.updated_at,d.generation,d.status,d.certificate_expires FROM fleet_devices d JOIN fleet_commands c ON c.id=? WHERE d.id=?", target.CommandID, target.DeviceID).Scan(&inventory, &seen, &completed, &generation, &status, &expires)
	if err != nil || generation != target.Generation || status != "active" || expires <= now.Unix() || seen < completed || seen < minimumSeen || seen <= now.Add(-OnlineWindow).Unix() {
		return false
	}
	var inv Inventory
	if json.Unmarshal([]byte(inventory), &inv) != nil || !inv.EngineConnected {
		return false
	}
	if operation == "inventory.refresh" {
		return true
	}
	if IsDeployment(operation) {
		c, err := scanCommand(tx.QueryRowContext(ctx, "SELECT "+commandColumns+" FROM fleet_commands WHERE id=?", target.CommandID))
		return err == nil && c.State == "succeeded" && deploymentObservedHealthy(ctx, tx, c, now, minimumSeen)
	}
	for _, c := range inv.Containers {
		if c.ID == target.TargetID && c.Managed {
			if operation == "container.stop" {
				return c.State == "exited"
			}
			return c.State == "running"
		}
	}
	return false
}
