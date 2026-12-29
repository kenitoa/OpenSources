package hostd

import (
	"context"
	"encoding/json"
	"net/http"
	"time"

	"dotger.local/os/internal/domain"
)

func (s *Server) details(w http.ResponseWriter, r *http.Request) {
	id := r.PathValue("id")
	if len(id) != 64 || !idPattern.MatchString(id) || r.URL.RawQuery != "" {
		fail(w, 400, "INVALID_INPUT", "전체 컨테이너 ID가 필요합니다.")
		return
	}
	ctx, cancel := context.WithTimeout(r.Context(), 8*time.Second)
	defer cancel()
	path := "/containers/" + id
	raw, err := s.engine.Read(ctx, path+"/json")
	if err != nil {
		s.engineError(w, err)
		return
	}
	var info struct {
		ID           string
		RestartCount int
		State        struct {
			Status, StartedAt, FinishedAt string
			Health                        struct{ Status string }
			OOMKilled                     bool
			ExitCode                      int
		}
		HostConfig struct {
			RestartPolicy               struct{ Name string }
			Memory, NanoCpus, PidsLimit int64
			ReadonlyRootfs              bool
		}
		Mounts []struct{ Type string }
	}
	if json.Unmarshal(raw, &info) != nil || info.ID != id || info.State.Status == "" {
		fail(w, 502, "ENGINE_RESPONSE_INVALID", "컨테이너 정보를 확인할 수 없습니다.")
		return
	}
	state, config := info.State, info.HostConfig
	details := domain.ContainerDetails{
		ID: id, State: state.Status, Health: state.Health.Status, StartedAt: state.StartedAt, FinishedAt: state.FinishedAt,
		ExitCode: state.ExitCode, OOMKilled: state.OOMKilled, Restarts: info.RestartCount,
		RestartPolicy: config.RestartPolicy.Name, Memory: config.Memory, NanoCPUs: config.NanoCpus,
		PidsLimit: config.PidsLimit, ReadOnly: config.ReadonlyRootfs,
	}
	for _, m := range info.Mounts {
		if m.Type == "volume" {
			details.Volumes++
		}
	}
	// A stop between inspect and stats makes usage unavailable, not zero.
	if state.Status == "running" {
		var stats struct {
			ID     string
			Memory struct {
				Usage *uint64 `json:"usage"`
			} `json:"memory_stats"`
			Pids struct {
				Current *uint64 `json:"current"`
			} `json:"pids_stats"`
		}
		raw, err = s.engine.Read(ctx, path+"/stats?stream=false&one-shot=true")
		if err == nil && json.Unmarshal(raw, &stats) == nil && stats.ID == id {
			details.Usage = &domain.ContainerUsage{Memory: stats.Memory.Usage, Pids: stats.Pids.Current}
		}
	}
	respond(w, 200, details, nil)
}
