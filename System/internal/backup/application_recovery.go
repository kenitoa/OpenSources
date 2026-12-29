package backup

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"io"
	"net/url"
	"os"
	"os/exec"
	"path/filepath"
	"slices"
	"sort"
	"strings"
	"time"

	"dotger.local/os/internal/engine"
	"dotger.local/os/internal/maintenance"
)

// ApplicationRecovery only operates on one pre-registered immutable profile.
// Construction through OpenApplicationRecovery enforces Linux/root ownership.
type ApplicationRecovery struct {
	profile ApplicationProfile
	docker  *applicationDocker
	native  bool
}

func OpenApplicationRecovery(configFile string) (*ApplicationRecovery, error) {
	b, e := rootPrivateFile(configFile, 256<<10)
	if e != nil {
		return nil, errors.New("APPLICATION_CONFIG_UNAVAILABLE")
	}
	var c ApplicationProfile
	if e = decodeApplicationJSON(b, &c); e != nil {
		return nil, e
	}
	return openApplicationRecovery(c, newApplicationDocker(c.Socket), true)
}
func openApplicationRecovery(c ApplicationProfile, d *applicationDocker, native bool) (*ApplicationRecovery, error) {
	if e := c.validate(); e != nil {
		return nil, e
	}
	if native {
		if e := validateApplicationNative(c); e != nil {
			return nil, e
		}
	}
	for _, dir := range []string{c.RepositoryDir, filepath.Join(c.RepositoryDir, "sets"), filepath.Join(c.RepositoryDir, "evidence")} {
		if e := os.Mkdir(dir, 0700); e != nil && !os.IsExist(e) {
			return nil, errors.New("APPLICATION_REPOSITORY_UNAVAILABLE")
		}
		if _, e := canonicalDir(dir); e != nil {
			return nil, errors.New("APPLICATION_REPOSITORY_UNTRUSTED")
		}
	}
	a := &ApplicationRecovery{profile: c, docker: d, native: native}
	if _, e := a.identity(); e != nil {
		return nil, e
	}
	return a, nil
}

type applicationHeldAdmissionKey struct{}
type applicationJobIDKey struct{}

func applicationOperationID(ctx context.Context, set string) string {
	if id, ok := ctx.Value(applicationJobIDKey{}).(string); ok && restoreID.MatchString(id) {
		return id
	}
	return set
}
func (a *ApplicationRecovery) admission(ctx context.Context) (func(), error) {
	unlock := func() {}
	if a.native && ctx.Value(applicationHeldAdmissionKey{}) != true {
		var e error
		unlock, e = maintenance.Exclusive(os.Getenv("DOTGER_MAINTENANCE_DIR"))
		if e != nil {
			return nil, errors.New("APPLICATION_MAINTENANCE_REQUIRED")
		}
	}
	r, e := os.OpenRoot(a.profile.RepositoryDir)
	if e != nil {
		unlock()
		return nil, errors.New("APPLICATION_REPOSITORY_UNAVAILABLE")
	}
	if e = r.Mkdir(".application-lock", 0700); e != nil {
		r.Close()
		unlock()
		return nil, errors.New("APPLICATION_BUSY_OR_STALE_LOCK")
	}
	return func() { _ = r.Remove(".application-lock"); _ = r.Close(); unlock() }, nil
}
func (a *ApplicationRecovery) operationContext(ctx context.Context) (context.Context, context.CancelFunc) {
	return context.WithTimeout(ctx, time.Duration(a.profile.TimeoutSeconds)*time.Second)
}
func (a *ApplicationRecovery) sourceVolume(ctx context.Context, v ApplicationVolume) (string, error) {
	b, e := a.docker.engine.Read(ctx, "/volumes/"+url.PathEscape(v.Source))
	if e != nil {
		return "", errors.New("APPLICATION_VOLUME_UNAVAILABLE")
	}
	var info struct {
		Name, Driver, Scope, Mountpoint string
		Options                         map[string]string
		Labels                          map[string]string
	}
	if json.Unmarshal(b, &info) != nil || info.Name != v.Source || info.Driver != "local" || info.Scope != "local" || len(info.Options) != 0 || info.Labels["io.dotger.managed"] != "true" || info.Labels["io.dotger.project"] != a.profile.ProjectID {
		return "", errors.New("APPLICATION_VOLUME_OWNERSHIP_INVALID")
	}
	expected := filepath.Join(a.profile.DockerDataRoot, "volumes", v.Source, "_data")
	if info.Mountpoint != expected {
		return "", errors.New("APPLICATION_VOLUME_PATH_INVALID")
	}
	if a.native {
		if _, e = validateApplicationDirectory(expected); e != nil {
			return "", errors.New("APPLICATION_VOLUME_PATH_UNTRUSTED")
		}
	}
	return expected, nil
}
func (a *ApplicationRecovery) preflight(ctx context.Context, checkHealth bool) error {
	if e := a.checkNetworkWriters(ctx); e != nil {
		return e
	}
	known := map[string]bool{}
	volumes := map[string]ApplicationVolume{}
	secrets := map[string]string{}
	for _, s := range a.profile.Services {
		known[s.SourceContainer] = true
	}
	for _, v := range a.profile.Volumes {
		volumes[v.ID] = v
		if _, e := a.sourceVolume(ctx, v); e != nil {
			return e
		}
	}
	for _, s := range a.profile.Secrets {
		secrets[s.ID] = s.File
	}
	b, e := a.docker.engine.Read(ctx, "/containers/json?all=1")
	if e != nil {
		return errors.New("APPLICATION_WRITER_INVENTORY_UNAVAILABLE")
	}
	var inventory []struct {
		ID     string `json:"Id"`
		State  string
		Labels map[string]string
		Mounts []struct{ Type, Name string }
	}
	if json.Unmarshal(b, &inventory) != nil || len(inventory) > 10000 {
		return errors.New("APPLICATION_WRITER_INVENTORY_INVALID")
	}
	for _, c := range inventory {
		if c.Labels["io.dotger.project"] == a.profile.ProjectID && !known[c.ID] {
			return errors.New("APPLICATION_SET_MEMBERSHIP_INCOMPLETE")
		}
		if c.State == "running" && !known[c.ID] {
			for _, m := range c.Mounts {
				for _, v := range volumes {
					if m.Type == "volume" && m.Name == v.Source {
						return errors.New("APPLICATION_EXTERNAL_VOLUME_WRITER")
					}
				}
			}
		}
	}
	for _, s := range a.profile.Services {
		c, e := a.docker.inspect(ctx, s.SourceContainer)
		if e != nil {
			return errors.New("APPLICATION_SOURCE_UNAVAILABLE")
		}
		if !c.State.Running || c.State.Paused || c.State.Restarting || c.State.OOMKilled || c.HostConfig.Privileged || c.HostConfig.AutoRemove || c.HostConfig.NetworkMode == "host" || c.Config.Labels["io.dotger.managed"] != "true" || c.Config.Labels["io.dotger.project"] != a.profile.ProjectID {
			return errors.New("APPLICATION_SOURCE_STATE_INVALID")
		}
		if (s.Database != nil && len(c.HostConfig.PortBindings) > 0) || (c.HostConfig.RestartPolicy.Name != "" && c.HostConfig.RestartPolicy.Name != "no" && c.HostConfig.RestartPolicy.Name != "unless-stopped") {
			return errors.New("APPLICATION_SOURCE_INGRESS_OR_RESTART_UNSAFE")
		}
		img, e := a.docker.engine.Read(ctx, "/images/"+url.PathEscape(s.Image)+"/json")
		if e != nil {
			return errors.New("APPLICATION_PINNED_IMAGE_UNAVAILABLE")
		}
		var image struct {
			ID     string `json:"Id"`
			Config struct{ Env, Cmd, Entrypoint []string }
		}
		if json.Unmarshal(img, &image) != nil || image.ID != c.Image {
			return errors.New("APPLICATION_IMAGE_REVISION_MISMATCH")
		}
		wantCmd := image.Config.Cmd
		if len(s.Command) > 0 {
			wantCmd = s.Command
		}
		if !slices.Equal(wantCmd, c.Config.Cmd) || !slices.Equal(image.Config.Entrypoint, c.Config.Entrypoint) {
			return errors.New("APPLICATION_COMMAND_REVISION_MISMATCH")
		}
		wantEnv := map[string]string{}
		for _, v := range append(append([]string{}, image.Config.Env...), s.Environment...) {
			k, val, _ := strings.Cut(v, "=")
			wantEnv[k] = val
		}
		actual := map[string]string{}
		for _, v := range c.Config.Env {
			k, val, _ := strings.Cut(v, "=")
			actual[k] = val
		}
		if applicationDigest(wantEnv) != applicationDigest(actual) {
			return errors.New("APPLICATION_ENV_REVISION_MISMATCH")
		}
		wantMount := map[string]string{}
		for _, m := range s.Mounts {
			wantMount[m.Destination] = "volume:" + volumes[m.VolumeID].Source + ":" + boolText(!m.ReadOnly)
		}
		for _, m := range s.Secrets {
			wantMount[m.Destination] = "bind:" + secrets[m.SecretID] + ":false"
		}
		if len(wantMount) != len(c.Mounts) {
			return errors.New("APPLICATION_MOUNT_MEMBERSHIP_MISMATCH")
		}
		for _, m := range c.Mounts {
			value := m.Type + ":" + m.Source + ":" + boolText(m.RW)
			if m.Type == "volume" {
				value = m.Type + ":" + m.Name + ":" + boolText(m.RW)
			}
			if wantMount[m.Destination] != value {
				return errors.New("APPLICATION_MOUNT_REVISION_MISMATCH")
			}
		}
		if len(c.NetworkSettings.Networks) != 1 || c.NetworkSettings.Networks[a.profile.ProductionNetwork] == nil {
			return errors.New("APPLICATION_NETWORK_MEMBERSHIP_MISMATCH")
		}
		// A readiness query must not execute a command in a live container.
		if checkHealth {
			if e = a.healthy(ctx, s, c.ID, false); e != nil {
				return e
			}
		}
	}
	return nil
}
func (a *ApplicationRecovery) checkNetworkWriters(ctx context.Context) error {
	b, e := a.docker.engine.Read(ctx, "/networks/"+url.PathEscape(a.profile.ProductionNetwork))
	if e != nil {
		return errors.New("APPLICATION_NETWORK_INVENTORY_UNAVAILABLE")
	}
	var n struct {
		Name       string
		Containers map[string]json.RawMessage
	}
	if json.Unmarshal(b, &n) != nil || n.Name != a.profile.ProductionNetwork || n.Containers == nil {
		return errors.New("APPLICATION_NETWORK_INVENTORY_INVALID")
	}
	allowed := map[string]bool{}
	for _, s := range a.profile.Services {
		allowed[s.SourceContainer] = true
	}
	for id := range n.Containers {
		if !allowed[id] {
			return errors.New("APPLICATION_EXTERNAL_NETWORK_WRITER")
		}
	}
	return nil
}
func (a *ApplicationRecovery) databaseFence(ctx context.Context, s ApplicationService) error {
	if e := a.checkNetworkWriters(ctx); e != nil {
		return e
	}
	checks := map[string]string{}
	if s.Database.Kind == "postgresql" {
		checks = map[string]string{
			"SELECT pg_is_in_recovery()":                            "f",
			"SELECT current_setting('shared_preload_libraries')":    "",
			"SELECT COUNT(*) FROM pg_subscription WHERE subenabled": "0",
			"SELECT COUNT(*) FROM pg_stat_activity WHERE datname=current_database() AND pid <> pg_backend_pid() AND backend_type='client backend'": "0",
			"SELECT COUNT(*) FROM pg_extension WHERE extname IN ('pg_cron','pgagent')":                                                             "0",
		}
	} else {
		checks = map[string]string{
			"SELECT @@event_scheduler": "OFF",
			"SELECT COUNT(*) FROM performance_schema.replication_connection_status WHERE SERVICE_STATE='ON'":                                    "0",
			"SELECT COUNT(*) FROM information_schema.processlist WHERE ID <> CONNECTION_ID() AND USER NOT IN ('system user','event_scheduler')": "0",
		}
	}
	for q, want := range checks {
		got, e := a.query(ctx, s, s.SourceContainer, q)
		if e != nil || (got != want && !(q == "SELECT @@event_scheduler" && got == "DISABLED")) {
			return errors.New("APPLICATION_DATABASE_WRITER_FENCE_NOT_ESTABLISHED")
		}
	}
	return nil
}
func boolText(b bool) string {
	if b {
		return "true"
	}
	return "false"
}
func (a *ApplicationRecovery) query(ctx context.Context, s ApplicationService, id, q string) (string, error) {
	out, e := a.queryRaw(ctx, s, id, q)
	return strings.TrimSpace(out), e
}
func (a *ApplicationRecovery) queryRaw(ctx context.Context, s ApplicationService, id, q string) (string, error) {
	argv, env, e := applicationDBCommand(s, "query", q)
	if e != nil {
		return "", e
	}
	var out bytes.Buffer
	limited := &applicationCounter{w: &out, remaining: 64 << 10}
	if e = a.docker.exec(ctx, id, argv, env, nil, limited); e != nil {
		return "", e
	}
	return out.String(), nil
}

func databaseReadiness(d *ApplicationDatabase) (string, string, error) {
	if d == nil || (d.Kind != "mysql" && d.Kind != "postgresql") {
		return "", "", errors.New("APPLICATION_DATABASE_READINESS_INVALID")
	}
	switch d.Readiness {
	case "", "query":
		return "SELECT 1", "1\n", nil
	case "mysql-network":
		if d.Kind == "mysql" {
			return "SELECT 1, @@GLOBAL.skip_networking", "1\t0\n", nil
		}
	}
	return "", "", errors.New("APPLICATION_DATABASE_READINESS_INVALID")
}

func (a *ApplicationRecovery) healthy(ctx context.Context, s ApplicationService, id string, wait bool) error {
	for {
		check, cancel := context.WithTimeout(ctx, 10*time.Second)
		var e error
		if s.Database != nil {
			var query, expected, observed string
			query, expected, e = databaseReadiness(s.Database)
			if e == nil {
				observed, e = a.queryRaw(check, s, id, query)
				if e == nil && observed != expected {
					e = errors.New("APPLICATION_DATABASE_NOT_READY")
				}
			}
		} else {
			var c applicationContainer
			c, e = a.docker.inspect(check, id)
			if e == nil && (!c.State.Running || c.State.Health.Status != "healthy") {
				e = errors.New("APPLICATION_HEALTH_NOT_READY")
			}
		}
		if e == nil {
			e = check.Err()
		}
		cancel()
		if e == nil {
			return nil
		}
		if !wait {
			return errors.New("APPLICATION_HEALTH_FAILED")
		}
		select {
		case <-ctx.Done():
			return errors.New("APPLICATION_HEALTH_TIMEOUT")
		case <-time.After(250 * time.Millisecond):
		}
	}
}
func (a *ApplicationRecovery) restartSources(ids map[string]bool) error {
	ctx, cancel := context.WithTimeout(context.Background(), 2*time.Minute)
	defer cancel()
	for _, database := range []bool{true, false} {
		for _, s := range a.profile.Services {
			if (s.Database != nil) != database || !ids[s.SourceContainer] {
				continue
			}
			if e := a.docker.start(ctx, s.SourceContainer); e != nil {
				return errors.New("APPLICATION_SOURCE_RESUME_REQUIRED")
			}
			if e := a.healthy(ctx, s, s.SourceContainer, true); e != nil {
				return errors.New("APPLICATION_SOURCE_RESUME_REQUIRED")
			}
		}
	}
	return nil
}
func (a *ApplicationRecovery) Create(ctx context.Context, set string) (out ApplicationEvidence, err error) {
	if !restoreID.MatchString(set) {
		return out, errors.New("APPLICATION_SET_ID_INVALID")
	}
	release, err := a.admission(ctx)
	if err != nil {
		return out, err
	}
	defer release()
	ctx, cancel := a.operationContext(ctx)
	defer cancel()
	if err = a.preflight(ctx, true); err != nil {
		return out, err
	}
	if err = os.Mkdir(filepath.Join(a.profile.RepositoryDir, "sets", set), 0700); err != nil {
		return out, errors.New("APPLICATION_SET_EXISTS")
	}
	out = ApplicationEvidence{OperationID: applicationOperationID(ctx, set), ProfileID: a.profile.ID, SetID: set, State: "backup_in_progress", StartedAt: time.Now().UTC()}
	if err = a.writeEvidence(out); err != nil {
		return out, err
	}
	stopped := map[string]bool{}
	defer func() {
		resume := a.restartSources(stopped)
		if resume != nil {
			out.State = "source_resume_required"
			out.ErrorCode = "APPLICATION_SOURCE_RESUME_REQUIRED"
			err = resume
		}
		if err != nil && out.ErrorCode == "" {
			out.ErrorCode = "APPLICATION_BACKUP_FAILED"
			out.State = "backup_needs_attention"
		}
		out.CompletedAt = time.Now().UTC()
		if e := a.writeEvidence(out); e != nil && err == nil {
			err = e
		}
	}()
	// Fence business writers before any dump or attachment snapshot. Databases
	// remain live for their own logical dump, then must exit cleanly as well.
	for _, s := range a.profile.Services {
		if s.Database == nil {
			stopped[s.SourceContainer] = true
			if err = a.docker.stop(ctx, s.SourceContainer, true); err != nil {
				return out, err
			}
		}
	}
	m := ApplicationManifest{Format: "dotger-application-set-v1", SetID: set, ProfileID: a.profile.ID, ProjectID: a.profile.ProjectID, PlanDigest: a.profile.planDigest(), ComposeRevision: a.profile.ComposeRevision, DataEpoch: a.profile.DataEpoch, Consistency: "application-consistent-with-writers-fenced", FrozenAt: time.Now().UTC(), Services: map[string]string{}}
	for _, s := range a.profile.Secrets {
		m.SecretReferences = append(m.SecretReferences, s.ID)
	}
	sort.Strings(m.SecretReferences)
	for _, s := range a.profile.Services {
		m.Services[s.ID] = s.Image
		if s.Database == nil {
			continue
		}
		if s.Database.Kind == "mysql" {
			var engines string
			engines, err = a.query(ctx, s, s.SourceContainer, "SELECT COUNT(*) FROM information_schema.tables WHERE table_schema='"+s.Database.Database+"' AND table_type='BASE TABLE' AND engine <> 'InnoDB'")
			if err != nil || strings.TrimSpace(engines) != "0" {
				return out, errors.New("APPLICATION_MYSQL_NONTRANSACTIONAL_TABLES")
			}
		}
		if err = a.databaseFence(ctx, s); err != nil {
			return out, err
		}
		checks := map[string]string{}
		for _, q := range s.Database.Checks {
			var value string
			value, err = a.query(ctx, s, s.SourceContainer, q.Query)
			if err != nil {
				return out, err
			}
			checks[q.ID] = applicationDigest(value)
		}
		argv, env, _ := applicationDBCommand(s, "dump", "")
		var c ApplicationComponent
		c, err = a.sealComponent(ctx, set, s.ID, "database", func(w io.Writer) error { return a.docker.exec(ctx, s.SourceContainer, argv, env, nil, w) })
		if err != nil {
			return out, err
		}
		c.Checks = checks
		m.Components = append(m.Components, c)
		if err = a.databaseFence(ctx, s); err != nil {
			return out, err
		}
	}
	for _, s := range a.profile.Services {
		if s.Database != nil {
			stopped[s.SourceContainer] = true
			if err = a.docker.stop(ctx, s.SourceContainer, true); err != nil {
				return out, err
			}
		}
	}
	for _, v := range a.profile.Volumes {
		if v.Kind != "files" {
			continue
		}
		var c ApplicationComponent
		c, err = a.exportFiles(ctx, set, v)
		if err != nil {
			return out, err
		}
		m.Components = append(m.Components, c)
	}
	for _, s := range a.profile.Services {
		var c applicationContainer
		c, err = a.docker.inspect(ctx, s.SourceContainer)
		if err != nil || c.State.Running || c.State.OOMKilled || c.State.ExitCode != 0 {
			return out, errors.New("APPLICATION_WRITER_FENCE_LOST")
		}
	}
	m.CompletedAt = time.Now().UTC()
	var manifestComponent ApplicationComponent
	manifestComponent, err = a.sealComponent(ctx, set, "manifest", "manifest", func(w io.Writer) error { return json.NewEncoder(w).Encode(m) })
	if err != nil {
		return out, err
	}
	if err = a.publishCatalog(set, manifestComponent); err != nil {
		return out, err
	}
	if _, err = a.readManifest(ctx, set); err != nil {
		return out, err
	}
	out.Manifest = &m
	out.State = "backup_verified"
	if a.profile.OffsiteDirectory != "" {
		if err = a.copySet(ctx, set, false); err != nil {
			return out, err
		}
		out.RemoteReadbackVerified = true
	}
	return out, nil
}
func (a *ApplicationRecovery) exportFiles(ctx context.Context, set string, v ApplicationVolume) (ApplicationComponent, error) {
	source, e := a.sourceVolume(ctx, v)
	if e != nil {
		return ApplicationComponent{}, e
	}
	meta, e := os.MkdirTemp(a.profile.RepositoryDir, ".application-meta-")
	if e != nil {
		return ApplicationComponent{}, errors.New("APPLICATION_VOLUME_METADATA_FAILED")
	}
	defer func() { _ = os.Remove(filepath.Join(meta, "manifest.json")); _ = os.Remove(meta) }()
	m := VolumeManifest{Format: "dotger-local-volume-v1", ID: set, Volume: v.Source, ProjectID: a.profile.ProjectID, Consistency: "stopped-consistent", CreatedAt: time.Now().UTC()}
	b, _ := json.Marshal(m)
	if e = os.WriteFile(filepath.Join(meta, "manifest.json"), b, 0600); e != nil {
		return ApplicationComponent{}, errors.New("APPLICATION_VOLUME_METADATA_FAILED")
	}
	return a.sealComponent(ctx, set, v.ID, "volume", func(w io.Writer) error {
		cmd := exec.CommandContext(ctx, a.profile.TarBinary, "--create", "--format=pax", "--numeric-owner", "--acls", "--xattrs", "--xattrs-include=*", "--one-file-system", "--transform=flags=rh;s,^\\./,data/,", "--transform=flags=rh;s,^\\.$,data,", "--file=-", "--directory", source, ".", "--directory", meta, "manifest.json")
		cmd.Env = []string{"PATH=/usr/bin:/bin", "LC_ALL=C"}
		cmd.Stdout = w
		cmd.Stderr = io.Discard
		return cmd.Run()
	})
}
func (a *ApplicationRecovery) Verify(ctx context.Context, set string) (ApplicationEvidence, error) {
	ctx, cancel := a.operationContext(ctx)
	defer cancel()
	m, e := a.readManifest(ctx, set)
	if e != nil {
		return ApplicationEvidence{}, e
	}
	return ApplicationEvidence{ProfileID: a.profile.ID, SetID: set, State: "backup_verified", Manifest: &m, StartedAt: time.Now().UTC(), CompletedAt: time.Now().UTC(), BackupAgeSeconds: int64(time.Since(m.FrozenAt).Seconds())}, nil
}
func (a *ApplicationRecovery) Import(ctx context.Context, set string) (ApplicationEvidence, error) {
	release, e := a.admission(ctx)
	if e != nil {
		return ApplicationEvidence{}, e
	}
	defer release()
	if !restoreID.MatchString(set) {
		return ApplicationEvidence{}, errors.New("APPLICATION_SET_ID_INVALID")
	}
	if e = a.copySet(ctx, set, true); e != nil {
		return ApplicationEvidence{}, e
	}
	out, e := a.Verify(ctx, set)
	if e == nil {
		out.State = "independent_copy_import_verified"
		out.RemoteReadbackVerified = true
		e = a.writeEvidence(out)
	}
	return out, e
}
func (a *ApplicationRecovery) volumeTarget(set, id string) string {
	return "dotger-restore-" + set + "-" + id
}
func (a *ApplicationRecovery) containerTarget(set, id string, live bool) string {
	name := "dotger-restore-" + set + "-" + id
	if live {
		name += "-live"
	}
	return name
}
func (a *ApplicationRecovery) createVolumes(ctx context.Context, set string) (map[string]string, error) {
	out := map[string]string{}
	for _, v := range a.profile.Volumes {
		name := a.volumeTarget(set, v.ID)
		_, e := a.docker.engine.Read(ctx, "/volumes/"+name)
		var ee *engine.Error
		if e == nil || !errors.As(e, &ee) || ee.Code != "RESOURCE_NOT_FOUND" {
			return nil, errors.New("APPLICATION_RESTORE_TARGET_EXISTS_OR_UNKNOWN")
		}
		b, e := a.docker.mutate(ctx, "POST", "/volumes/create", map[string]any{"Name": name, "Driver": "local", "Labels": map[string]string{"io.dotger.managed": "true", "io.dotger.project": a.profile.ProjectID, "io.dotger.restore": set}})
		if e != nil {
			return nil, e
		}
		var created struct {
			Name, Mountpoint string
			Labels           map[string]string
			Driver           string
			Options          map[string]string
		}
		if json.Unmarshal(b, &created) != nil || created.Name != name || created.Driver != "local" || len(created.Options) != 0 || created.Labels["io.dotger.restore"] != set || created.Mountpoint != filepath.Join(a.profile.DockerDataRoot, "volumes", name, "_data") {
			return nil, errors.New("APPLICATION_RESTORE_VOLUME_IDENTITY_INVALID")
		}
		if a.native {
			if _, e = validateApplicationDirectory(created.Mountpoint); e != nil {
				return nil, errors.New("APPLICATION_RESTORE_VOLUME_PATH_UNTRUSTED")
			}
		}
		entries, e := os.ReadDir(created.Mountpoint)
		if e != nil || len(entries) != 0 {
			return nil, errors.New("APPLICATION_RESTORE_VOLUME_NOT_EMPTY")
		}
		out[v.ID] = created.Mountpoint
	}
	return out, nil
}
func (a *ApplicationRecovery) createContainer(ctx context.Context, set string, s ApplicationService, network string, live bool) (string, error) {
	name := a.containerTarget(set, s.ID, live)
	_, e := a.docker.inspect(ctx, name)
	var ee *engine.Error
	if e == nil || !errors.As(e, &ee) || ee.Code != "RESOURCE_NOT_FOUND" {
		return "", errors.New("APPLICATION_RESTORE_CONTAINER_EXISTS_OR_UNKNOWN")
	}
	mounts := []map[string]any{}
	for _, m := range s.Mounts {
		mounts = append(mounts, map[string]any{"Type": "volume", "Source": a.volumeTarget(set, m.VolumeID), "Target": m.Destination, "ReadOnly": m.ReadOnly, "VolumeOptions": map[string]any{"NoCopy": true}})
	}
	secretFiles := map[string]string{}
	for _, v := range a.profile.Secrets {
		secretFiles[v.ID] = v.File
	}
	for _, m := range s.Secrets {
		mounts = append(mounts, map[string]any{"Type": "bind", "Source": secretFiles[m.SecretID], "Target": m.Destination, "ReadOnly": true})
	}
	host := map[string]any{"Mounts": mounts, "NetworkMode": network, "Privileged": false, "AutoRemove": false, "Memory": s.MemoryBytes, "NanoCpus": s.NanoCPUs, "RestartPolicy": map[string]string{"Name": "no"}, "SecurityOpt": []string{"no-new-privileges:true"}, "CapDrop": []string{"ALL"}, "CapAdd": []string{"CHOWN", "DAC_OVERRIDE", "FOWNER", "SETUID", "SETGID"}}
	exposed := map[string]any{}
	ports := map[string][]map[string]string{}
	if live {
		for _, p := range s.Ports {
			exposed[p.ContainerPort] = struct{}{}
			ports[p.ContainerPort] = append(ports[p.ContainerPort], map[string]string{"HostIp": p.HostIP, "HostPort": p.HostPort})
		}
		host["PortBindings"] = ports
	}
	body := map[string]any{"Image": s.Image, "Env": s.Environment, "Labels": map[string]string{"io.dotger.managed": "true", "io.dotger.project": a.profile.ProjectID, "io.dotger.restore": set, "io.dotger.service": s.ID}, "HostConfig": host, "NetworkingConfig": map[string]any{"EndpointsConfig": map[string]any{network: map[string]any{"Aliases": []string{s.ID}}}}, "ExposedPorts": exposed}
	if len(s.Command) > 0 {
		body["Cmd"] = s.Command
	}
	if len(s.HealthCommand) > 0 {
		body["Healthcheck"] = map[string]any{"Test": append([]string{"CMD"}, s.HealthCommand...), "Interval": 1000000000, "Timeout": 5000000000, "Retries": 10, "StartPeriod": 1000000000}
	}
	b, e := a.docker.mutate(ctx, "POST", "/containers/create?name="+url.QueryEscape(name), body)
	if e != nil {
		return "", e
	}
	var c struct {
		ID string `json:"Id"`
	}
	if json.Unmarshal(b, &c) != nil || !containerIdentity.MatchString(c.ID) {
		return "", errors.New("APPLICATION_RESTORE_CREATE_OUTCOME_UNKNOWN")
	}
	return c.ID, nil
}
func (a *ApplicationRecovery) restoreFiles(ctx context.Context, set string, c ApplicationComponent, target string) error {
	if a.native {
		if _, e := validateApplicationDirectory(target); e != nil {
			return errors.New("APPLICATION_RESTORE_VOLUME_PATH_UNTRUSTED")
		}
	}
	marker := filepath.Join(target, "RESTORE_INCOMPLETE")
	f, e := os.OpenFile(marker, os.O_WRONLY|os.O_CREATE|os.O_EXCL, 0600)
	if e != nil {
		return errors.New("APPLICATION_RESTORE_MARKER_FAILED")
	}
	_, e = f.WriteString("Application set restore incomplete; do not activate.\n")
	if e == nil {
		e = f.Sync()
	}
	f.Close()
	if e != nil {
		return errors.New("APPLICATION_RESTORE_MARKER_FAILED")
	}
	clear, e := a.openClear(set, c)
	if e != nil {
		return e
	}
	defer clear.Close()
	cmd := exec.CommandContext(ctx, a.profile.TarBinary, "--extract", "--file=-", "--numeric-owner", "--same-owner", "--same-permissions", "--acls", "--xattrs", "--xattrs-include=*", "--keep-old-files", "--strip-components=1", "--directory", target, "--", "data")
	cmd.Env = []string{"PATH=/usr/bin:/bin", "LC_ALL=C"}
	cmd.Stdin = clear
	cmd.Stdout = io.Discard
	cmd.Stderr = io.Discard
	if e = cmd.Run(); e != nil {
		return errors.New("APPLICATION_VOLUME_RESTORE_FAILED")
	}
	if _, e = io.Copy(io.Discard, clear); e != nil {
		return errors.New("APPLICATION_VOLUME_AUTHENTICATION_FAILED")
	}
	if e = syncApplicationFilesystem(target); e != nil {
		return e
	}
	if e = os.Remove(marker); e != nil {
		return errors.New("APPLICATION_RESTORE_MARKER_FAILED")
	}
	return syncDir(target)
}
func (e ApplicationEvidence) canRestore() bool {
	return e.State == "backup_verified" || e.State == "independent_copy_import_verified"
}

func (a *ApplicationRecovery) Restore(ctx context.Context, set string) (out ApplicationEvidence, err error) {
	release, err := a.admission(ctx)
	if err != nil {
		return out, err
	}
	defer release()
	ctx, cancel := a.operationContext(ctx)
	defer cancel()
	// A second restore would replace the first review digest with an error
	// as soon as Docker reports that the first generation already exists.
	previous, err := a.Status(set)
	if err != nil || !previous.canRestore() {
		return out, errors.New("APPLICATION_RESTORE_REVIEW_REQUIRED")
	}
	m, err := a.readManifest(ctx, set)
	if err != nil {
		return out, err
	}
	out = ApplicationEvidence{OperationID: applicationOperationID(ctx, set), ProfileID: a.profile.ID, SetID: set, State: "restore_in_progress", Manifest: &m, StartedAt: time.Now().UTC(), BackupAgeSeconds: int64(time.Since(m.FrozenAt).Seconds()), Containers: map[string]string{}}
	out.RemoteReadbackVerified = previous.RemoteReadbackVerified && previous.Manifest != nil && applicationDigest(previous.Manifest) == applicationDigest(m)
	if err = a.writeEvidence(out); err != nil {
		return out, err
	}
	defer func() {
		out.CompletedAt = time.Now().UTC()
		out.RecoveryMilliseconds = out.CompletedAt.Sub(out.StartedAt).Milliseconds()
		if err != nil {
			out.State = "restore_needs_attention"
			out.ErrorCode = "APPLICATION_RESTORE_FAILED"
		}
		if e := a.writeEvidence(out); e != nil && err == nil {
			err = e
		}
	}()
	var targets map[string]string
	targets, err = a.createVolumes(ctx, set)
	if err != nil {
		return out, err
	}
	for _, c := range m.Components {
		if c.Kind == "volume" {
			if err = a.restoreFiles(ctx, set, c, targets[c.ID]); err != nil {
				return out, err
			}
		}
	}
	network := "dotger-restore-" + set
	_, e := a.docker.engine.Read(ctx, "/networks/"+network)
	var ee *engine.Error
	if e == nil || !errors.As(e, &ee) || ee.Code != "RESOURCE_NOT_FOUND" {
		return out, errors.New("APPLICATION_RESTORE_NETWORK_EXISTS_OR_UNKNOWN")
	}
	_, err = a.docker.mutate(ctx, "POST", "/networks/create", map[string]any{"Name": network, "Internal": true, "CheckDuplicate": true, "Labels": map[string]string{"io.dotger.restore": set, "io.dotger.project": a.profile.ProjectID}})
	if err != nil {
		return out, err
	}
	for _, s := range a.profile.Services {
		var id string
		id, err = a.createContainer(ctx, set, s, network, false)
		if err != nil {
			return out, err
		}
		out.Containers[s.ID] = id
		if err = a.writeEvidence(out); err != nil {
			return out, err
		}
	}
	for _, s := range a.profile.Services {
		if s.Database == nil {
			continue
		}
		id := out.Containers[s.ID]
		if err = a.docker.start(ctx, id); err != nil {
			return out, err
		}
		if err = a.healthy(ctx, s, id, true); err != nil {
			return out, err
		}
		var component ApplicationComponent
		for _, c := range m.Components {
			if c.Kind == "database" && c.ID == s.ID {
				component = c
			}
		}
		var clear io.ReadCloser
		clear, err = a.openClear(set, component)
		if err != nil {
			return out, err
		}
		argv, env, _ := applicationDBCommand(s, "restore", "")
		err = a.docker.exec(ctx, id, argv, env, clear, io.Discard)
		if err == nil {
			_, err = io.Copy(io.Discard, clear)
		}
		clear.Close()
		if err != nil {
			return out, err
		}
		for _, q := range s.Database.Checks {
			var value string
			value, err = a.query(ctx, s, id, q.Query)
			if err != nil || applicationDigest(value) != component.Checks[q.ID] {
				return out, errors.New("APPLICATION_BUSINESS_INVARIANT_MISMATCH")
			}
		}
	}
	for _, s := range a.profile.Services {
		if s.Database == nil {
			if err = a.docker.start(ctx, out.Containers[s.ID]); err != nil {
				return out, err
			}
			if err = a.healthy(ctx, s, out.Containers[s.ID], true); err != nil {
				return out, err
			}
		}
	}
	out.State = "restore_ready_for_owner_review"
	out.ReviewDigest = applicationDigest(map[string]any{"manifest": m, "containers": out.Containers, "restoreStarted": out.StartedAt})
	return out, nil
}
func (a *ApplicationRecovery) Activate(ctx context.Context, set, review string) (out ApplicationEvidence, err error) {
	if !shaPattern.MatchString(review) {
		return out, errors.New("APPLICATION_OWNER_REVIEW_REQUIRED")
	}
	release, err := a.admission(ctx)
	if err != nil {
		return out, err
	}
	defer release()
	ctx, cancel := a.operationContext(ctx)
	defer cancel()
	out, err = a.Status(set)
	if err != nil {
		return out, err
	}
	if out.State != "restore_ready_for_owner_review" || out.ReviewDigest != review || out.Manifest == nil {
		return out, errors.New("APPLICATION_REVIEW_STALE_OR_UNREADY")
	}
	m, err := a.readManifest(ctx, set)
	if err != nil {
		return out, err
	}
	if applicationDigest(map[string]any{"manifest": m, "containers": out.Containers, "restoreStarted": out.StartedAt}) != review {
		return out, errors.New("APPLICATION_REVIEW_DIGEST_MISMATCH")
	}
	// Verify every isolated target before stopping the existing generation.
	for _, s := range a.profile.Services {
		c, e := a.docker.inspect(ctx, out.Containers[s.ID])
		if e != nil || c.Config.Labels["io.dotger.restore"] != set {
			return out, errors.New("APPLICATION_TARGET_IDENTITY_CHANGED")
		}
		if err = a.healthy(ctx, s, c.ID, false); err != nil {
			return out, err
		}
	}
	// Either the complete original generation is still present, or this is an
	// independently imported disaster set and every original ID is absent.
	present := 0
	stopped := map[string]bool{}
	for _, s := range a.profile.Services {
		c, e := a.docker.inspect(ctx, s.SourceContainer)
		var ee *engine.Error
		if e != nil {
			if !errors.As(e, &ee) || ee.Code != "RESOURCE_NOT_FOUND" {
				return out, errors.New("APPLICATION_SOURCE_OUTCOME_UNKNOWN")
			}
			continue
		}
		present++
		if c.Config.Labels["io.dotger.project"] != a.profile.ProjectID {
			return out, errors.New("APPLICATION_SOURCE_IDENTITY_CHANGED")
		}
		if c.State.Running {
			stopped[c.ID] = true
		}
	}
	if present != 0 && present != len(a.profile.Services) {
		return out, errors.New("APPLICATION_SOURCE_GENERATION_PARTIAL")
	}
	out.OperationID = applicationOperationID(ctx, set)
	out.State = "activation_in_progress"
	out.ReviewDigest = ""
	if err = a.writeEvidence(out); err != nil {
		return out, err
	}
	promoted := map[string]string{}
	began := time.Now()
	defer func() {
		if err != nil {
			cleanup, cancel := context.WithTimeout(context.Background(), 2*time.Minute)
			defer cancel()
			safe := true
			for _, id := range promoted {
				if e := a.docker.stop(cleanup, id, false); e != nil {
					safe = false
				}
			}
			if safe && a.restartSources(stopped) == nil {
				out.State = "activation_rolled_back"
				out.ErrorCode = "APPLICATION_ACTIVATION_FAILED_ROLLED_BACK"
			} else {
				out.State = "activation_needs_attention"
				out.ErrorCode = "APPLICATION_ACTIVATION_OUTCOME_UNKNOWN"
			}
		}
		out.CompletedAt = time.Now().UTC()
		out.RecoveryMilliseconds = out.CompletedAt.Sub(began).Milliseconds()
		if e := a.writeEvidence(out); e != nil && err == nil {
			err = e
		}
	}()
	// Freeze and recheck the reviewed generation BEFORE stopping production.
	// Isolated health checks/background jobs may have changed its business data.
	for _, s := range a.profile.Services {
		if s.Database == nil {
			if err = a.docker.stop(ctx, out.Containers[s.ID], true); err != nil {
				return out, err
			}
		}
	}
	for _, s := range a.profile.Services {
		if s.Database == nil {
			continue
		}
		var component ApplicationComponent
		for _, c := range m.Components {
			if c.Kind == "database" && c.ID == s.ID {
				component = c
			}
		}
		for _, q := range s.Database.Checks {
			var value string
			value, err = a.query(ctx, s, out.Containers[s.ID], q.Query)
			if err != nil || applicationDigest(value) != component.Checks[q.ID] {
				return out, errors.New("APPLICATION_REVIEWED_DATA_CHANGED")
			}
		}
	}
	// Stop detached DBs before the new generation mounts the same data.
	for _, database := range []bool{false, true} {
		for _, s := range a.profile.Services {
			if (s.Database != nil) != database {
				continue
			}
			if err = a.docker.stop(ctx, out.Containers[s.ID], true); err != nil {
				return out, err
			}
		}
	}
	for _, database := range []bool{false, true} {
		for _, s := range a.profile.Services {
			if (s.Database != nil) != database || !stopped[s.SourceContainer] {
				continue
			}
			if err = a.docker.stop(ctx, s.SourceContainer, true); err != nil {
				return out, err
			}
		}
	}
	for _, database := range []bool{true, false} {
		for _, s := range a.profile.Services {
			if (s.Database != nil) != database {
				continue
			}
			var id string
			id, err = a.createContainer(ctx, set, s, a.profile.ProductionNetwork, true)
			if err != nil {
				return out, err
			}
			promoted[s.ID] = id
			if err = a.docker.start(ctx, id); err != nil {
				return out, err
			}
			if err = a.healthy(ctx, s, id, true); err != nil {
				return out, err
			}
			if s.Database != nil {
				var component ApplicationComponent
				for _, c := range m.Components {
					if c.Kind == "database" && c.ID == s.ID {
						component = c
					}
				}
				for _, q := range s.Database.Checks {
					var value string
					value, err = a.query(ctx, s, id, q.Query)
					if err != nil || applicationDigest(value) != component.Checks[q.ID] {
						return out, errors.New("APPLICATION_PROMOTED_BUSINESS_INVARIANT_MISMATCH")
					}
				}
			}
		}
	}
	for _, id := range promoted {
		if _, err = a.docker.mutate(ctx, "POST", "/containers/"+id+"/update", map[string]any{"RestartPolicy": map[string]string{"Name": "unless-stopped"}}); err != nil {
			return out, err
		}
	}
	out.State = "active"
	out.Containers = promoted
	out.ErrorCode = ""
	return out, nil
}

// Inventory returns evidence only, never credentials or administrator paths.
func (a *ApplicationRecovery) Inventory() ([]ApplicationEvidence, error) {
	out := []ApplicationEvidence{}
	err := a.walkEvidence(func(v ApplicationEvidence) { out = append(out, v) })
	if err != nil {
		return nil, err
	}
	sort.Slice(out, func(i, j int) bool { return out[i].StartedAt.After(out[j].StartedAt) })
	return out, nil
}

func (a *ApplicationRecovery) walkEvidence(visit func(ApplicationEvidence)) error {
	r, e := os.Open(filepath.Join(a.profile.RepositoryDir, "evidence"))
	if e != nil {
		return errors.New("APPLICATION_EVIDENCE_UNAVAILABLE")
	}
	defer r.Close()
	names, e := r.Readdirnames(1001)
	if e != nil && e != io.EOF {
		return errors.New("APPLICATION_EVIDENCE_UNAVAILABLE")
	}
	if len(names) > 1000 {
		return errors.New("APPLICATION_INVENTORY_LIMIT")
	}
	for _, name := range names {
		if strings.HasSuffix(name, ".json") && restoreID.MatchString(strings.TrimSuffix(name, ".json")) {
			v, e := a.Status(strings.TrimSuffix(name, ".json"))
			if e != nil {
				return e
			}
			visit(v)
		}
	}
	return nil
}
