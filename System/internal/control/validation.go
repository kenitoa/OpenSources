package control

import (
	"errors"
	"regexp"
	"strings"

	"dotger.local/os/internal/compose"
	"dotger.local/os/internal/domain"
)

var usernamePattern = regexp.MustCompile(`^[a-z][a-z0-9_.-]{2,63}$`)
var namePattern = regexp.MustCompile(`^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,62}$`)
var containerIDPattern = regexp.MustCompile(`^[a-f0-9]{12,64}$`)
var imagePattern = regexp.MustCompile(`^[a-zA-Z0-9][a-zA-Z0-9._:/@-]{0,254}$`)
var keyPattern = regexp.MustCompile(`^[a-zA-Z0-9][a-zA-Z0-9_.:-]{7,127}$`)

type ContainerCreate struct {
	Name           string          `json:"name"`
	Image          string          `json:"image"`
	Command        []string        `json:"command"`
	Ports          []PublishedPort `json:"ports"`
	MemoryMiB      int             `json:"memoryMiB"`
	CPUs           float64         `json:"cpus"`
	ReadonlyRootfs bool            `json:"readonlyRootfs"`
	RestartPolicy  string          `json:"restartPolicy,omitempty"`
	PidsLimit      int64           `json:"pidsLimit,omitempty"`
}
type PublishedPort struct {
	HostIP        string `json:"hostIp,omitempty"`
	HostPort      int    `json:"hostPort"`
	ContainerPort int    `json:"containerPort"`
	Protocol      string `json:"protocol"`
}

func (c ContainerCreate) Validate() error {
	return c.ValidateWithPublishIP("")
}

func (c ContainerCreate) ValidateWithPublishIP(allowedIP string) error {
	if !namePattern.MatchString(c.Name) || compose.ReservedName(c.Name) || !imagePattern.MatchString(c.Image) {
		return errors.New("valid container name and image are required")
	}
	if c.MemoryMiB < 16 || c.MemoryMiB > 16384 {
		return errors.New("memoryMiB must be between 16 and 16384")
	}
	if c.CPUs < 0.1 || c.CPUs > 16 {
		return errors.New("cpus must be between 0.1 and 16")
	}
	if !domain.ValidContainerLimits(c.RestartPolicy, c.PidsLimit) {
		return errors.New("invalid restart policy or process limit")
	}
	if len(c.Command) > 64 || len(c.Ports) > 16 {
		return errors.New("too many command arguments or published ports")
	}
	for _, arg := range c.Command {
		if len(arg) > 2048 || strings.ContainsRune(arg, '\x00') {
			return errors.New("invalid command argument")
		}
	}
	seen := map[string]bool{}
	for _, p := range c.Ports {
		if !domain.AllowedPublishIP(p.HostIP, allowedIP) {
			return errors.New("invalid port binding address")
		}
		if p.HostPort < 1024 || p.HostPort > 65535 || p.ContainerPort < 1 || p.ContainerPort > 65535 || (p.Protocol != "tcp" && p.Protocol != "udp") {
			return errors.New("ports require hostPort 1024-65535, containerPort 1-65535 and tcp or udp")
		}
		key := string(rune(p.HostPort)) + p.Protocol
		if seen[key] {
			return errors.New("duplicate published port")
		}
		seen[key] = true
	}
	return nil
}
