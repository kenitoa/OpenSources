package control

import (
	"context"
	"encoding/json"
	"net/http"
	"net/url"
	"os"
	"runtime"
	"strconv"
	"strings"
	"time"
	"unicode/utf8"

	"dotger.local/os/internal/compose"
	"dotger.local/os/internal/domain"
	"dotger.local/os/internal/security"
)

func (s *Server) dashboard(w http.ResponseWriter, r *http.Request, u domain.User, _ string) {
	// Bound the entire sequential inventory scan, including a degraded broker.
	ctx, cancel := context.WithTimeout(r.Context(), 14*time.Second)
	defer cancel()
	status, err := s.cfg.Broker.Status(ctx)
	if err != nil {
		status.Connected = false
		if status.ErrorCode == "" {
			status.ErrorCode = "BROKER_UNAVAILABLE"
		}
	}
	counts := map[string]int{"containers": 0, "running": 0, "unhealthy": 0, "restarting": 0, "images": 0, "volumes": 0, "networks": 0}
	observed := map[string]bool{}
	if status.Connected {
		if containers, err := s.cfg.Broker.Containers(ctx); err == nil {
			observed["containers"] = true
			counts["containers"] = len(containers)
			for _, c := range containers {
				if c.State == "running" {
					counts["running"]++
					if strings.Contains(c.Status, "(unhealthy)") {
						counts["unhealthy"]++
					}
				} else if c.State == "restarting" {
					counts["restarting"]++
				}
			}
		}
		if images, err := s.cfg.Broker.Images(ctx); err == nil {
			observed["images"] = true
			counts["images"] = len(images)
		}
		if volumes, err := s.cfg.Broker.Volumes(ctx); err == nil {
			observed["volumes"] = true
			counts["volumes"] = len(volumes)
		}
		if networks, err := s.cfg.Broker.Networks(ctx); err == nil {
			observed["networks"] = true
			counts["networks"] = len(networks)
		}
		if len(observed) != 4 {
			status.ErrorCode = "ENGINE_PARTIAL_READ"
		}
	}
	s.filterPublication(&status)
	if n, err := s.cfg.Store.ProjectCount(r.Context(), u); err == nil {
		counts["projects"] = n
	}
	jobs, err := s.cfg.Store.Jobs(r.Context(), u, 8, 0)
	if err != nil {
		s.fail(w, r, err)
		return
	}
	hostname, err := os.Hostname()
	if err != nil {
		hostname = "unavailable"
	}
	s.write(w, r, 200, map[string]any{
		"host":       map[string]any{"hostname": hostname, "os": runtime.GOOS, "arch": runtime.GOARCH, "uptimeSeconds": int64(time.Since(s.started).Seconds()), "uptimeSource": "control_process"},
		"metrics":    s.metrics.sample(s.cfg.DataDir),
		"configured": map[string]bool{"backup": s.cfg.Backup != nil, "fleet": s.cfg.Fleet != nil, "update": s.cfg.Updater != nil, "recovery": s.cfg.ApplicationRecovery != nil},
		"engine":     status, "counts": counts, "observed": observed, "jobs": jobs,
	}, nil)
}

// Search applies before pagination. It is limited to public inventory fields.
func inventoryPage[T any](s *Server, w http.ResponseWriter, r *http.Request, read func(context.Context) ([]T, error), fields func(T) string) {
	limit, offset, search, ok := s.listQuery(w, r, 100)
	if !ok {
		return
	}
	items, err := read(r.Context())
	if err != nil {
		s.fail(w, r, err)
		return
	}
	if search != "" {
		matched := items[:0]
		for _, item := range items {
			if strings.Contains(strings.ToLower(fields(item)), search) {
				matched = append(matched, item)
			}
		}
		items = matched
	}
	start, end := bounds(len(items), limit, offset)
	s.write(w, r, 200, items[start:end], map[string]any{"limit": limit, "offset": offset, "total": len(items), "hasMore": end < len(items)})
}

func (s *Server) containers(w http.ResponseWriter, r *http.Request, _ domain.User, _ string) {
	inventoryPage(s, w, r, s.cfg.Broker.Containers, func(c Container) string {
		return c.ID + " " + strings.Join(c.Names, " ") + " " + c.Image + " " + c.State + " " + c.Status
	})
}
func (s *Server) images(w http.ResponseWriter, r *http.Request, _ domain.User, _ string) {
	inventoryPage(s, w, r, s.cfg.Broker.Images, func(i Image) string { return i.ID + " " + strings.Join(i.Tags, " ") })
}
func (s *Server) volumes(w http.ResponseWriter, r *http.Request, _ domain.User, _ string) {
	inventoryPage(s, w, r, s.cfg.Broker.Volumes, func(v Volume) string { return v.Name + " " + v.Driver })
}
func (s *Server) networks(w http.ResponseWriter, r *http.Request, _ domain.User, _ string) {
	inventoryPage(s, w, r, s.cfg.Broker.Networks, func(n Network) string { return n.ID + " " + n.Name + " " + n.Driver })
}

func (s *Server) listQuery(w http.ResponseWriter, r *http.Request, defaultLimit int) (int, int, string, bool) {
	q, err := url.ParseQuery(r.URL.RawQuery)
	search := strings.TrimSpace(q.Get("q"))
	if err != nil || len(q["q"]) > 1 || len(q["limit"]) > 1 || len(q["offset"]) > 1 || !utf8.ValidString(search) || len(search) > 256 || strings.ContainsRune(search, 0) {
		s.failure(w, r, 400, "INVALID_INPUT", "Invalid search or pagination parameters")
		return 0, 0, "", false
	}
	q.Del("q")
	limit, offset, err := parsePage(q, defaultLimit)
	if err != nil {
		s.failure(w, r, 400, "INVALID_INPUT", "Use limit 1-500 and offset 0-1000000")
		return 0, 0, "", false
	}
	return limit, offset, strings.ToLower(search), true
}

func writeList[T any](s *Server, w http.ResponseWriter, r *http.Request, items []T, limit, offset int) {
	more := len(items) > limit
	if more {
		items = items[:limit]
	}
	s.write(w, r, 200, items, map[string]any{"limit": limit, "offset": offset, "hasMore": more})
}
func bounds(total, limit, offset int) (int, int) {
	if offset > total {
		offset = total
	}
	end := offset + limit
	if end > total {
		end = total
	}
	return offset, end
}
func (s *Server) containerDetails(w http.ResponseWriter, r *http.Request, _ domain.User, _ string) {
	id := r.PathValue("id")
	if len(id) != 64 || !containerIDPattern.MatchString(id) || r.URL.RawQuery != "" {
		s.failure(w, r, 400, "INVALID_INPUT", "A complete container ID is required")
		return
	}
	var item domain.ContainerDetails
	if err := s.cfg.Broker.request(r.Context(), http.MethodGet, "/v1/containers/"+id+"/details", nil, &item); err != nil {
		s.fail(w, r, err)
		return
	}
	if item.ID != id || item.State == "" {
		s.failure(w, r, 502, "BROKER_INVALID_RESPONSE", "Container identity mismatch")
		return
	}
	s.write(w, r, 200, item, nil)
}

func (s *Server) logs(w http.ResponseWriter, r *http.Request, u domain.User, _ string) {
	// Container output may contain workload secrets; read access is administrator-only.
	if !s.admin(w, r, u) {
		return
	}
	id := r.PathValue("id")
	if !containerIDPattern.MatchString(id) {
		s.failure(w, r, 400, "INVALID_INPUT", "Invalid container ID")
		return
	}
	tail := 100
	for key := range r.URL.Query() {
		if key != "tail" {
			s.failure(w, r, 400, "INVALID_INPUT", "Only tail is supported")
			return
		}
	}
	if value := r.URL.Query().Get("tail"); value != "" {
		var err error
		tail, err = strconv.Atoi(value)
		if err != nil || tail < 1 || tail > 1000 {
			s.failure(w, r, 400, "INVALID_INPUT", "tail must be between 1 and 1000")
			return
		}
	}
	lines, err := s.cfg.Broker.Logs(r.Context(), id, tail)
	if err != nil {
		s.fail(w, r, err)
		return
	}
	if err = s.cfg.Store.Audit(r.Context(), u.ID, "container.logs", id, "succeeded", time.Now().UTC()); err != nil {
		s.fail(w, r, err)
		return
	}
	s.write(w, r, 200, map[string]any{"lines": lines}, nil)
}
func (s *Server) createContainer(w http.ResponseWriter, r *http.Request, u domain.User, _ string) {
	if !s.admin(w, r, u) {
		return
	}
	var input ContainerCreate
	if !s.decode(w, r, &input) {
		return
	}
	if err := input.ValidateWithPublishIP(s.cfg.PublishIP); err != nil {
		s.failure(w, r, 400, "INVALID_INPUT", err.Error())
		return
	}
	s.enqueue(w, r, u, "container.create", input.Name, "container-name:"+input.Name, input)
}
func (s *Server) containerAction(w http.ResponseWriter, r *http.Request, u domain.User, _ string) {
	if !s.admin(w, r, u) {
		return
	}
	id := r.PathValue("id")
	var input struct {
		Action string `json:"action"`
	}
	if !s.decode(w, r, &input) {
		return
	}
	if !containerIDPattern.MatchString(id) || (input.Action != "start" && input.Action != "stop" && input.Action != "restart" && input.Action != "remove") {
		s.failure(w, r, 400, "INVALID_INPUT", "Use a container ID and start/stop/restart/remove action")
		return
	}
	s.enqueue(w, r, u, "container."+input.Action, id, "container:"+id, map[string]any{})
}
func (s *Server) pullImage(w http.ResponseWriter, r *http.Request, u domain.User, _ string) {
	if !s.admin(w, r, u) {
		return
	}
	var input struct {
		Image string `json:"image"`
	}
	if !s.decode(w, r, &input) {
		return
	}
	if !imagePattern.MatchString(input.Image) {
		s.failure(w, r, 400, "INVALID_INPUT", "Provide a valid image reference")
		return
	}
	s.enqueue(w, r, u, "image.pull", input.Image, "image:"+input.Image, input)
}
func (s *Server) createVolume(w http.ResponseWriter, r *http.Request, u domain.User, _ string) {
	if !s.admin(w, r, u) {
		return
	}
	var input struct {
		Name string `json:"name"`
	}
	if !s.decode(w, r, &input) {
		return
	}
	if !namePattern.MatchString(input.Name) || compose.ReservedName(input.Name) {
		s.failure(w, r, 400, "INVALID_INPUT", "Provide a valid volume name")
		return
	}
	s.enqueue(w, r, u, "volume.create", input.Name, "volume:"+input.Name, input)
}
func (s *Server) createNetwork(w http.ResponseWriter, r *http.Request, u domain.User, _ string) {
	if !s.admin(w, r, u) {
		return
	}
	var input struct {
		Name     string `json:"name"`
		Internal bool   `json:"internal"`
	}
	if !s.decode(w, r, &input) {
		return
	}
	if !namePattern.MatchString(input.Name) || compose.ReservedName(input.Name) || input.Name == "host" || input.Name == "bridge" || input.Name == "none" {
		s.failure(w, r, 400, "INVALID_INPUT", "Provide a valid network name")
		return
	}
	s.enqueue(w, r, u, "network.create", input.Name, "network:"+input.Name, input)
}
func (s *Server) enqueue(w http.ResponseWriter, r *http.Request, u domain.User, operation, target, resource string, input any) {
	key := r.Header.Get("Idempotency-Key")
	if !keyPattern.MatchString(key) {
		s.failure(w, r, 400, "IDEMPOTENCY_KEY_REQUIRED", "Provide an Idempotency-Key containing 8-128 ASCII identifier characters")
		return
	}
	payload, err := json.Marshal(input)
	if err != nil {
		s.fail(w, r, err)
		return
	}
	id := security.ID()
	encrypted, err := s.cfg.Vault.Encrypt(payload, id)
	if err != nil {
		s.fail(w, r, err)
		return
	}
	requestHash := security.Digest(operation + "\n" + target + "\n" + string(payload))
	job, created, err := s.cfg.Store.CreateJob(r.Context(), u, domain.Job{ID: id, Operation: operation, TargetID: target, Payload: encrypted}, resource, key, requestHash, time.Now().UTC())
	if err != nil {
		s.fail(w, r, err)
		return
	}
	s.write(w, r, 202, job, map[string]any{"created": created})
}
func (s *Server) jobs(w http.ResponseWriter, r *http.Request, u domain.User, _ string) {
	limit, offset, search, ok := s.listQuery(w, r, 100)
	if !ok {
		return
	}
	items, err := s.cfg.Store.SearchJobs(r.Context(), u, limit+1, offset, search)
	if err != nil {
		s.fail(w, r, err)
		return
	}
	writeList(s, w, r, items, limit, offset)
}
func (s *Server) job(w http.ResponseWriter, r *http.Request, u domain.User, _ string) {
	item, err := s.cfg.Store.Job(r.Context(), u, r.PathValue("id"))
	if err != nil {
		s.fail(w, r, err)
		return
	}
	s.write(w, r, 200, item, nil)
}
func (s *Server) cancelJob(w http.ResponseWriter, r *http.Request, u domain.User, _ string) {
	if !s.admin(w, r, u) {
		return
	}
	if err := s.cfg.Store.CancelJob(r.Context(), u, r.PathValue("id"), time.Now().UTC()); err != nil {
		s.fail(w, r, err)
		return
	}
	s.write(w, r, 200, map[string]bool{"cancelled": true}, nil)
}
func (s *Server) auditEvents(w http.ResponseWriter, r *http.Request, u domain.User, _ string) {
	if !s.admin(w, r, u) {
		return
	}
	limit, offset, search, ok := s.listQuery(w, r, 100)
	if !ok {
		return
	}
	items, err := s.cfg.Store.SearchAuditEvents(r.Context(), limit+1, offset, search)
	if err != nil {
		s.fail(w, r, err)
		return
	}
	writeList(s, w, r, items, limit, offset)
}

type projectInput struct {
	Name        string `json:"name"`
	Description string `json:"description"`
}

func (s *Server) projectInput(w http.ResponseWriter, r *http.Request) (projectInput, bool) {
	var input projectInput
	if !s.decode(w, r, &input) {
		return input, false
	}
	input.Name = strings.TrimSpace(input.Name)
	if !namePattern.MatchString(input.Name) || len(input.Description) > 2000 {
		s.failure(w, r, 400, "INVALID_INPUT", "Use a 1-63 character project name and a description up to 2000 bytes")
		return input, false
	}
	return input, true
}
func (s *Server) projects(w http.ResponseWriter, r *http.Request, u domain.User, _ string) {
	limit, offset, search, ok := s.listQuery(w, r, 100)
	if !ok {
		return
	}
	items, err := s.cfg.Store.SearchProjects(r.Context(), u, limit+1, offset, search)
	if err != nil {
		s.fail(w, r, err)
		return
	}
	writeList(s, w, r, items, limit, offset)
}
func (s *Server) project(w http.ResponseWriter, r *http.Request, u domain.User, _ string) {
	item, err := s.cfg.Store.Project(r.Context(), u, r.PathValue("id"))
	if err != nil {
		s.fail(w, r, err)
		return
	}
	s.write(w, r, 200, item, nil)
}
func (s *Server) createProject(w http.ResponseWriter, r *http.Request, u domain.User, _ string) {
	if !s.operator(w, r, u) {
		return
	}
	input, ok := s.projectInput(w, r)
	if !ok {
		return
	}
	item, err := s.cfg.Store.CreateProject(r.Context(), u, input.Name, input.Description, time.Now().UTC())
	if err != nil {
		s.fail(w, r, err)
		return
	}
	s.write(w, r, 201, item, nil)
}
func (s *Server) updateProject(w http.ResponseWriter, r *http.Request, u domain.User, _ string) {
	if !s.operator(w, r, u) {
		return
	}
	input, ok := s.projectInput(w, r)
	if !ok {
		return
	}
	item, err := s.cfg.Store.UpdateProject(r.Context(), u, r.PathValue("id"), input.Name, input.Description, time.Now().UTC())
	if err != nil {
		s.fail(w, r, err)
		return
	}
	s.write(w, r, 200, item, nil)
}
func (s *Server) deleteProject(w http.ResponseWriter, r *http.Request, u domain.User, _ string) {
	if !s.operator(w, r, u) {
		return
	}
	if err := s.cfg.Store.DeleteProject(r.Context(), u, r.PathValue("id"), time.Now().UTC()); err != nil {
		s.fail(w, r, err)
		return
	}
	s.write(w, r, 200, map[string]bool{"deleted": true}, nil)
}
