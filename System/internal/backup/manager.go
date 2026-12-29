package backup

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"regexp"
	"sort"
	"time"
)

var repositoryID = regexp.MustCompile(`^[a-z][a-z0-9-]{0,47}$`)
var restoreID = regexp.MustCompile(`^[a-f0-9]{32}$`)
var invalidArchiveChar = regexp.MustCompile(`[^A-Za-z0-9_.-]`)

// Registry is an administrator-provided allowlist. API callers only supply IDs,
// never local paths, remote URLs, executable names or credentials.
type Registry struct {
	Repositories []RepositoryConfig `json:"repositories"`
}
type RepositoryConfig struct {
	ID          string        `json:"id"`
	Name        string        `json:"name"`
	Config      Config        `json:"config"`
	RestoreRoot string        `json:"restoreRoot"`
	Remote      *RemoteConfig `json:"remote,omitempty"`
}
type RepositoryView struct {
	ID            string `json:"id"`
	Name          string `json:"name"`
	Scope         string `json:"scope"`
	RemoteEnabled bool   `json:"remoteEnabled"`
}
type ArchiveView struct {
	Name         string    `json:"name"`
	Bytes        int64     `json:"bytes"`
	ModifiedAt   time.Time `json:"modifiedAt"`
	Verification string    `json:"verification"`
}
type Request struct {
	RunID        string `json:"runId,omitempty"`
	RepositoryID string `json:"repositoryId"`
	Action       string `json:"action"`
	Archive      string `json:"archive,omitempty"`
	RestoreID    string `json:"restoreId,omitempty"`
	Keep         int    `json:"keep"`
}
type Evidence struct {
	Action             string    `json:"action"`
	Archive            string    `json:"archive,omitempty"`
	ArchiveSHA256      string    `json:"archiveSha256,omitempty"`
	Manifest           *Manifest `json:"manifest,omitempty"`
	RestoreID          string    `json:"restoreId,omitempty"`
	State              string    `json:"state"`
	QuarantinedJobs    int64     `json:"quarantinedJobs,omitempty"`
	SourceMigrations   []string  `json:"sourceMigrations,omitempty"`
	RestoredMigrations []string  `json:"restoredMigrations,omitempty"`
	Removed            []string  `json:"removed,omitempty"`
	CompletedAt        time.Time `json:"completedAt"`
}
type Manager struct{ repositories map[string]RepositoryConfig }

func LoadManager(path string) (*Manager, error) {
	if !filepath.IsAbs(path) {
		return nil, errors.New("backup registry path must be absolute")
	}
	parent, err := canonicalDir(filepath.Dir(path))
	if err != nil {
		return nil, err
	}
	r, err := os.OpenRoot(parent)
	if err != nil {
		return nil, err
	}
	defer r.Close()
	b, err := readRegular(r, filepath.Base(path), 64<<10)
	if err != nil {
		return nil, err
	}
	var cfg Registry
	d := json.NewDecoder(bytes.NewReader(b))
	d.DisallowUnknownFields()
	if err = d.Decode(&cfg); err != nil {
		return nil, err
	}
	if d.Decode(new(any)) != io.EOF {
		return nil, errors.New("backup registry has trailing data")
	}
	return NewManager(cfg)
}

func NewManager(registry Registry) (*Manager, error) {
	if len(registry.Repositories) < 1 || len(registry.Repositories) > 32 {
		return nil, errors.New("register 1..32 backup repositories")
	}
	m := &Manager{repositories: map[string]RepositoryConfig{}}
	for _, entry := range registry.Repositories {
		if !repositoryID.MatchString(entry.ID) || len(entry.Name) == 0 || len(entry.Name) > 80 {
			return nil, errors.New("invalid repository ID/name")
		}
		if _, ok := m.repositories[entry.ID]; ok {
			return nil, errors.New("duplicate repository ID")
		}
		c, err := entry.Config.validate(true)
		if err != nil {
			return nil, fmt.Errorf("repository %s: %w", entry.ID, err)
		}
		entry.Config = c
		if _, err = readKey(c.KeyFile); err != nil {
			return nil, err
		}
		r, _, err := openRepository(c.RepositoryDir)
		if err != nil {
			return nil, err
		}
		r.Close()
		entry.RestoreRoot, err = canonicalDir(entry.RestoreRoot)
		if err != nil {
			return nil, err
		}
		if overlaps(entry.RestoreRoot, c.SourceDataDir) || overlaps(entry.RestoreRoot, c.RepositoryDir) || within(entry.RestoreRoot, c.KeyFile) {
			return nil, errors.New("restore root overlaps protected paths")
		}
		if entry.Remote != nil {
			if err = entry.Remote.validate(); err != nil {
				return nil, err
			}
		}
		for _, old := range m.repositories {
			if overlaps(old.Config.RepositoryDir, c.RepositoryDir) || overlaps(old.RestoreRoot, entry.RestoreRoot) {
				return nil, errors.New("repository/restore roots must be distinct")
			}
		}
		m.repositories[entry.ID] = entry
	}
	return m, nil
}
func (m *Manager) Repositories() []RepositoryView {
	out := []RepositoryView{}
	if m == nil {
		return out
	}
	for _, r := range m.repositories {
		out = append(out, RepositoryView{r.ID, r.Name, "management-db-and-job-vault-only", r.Remote != nil})
	}
	sort.Slice(out, func(i, j int) bool { return out[i].ID < out[j].ID })
	return out
}
func (m *Manager) Has(id string) bool {
	if m == nil {
		return false
	}
	_, ok := m.repositories[id]
	return ok
}

// Archives is an inventory, not a verification claim. It includes externally
// recovered archives so recovery does not depend on the source job database.
func (m *Manager) Archives(id string) ([]ArchiveView, error) {
	if !m.Has(id) {
		return nil, errors.New("repository is not registered")
	}
	r, _, err := openRepository(m.repositories[id].Config.RepositoryDir)
	if err != nil {
		return nil, err
	}
	defer r.Close()
	names, err := repositoryEntries(r)
	if err != nil {
		return nil, err
	}
	out := make([]ArchiveView, 0, len(names))
	for _, name := range names {
		info, err := r.Lstat(name)
		if err != nil {
			return nil, err
		}
		if !info.Mode().IsRegular() {
			continue
		}
		out = append(out, ArchiveView{Name: name, Bytes: info.Size(), ModifiedAt: info.ModTime().UTC(), Verification: "not_checked"})
	}
	sort.Slice(out, func(i, j int) bool { return out[i].Name > out[j].Name })
	return out, nil
}

// Apply one inventory limit to both display and retention. Only retain
// filenames as we scan, and never act on an incomplete directory listing.
func repositoryEntries(r *os.Root) ([]string, error) {
	d, err := r.Open(".")
	if err != nil {
		return nil, err
	}
	defer d.Close()
	var names []string
	count := 0
	for {
		batch, err := d.Readdirnames(128)
		if err != nil && err != io.EOF {
			return nil, err
		}
		count += len(batch)
		if count > 5000 {
			return nil, errors.New("repository inventory exceeds 5000 entries; review retention")
		}
		for _, name := range batch {
			if validArchiveName(name) {
				names = append(names, name)
			}
		}
		if err == io.EOF {
			return names, nil
		}
	}
}

func (m *Manager) Check(req Request) error {
	if req.RunID != "" && !restoreID.MatchString(req.RunID) {
		return errors.New("invalid backup run ID")
	}
	if !m.Has(req.RepositoryID) {
		return errors.New("repository is not registered")
	}
	if req.Keep < 1 || req.Keep > 1000 {
		return errors.New("retention must be 1..1000")
	}
	switch req.Action {
	case "create":
		if req.Archive != "" || req.RestoreID != "" {
			return errors.New("create takes no archive or restore ID")
		}
	case "verify", "upload":
		if !validArchiveName(req.Archive) || req.RestoreID != "" {
			return errors.New("valid archive basename required")
		}
		if req.Action == "upload" && m.repositories[req.RepositoryID].Remote == nil {
			return errors.New("remote is not configured")
		}
	case "restore":
		if !validArchiveName(req.Archive) || !restoreID.MatchString(req.RestoreID) {
			return errors.New("restore requires archive and generated restore ID")
		}
	default:
		return errors.New("unsupported backup action")
	}
	return nil
}
func validArchiveName(name string) bool {
	return len(name) > 6 && len(name) < 160 && filepath.Base(name) == name && filepath.Ext(name) == ".dgbak" && !invalidArchiveChar.MatchString(name)
}

// Execute is called after a durable job claim. It never activates a recovered
// source or changes firmware, a service configuration or a Docker resource.
func (m *Manager) Execute(ctx context.Context, req Request) (Evidence, error) {
	var out Evidence
	if err := m.Check(req); err != nil {
		return out, err
	}
	r := m.repositories[req.RepositoryID]
	c := r.Config
	c.Keep = req.Keep
	out = Evidence{Action: req.Action, Archive: req.Archive, RestoreID: req.RestoreID, State: "verified", CompletedAt: time.Now().UTC()}
	switch req.Action {
	case "create":
		result, err := create(ctx, c, req.RunID)
		if err != nil {
			return out, err
		}
		out.Archive = result.Name
		out.ArchiveSHA256 = result.ArchiveSHA256
		out.Manifest = &result.Manifest
		// Verify the published ciphertext and DB before retention can remove an old copy.
		if err = verifyPublished(ctx, c, result); err != nil {
			return out, err
		}
		if r.Remote != nil {
			if err = Upload(ctx, c, *r.Remote, result.Name, result.ArchiveSHA256); err != nil {
				return out, err
			}
		}
		out.Removed, err = retain(ctx, c, &result)
		if err != nil {
			return out, err
		}
		out.State = "local_verified"
		if r.Remote != nil {
			out.State = "local_and_remote_readback_verified"
		}
	case "verify":
		result, err := Verify(ctx, c, req.Archive)
		if err != nil {
			return out, err
		}
		out.ArchiveSHA256 = result.ArchiveSHA256
		out.Manifest = &result.Manifest
	case "restore":
		result, err := Restore(ctx, c, req.Archive, filepath.Join(r.RestoreRoot, req.RestoreID))
		if err != nil {
			return out, err
		}
		out.Manifest = &result.Manifest
		out.State = result.State
		out.QuarantinedJobs = result.QuarantinedJobs
		out.SourceMigrations = result.SourceMigrations
		out.RestoredMigrations = result.RestoredMigrations
	case "upload":
		result, err := Verify(ctx, c, req.Archive)
		if err != nil {
			return out, err
		}
		out.Manifest = &result.Manifest
		out.ArchiveSHA256 = result.ArchiveSHA256
		if err = Upload(ctx, c, *r.Remote, req.Archive, result.ArchiveSHA256); err != nil {
			return out, err
		}
		out.State = "remote_readback_verified"
	}
	out.CompletedAt = time.Now().UTC()
	return out, nil
}
