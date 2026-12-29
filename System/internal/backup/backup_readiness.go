package backup

import (
	"bytes"
	"os"
	"path/filepath"
	"time"
)

// Readiness is a point-in-time observation. It grants no admission and never
// replaces archive verification or owner review.
type Readiness struct {
	TargetID  string          `json:"targetId"`
	CheckedAt time.Time       `json:"checkedAt"`
	Checks    map[string]bool `json:"checks"`
	Issue     string          `json:"issue,omitempty"`
}

func privateDirectory(path string) bool {
	_, err := canonicalDir(path)
	return err == nil
}

func regularFileAvailable(root *os.Root, name string, limit int64, exact bool) bool {
	f, size, err := openRegular(root, name, limit)
	if err != nil {
		return false
	}
	return f.Close() == nil && size > 0 && (!exact || size == limit)
}

// Inspect only the selected registered paths. Source loss must not conceal
// the status of the independent key, repository or detached restore root.
func (m *Manager) Readiness(id string) (Readiness, bool) {
	if !m.Has(id) {
		return Readiness{}, false
	}
	entry := m.repositories[id]
	c := entry.Config
	checks := map[string]bool{
		"repository": false, "unlocked": false, "key": false,
		"database": false, "vault": false, "restoreRoot": privateDirectory(entry.RestoreRoot),
	}
	if privateDirectory(c.RepositoryDir) {
		if r, _, err := openRepository(c.RepositoryDir); err == nil {
			checks["repository"] = true
			_, err = r.Lstat(".backup-lock")
			checks["unlocked"] = os.IsNotExist(err)
			r.Close()
		}
	}
	var key []byte
	if privateDirectory(filepath.Dir(c.KeyFile)) {
		var err error
		key, err = readKey(c.KeyFile)
		checks["key"] = err == nil
		defer clear(key)
	}
	if privateDirectory(c.SourceDataDir) {
		if source, err := os.OpenRoot(c.SourceDataDir); err == nil {
			defer source.Close()
			checks["database"] = privateDirectory(filepath.Join(c.SourceDataDir, "db")) &&
				regularFileAvailable(source, "db/control.db", c.MaxDatabaseBytes, false)
			if checks["key"] && privateDirectory(filepath.Join(c.SourceDataDir, "identity")) {
				vault, err := readRegular(source, "identity/secrets.key", 32)
				checks["vault"] = err == nil && len(vault) == 32 && !bytes.Equal(vault, key)
				clear(vault)
			}
		}
	}
	return Readiness{TargetID: id, CheckedAt: time.Now().UTC(), Checks: checks}, true
}
