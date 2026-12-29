package fleet

import (
	"context"
	"database/sql"
	"encoding/base64"
	"encoding/json"
	"net/url"
	"strconv"
	"strings"
	"time"

	"dotger.local/os/internal/domain"
)

type Page[T any] struct {
	Items      []T    `json:"items"`
	NextCursor string `json:"nextCursor"`
}

func pageInput(query url.Values, extra string) (int, string, error) {
	for key, values := range query {
		if (key != "limit" && key != "cursor" && key != extra) || len(values) != 1 {
			return 0, "", ErrInvalid
		}
	}
	limit := 50
	var err error
	if raw := query.Get("limit"); raw != "" {
		limit, err = strconv.Atoi(raw)
	}
	if err != nil || limit < 1 || limit > 100 || len(query.Get("cursor")) > 160 {
		return 0, "", ErrInvalid
	}
	return limit, query.Get("cursor"), nil
}

func (s *Store) DevicePage(ctx context.Context, actor domain.User, limit int, cursor string, now time.Time) (Page[Device], error) {
	out := Page[Device]{Items: []Device{}}
	if actor.ID == "" || !domain.ValidRole(actor.Role) {
		return out, ErrForbidden
	}
	if limit < 1 || limit > 100 || (cursor != "" && !idPattern.MatchString(cursor)) {
		return out, ErrInvalid
	}
	query := "SELECT id,name,generation,status,certificate_sha256,certificate_expires,last_seen,agent_version,inventory_json FROM fleet_devices WHERE id>?"
	args := []any{cursor}
	if !administrative(actor) {
		query += " AND id IN(SELECT device_id FROM fleet_grants WHERE user_id=?)"
		args = append(args, actor.ID)
	}
	args = append(args, limit+1)
	rows, err := s.db.QueryContext(ctx, query+" ORDER BY id LIMIT ?", args...)
	if err != nil {
		return out, err
	}
	defer rows.Close()
	for rows.Next() {
		var d Device
		var expiry, seen int64
		var inventory string
		if err = rows.Scan(&d.ID, &d.Name, &d.Generation, &d.Status, &d.CertificateSHA256, &expiry, &seen, &d.AgentVersion, &inventory); err != nil {
			return out, err
		}
		if expiry > 0 {
			v := time.Unix(expiry, 0).UTC()
			d.CertificateExpiresAt = &v
		}
		if seen > 0 {
			v := time.Unix(seen, 0).UTC()
			d.LastSeenAt = &v
		}
		d.Online = d.Status == "active" && seen > now.Add(-OnlineWindow).Unix() && expiry > now.Unix()
		if err = json.Unmarshal([]byte(inventory), &d.Inventory); err != nil {
			return out, err
		}
		if d.Inventory.Containers == nil {
			d.Inventory.Containers = []Container{}
		}
		out.Items = append(out.Items, d)
	}
	if err = rows.Err(); err != nil {
		return out, err
	}
	if len(out.Items) > limit {
		out.Items = out.Items[:limit]
		out.NextCursor = out.Items[limit-1].ID
	}
	return out, nil
}

func historyCursor(value string) (int64, string, error) {
	if value == "" {
		return int64(1 << 62), strings.Repeat("f", 32), nil
	}
	raw, err := base64.RawURLEncoding.DecodeString(value)
	if err != nil || len(raw) > 70 {
		return 0, "", ErrInvalid
	}
	parts := strings.Split(string(raw), ".")
	if len(parts) != 2 || !idPattern.MatchString(parts[1]) {
		return 0, "", ErrInvalid
	}
	timestamp, err := strconv.ParseInt(parts[0], 10, 64)
	if err != nil || timestamp < 0 {
		return 0, "", ErrInvalid
	}
	return timestamp, parts[1], nil
}
func makeHistoryCursor(timestamp int64, id string) string {
	return base64.RawURLEncoding.EncodeToString([]byte(strconv.FormatInt(timestamp, 10) + "." + id))
}

func (s *Store) CommandPage(ctx context.Context, actor domain.User, id string, limit int, cursor string) (Page[Command], error) {
	out := Page[Command]{Items: []Command{}}
	stamp, after, err := historyCursor(cursor)
	if err != nil || !idPattern.MatchString(id) || limit < 1 || limit > 100 {
		return out, ErrInvalid
	}
	tx, err := s.db.BeginTx(ctx, &sql.TxOptions{ReadOnly: true})
	if err != nil {
		return out, err
	}
	defer tx.Rollback()
	if !allowed(ctx, tx, actor, id, false) {
		return out, ErrForbidden
	}
	rows, err := tx.QueryContext(ctx, "SELECT "+commandColumns+" FROM fleet_commands WHERE device_id=? AND (created_at<? OR (created_at=? AND id<?)) ORDER BY created_at DESC,id DESC LIMIT ?", id, stamp, stamp, after, limit+1)
	if err != nil {
		return out, err
	}
	defer rows.Close()
	for rows.Next() {
		c, err := scanCommand(rows)
		if err != nil {
			return out, err
		}
		out.Items = append(out.Items, c)
	}
	if err = rows.Err(); err != nil {
		return out, err
	}
	if len(out.Items) > limit {
		out.Items = out.Items[:limit]
		last := out.Items[limit-1]
		out.NextCursor = makeHistoryCursor(last.CreatedAt.Unix(), last.ID)
	}
	return out, nil
}

func (s *Store) AuditPage(ctx context.Context, actor domain.User, limit int, cursor string) (Page[Audit], error) {
	out := Page[Audit]{Items: []Audit{}}
	if !administrative(actor) {
		return out, ErrForbidden
	}
	stamp, after, err := historyCursor(cursor)
	if err != nil || limit < 1 || limit > 100 {
		return out, ErrInvalid
	}
	rows, err := s.db.QueryContext(ctx, "SELECT id,actor_id,operation,target_id,outcome,created_at FROM fleet_audit WHERE created_at<? OR (created_at=? AND id<?) ORDER BY created_at DESC,id DESC LIMIT ?", stamp, stamp, after, limit+1)
	if err != nil {
		return out, err
	}
	defer rows.Close()
	for rows.Next() {
		var a Audit
		var created int64
		if err = rows.Scan(&a.ID, &a.ActorID, &a.Operation, &a.TargetID, &a.Outcome, &created); err != nil {
			return out, err
		}
		a.CreatedAt = time.Unix(created, 0).UTC()
		out.Items = append(out.Items, a)
	}
	if err = rows.Err(); err != nil {
		return out, err
	}
	if len(out.Items) > limit {
		out.Items = out.Items[:limit]
		last := out.Items[limit-1]
		out.NextCursor = makeHistoryCursor(last.CreatedAt.Unix(), last.ID)
	}
	return out, nil
}

func (s *Store) RolloutPage(ctx context.Context, actor domain.User, limit int, cursor string) (Page[Rollout], error) {
	out := Page[Rollout]{Items: []Rollout{}}
	if !administrative(actor) {
		return out, ErrForbidden
	}
	stamp, after, cursorErr := historyCursor(cursor)
	if limit < 1 || limit > 100 || cursorErr != nil {
		return out, ErrInvalid
	}
	tx, err := s.db.BeginTx(ctx, &sql.TxOptions{ReadOnly: true})
	if err != nil {
		return out, err
	}
	defer tx.Rollback()
	rows, err := tx.QueryContext(ctx, "SELECT id FROM fleet_rollouts WHERE created_at<? OR(created_at=? AND id<?) ORDER BY created_at DESC,id DESC LIMIT ?", stamp, stamp, after, limit+1)
	if err != nil {
		return out, err
	}
	ids := []string{}
	for rows.Next() {
		var id string
		if err = rows.Scan(&id); err != nil {
			_ = rows.Close()
			return out, err
		}
		ids = append(ids, id)
	}
	err = rows.Err()
	_ = rows.Close()
	if err != nil {
		return out, err
	}
	hasMore := len(ids) > limit
	if hasMore {
		ids = ids[:limit]
	}
	for _, id := range ids {
		r, err := readRollout(ctx, tx, id)
		if err != nil {
			return out, err
		}
		out.Items = append(out.Items, r)
	}
	if hasMore {
		last := out.Items[limit-1]
		out.NextCursor = makeHistoryCursor(last.CreatedAt.Unix(), last.ID)
	}
	return out, nil
}

type OperationalSummary struct {
	DeploymentEnabled   bool      `json:"deploymentEnabled"`
	Devices             int       `json:"devices"`
	Online              int       `json:"online"`
	Queued              int       `json:"queued"`
	Leased              int       `json:"leased"`
	Unknown             int       `json:"unknown"`
	ActiveRollouts      int       `json:"activeRollouts"`
	OldestQueuedSeconds int64     `json:"oldestQueuedSeconds"`
	ObservedAt          time.Time `json:"observedAt"`
}

func (s *Store) OperationalSummary(ctx context.Context, actor domain.User, now time.Time) (OperationalSummary, error) {
	out := OperationalSummary{ObservedAt: now.UTC()}
	if !administrative(actor) {
		return out, ErrForbidden
	}
	err := s.db.QueryRowContext(ctx, `SELECT (SELECT count(*) FROM fleet_devices),(SELECT count(*) FROM fleet_devices WHERE status='active' AND last_seen>? AND certificate_expires>?),(SELECT count(*) FROM fleet_commands WHERE state='queued'),(SELECT count(*) FROM fleet_commands WHERE state='leased'),(SELECT count(*) FROM fleet_commands WHERE state='needs_attention'),(SELECT count(*) FROM fleet_rollouts WHERE state IN('running','observing')),(SELECT coalesce(min(created_at),?) FROM fleet_commands WHERE state='queued')`, now.Add(-OnlineWindow).Unix(), now.Unix(), now.Unix()).Scan(&out.Devices, &out.Online, &out.Queued, &out.Leased, &out.Unknown, &out.ActiveRollouts, &out.OldestQueuedSeconds)
	out.OldestQueuedSeconds = now.Unix() - out.OldestQueuedSeconds
	return out, err
}
