package store

import (
	"context"
	"database/sql"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"sort"
	"strconv"
	"strings"
	"time"

	"dotger.local/os/db/migrations"
	"dotger.local/os/internal/domain"
	"dotger.local/os/internal/security"
	_ "modernc.org/sqlite"
)

var (
	ErrNotFound  = errors.New("resource not found")
	ErrConflict  = errors.New("resource conflict")
	ErrForbidden = errors.New("access denied")
	ErrPairing   = errors.New("invalid or expired pairing token")
)

type Store struct{ db *sql.DB }

func Open(path string) (*Store, error) {
	if err := os.MkdirAll(filepath.Dir(path), 0700); err != nil {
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
	for _, pragma := range []string{"PRAGMA foreign_keys=ON", "PRAGMA busy_timeout=10000", "PRAGMA journal_mode=WAL", "PRAGMA synchronous=FULL"} {
		if _, err := s.db.Exec(pragma); err != nil {
			return err
		}
	}
	var mode string
	if err := s.db.QueryRow("PRAGMA journal_mode").Scan(&mode); err != nil {
		return err
	}
	if strings.ToLower(mode) != "wal" {
		return errors.New("SQLite WAL could not be enabled")
	}
	var version string
	if err := s.db.QueryRow("SELECT sqlite_version()").Scan(&version); err != nil {
		return err
	}
	if !supportedSQLiteVersion(version) {
		return errors.New("SQLite runtime must be at least 3.53.4 with the WAL corruption fixes")
	}
	if _, err := s.db.Exec("CREATE TABLE IF NOT EXISTS schema_migrations (version TEXT PRIMARY KEY, applied_at INTEGER NOT NULL)"); err != nil {
		return err
	}
	entries, err := migrations.Files.ReadDir(".")
	if err != nil {
		return err
	}
	sort.Slice(entries, func(i, j int) bool { return entries[i].Name() < entries[j].Name() })
	for _, entry := range entries {
		if !strings.HasSuffix(entry.Name(), ".sql") {
			continue
		}
		body, err := migrations.Files.ReadFile(entry.Name())
		if err != nil {
			return err
		}
		tx, err := s.db.Begin()
		if err != nil {
			return err
		}
		// Serialize discovery and application across control and worker processes.
		if _, err = tx.Exec("UPDATE schema_migrations SET applied_at=applied_at WHERE version=?", entry.Name()); err != nil {
			_ = tx.Rollback()
			return err
		}
		var applied int
		if err = tx.QueryRow("SELECT count(*) FROM schema_migrations WHERE version=?", entry.Name()).Scan(&applied); err != nil {
			_ = tx.Rollback()
			return err
		}
		if applied != 0 {
			if err = tx.Commit(); err != nil {
				return err
			}
			continue
		}
		if _, err = tx.Exec(string(body)); err == nil {
			_, err = tx.Exec("INSERT INTO schema_migrations(version,applied_at) VALUES(?,?)", entry.Name(), time.Now().UTC().Unix())
		}
		if err != nil {
			_ = tx.Rollback()
			return fmt.Errorf("migration %s: %w", entry.Name(), err)
		}
		if err := tx.Commit(); err != nil {
			return err
		}
	}
	return nil
}

func supportedSQLiteVersion(version string) bool {
	parts := strings.Split(version, ".")
	if len(parts) < 3 {
		return false
	}
	minimum := []int{3, 53, 4}
	for index, want := range minimum {
		have, err := strconv.Atoi(parts[index])
		if err != nil {
			return false
		}
		if have > want {
			return true
		}
		if have < want {
			return false
		}
	}
	return true
}

func (s *Store) Initialized(ctx context.Context) (bool, error) {
	var n int
	err := s.db.QueryRowContext(ctx, "SELECT count(*) FROM users").Scan(&n)
	return n > 0, err
}

func (s *Store) SetPairing(ctx context.Context, hash string, expires time.Time) error {
	_, err := s.db.ExecContext(ctx, "INSERT INTO pairing(id,token_hash,expires_at) SELECT 1,?,? WHERE NOT EXISTS(SELECT 1 FROM users) ON CONFLICT(id) DO UPDATE SET token_hash=excluded.token_hash, expires_at=excluded.expires_at", hash, expires.Unix())
	return err
}

func (s *Store) PairingValid(ctx context.Context, hash string, now time.Time) bool {
	var expected string
	var expires int64
	err := s.db.QueryRowContext(ctx, "SELECT token_hash,expires_at FROM pairing WHERE id=1").Scan(&expected, &expires)
	return err == nil && security.Equal(expected, hash) && expires > now.Unix()
}

func (s *Store) Bootstrap(ctx context.Context, username, passwordHash, pairingHash, sessionHash string, now time.Time) (domain.User, error) {
	tx, err := s.db.BeginTx(ctx, nil)
	if err != nil {
		return domain.User{}, err
	}
	defer tx.Rollback()
	if _, err = tx.ExecContext(ctx, "INSERT INTO bootstrap_guard(id) VALUES(1)"); err != nil {
		if strings.Contains(err.Error(), "UNIQUE constraint") {
			return domain.User{}, ErrConflict
		}
		return domain.User{}, err
	}
	var expected string
	var expires int64
	if err = tx.QueryRowContext(ctx, "SELECT token_hash,expires_at FROM pairing WHERE id=1").Scan(&expected, &expires); err != nil || !security.Equal(expected, pairingHash) || expires <= now.Unix() {
		return domain.User{}, ErrPairing
	}
	u := domain.User{ID: security.ID(), Username: username, Role: domain.Owner}
	if _, err = tx.ExecContext(ctx, "INSERT INTO users(id,username,password_hash,role,created_at) VALUES(?,?,?,?,?)", u.ID, u.Username, passwordHash, u.Role, now.Unix()); err != nil {
		return domain.User{}, err
	}
	if _, err = tx.ExecContext(ctx, "INSERT INTO sessions(token_hash,user_id,created_at,last_seen_at,expires_at) VALUES(?,?,?,?,?)", sessionHash, u.ID, now.Unix(), now.Unix(), now.Add(12*time.Hour).Unix()); err != nil {
		return domain.User{}, err
	}
	if _, err = tx.ExecContext(ctx, "DELETE FROM pairing"); err != nil {
		return domain.User{}, err
	}
	if err = audit(ctx, tx, u.ID, "identity.bootstrap", u.ID, "succeeded", now); err != nil {
		return domain.User{}, err
	}
	return u, tx.Commit()
}

func (s *Store) Credentials(ctx context.Context, username string) (domain.User, string, error) {
	var u domain.User
	var hash string
	err := s.db.QueryRowContext(ctx, "SELECT id,username,role,password_hash FROM users WHERE username=? COLLATE NOCASE", username).Scan(&u.ID, &u.Username, &u.Role, &hash)
	if errors.Is(err, sql.ErrNoRows) {
		err = ErrNotFound
	}
	return u, hash, err
}

func (s *Store) CreateSession(ctx context.Context, hash, userID string, now time.Time) error {
	tx, err := s.db.BeginTx(ctx, nil)
	if err != nil {
		return err
	}
	defer tx.Rollback()
	if _, err = tx.ExecContext(ctx, "DELETE FROM sessions WHERE expires_at<=? OR last_seen_at<=?", now.Unix(), now.Add(-30*time.Minute).Unix()); err != nil {
		return err
	}
	// Bound session count per identity; a new login revokes the oldest session.
	if _, err = tx.ExecContext(ctx, "DELETE FROM sessions WHERE token_hash IN (SELECT token_hash FROM sessions WHERE user_id=? ORDER BY created_at DESC LIMIT -1 OFFSET 4)", userID); err != nil {
		return err
	}
	if _, err = tx.ExecContext(ctx, "INSERT INTO sessions(token_hash,user_id,created_at,last_seen_at,expires_at) VALUES(?,?,?,?,?)", hash, userID, now.Unix(), now.Unix(), now.Add(12*time.Hour).Unix()); err != nil {
		return err
	}
	if err = audit(ctx, tx, userID, "session.login", userID, "succeeded", now); err != nil {
		return err
	}
	return tx.Commit()
}

func (s *Store) Session(ctx context.Context, hash string, now time.Time) (domain.User, error) {
	var u domain.User
	var lastSeen int64
	err := s.db.QueryRowContext(ctx, "SELECT u.id,u.username,u.role,s.last_seen_at FROM sessions s JOIN users u ON u.id=s.user_id WHERE s.token_hash=? AND s.expires_at>? AND s.last_seen_at>?", hash, now.Unix(), now.Add(-30*time.Minute).Unix()).Scan(&u.ID, &u.Username, &u.Role, &lastSeen)
	if errors.Is(err, sql.ErrNoRows) {
		return u, ErrNotFound
	}
	if err != nil {
		return u, err
	}
	if now.Unix()-lastSeen >= 60 {
		_, err = s.db.ExecContext(ctx, "UPDATE sessions SET last_seen_at=? WHERE token_hash=? AND expires_at>?", now.Unix(), hash, now.Unix())
	}
	return u, err
}

func (s *Store) DeleteSession(ctx context.Context, hash, actor string, now time.Time) error {
	tx, err := s.db.BeginTx(ctx, nil)
	if err != nil {
		return err
	}
	defer tx.Rollback()
	if _, err = tx.ExecContext(ctx, "DELETE FROM sessions WHERE token_hash=?", hash); err != nil {
		return err
	}
	if err = audit(ctx, tx, actor, "session.logout", actor, "succeeded", now); err != nil {
		return err
	}
	return tx.Commit()
}

func (s *Store) Users(ctx context.Context) ([]domain.User, error) {
	return s.SearchUsers(ctx, 500, 0, "")
}
func (s *Store) SearchUsers(ctx context.Context, limit, offset int, search string) ([]domain.User, error) {
	rows, err := s.db.QueryContext(ctx, "SELECT id,username,role FROM users WHERE ?='' OR instr(lower(id||' '||username||' '||role),lower(?))>0 ORDER BY username LIMIT ? OFFSET ?", search, search, limit, offset)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	users := []domain.User{}
	for rows.Next() {
		var u domain.User
		if err := rows.Scan(&u.ID, &u.Username, &u.Role); err != nil {
			return nil, err
		}
		users = append(users, u)
	}
	return users, rows.Err()
}

// UserByID reads the current role for local signed-deployment authorization.
func (s *Store) UserByID(ctx context.Context, id string) (domain.User, error) {
	var u domain.User
	err := s.db.QueryRowContext(ctx, "SELECT id,username,role FROM users WHERE id=?", id).Scan(&u.ID, &u.Username, &u.Role)
	if err == sql.ErrNoRows {
		return u, ErrNotFound
	}
	return u, err
}

func (s *Store) CreateUser(ctx context.Context, actor domain.User, username, hash string, role domain.Role, now time.Time) (domain.User, error) {
	if !domain.CanAdmin(actor.Role) || !domain.ValidRole(role) || role == domain.Owner || (actor.Role == domain.Admin && role == domain.Admin) {
		return domain.User{}, ErrForbidden
	}
	tx, err := s.db.BeginTx(ctx, nil)
	if err != nil {
		return domain.User{}, err
	}
	defer tx.Rollback()
	u := domain.User{ID: security.ID(), Username: username, Role: role}
	if _, err = tx.ExecContext(ctx, "INSERT INTO users(id,username,password_hash,role,created_at) VALUES(?,?,?,?,?)", u.ID, username, hash, role, now.Unix()); err != nil {
		if strings.Contains(err.Error(), "UNIQUE constraint") {
			return u, ErrConflict
		}
		return u, err
	}
	if err = audit(ctx, tx, actor.ID, "user.create", u.ID, "succeeded", now); err != nil {
		return u, err
	}
	return u, tx.Commit()
}

type executor interface {
	ExecContext(context.Context, string, ...any) (sql.Result, error)
}

func audit(ctx context.Context, db executor, actor, operation, target, outcome string, now time.Time) error {
	_, err := db.ExecContext(ctx, "INSERT INTO audit_events(id,actor_id,operation,target_id,outcome,created_at) VALUES(?,?,?,?,?,?)", security.ID(), actor, operation, target, outcome, now.Unix())
	return err
}

func (s *Store) Audit(ctx context.Context, actor, operation, target, outcome string, now time.Time) error {
	return audit(ctx, s.db, actor, operation, target, outcome, now)
}
func (s *Store) AuditEvents(ctx context.Context, limit, offset int) ([]domain.AuditEvent, error) {
	return s.SearchAuditEvents(ctx, limit, offset, "")
}
func (s *Store) SearchAuditEvents(ctx context.Context, limit, offset int, search string) ([]domain.AuditEvent, error) {
	rows, err := s.db.QueryContext(ctx, "SELECT id,actor_id,operation,target_id,outcome,created_at FROM audit_events WHERE ?='' OR instr(lower(id||' '||operation||' '||actor_id||' '||target_id||' '||outcome),lower(?))>0 ORDER BY created_at DESC,id DESC LIMIT ? OFFSET ?", search, search, limit, offset)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	items := []domain.AuditEvent{}
	for rows.Next() {
		var a domain.AuditEvent
		var created int64
		if err := rows.Scan(&a.ID, &a.ActorID, &a.Operation, &a.TargetID, &a.Outcome, &created); err != nil {
			return nil, err
		}
		a.CreatedAt = time.Unix(created, 0).UTC()
		items = append(items, a)
	}
	return items, rows.Err()
}
