package backup

import (
	"bytes"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"io"
	"net"
	"path"
	"path/filepath"
	"regexp"
	"strconv"
	"strings"
	"time"

	"filippo.io/age"
)

// ApplicationProfile is an administrator-owned recovery contract, never web
// input. Secret contents are mounted from registered files and are never stored
// in a manifest, an environment value, an argv, or an RPC response.
type ApplicationProfile struct {
	ID                string               `json:"id"`
	Name              string               `json:"name"`
	ProjectID         string               `json:"projectId"`
	Socket            string               `json:"socket"`
	RepositoryDir     string               `json:"repositoryDir"`
	OffsiteDirectory  string               `json:"offsiteDirectory,omitempty"`
	IdentityFile      string               `json:"identityFile"`
	Recipient         string               `json:"recipient"`
	DockerDataRoot    string               `json:"dockerDataRoot"`
	TarBinary         string               `json:"tarBinary"`
	TarSHA256         string               `json:"tarSha256"`
	ComposeRevision   string               `json:"composeRevision"`
	DataEpoch         int64                `json:"dataEpoch"`
	ProductionNetwork string               `json:"productionNetwork"`
	TimeoutSeconds    int                  `json:"timeoutSeconds"`
	MaxComponentBytes int64                `json:"maxComponentBytes"`
	Services          []ApplicationService `json:"services"`
	Volumes           []ApplicationVolume  `json:"volumes"`
	Secrets           []ApplicationSecret  `json:"secrets"`
}
type ApplicationSecret struct {
	ID   string `json:"id"`
	File string `json:"file"`
}
type ApplicationMount struct {
	VolumeID    string `json:"volumeId"`
	Destination string `json:"destination"`
	ReadOnly    bool   `json:"readOnly"`
}
type ApplicationSecretMount struct {
	SecretID    string `json:"secretId"`
	Destination string `json:"destination"`
}
type ApplicationPort struct {
	ContainerPort string `json:"containerPort"`
	HostIP        string `json:"hostIp"`
	HostPort      string `json:"hostPort"`
}
type ApplicationCheck struct {
	ID    string `json:"id"`
	Query string `json:"query"`
}
type ApplicationDatabase struct {
	Kind           string             `json:"kind"`
	Database       string             `json:"database"`
	Username       string             `json:"username"`
	CredentialFile string             `json:"credentialFile"`
	Readiness      string             `json:"readiness,omitempty"`
	Checks         []ApplicationCheck `json:"checks"`
}
type ApplicationService struct {
	ID              string                   `json:"id"`
	SourceContainer string                   `json:"sourceContainer"`
	Image           string                   `json:"image"`
	Environment     []string                 `json:"environment,omitempty"`
	Command         []string                 `json:"command,omitempty"`
	HealthCommand   []string                 `json:"healthCommand,omitempty"`
	Mounts          []ApplicationMount       `json:"mounts"`
	Secrets         []ApplicationSecretMount `json:"secrets,omitempty"`
	Ports           []ApplicationPort        `json:"ports,omitempty"`
	Database        *ApplicationDatabase     `json:"database,omitempty"`
	MemoryBytes     int64                    `json:"memoryBytes"`
	NanoCPUs        int64                    `json:"nanoCpus"`
}
type ApplicationVolume struct {
	ID     string `json:"id"`
	Source string `json:"source"`
	Kind   string `json:"kind"`
}
type ApplicationComponent struct {
	ID          string            `json:"id"`
	Kind        string            `json:"kind"`
	File        string            `json:"file"`
	SHA256      string            `json:"sha256"`
	PlainBytes  int64             `json:"plainBytes"`
	CipherBytes int64             `json:"cipherBytes"`
	Checks      map[string]string `json:"checks,omitempty"`
}
type ApplicationManifest struct {
	Format           string                 `json:"format"`
	SetID            string                 `json:"setId"`
	ProfileID        string                 `json:"profileId"`
	ProjectID        string                 `json:"projectId"`
	PlanDigest       string                 `json:"planDigest"`
	ComposeRevision  string                 `json:"composeRevision"`
	DataEpoch        int64                  `json:"dataEpoch"`
	Consistency      string                 `json:"consistency"`
	FrozenAt         time.Time              `json:"frozenAt"`
	CompletedAt      time.Time              `json:"completedAt"`
	Services         map[string]string      `json:"images"`
	SecretReferences []string               `json:"secretReferences"`
	Components       []ApplicationComponent `json:"components"`
}
type ApplicationEvidence struct {
	OperationID            string               `json:"operationId"`
	ProfileID              string               `json:"profileId"`
	SetID                  string               `json:"setId"`
	State                  string               `json:"state"`
	ReviewDigest           string               `json:"reviewDigest,omitempty"`
	Manifest               *ApplicationManifest `json:"manifest,omitempty"`
	StartedAt              time.Time            `json:"startedAt"`
	CompletedAt            time.Time            `json:"completedAt"`
	BackupAgeSeconds       int64                `json:"backupAgeSeconds"`
	RecoveryMilliseconds   int64                `json:"recoveryMilliseconds"`
	RemoteReadbackVerified bool                 `json:"remoteReadbackVerified"`
	ErrorCode              string               `json:"errorCode,omitempty"`
	Containers             map[string]string    `json:"containers,omitempty"`
}

var applicationID = regexp.MustCompile(`^[a-z][a-z0-9-]{0,31}$`)
var containerIdentity = regexp.MustCompile(`^[a-f0-9]{64}$`)
var applicationImage = regexp.MustCompile(`^[a-zA-Z0-9][a-zA-Z0-9._:/-]{0,220}@sha256:[a-f0-9]{64}$`)
var databaseIdentifier = regexp.MustCompile(`^[a-zA-Z_][a-zA-Z0-9_]{0,62}$`)
var applicationPort = regexp.MustCompile(`^[1-9][0-9]{0,4}/(tcp|udp)$`)
var hostPort = regexp.MustCompile(`^[1-9][0-9]{0,4}$`)
var applicationVolumeName = regexp.MustCompile(`^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}$`)

func decodeApplicationJSON(b []byte, v any) error {
	if applicationUniqueJSON(b) != nil {
		return errors.New("APPLICATION_CONFIG_INVALID")
	}
	d := json.NewDecoder(bytes.NewReader(b))
	d.DisallowUnknownFields()
	if err := d.Decode(v); err != nil {
		return errors.New("APPLICATION_CONFIG_INVALID")
	}
	if d.Decode(new(any)) != io.EOF {
		return errors.New("APPLICATION_CONFIG_INVALID")
	}
	return nil
}
func applicationUniqueJSON(b []byte) error {
	d := json.NewDecoder(bytes.NewReader(b))
	d.UseNumber()
	var value func(int) error
	value = func(depth int) error {
		if depth > 32 {
			return errors.New("nesting")
		}
		t, e := d.Token()
		if e != nil {
			return e
		}
		delimiter, ok := t.(json.Delim)
		if !ok {
			return nil
		}
		switch delimiter {
		case '{':
			seen := map[string]bool{}
			for d.More() {
				key, e := d.Token()
				if e != nil {
					return e
				}
				name, ok := key.(string)
				if !ok || seen[name] {
					return errors.New("duplicate key")
				}
				seen[name] = true
				if e = value(depth + 1); e != nil {
					return e
				}
			}
			end, e := d.Token()
			if e != nil || end != json.Delim('}') {
				return errors.New("object")
			}
		case '[':
			for d.More() {
				if e = value(depth + 1); e != nil {
					return e
				}
			}
			end, e := d.Token()
			if e != nil || end != json.Delim(']') {
				return errors.New("array")
			}
		default:
			return errors.New("delimiter")
		}
		return nil
	}
	if e := value(0); e != nil {
		return e
	}
	if _, e := d.Token(); e != io.EOF {
		return errors.New("trailing")
	}
	return nil
}
func applicationDigest(v any) string {
	b, _ := json.Marshal(v)
	h := sha256.Sum256(b)
	return hex.EncodeToString(h[:])
}
func (c ApplicationProfile) planDigest() string {
	// Host locations and the Unix socket may differ on a replacement device.
	c.Socket = ""
	c.RepositoryDir = ""
	c.OffsiteDirectory = ""
	c.IdentityFile = ""
	c.DockerDataRoot = ""
	c.TarBinary = ""
	c.TarSHA256 = ""
	c.Secrets = append([]ApplicationSecret{}, c.Secrets...)
	for i := range c.Secrets {
		c.Secrets[i].File = ""
	}
	return applicationDigest(c)
}
func (c ApplicationProfile) validate() error {
	if !applicationID.MatchString(c.ID) || len(c.Name) < 1 || len(c.Name) > 80 || !restoreID.MatchString(c.ProjectID) || !shaPattern.MatchString(c.ComposeRevision) || c.DataEpoch < 1 || !applicationID.MatchString(c.ProductionNetwork) || c.TimeoutSeconds < 30 || c.TimeoutSeconds > 21600 || c.MaxComponentBytes < 1<<20 || c.MaxComponentBytes > 1<<40 || len(c.Services) < 1 || len(c.Services) > 32 || len(c.Volumes) < 1 || len(c.Volumes) > 64 || len(c.Secrets) > 64 {
		return errors.New("APPLICATION_PROFILE_INVALID")
	}
	for _, p := range []string{c.Socket, c.RepositoryDir, c.IdentityFile, c.DockerDataRoot, c.TarBinary} {
		if !filepath.IsAbs(p) || filepath.Clean(p) != p {
			return errors.New("APPLICATION_PATH_INVALID")
		}
	}
	if _, e := age.ParseX25519Recipient(c.Recipient); e != nil || !shaPattern.MatchString(c.TarSHA256) {
		return errors.New("APPLICATION_CRYPTO_PROFILE_INVALID")
	}
	if overlaps(c.RepositoryDir, c.DockerDataRoot) || within(c.RepositoryDir, c.IdentityFile) || within(c.DockerDataRoot, c.IdentityFile) {
		return errors.New("APPLICATION_PATH_OVERLAP")
	}
	if c.OffsiteDirectory != "" && (!filepath.IsAbs(c.OffsiteDirectory) || overlaps(c.RepositoryDir, c.OffsiteDirectory) || overlaps(c.DockerDataRoot, c.OffsiteDirectory) || within(c.OffsiteDirectory, c.IdentityFile)) {
		return errors.New("APPLICATION_OFFSITE_PATH_INVALID")
	}
	secrets := map[string]bool{}
	volumes := map[string]ApplicationVolume{}
	services := map[string]bool{}
	containers := map[string]bool{}
	used := map[string]bool{}
	for _, s := range c.Secrets {
		if !applicationID.MatchString(s.ID) || secrets[s.ID] || !filepath.IsAbs(s.File) || within(c.RepositoryDir, s.File) || within(c.DockerDataRoot, s.File) {
			return errors.New("APPLICATION_SECRET_REFERENCE_INVALID")
		}
		secrets[s.ID] = true
	}
	sourceVolumes := map[string]bool{}
	for _, v := range c.Volumes {
		if !applicationID.MatchString(v.ID) || volumes[v.ID].ID != "" || sourceVolumes[v.Source] || !applicationVolumeName.MatchString(v.Source) || (v.Kind != "database" && v.Kind != "files") {
			return errors.New("APPLICATION_VOLUME_INVALID")
		}
		volumes[v.ID] = v
		sourceVolumes[v.Source] = true
	}
	for _, s := range c.Services {
		if !applicationID.MatchString(s.ID) || services[s.ID] || !containerIdentity.MatchString(s.SourceContainer) || containers[s.SourceContainer] || !applicationImage.MatchString(s.Image) || s.MemoryBytes < 16<<20 || s.MemoryBytes > 1<<40 || s.NanoCPUs < 1000000 || s.NanoCPUs > 128000000000 || len(s.Mounts) > 64 || len(s.Environment) > 128 || len(s.Command) > 64 || len(s.HealthCommand) > 32 {
			return errors.New("APPLICATION_SERVICE_INVALID")
		}
		services[s.ID] = true
		containers[s.SourceContainer] = true
		paths := map[string]bool{}
		for _, m := range s.Mounts {
			v, ok := volumes[m.VolumeID]
			if !ok || !safeApplicationMount(m.Destination) || paths[m.Destination] || (s.Database != nil && v.Kind != "database") || (s.Database == nil && v.Kind != "files") {
				return errors.New("APPLICATION_MOUNT_INVALID")
			}
			paths[m.Destination] = true
			used[m.VolumeID] = true
		}
		for _, m := range s.Secrets {
			if !secrets[m.SecretID] || !strings.HasPrefix(m.Destination, "/run/secrets/") || !safeApplicationMount(m.Destination) || paths[m.Destination] {
				return errors.New("APPLICATION_SECRET_MOUNT_INVALID")
			}
			paths[m.Destination] = true
		}
		for _, e := range s.Environment {
			k, v, ok := strings.Cut(e, "=")
			upper := strings.ToUpper(k)
			sensitive := strings.Contains(upper, "PASSWORD") || strings.Contains(upper, "TOKEN") || strings.Contains(upper, "SECRET") || strings.Contains(upper, "KEY") || strings.Contains(upper, "CREDENTIAL")
			if !ok || len(k) > 128 || len(v) > 4096 || strings.ContainsAny(e, "\x00\r\n") || (sensitive && (!strings.HasSuffix(upper, "_FILE") || !paths[v])) {
				return errors.New("APPLICATION_ENV_REQUIRES_SECRET_FILE")
			}
		}
		for _, p := range s.Ports {
			cp, _, _ := strings.Cut(p.ContainerPort, "/")
			cn, _ := strconv.Atoi(cp)
			hn, _ := strconv.Atoi(p.HostPort)
			if !applicationPort.MatchString(p.ContainerPort) || cn > 65535 || net.ParseIP(p.HostIP) == nil || !hostPort.MatchString(p.HostPort) || hn > 65535 {
				return errors.New("APPLICATION_PORT_INVALID")
			}
		}
		if s.Database == nil {
			if len(s.HealthCommand) == 0 {
				return errors.New("APPLICATION_HEALTH_REQUIRED")
			}
		} else {
			if len(s.Ports) != 0 {
				return errors.New("APPLICATION_DATABASE_INGRESS_MUST_BE_PRIVATE")
			}
			d := s.Database
			if d.Readiness != "" && d.Readiness != "query" && d.Readiness != "mysql-network" || d.Readiness == "mysql-network" && d.Kind != "mysql" {
				return errors.New("APPLICATION_DATABASE_READINESS_INVALID")
			}
			if (d.Kind != "postgresql" && d.Kind != "mysql") || !databaseIdentifier.MatchString(d.Database) || !databaseIdentifier.MatchString(d.Username) || !paths[d.CredentialFile] || !strings.HasPrefix(d.CredentialFile, "/run/secrets/") || len(d.Checks) == 0 || len(d.Checks) > 32 {
				return errors.New("APPLICATION_DATABASE_INVALID")
			}
			ids := map[string]bool{}
			for _, q := range d.Checks {
				if !applicationID.MatchString(q.ID) || ids[q.ID] || !safeApplicationQuery(q.Query) {
					return errors.New("APPLICATION_DATABASE_CHECK_INVALID")
				}
				ids[q.ID] = true
			}
		}
		for _, a := range append(append([]string{}, s.Command...), s.HealthCommand...) {
			if len(a) > 4096 || strings.ContainsRune(a, 0) {
				return errors.New("APPLICATION_ARG_INVALID")
			}
		}
	}
	if len(used) != len(volumes) {
		return errors.New("APPLICATION_VOLUME_MEMBERSHIP_INCOMPLETE")
	}
	return nil
}
func safeApplicationMount(p string) bool {
	return strings.HasPrefix(p, "/") && path.Clean(p) == p && p != "/" && !strings.ContainsAny(p, "\\\x00") && p != "/var/run/docker.sock" && p != "/run/docker.sock" && !strings.HasPrefix(p, "/proc") && !strings.HasPrefix(p, "/sys") && !strings.HasPrefix(p, "/dev")
}
func safeApplicationQuery(q string) bool {
	u := strings.ToUpper(strings.TrimSpace(q))
	if len(q) > 8192 || !strings.HasPrefix(u, "SELECT ") || strings.ContainsAny(q, ";\x00") || strings.Contains(q, "--") || strings.Contains(q, "/*") {
		return false
	}
	for _, word := range []string{" INTO ", " FOR UPDATE", " LOCK ", "SLEEP(", "PG_SLEEP(", "BENCHMARK("} {
		if strings.Contains(u, word) {
			return false
		}
	}
	return true
}
