package control

import (
	"net/http"
	"sort"
	"strconv"
	"strings"
	"time"

	"dotger.local/os/internal/domain"
)

func (s *Server) filterPublication(status *EngineStatus) {
	if !status.Connected || status.PublishIP != s.cfg.PublishIP || !domain.PrivateIPv4(status.PublishIP) {
		status.PublishIP = ""
	}
}

func (s *Server) engineStatus(w http.ResponseWriter, r *http.Request, _ domain.User, _ string) {
	status, err := s.cfg.Broker.Status(r.Context())
	if err != nil {
		s.fail(w, r, err)
		return
	}
	s.filterPublication(&status)
	s.write(w, r, 200, status, nil)
}

func (s *Server) storage(w http.ResponseWriter, r *http.Request, _ domain.User, _ string) {
	limit, offset, search, ok := s.listQuery(w, r, 25)
	if !ok {
		return
	}
	var report domain.StorageUsage
	if err := s.cfg.Broker.request(r.Context(), http.MethodGet, "/v1/storage", nil, &report); err != nil {
		s.fail(w, r, err)
		return
	}
	volumes := report.Volumes[:0]
	review, unknown := 0, 0
	for _, v := range report.Volumes {
		if v.References == nil {
			unknown++
		} else if *v.References == 0 {
			review++
		}
		if search == "" || strings.Contains(strings.ToLower(v.Name), search) {
			volumes = append(volumes, v)
		}
	}
	start, end := bounds(len(volumes), limit, offset)
	report.Volumes = volumes[start:end]
	s.write(w, r, 200, map[string]any{"usage": report, "matched": len(volumes), "unreferenced": review, "unknownReferences": unknown, "observedAt": time.Now().UTC()}, nil)
}

type publication struct {
	Port
	ID    string `json:"id"`
	Name  string `json:"name"`
	State string `json:"state"`
}

func (s *Server) publications(w http.ResponseWriter, r *http.Request, _ domain.User, _ string) {
	limit, offset, search, ok := s.listQuery(w, r, 25)
	if !ok {
		return
	}
	containers, err := s.cfg.Broker.Containers(r.Context())
	if err != nil {
		s.fail(w, r, err)
		return
	}
	rows := []publication{}
	for _, c := range containers {
		name := c.ID
		if len(c.Names) > 0 {
			name = strings.TrimPrefix(c.Names[0], "/")
		}
		for _, p := range c.Ports {
			if p.PublicPort <= 0 || p.PublicPort > 65535 || p.PrivatePort <= 0 || p.PrivatePort > 65535 {
				continue
			}
			if search != "" && !strings.Contains(strings.ToLower(name+" "+p.IP+" "+p.Type+" "+strconv.Itoa(p.PublicPort)+" "+strconv.Itoa(p.PrivatePort)), search) {
				continue
			}
			rows = append(rows, publication{Port: p, ID: c.ID, Name: name, State: c.State})
		}
	}
	sort.Slice(rows, func(i, j int) bool {
		a, b := rows[i], rows[j]
		if a.PublicPort != b.PublicPort {
			return a.PublicPort < b.PublicPort
		}
		if a.IP != b.IP {
			return a.IP < b.IP
		}
		if a.Type != b.Type {
			return a.Type < b.Type
		}
		return a.ID < b.ID
	})
	start, end := bounds(len(rows), limit, offset)
	s.write(w, r, 200, map[string]any{"items": rows[start:end], "matched": len(rows)}, nil)
}
