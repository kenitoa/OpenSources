package fleet

import (
	"context"
	"database/sql"
	"encoding/json"
	"errors"
	"net/url"
	"os"
	"path/filepath"
	"strings"
	"time"

	"dotger.local/os/internal/domain"
	"dotger.local/os/internal/fleetdeploy"
)

func (m *Manager) authorizeDeployment(ctx context.Context, c Command, now time.Time) (Command, error) {
	if !m.DeploymentConfigured || m.ActorResolver == nil || m.Authority == nil {
		return c, ErrForbidden
	}
	actor, err := m.ActorResolver(ctx, c.ActorID)
	if err != nil || !administrative(actor) || actor.ID != c.ActorID {
		return c, ErrForbidden
	}
	auth, err := fleetdeploy.SignAuthorization(m.Authority.key, m.Authority.certificate, fleetdeploy.Claims{SchemaVersion: 1, CommandID: c.ID, DeviceID: c.DeviceID, Generation: c.Generation, Operation: c.Operation, ArtifactSHA256: c.TargetID, ActorID: actor.ID, ActorRole: string(actor.Role), RequestSHA256: CommandDigest(c), IssuedAt: now.Unix(), ExpiresAt: now.Add(5 * time.Minute).Unix()})
	if err != nil {
		return c, ErrForbidden
	}
	raw, _ := json.Marshal(auth)
	result, err := m.Store.db.ExecContext(ctx, "UPDATE fleet_commands SET authorization_json=? WHERE id=? AND state='leased' AND authorization_json=''", string(raw), c.ID)
	if err != nil {
		return c, err
	}
	changed, err := result.RowsAffected()
	if err != nil {
		return c, err
	}
	if changed != 1 {
		return c, ErrConflict
	}
	c.Authorization = &auth
	return c, nil
}

type ReadOnlyActors struct{ db *sql.DB }

func OpenReadOnlyActors(path string) (*ReadOnlyActors, error) {
	absolute, err := filepath.Abs(path)
	if err != nil || strings.ContainsAny(absolute, "\x00?#") {
		return nil, ErrInvalid
	}
	info, err := os.Lstat(absolute)
	if err != nil || !info.Mode().IsRegular() {
		return nil, ErrInvalid
	}
	uriPath := filepath.ToSlash(absolute)
	if filepath.VolumeName(absolute) != "" && !strings.HasPrefix(uriPath, "/") {
		uriPath = "/" + uriPath
	}
	dsn := (&url.URL{Scheme: "file", Path: uriPath}).String() + "?mode=ro"
	db, err := sql.Open("sqlite", dsn)
	if err != nil {
		return nil, err
	}
	db.SetMaxOpenConns(1)
	if _, err = db.Exec("PRAGMA query_only=ON"); err != nil {
		_ = db.Close()
		return nil, err
	}
	if err = db.Ping(); err != nil {
		_ = db.Close()
		return nil, err
	}
	return &ReadOnlyActors{db}, nil
}
func (a *ReadOnlyActors) Close() error { return a.db.Close() }
func (a *ReadOnlyActors) Resolve(ctx context.Context, id string) (domain.User, error) {
	var u domain.User
	if !idPattern.MatchString(id) {
		return u, ErrForbidden
	}
	ctx, cancel := context.WithTimeout(ctx, 3*time.Second)
	defer cancel()
	err := a.db.QueryRowContext(ctx, "SELECT id,username,role FROM users WHERE id=?", id).Scan(&u.ID, &u.Username, &u.Role)
	if errors.Is(err, sql.ErrNoRows) {
		return u, ErrForbidden
	}
	return u, err
}
