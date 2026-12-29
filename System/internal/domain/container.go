package domain

import "net/netip"

// Container publishing is restricted to one explicitly provisioned RFC1918
// address. Binding to that address is not a substitute for a source firewall.
func PrivateIPv4(value string) bool {
	ip, err := netip.ParseAddr(value)
	return err == nil && ip.Is4() && ip.IsPrivate()
}

func AllowedPublishIP(requested, configured string) bool {
	return requested == "" || requested == "127.0.0.1" || requested == configured && PrivateIPv4(configured)
}

// Zero values keep the original create contract for previously queued jobs.
func ValidContainerLimits(restart string, pids int64) bool {
	switch restart {
	case "", "unless-stopped", "always", "on-failure", "no":
		return pids == 0 || pids >= 16 && pids <= 4096
	default:
		return false
	}
}

// Only these operational fields may cross the host broker boundary.
type ContainerDetails struct {
	ID            string          `json:"id"`
	State         string          `json:"state"`
	Health        string          `json:"health,omitempty"`
	StartedAt     string          `json:"startedAt,omitempty"`
	FinishedAt    string          `json:"finishedAt,omitempty"`
	ExitCode      int             `json:"exitCode"`
	OOMKilled     bool            `json:"oomKilled"`
	Restarts      int             `json:"restarts"`
	RestartPolicy string          `json:"restartPolicy"`
	Memory        int64           `json:"memoryBytes"`
	NanoCPUs      int64           `json:"nanoCPUs"`
	PidsLimit     int64           `json:"pidsLimit"`
	ReadOnly      bool            `json:"readOnly"`
	Volumes       int             `json:"volumes"`
	Usage         *ContainerUsage `json:"usage,omitempty"`
}

type ContainerUsage struct {
	Memory *uint64 `json:"memoryBytes,omitempty"`
	Pids   *uint64 `json:"pids,omitempty"`
}
