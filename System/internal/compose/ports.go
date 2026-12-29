package compose

import (
	"net/netip"
	"strings"
)

// ContainerPorts only reads public inventory fields. hostd marks managed Compose
// containers with ProjectManaged and hides their individual management flag.
type ContainerPorts struct {
	ID             string `json:"Id"`
	Names          []string
	State          string
	ProjectManaged bool
	Labels         struct {
		Managed string `json:"io.dotger.managed"`
		Project string `json:"io.dotger.project"`
	}
	Ports []struct {
		PublicPort int
		Type, IP   string
	}
}

type PortConflict struct {
	Service   string `json:"service"`
	HostIP    string `json:"hostIp"`
	Published int    `json:"published"`
	Protocol  string `json:"protocol"`
	Container string `json:"container"`
}

func (m Model) HasPublishedPorts() bool {
	for _, service := range m.Services {
		if len(service.Ports) > 0 {
			return true
		}
	}
	return false
}

// PortConflicts checks only other containers. A project replacing its own
// service must be able to retain the same binding. Each published port and
// protocol pair is unique within the validated model, bounding this result.
func (m Model) PortConflicts(project string, inventory []ContainerPorts) []PortConflict {
	requested := make(map[binding]PortConflict)
	for name, service := range m.Services {
		for _, p := range service.Ports {
			requested[binding{p.Published, p.Protocol}] = PortConflict{
				Service: name, HostIP: p.BindAddress(), Published: p.Published, Protocol: p.Protocol,
			}
		}
	}
	var conflicts []PortConflict
	for _, row := range inventory {
		if project != "" && row.Labels.Project == project && (row.ProjectManaged || row.Labels.Managed == "true") {
			continue
		}
		switch row.State {
		case "dead", "exited", "created", "removing":
			continue
		}
		for _, p := range row.Ports {
			key := binding{p.PublicPort, p.Type}
			match, found := requested[key]
			if !found || !overlaps(p.IP, match.HostIP) {
				continue
			}
			match.Container = row.ID[:min(len(row.ID), 12)]
			if len(row.Names) > 0 && len(row.Names[0]) > 1 && len(row.Names[0]) <= 128 {
				match.Container = strings.TrimPrefix(row.Names[0], "/")
			}
			conflicts = append(conflicts, match)
			delete(requested, key)
		}
	}
	return conflicts
}

func overlaps(actual, requested string) bool {
	if actual == "" || actual == "0.0.0.0" || actual == requested {
		return true
	}
	// Docker may also report a separate IPv6-only listener. Only an IPv4
	// wildcard or an exact (including mapped) IPv4 binding overlaps here.
	ip, err := netip.ParseAddr(actual)
	return err == nil && ip.Unmap().Is4() && (ip.Unmap().IsUnspecified() || ip.Unmap().String() == requested)
}
