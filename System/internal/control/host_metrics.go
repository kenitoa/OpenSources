package control

import (
	"runtime"
	"sync"
	"time"
)

type capacity struct {
	Total     uint64 `json:"total"`
	Available uint64 `json:"available"`
}

func measuredCapacity(total, available uint64) *capacity {
	if total == 0 || available > total {
		return nil
	}
	return &capacity{Total: total, Available: available}
}

type traffic struct {
	Received uint64 `json:"received"`
	Sent     uint64 `json:"sent"`
}

type memoryPressure struct {
	Some *float64 `json:"someAvg10,omitempty"`
	Full *float64 `json:"fullAvg10,omitempty"`
}

type hostMetrics struct {
	Cores          int             `json:"cores"`
	Uptime         *uint64         `json:"uptimeSeconds,omitempty"`
	CPU            *float64        `json:"cpuPercent,omitempty"`
	Memory         *capacity       `json:"memory,omitempty"`
	Swap           *capacity       `json:"swap,omitempty"`
	MemoryPressure *memoryPressure `json:"memoryPressure,omitempty"`
	Disk           *capacity       `json:"dataDisk,omitempty"`
	Inodes         *capacity       `json:"inodes,omitempty"`
	Network        *traffic        `json:"networkBytes,omitempty"`
	Rate           *traffic        `json:"networkBytesPerSecond,omitempty"`
}

type counters struct {
	at          time.Time
	total, idle uint64
	network     *traffic
}

// One previous observation per server. No background sampler or per-session history.
type hostSampler struct {
	mu         sync.Mutex
	last       counters
	recentCPU  *float64
	recentRate *traffic
}

func (s *hostSampler) sample(dataDir string) hostMetrics {
	s.mu.Lock()
	defer s.mu.Unlock()
	m := hostMetrics{Cores: runtime.NumCPU()}
	current := platformMetrics(&m, dataDir)
	current.at = time.Now()
	m.CPU, m.Rate = s.rates(current)
	return m
}

func (s *hostSampler) rates(now counters) (*float64, *traffic) {
	last := s.last
	elapsed := now.at.Sub(last.at)
	if elapsed < time.Second && !last.at.IsZero() {
		return s.recentCPU, s.recentRate
	}
	s.last, s.recentCPU, s.recentRate = now, nil, nil
	if last.at.IsZero() || elapsed > 90*time.Second {
		return nil, nil
	}
	if last.total != 0 && now.total > last.total && now.idle >= last.idle {
		total, idle := now.total-last.total, now.idle-last.idle
		if idle <= total {
			usage := 100 * float64(total-idle) / float64(total)
			s.recentCPU = &usage
		}
	}
	a, b := last.network, now.network
	if a != nil && b != nil && b.Received >= a.Received && b.Sent >= a.Sent {
		s.recentRate = &traffic{
			Received: uint64(float64(b.Received-a.Received) / elapsed.Seconds()),
			Sent:     uint64(float64(b.Sent-a.Sent) / elapsed.Seconds()),
		}
	}
	return s.recentCPU, s.recentRate
}
