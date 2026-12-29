// Package compose implements the supported, closed Compose application profile.
// Input is Compose JSON (also valid YAML); no host-side interpolation or files are read.
package compose

import (
	"bytes"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"io"
	"math"
	"path"
	"regexp"
	"strings"
	"unicode/utf8"

	"dotger.local/os/internal/domain"
)

var Name = regexp.MustCompile(`^[a-z][a-z0-9_-]{0,39}$`)
var ProjectID = regexp.MustCompile(`^[a-f0-9]{32}$`)
var image = regexp.MustCompile(`^[a-zA-Z0-9][a-zA-Z0-9._/@:+-]{0,255}$`)
var envName = regexp.MustCompile(`^[A-Za-z_][A-Za-z0-9_]{0,127}$`)
var reservedName = regexp.MustCompile(`(?i)^dotger-[a-f0-9]{32}([_-]|$)`)

// ReservedName protects the namespace owned exclusively by typed Compose jobs.
// It is case-insensitive so another creation path cannot race an equivalent
// spelling, even on hosts with case-sensitive Docker resource names.
func ReservedName(name string) bool { return reservedName.MatchString(name) }

type Model struct {
	Services map[string]Service `json:"services"`
	Volumes  map[string]Volume  `json:"volumes,omitempty"`
}
type Volume struct{}
type Service struct {
	Image       string            `json:"image"`
	Command     []string          `json:"command,omitempty"`
	Environment map[string]string `json:"environment,omitempty"`
	Ports       []Port            `json:"ports,omitempty"`
	Volumes     []Mount           `json:"volumes,omitempty"`
	DependsOn   []string          `json:"depends_on,omitempty"`
	MemoryMiB   int64             `json:"x-dotger-memory-mib"`
	CPUs        float64           `json:"cpus"`
	ReadOnly    bool              `json:"read_only"`
}
type Port struct {
	Target    int    `json:"target"`
	Published int    `json:"published"`
	Protocol  string `json:"protocol"`
	HostIP    string `json:"host_ip,omitempty"`
}
type binding struct {
	port     int
	protocol string
}

func (p Port) BindAddress() string {
	if p.HostIP == "" {
		return "127.0.0.1"
	}
	return p.HostIP
}

func (m Model) PublishesPrivatePort() bool {
	for _, service := range m.Services {
		for _, port := range service.Ports {
			if port.BindAddress() != "127.0.0.1" {
				return true
			}
		}
	}
	return false
}

type Mount struct {
	Source   string `json:"source"`
	Target   string `json:"target"`
	ReadOnly bool   `json:"read_only,omitempty"`
}
type Operation struct {
	ProjectID  string          `json:"projectId"`
	Definition json.RawMessage `json:"definition"`
}

const MaxDefinitionBytes = 48 << 10

var ErrDefinitionSize = &PolicyError{"COMPOSE_SIZE", "Compose JSON must contain 1-49152 bytes"}

// PolicyError is safe to return without reflecting command or environment values.
type PolicyError struct {
	Code    string
	Message string
}

func (e *PolicyError) Error() string { return e.Message }

func Parse(raw []byte, registries map[string]bool, maxMemory int64, maxCPU float64) (Model, error) {
	return ParseWithPublishIP(raw, registries, maxMemory, maxCPU, "")
}

// Only the local control plane and host policy may opt in to a private IP.
// Fleet artifacts and previously saved documents retain their loopback default.
func ParseWithPublishIP(raw []byte, registries map[string]bool, maxMemory int64, maxCPU float64, publishIP string) (Model, error) {
	var m Model
	if len(raw) == 0 || len(raw) > MaxDefinitionBytes {
		return m, ErrDefinitionSize
	}
	if !utf8.Valid(raw) {
		return m, &PolicyError{"COMPOSE_FORMAT", "Use UTF-8 JSON"}
	}
	dec := json.NewDecoder(bytes.NewReader(raw))
	dec.DisallowUnknownFields()
	if err := dec.Decode(&m); err != nil {
		return m, &PolicyError{"COMPOSE_FORMAT", "Use the supported Compose JSON fields; YAML, duplicate documents and unsupported fields are rejected"}
	}
	if dec.Decode(new(any)) != io.EOF {
		return m, &PolicyError{"COMPOSE_FORMAT", "Provide one Compose JSON object"}
	}
	// Reject duplicate object keys, which different parsers may interpret differently.
	if err := uniqueKeys(raw); err != nil {
		return m, err
	}
	if len(m.Services) < 1 || len(m.Services) > 16 || len(m.Volumes) > 16 {
		return m, &PolicyError{"COMPOSE_COUNTS", "Use 1-16 services and at most 16 named volumes"}
	}
	for name := range m.Volumes {
		if !Name.MatchString(name) {
			return m, &PolicyError{"COMPOSE_VOLUME", "Invalid named volume"}
		}
	}
	ports := map[binding]bool{}
	totalMemory := int64(0)
	totalCPU := float64(0)
	for name, s := range m.Services {
		if !Name.MatchString(name) || !image.MatchString(s.Image) || strings.Contains(s.Image, "..") {
			return m, &PolicyError{"COMPOSE_NAME", "Invalid service or image name"}
		}
		first, _, slash := strings.Cut(s.Image, "/")
		registry := "docker.io"
		if slash && (strings.ContainsAny(first, ".:") || first == "localhost") {
			registry = strings.ToLower(first)
		}
		if registries != nil && !registries[registry] {
			return m, errors.New("Image registry is not allowed")
		}
		if s.MemoryMiB < 16 || s.MemoryMiB > maxMemory || s.CPUs < .1 || s.CPUs > maxCPU || math.IsNaN(s.CPUs) || math.IsInf(s.CPUs, 0) {
			return m, &PolicyError{"COMPOSE_RESOURCES", "Specify bounded memory and CPU for each service"}
		}
		totalMemory += s.MemoryMiB
		totalCPU += s.CPUs
		if len(s.Command) > 64 || len(s.Environment) > 64 || len(s.Ports) > 16 || len(s.Volumes) > 16 || len(s.DependsOn) > 16 {
			return m, &PolicyError{"COMPOSE_SERVICE_LIMIT", "Service limits exceeded"}
		}
		for _, value := range s.Command {
			if !safe(value, 4096) {
				return m, &PolicyError{"COMPOSE_COMMAND", "Command contains unsupported interpolation or control bytes"}
			}
		}
		for key, value := range s.Environment {
			if !envName.MatchString(key) || !safe(value, 4096) {
				return m, &PolicyError{"COMPOSE_ENVIRONMENT", "Invalid environment; interpolation and control bytes are unsupported"}
			}
		}
		for _, p := range s.Ports {
			if !domain.AllowedPublishIP(p.HostIP, publishIP) {
				return m, &PolicyError{"COMPOSE_PUBLISH_IP", "Use loopback or the private IPv4 address configured on this host"}
			}
			if p.Target < 1 || p.Target > 65535 || p.Published < 1024 || p.Published > 65535 || (p.Protocol != "tcp" && p.Protocol != "udp") {
				return m, &PolicyError{"COMPOSE_PORT", "Use explicit TCP/UDP ports and published ports 1024-65535"}
			}
			key := binding{p.Published, p.Protocol}
			if ports[key] {
				return m, &PolicyError{"COMPOSE_PORT_CONFLICT", "Duplicate published port"}
			}
			ports[key] = true
		}
		targets := map[string]bool{}
		for _, v := range s.Volumes {
			if _, ok := m.Volumes[v.Source]; !ok || !Name.MatchString(v.Source) || !strings.HasPrefix(v.Target, "/") || path.Clean(v.Target) != v.Target || v.Target == "/" || !safe(v.Target, 256) || strings.Contains(v.Target, "\\") || v.Target == "/var/run/docker.sock" || targets[v.Target] {
				return m, &PolicyError{"COMPOSE_VOLUME", "Use declared named volumes and unique canonical container mount targets"}
			}
			targets[v.Target] = true
		}
		dependencies := map[string]bool{}
		for _, dep := range s.DependsOn {
			if _, ok := m.Services[dep]; !ok || dep == name || dependencies[dep] {
				return m, &PolicyError{"COMPOSE_DEPENDENCY", "Invalid service dependency"}
			}
			dependencies[dep] = true
		}
	}
	if totalMemory > maxMemory || totalCPU > maxCPU {
		return m, &PolicyError{"COMPOSE_RESOURCES", "Aggregate project memory/CPU exceeds the host policy"}
	}
	visiting, visited := map[string]bool{}, map[string]bool{}
	var visit func(string) bool
	visit = func(name string) bool {
		if visiting[name] {
			return false
		}
		if visited[name] {
			return true
		}
		visiting[name] = true
		for _, dep := range m.Services[name].DependsOn {
			if !visit(dep) {
				return false
			}
		}
		visiting[name] = false
		visited[name] = true
		return true
	}
	for name := range m.Services {
		if !visit(name) {
			return m, &PolicyError{"COMPOSE_DEPENDENCY", "Cyclic service dependencies are unsupported"}
		}
	}
	return m, nil
}
func safe(s string, max int) bool {
	if len(s) > max {
		return false
	}
	for _, r := range s {
		if r == '$' || r < 32 || r == 127 {
			return false
		}
	}
	return true
}

func uniqueKeys(raw []byte) error {
	d := json.NewDecoder(bytes.NewReader(raw))
	var value func(depth int, environment bool) error
	value = func(depth int, environment bool) error {
		t, err := d.Token()
		if err != nil {
			return err
		}
		if t == nil {
			return &PolicyError{"COMPOSE_FORMAT", "Explicit null is not supported"}
		}
		delim, ok := t.(json.Delim)
		if !ok {
			return nil
		}
		if delim == '{' {
			seen := map[string]bool{}
			for d.More() {
				key, err := d.Token()
				if err != nil {
					return err
				}
				s, ok := key.(string)
				if !ok || seen[s] {
					return &PolicyError{"COMPOSE_DUPLICATE", "Duplicate JSON keys are forbidden"}
				}
				// Go's JSON decoder also accepts case variants of field names.
				// Environment variables are the only case-sensitive map in this profile.
				if !environment && (utf8.RuneCountInString(s) != len(s) || strings.ToLower(s) != s) {
					return &PolicyError{"COMPOSE_FORMAT", "Use exact lowercase Compose field names"}
				}
				seen[s] = true
				if err = value(depth+1, depth == 2 && s == "environment"); err != nil {
					return err
				}
			}
		} else if delim == '[' {
			for d.More() {
				if err = value(depth+1, false); err != nil {
					return err
				}
			}
		} else {
			return errors.New("Invalid JSON delimiter")
		}
		_, err = d.Token()
		return err
	}
	return value(0, false)
}

// Render produces the only document passed to the trusted Compose process.
func (m Model) Render(projectID string) ([]byte, error) {
	if !ProjectID.MatchString(projectID) {
		return nil, errors.New("Invalid project identifier")
	}
	services := map[string]any{}
	canonical, err := json.Marshal(m)
	if err != nil {
		return nil, err
	}
	digest := sha256.Sum256(canonical)
	definitionSHA256 := hex.EncodeToString(digest[:])
	for name, s := range m.Services {
		ports := []map[string]any{}
		for _, p := range s.Ports {
			ports = append(ports, map[string]any{"target": p.Target, "published": p.Published, "protocol": p.Protocol, "host_ip": p.BindAddress()})
		}
		mounts := []map[string]any{}
		for _, v := range s.Volumes {
			mounts = append(mounts, map[string]any{"type": "volume", "source": v.Source, "target": v.Target, "read_only": v.ReadOnly})
		}
		service := map[string]any{"image": s.Image, "ports": ports, "volumes": mounts, "mem_limit": s.MemoryMiB * 1024 * 1024, "cpus": s.CPUs, "read_only": s.ReadOnly, "cap_drop": []string{"ALL"}, "security_opt": []string{"no-new-privileges:true"}, "restart": "unless-stopped", "labels": map[string]string{"io.dotger.managed": "true", "io.dotger.project": projectID, "io.dotger.service": name, "io.dotger.definition-sha256": definitionSHA256}, "logging": map[string]any{"driver": "local", "options": map[string]string{"max-size": "10m", "max-file": "3"}}}
		if len(s.Command) > 0 {
			service["command"] = s.Command
		}
		if len(s.Environment) > 0 {
			service["environment"] = s.Environment
		}
		if len(s.DependsOn) > 0 {
			service["depends_on"] = s.DependsOn
		}
		services[name] = service
	}
	volumes := map[string]any{}
	for name := range m.Volumes {
		volumes[name] = map[string]any{"labels": map[string]string{"io.dotger.managed": "true", "io.dotger.project": projectID}}
	}
	return json.Marshal(map[string]any{"name": ProjectName(projectID), "services": services, "volumes": volumes, "networks": map[string]any{"default": map[string]any{"labels": map[string]string{"io.dotger.managed": "true", "io.dotger.project": projectID}}}})
}
func ProjectName(id string) string { return "dotger-" + strings.ToLower(id) }
