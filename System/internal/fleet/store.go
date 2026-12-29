package fleet

import (
	"context"
	"database/sql"
	"embed"
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"sort"
	"strings"
	"time"

	"dotger.local/os/internal/domain"
	"dotger.local/os/internal/security"
	_ "modernc.org/sqlite"
)

//go:embed migrations/*.sql
var migrationFiles embed.FS

// Fleet has a separate durable database, so enabling it never modifies an
// existing alpha installation's identity database or migration history.
type Store struct{ db *sql.DB }

func OpenStore(path string) (*Store, error) {
	if path == "" {
		return nil, ErrInvalid
	}
	dir, err := privateDirectory(filepath.Dir(path))
	if err != nil {
		return nil, err
	}
	path = filepath.Join(dir, filepath.Base(path))
	if info, err := os.Lstat(path); err == nil && !info.Mode().IsRegular() {
		return nil, ErrInvalid
	} else if err != nil && !os.IsNotExist(err) {
		return nil, err
	}
	db, err := sql.Open("sqlite", path)
	if err != nil {
		return nil, err
	}
	db.SetMaxOpenConns(1)
	s := &Store{db: db}
	if err := s.initialize(); err != nil {
		_ = db.Close()
		return nil, err
	}
	if err := os.Chmod(path, 0600); err != nil {
		_ = db.Close()
		return nil, err
	}
	return s, nil
}
func (s *Store) Close() error { return s.db.Close() }
func (s *Store) initialize() error {
	for _, statement := range []string{"PRAGMA foreign_keys=ON", "PRAGMA busy_timeout=10000", "PRAGMA journal_mode=WAL", "PRAGMA synchronous=FULL", "CREATE TABLE IF NOT EXISTS fleet_schema_migrations(version TEXT PRIMARY KEY,applied_at INTEGER NOT NULL)"} {
		if _, err := s.db.Exec(statement); err != nil {
			return err
		}
	}
	var mode, version string
	if err := s.db.QueryRow("PRAGMA journal_mode").Scan(&mode); err != nil || mode != "wal" {
		return fmt.Errorf("fleet requires SQLite WAL mode")
	}
	if err := s.db.QueryRow("SELECT sqlite_version()").Scan(&version); err != nil {
		return err
	}
	var major, minor, patch int
	if n, _ := fmt.Sscanf(version, "%d.%d.%d", &major, &minor, &patch); n != 3 || major < 3 || (major == 3 && (minor < 53 || (minor == 53 && patch < 4))) {
		return fmt.Errorf("fleet requires SQLite 3.53.4 or later")
	}
	entries, err := migrationFiles.ReadDir("migrations")
	if err != nil {
		return err
	}
	sort.Slice(entries, func(i, j int) bool { return entries[i].Name() < entries[j].Name() })
	for _, entry := range entries {
		if !strings.HasSuffix(entry.Name(), ".sql") {
			continue
		}
		body, err := migrationFiles.ReadFile("migrations/" + entry.Name())
		if err != nil {
			return err
		}
		tx, err := s.db.Begin()
		if err != nil {
			return err
		}
		if _, err = tx.Exec("UPDATE fleet_schema_migrations SET applied_at=applied_at WHERE version=?", entry.Name()); err != nil {
			_ = tx.Rollback()
			return err
		}
		var count int
		err = tx.QueryRow("SELECT count(*) FROM fleet_schema_migrations WHERE version=?", entry.Name()).Scan(&count)
		if err == nil && count == 0 {
			_, err = tx.Exec(string(body))
			if err == nil {
				_, err = tx.Exec("INSERT INTO fleet_schema_migrations VALUES(?,?)", entry.Name(), time.Now().UTC().Unix())
			}
		}
		if err != nil {
			_ = tx.Rollback()
			return err
		}
		if err = tx.Commit(); err != nil {
			return err
		}
	}
	return nil
}
func (s *Store) transaction(ctx context.Context) (*sql.Tx, error) {
	tx, err := s.db.BeginTx(ctx, nil)
	if err != nil {
		return nil, err
	}
	if _, err = tx.ExecContext(ctx, "UPDATE fleet_meta SET value=value WHERE key='write_lock'"); err != nil {
		_ = tx.Rollback()
		return nil, err
	}
	return tx, nil
}
func audit(ctx context.Context, tx *sql.Tx, actor, operation, target, outcome string, now time.Time) error {
	_, err := tx.ExecContext(ctx, "INSERT INTO fleet_audit VALUES(?,?,?,?,?,?)", security.ID(), actor, operation, target, outcome, now.Unix())
	return err
}

type queryer interface {
	QueryRowContext(context.Context, string, ...any) *sql.Row
}

func allowed(ctx context.Context, q queryer, actor domain.User, deviceID string, operate bool) bool {
	if administrative(actor) {
		return true
	}
	if actor.ID == "" || !domain.ValidRole(actor.Role) {
		return false
	}
	// A global viewer can never gain mutation privileges through a device grant.
	if operate && !domain.CanOperate(actor.Role) {
		return false
	}
	var role string
	if q.QueryRowContext(ctx, "SELECT role FROM fleet_grants WHERE device_id=? AND user_id=?", deviceID, actor.ID).Scan(&role) != nil {
		return false
	}
	return role == "operator" || (!operate && role == "viewer")
}

func (s *Store) IssuePairing(ctx context.Context, actor domain.User, input PairingInput, now time.Time) (Pairing, error) {
	if !administrative(actor) {
		return Pairing{}, ErrForbidden
	}
	input.Name = strings.TrimSpace(input.Name)
	if input.Name == "" || len(input.Name) > 96 || strings.ContainsAny(input.Name, "\r\n\x00") || !digestPattern.MatchString(input.PublicKeySHA256) {
		return Pairing{}, ErrInvalid
	}
	if input.DeviceID != "" && !idPattern.MatchString(input.DeviceID) {
		return Pairing{}, ErrInvalid
	}
	token, err := security.RandomToken()
	if err != nil {
		return Pairing{}, err
	}
	tx, err := s.transaction(ctx)
	if err != nil {
		return Pairing{}, err
	}
	defer tx.Rollback()
	id := input.DeviceID
	generation := int64(1)
	if id == "" {
		id = security.ID()
		_, err = tx.ExecContext(ctx, "INSERT INTO fleet_devices(id,name,status) VALUES(?,?,'pending')", id, input.Name)
	} else {
		var status string
		err = tx.QueryRowContext(ctx, "SELECT generation,status FROM fleet_devices WHERE id=?", id).Scan(&generation, &status)
		if err == sql.ErrNoRows {
			return Pairing{}, ErrNotFound
		}
		if err != nil {
			return Pairing{}, err
		}
		if status != "revoked" && status != "pending" {
			return Pairing{}, ErrConflict
		}
		generation++
		_, err = tx.ExecContext(ctx, "UPDATE fleet_devices SET name=? WHERE id=?", input.Name, id)
	}
	if err != nil {
		return Pairing{}, err
	}
	expires := now.Add(PairingLifetime)
	_, err = tx.ExecContext(ctx, "INSERT INTO fleet_pairings VALUES(?,?,?,?,?) ON CONFLICT(device_id) DO UPDATE SET generation=excluded.generation,token_hash=excluded.token_hash,public_key_sha256=excluded.public_key_sha256,expires_at=excluded.expires_at", id, generation, security.Digest(token), input.PublicKeySHA256, expires.Unix())
	if err != nil {
		return Pairing{}, err
	}
	if err = audit(ctx, tx, actor.ID, "fleet.pairing.issue", id, "succeeded", now); err != nil {
		return Pairing{}, err
	}
	if err = tx.Commit(); err != nil {
		return Pairing{}, err
	}
	return Pairing{id, generation, token, expires}, nil
}

// completeEnrollment consumes the token and changes identity in one commit.
// The already-created certificate is unusable until this transaction succeeds.
func (s *Store) completeEnrollment(ctx context.Context, in Enrollment, spki string, expires, now time.Time, issue func(int64) ([]byte, error)) ([]byte, int64, error) {
	tx, err := s.transaction(ctx)
	if err != nil {
		return nil, 0, err
	}
	defer tx.Rollback()
	var expected, key string
	var generation, expiry int64
	err = tx.QueryRowContext(ctx, "SELECT token_hash,public_key_sha256,generation,expires_at FROM fleet_pairings WHERE device_id=?", in.DeviceID).Scan(&expected, &key, &generation, &expiry)
	if err == sql.ErrNoRows {
		return nil, 0, ErrPairing
	}
	if err != nil {
		return nil, 0, err
	}
	if !security.Equal(expected, security.Digest(in.Token)) || !security.Equal(key, spki) || expiry <= now.Unix() {
		return nil, 0, ErrPairing
	}
	der, err := issue(generation)
	if err != nil {
		return nil, 0, err
	}
	cert := certificateDigest(der)
	_, err = tx.ExecContext(ctx, "UPDATE fleet_devices SET generation=?,status='active',certificate_sha256=?,certificate_expires=?,certificate_pem=?,previous_certificate_sha256='',previous_certificate_until=0,last_seen=?,agent_version=?,inventory_json=? WHERE id=?", generation, cert, expires.Unix(), certificatePEM(der), now.Unix(), in.AgentVersion, `{"engineConnected":false,"engineVersion":"","containers":[]}`, in.DeviceID)
	if err != nil {
		return nil, 0, err
	}
	if _, err = tx.ExecContext(ctx, "DELETE FROM fleet_pairings WHERE device_id=?", in.DeviceID); err != nil {
		return nil, 0, err
	}
	if err = audit(ctx, tx, "device:"+in.DeviceID, "fleet.enroll", in.DeviceID, "succeeded", now); err != nil {
		return nil, 0, err
	}
	if err = tx.Commit(); err != nil {
		return nil, 0, err
	}
	return der, generation, nil
}
func (s *Store) authenticate(ctx context.Context, id string, generation int64, digest string, now time.Time) error {
	var status, expected, previous string
	var actual, expires, previousUntil int64
	err := s.db.QueryRowContext(ctx, "SELECT status,generation,certificate_sha256,certificate_expires,previous_certificate_sha256,previous_certificate_until FROM fleet_devices WHERE id=?", id).Scan(&status, &actual, &expected, &expires, &previous, &previousUntil)
	if err == sql.ErrNoRows {
		return ErrForbidden
	}
	if err != nil {
		return err
	}
	if status != "active" || generation != actual || expires <= now.Unix() || (!security.Equal(expected, digest) && !(previousUntil > now.Unix() && security.Equal(previous, digest))) {
		return ErrForbidden
	}
	return nil
}
func (s *Store) Devices(ctx context.Context, actor domain.User, now time.Time) ([]Device, error) {
	if actor.ID == "" || !domain.ValidRole(actor.Role) {
		return nil, ErrForbidden
	}
	query := "SELECT id,name,generation,status,certificate_sha256,certificate_expires,last_seen,agent_version,inventory_json FROM fleet_devices"
	var args []any
	if !administrative(actor) {
		query += " WHERE id IN (SELECT device_id FROM fleet_grants WHERE user_id=?)"
		args = append(args, actor.ID)
	}
	rows, err := s.db.QueryContext(ctx, query+" ORDER BY name,id LIMIT 1000", args...)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	out := []Device{}
	for rows.Next() {
		var d Device
		var expiry, seen int64
		var inventory string
		if err = rows.Scan(&d.ID, &d.Name, &d.Generation, &d.Status, &d.CertificateSHA256, &expiry, &seen, &d.AgentVersion, &inventory); err != nil {
			return nil, err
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
			return nil, err
		}
		if d.Inventory.Containers == nil {
			d.Inventory.Containers = []Container{}
		}
		out = append(out, d)
	}
	return out, rows.Err()
}
func (s *Store) Heartbeat(ctx context.Context, id string, generation int64, in Heartbeat, now time.Time) error {
	if !versionPattern.MatchString(in.AgentVersion) || len(in.Inventory.EngineVersion) > 64 || len(in.Inventory.Containers) > 2000 {
		return ErrInvalid
	}
	for _, v := range in.Inventory.Containers {
		if !digestPattern.MatchString(v.ID) || len(v.Name) > 256 || len(v.Image) > 512 || len(v.State) > 64 {
			return ErrInvalid
		}
	}
	if in.Inventory.Containers == nil {
		in.Inventory.Containers = []Container{}
	}
	raw, err := json.Marshal(in.Inventory)
	if err != nil {
		return err
	}
	if len(raw) > 512<<10 {
		return ErrInvalid
	}
	result, err := s.db.ExecContext(ctx, "UPDATE fleet_devices SET last_seen=?,agent_version=?,inventory_json=? WHERE id=? AND generation=? AND status='active'", now.Unix(), in.AgentVersion, string(raw), id, generation)
	if err != nil {
		return err
	}
	n, err := result.RowsAffected()
	if err == nil && n != 1 {
		return ErrForbidden
	}
	return err
}
func (s *Store) Revoke(ctx context.Context, actor domain.User, id string, now time.Time) error {
	if !administrative(actor) {
		return ErrForbidden
	}
	if !idPattern.MatchString(id) {
		return ErrInvalid
	}
	tx, err := s.transaction(ctx)
	if err != nil {
		return err
	}
	defer tx.Rollback()
	res, err := tx.ExecContext(ctx, "UPDATE fleet_devices SET status='revoked' WHERE id=?", id)
	if err != nil {
		return err
	}
	n, _ := res.RowsAffected()
	if n != 1 {
		return ErrNotFound
	}
	if _, err = tx.ExecContext(ctx, "DELETE FROM fleet_pairings WHERE device_id=?", id); err != nil {
		return err
	}
	// A revoked agent may already have crossed its local mutation boundary.
	if _, err = tx.ExecContext(ctx, "UPDATE fleet_commands SET state=CASE state WHEN 'leased' THEN 'needs_attention' ELSE 'failed' END,error_code=CASE state WHEN 'leased' THEN 'DEVICE_REVOKED_DURING_HANDOFF' ELSE 'DEVICE_REVOKED' END,updated_at=? WHERE device_id=? AND state IN ('queued','leased')", now.Unix(), id); err != nil {
		return err
	}
	if err = audit(ctx, tx, actor.ID, "fleet.device.revoke", id, "succeeded", now); err != nil {
		return err
	}
	return tx.Commit()
}
func (s *Store) SetGrant(ctx context.Context, actor domain.User, g Grant, now time.Time) error {
	if !administrative(actor) {
		return ErrForbidden
	}
	if !idPattern.MatchString(g.DeviceID) || !idPattern.MatchString(g.UserID) || (g.Role != "viewer" && g.Role != "operator" && g.Role != "none") {
		return ErrInvalid
	}
	tx, err := s.transaction(ctx)
	if err != nil {
		return err
	}
	defer tx.Rollback()
	var count int
	if err = tx.QueryRowContext(ctx, "SELECT count(*) FROM fleet_devices WHERE id=?", g.DeviceID).Scan(&count); err != nil {
		return err
	}
	if count == 0 {
		return ErrNotFound
	}
	if g.Role == "none" {
		_, err = tx.ExecContext(ctx, "DELETE FROM fleet_grants WHERE device_id=? AND user_id=?", g.DeviceID, g.UserID)
	} else {
		_, err = tx.ExecContext(ctx, "INSERT INTO fleet_grants VALUES(?,?,?) ON CONFLICT(device_id,user_id) DO UPDATE SET role=excluded.role", g.DeviceID, g.UserID, g.Role)
	}
	if err != nil {
		return err
	}
	if g.Role != "operator" {
		if _, err = tx.ExecContext(ctx, "UPDATE fleet_commands SET state=CASE state WHEN 'leased' THEN 'needs_attention' ELSE 'failed' END,error_code='DEVICE_PERMISSION_REVOKED',updated_at=? WHERE device_id=? AND actor_id=? AND state IN ('queued','leased')", now.Unix(), g.DeviceID, g.UserID); err != nil {
			return err
		}
	}
	if err = audit(ctx, tx, actor.ID, "fleet.grant."+g.Role, g.DeviceID, "succeeded", now); err != nil {
		return err
	}
	return tx.Commit()
}
func (s *Store) Grants(ctx context.Context, actor domain.User) ([]Grant, error) {
	if !administrative(actor) {
		return nil, ErrForbidden
	}
	rows, err := s.db.QueryContext(ctx, "SELECT device_id,user_id,role FROM fleet_grants ORDER BY device_id,user_id LIMIT 2000")
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	out := []Grant{}
	for rows.Next() {
		var g Grant
		if err = rows.Scan(&g.DeviceID, &g.UserID, &g.Role); err != nil {
			return nil, err
		}
		out = append(out, g)
	}
	return out, rows.Err()
}
func (s *Store) Audit(ctx context.Context, actor domain.User) ([]Audit, error) {
	if !administrative(actor) {
		return nil, ErrForbidden
	}
	rows, err := s.db.QueryContext(ctx, "SELECT id,actor_id,operation,target_id,outcome,created_at FROM fleet_audit ORDER BY created_at DESC,id DESC LIMIT 200")
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	out := []Audit{}
	for rows.Next() {
		var a Audit
		var at int64
		if err = rows.Scan(&a.ID, &a.ActorID, &a.Operation, &a.TargetID, &a.Outcome, &at); err != nil {
			return nil, err
		}
		a.CreatedAt = time.Unix(at, 0).UTC()
		out = append(out, a)
	}
	return out, rows.Err()
}
