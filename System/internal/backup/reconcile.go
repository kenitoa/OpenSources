package backup

import (
	"context"
	"database/sql"
	"encoding/json"
	"errors"
	"os"
	"path/filepath"
	"reflect"
	"slices"
	"time"
)

// ReviewFailure proves no repository operation still holds its lock. It keeps
// every archive and incomplete target; only the owner-facing result changes.
func (m *Manager) ReviewFailure(req Request) (Evidence, error) {
	var out Evidence
	if err := m.Check(req); err != nil {
		return out, err
	}
	r, _, err := openRepository(m.repositories[req.RepositoryID].Config.RepositoryDir)
	if err != nil {
		return out, err
	}
	defer r.Close()
	release, err := lock(r)
	if err != nil {
		return out, err
	}
	if err = release(); err != nil {
		return out, err
	}
	return Evidence{Action: req.Action, Archive: req.Archive, RestoreID: req.RestoreID, State: "owner_reviewed_failure", CompletedAt: time.Now().UTC()}, nil
}

// Reconcile only produces evidence after inspecting durable output. It never
// replays a create/restore or changes a recovered database. A remote upload may
// safely re-send the exact immutable ciphertext to complete its readback.
func (m *Manager) Reconcile(ctx context.Context, req Request, archive string) (Evidence, error) {
	var out Evidence
	if err := m.Check(req); err != nil {
		return out, err
	}
	r := m.repositories[req.RepositoryID]
	if req.Action != "create" && archive != req.Archive {
		return out, errors.New("archive differs from original operation")
	}
	verified, err := Verify(ctx, r.Config, archive)
	if err != nil {
		return out, err
	}
	if req.Action == "create" && (req.RunID == "" || verified.Manifest.ID != req.RunID) {
		return out, errors.New("archive is not bound to the original backup operation")
	}
	out = Evidence{Action: req.Action, Archive: archive, ArchiveSHA256: verified.ArchiveSHA256, Manifest: &verified.Manifest, State: "local_verified_reconciled", CompletedAt: time.Now().UTC()}
	if req.Action == "restore" {
		target := filepath.Join(r.RestoreRoot, req.RestoreID)
		for _, dir := range []string{target, filepath.Join(target, "db"), filepath.Join(target, "identity")} {
			if _, err := canonicalDir(dir); err != nil {
				return out, errors.New("detached restore directory is unavailable or unsafe")
			}
		}
		if _, err := os.Lstat(filepath.Join(target, "RESTORE_INCOMPLETE")); !os.IsNotExist(err) {
			return out, errors.New("detached restore is incomplete")
		}
		root, err := os.OpenRoot(target)
		if err != nil {
			return out, err
		}
		defer root.Close()
		b, err := readRegular(root, "RESTORE_REVIEW_REQUIRED.json", 64<<10)
		if err != nil {
			return out, err
		}
		var result RestoreResult
		if json.Unmarshal(b, &result) != nil || result.State != "detached_review_required" || result.Target != target || !reflect.DeepEqual(result.Manifest, verified.Manifest) {
			return out, errors.New("detached restore evidence differs")
		}
		if err = checkDetachedOutput(ctx, root, result); err != nil {
			return out, err
		}
		out.State = "detached_review_required"
		out.RestoreID = req.RestoreID
		out.QuarantinedJobs = result.QuarantinedJobs
		out.SourceMigrations = result.SourceMigrations
		out.RestoredMigrations = result.RestoredMigrations
	}
	if req.Action == "upload" || (req.Action == "create" && r.Remote != nil) {
		if r.Remote == nil {
			return out, errors.New("remote profile is unavailable")
		}
		if err = Upload(ctx, r.Config, *r.Remote, archive, verified.ArchiveSHA256); err != nil {
			return out, err
		}
		out.State = "remote_readback_reconciled"
	}
	out.CompletedAt = time.Now().UTC()
	return out, nil
}

// A healthy SQLite file alone cannot prove that the isolated copy is safe
// to review. Its original vault and restore barriers must still be present.
func checkDetachedOutput(ctx context.Context, root *os.Root, result RestoreResult) error {
	vault, err := readRegular(root, "identity/secrets.key", 32)
	if err != nil || len(vault) != 32 || digest(vault) != result.Manifest.VaultKeySHA256 {
		return errors.New("detached vault differs from verified backup")
	}
	info, err := root.Lstat("db/control.db")
	if err != nil || !info.Mode().IsRegular() {
		return errors.New("detached database is unavailable")
	}
	path := filepath.Join(result.Target, "db", "control.db")
	versions, err := databaseCheck(ctx, path)
	if err != nil {
		return err
	}
	if len(result.RestoredMigrations) > 0 && !slices.Equal(result.RestoredMigrations, versions) {
		return errors.New("detached migrations differ from restore evidence")
	}
	db, err := sql.Open("sqlite", sqlitePath(path, true))
	if err != nil {
		return err
	}
	defer db.Close()
	var unsafe bool
	err = db.QueryRowContext(ctx, `SELECT EXISTS(SELECT 1 FROM sessions)
		OR EXISTS(SELECT 1 FROM pairing)
		OR EXISTS(SELECT 1 FROM backup_policies WHERE enabled=1)
		OR EXISTS(SELECT 1 FROM jobs WHERE state IN ('queued','running'))`).Scan(&unsafe)
	if err != nil || unsafe {
		return errors.New("detached restore isolation has changed")
	}
	return nil
}
