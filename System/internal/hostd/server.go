package hostd

import (
	"context"
	"crypto/subtle"
	"encoding/json"
	"errors"
	"io"
	"log/slog"
	"net/http"
	"net/url"
	"strconv"
	"strings"
	"sync/atomic"
	"time"

	"dotger.local/os/internal/compose"
	"dotger.local/os/internal/engine"
	"dotger.local/os/internal/maintenance"
)

type Server struct {
	storageBusy      atomic.Bool
	composer         Composer
	engine           *engine.Client
	journal          *Journal
	policy           Policy
	token            string
	log              *slog.Logger
	operationTimeout time.Duration
}
type apiError struct {
	Code    string `json:"code"`
	Message string `json:"message"`
}

func NewServer(client *engine.Client, journal *Journal, policy Policy, token string, logger *slog.Logger, operationTimeout time.Duration) *Server {
	if logger == nil {
		logger = slog.Default()
	}
	if operationTimeout < time.Second || operationTimeout > 3*time.Minute {
		operationTimeout = 30 * time.Second
	}
	return &Server{engine: client, journal: journal, policy: policy, token: token, log: logger, operationTimeout: operationTimeout}
}
func respond(w http.ResponseWriter, status int, data any, problem *apiError) {
	w.Header().Set("Content-Type", "application/json; charset=utf-8")
	w.Header().Set("Cache-Control", "no-store")
	w.Header().Set("X-Content-Type-Options", "nosniff")
	w.WriteHeader(status)
	_ = json.NewEncoder(w).Encode(struct {
		Data  any       `json:"data"`
		Error *apiError `json:"error"`
	}{data, problem})
}
func fail(w http.ResponseWriter, status int, code, message string) {
	respond(w, status, nil, &apiError{code, message})
}
func (s *Server) Handler() http.Handler {
	mux := http.NewServeMux()
	mux.HandleFunc("GET /healthz", func(w http.ResponseWriter, r *http.Request) {
		respond(w, 200, map[string]string{"status": "ready", "service": "dotger-hostd"}, nil)
	})
	mux.HandleFunc("GET /v1/status", s.status)
	mux.HandleFunc("GET /v1/storage", s.storage)
	for _, resource := range []string{"containers", "images", "volumes", "networks"} {
		mux.HandleFunc("GET /v1/"+resource, s.list(resource))
	}
	mux.HandleFunc("GET /v1/containers/{id}/logs", s.logs)
	mux.HandleFunc("GET /v1/containers/{id}/details", s.details)
	mux.HandleFunc("POST /v1/operations", s.operation)
	mux.HandleFunc("GET /v1/operations/{id}", func(w http.ResponseWriter, r *http.Request) {
		v, ok := s.journal.Get(r.PathValue("id"))
		if !ok {
			fail(w, 404, "RESOURCE_NOT_FOUND", "작업 원장이 없습니다.")
			return
		}
		respond(w, 200, v, nil)
	})
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if s.token != "" && r.URL.Path != "/healthz" {
			if !strings.HasPrefix(r.Header.Get("Authorization"), "Bearer ") {
				fail(w, 401, "BROKER_UNAUTHORIZED", "호스트 서비스 인증이 필요합니다.")
				return
			}
			supplied := strings.TrimPrefix(r.Header.Get("Authorization"), "Bearer ")
			if len(supplied) != len(s.token) || subtle.ConstantTimeCompare([]byte(supplied), []byte(s.token)) != 1 {
				fail(w, 401, "BROKER_UNAUTHORIZED", "호스트 서비스 인증이 필요합니다.")
				return
			}
		}
		mux.ServeHTTP(w, r)
	})
}
func (s *Server) status(w http.ResponseWriter, r *http.Request) {
	ctx, cancel := context.WithTimeout(r.Context(), 5*time.Second)
	defer cancel()
	v, err := s.engine.Version(ctx)
	if err != nil {
		respond(w, 200, map[string]any{"connected": false, "version": "", "apiVersion": "", "errorCode": "ENGINE_UNAVAILABLE", "composeEnabled": s.composer != nil}, nil)
		return
	}
	respond(w, 200, map[string]any{"connected": true, "version": v.Version, "apiVersion": v.APIVersion, "os": v.OS, "arch": v.Arch, "composeEnabled": s.composer != nil, "publishIp": s.policy.PublishIP}, nil)
}
func (s *Server) list(resource string) http.HandlerFunc {
	path := map[string]string{"containers": "/containers/json?all=1", "images": "/images/json", "volumes": "/volumes", "networks": "/networks"}[resource]
	return func(w http.ResponseWriter, r *http.Request) {
		ctx, cancel := context.WithTimeout(r.Context(), 10*time.Second)
		defer cancel()
		raw, err := s.engine.Read(ctx, path)
		if err != nil {
			s.engineError(w, err)
			return
		}
		result, err := filteredInventory(resource, raw)
		if err != nil {
			fail(w, 502, "ENGINE_RESPONSE_INVALID", "Engine 목록 응답이 유효하지 않습니다.")
			return
		}
		respond(w, 200, result, nil)
	}
}
func (s *Server) logs(w http.ResponseWriter, r *http.Request) {
	id := r.PathValue("id")
	if !idPattern.MatchString(id) {
		fail(w, 400, "INVALID_INPUT", "고정된 컨테이너 ID가 필요합니다.")
		return
	}
	tail := 100
	if raw := r.URL.Query().Get("tail"); raw != "" {
		v, err := strconv.Atoi(raw)
		if err != nil || v < 1 || v > 1000 {
			fail(w, 400, "INVALID_INPUT", "로그 줄 수는 1~1000 범위입니다.")
			return
		}
		tail = v
	}
	ctx, cancel := context.WithTimeout(r.Context(), 10*time.Second)
	defer cancel()
	lines, err := s.engine.Logs(ctx, id, tail)
	if err != nil {
		s.engineError(w, err)
		return
	}
	respond(w, 200, map[string]any{"lines": lines}, nil)
}
func (s *Server) engineError(w http.ResponseWriter, err error) {
	var e *engine.Error
	if errors.As(err, &e) {
		code := e.Code
		status := 502
		if code == "ENGINE_UNAVAILABLE" {
			status = 503
		}
		if code == "DENIED_EXTERNAL_RESOURCE" {
			status = 403
		}
		if code == "ENGINE_INPUT_REJECTED" {
			status = 400
		}
		if code == "RESOURCE_NOT_FOUND" {
			status = 404
		}
		if code == "RESOURCE_CONFLICT" {
			status = 409
		}
		if e.Uncertain {
			code = "OUTCOME_UNKNOWN"
			status = 409
		}
		fail(w, status, code, e.Message)
		return
	}
	fail(w, 502, "ENGINE_OPERATION_FAILED", "Docker 작업을 완료할 수 없습니다.")
}
func (s *Server) operation(w http.ResponseWriter, r *http.Request) {
	releaseAdmission, err := maintenance.Acquire()
	if err != nil {
		fail(w, 503, "MAINTENANCE_ACTIVE", "유지보수 중에는 새 작업을 실행할 수 없습니다.")
		return
	}
	defer releaseAdmission()
	r.Body = http.MaxBytesReader(w, r.Body, 64<<10)
	b, err := io.ReadAll(r.Body)
	if err != nil {
		fail(w, 413, "REQUEST_TOO_LARGE", "요청이 너무 큽니다.")
		return
	}
	var op Operation
	if err = StrictJSON(b, &op); err != nil {
		fail(w, 400, "INVALID_INPUT", err.Error())
		return
	}
	var value any
	var resource string
	if prior, ok := s.journal.Get(op.JobID); ok && (prior.State == "succeeded" || prior.State == "failed") {
		// A completed historic operation has no further side effect. Preserve its
		// replay after policy tightening; Begin still checks fingerprint and fence.
		resource = prior.Resource
	} else {
		value, resource, err = s.policy.Validate(op)
		if err != nil {
			fail(w, 400, "POLICY_DENIED", err.Error())
			return
		}
	}
	old, run, err := s.journal.Begin(op, resource)
	if err != nil {
		code := "OPERATION_IN_PROGRESS"
		message := "작업이 이미 실행 중이거나 충돌합니다."
		status := 409
		switch err.Error() {
		case "OUTCOME_UNKNOWN", "IDEMPOTENCY_CONFLICT", "RESOURCE_BUSY", "OPERATION_IN_PROGRESS":
		default:
			status = 503
			code = "JOURNAL_WRITE_FAILED"
			message = "실행 원장을 저장할 수 없어 Docker 작업을 시작하지 않았습니다."
		}
		if err.Error() == "OUTCOME_UNKNOWN" {
			code = "OUTCOME_UNKNOWN"
			message = "이전 실행 결과를 재조정해야 합니다."
		}
		if err.Error() == "IDEMPOTENCY_CONFLICT" {
			code = "IDEMPOTENCY_CONFLICT"
		}
		fail(w, status, code, message)
		return
	}
	if !run {
		if old.State == "failed" {
			fail(w, 409, old.ErrorCode, "이 작업은 이미 실패했습니다. 새 작업 계획을 확인하세요.")
			return
		}
		respond(w, 200, old.Result, nil)
		return
	}
	timeout := s.operationTimeout
	if op.Operation == "image.pull" || strings.HasPrefix(op.Operation, "compose.") {
		timeout = 210 * time.Second
	}
	ctx, cancel := context.WithTimeout(r.Context(), timeout)
	defer cancel()
	result, err := s.execute(ctx, op, value)
	code := ""
	uncertain := false
	if err != nil {
		code = "ENGINE_OPERATION_FAILED"
		var e *engine.Error
		if errors.As(err, &e) {
			code = e.Code
			uncertain = e.Uncertain
		}
		if uncertain {
			code = "OUTCOME_UNKNOWN"
		}
	}
	if journalErr := s.journal.Finish(op, resource, result, code, uncertain); journalErr != nil {
		s.log.Error("operation journal persistence failed", "operation", op.Operation, "jobId", op.JobID, "errorCode", "JOURNAL_WRITE_FAILED")
		fail(w, 503, "OUTCOME_UNKNOWN", "결과 원장을 저장하지 못했습니다. 실제 상태를 확인해야 합니다.")
		return
	}
	if err != nil {
		s.engineError(w, err)
		return
	}
	s.log.Info("operation completed", "operation", op.Operation, "jobId", op.JobID, "status", "succeeded")
	respond(w, 200, result, nil)
}
func (s *Server) execute(ctx context.Context, op Operation, value any) (json.RawMessage, error) {
	switch v := value.(type) {
	case compose.Operation:
		return s.executeCompose(ctx, op, v)
	case CreateContainer:
		ports := map[string]any{}
		bindings := map[string][]map[string]string{}
		for _, p := range v.Ports {
			key := strconv.Itoa(p.ContainerPort) + "/" + p.Protocol
			ports[key] = struct{}{}
			address := p.HostIP
			if address == "" {
				address = "127.0.0.1"
			}
			bindings[key] = append(bindings[key], map[string]string{"HostIp": address, "HostPort": strconv.Itoa(p.HostPort)})
		}
		restart := v.RestartPolicy
		if restart == "" {
			restart = "unless-stopped"
		}
		config := map[string]any{
			"Privileged": false, "CapDrop": []string{"ALL"}, "SecurityOpt": []string{"no-new-privileges:true"},
			"ReadonlyRootfs": v.ReadonlyRootfs, "Memory": v.MemoryMiB * 1024 * 1024, "NanoCpus": int64(v.CPUs * 1e9),
			"PortBindings": bindings, "LogConfig": map[string]any{"Type": "local", "Config": map[string]string{"max-size": "10m", "max-file": "3"}},
			"RestartPolicy": map[string]string{"Name": restart},
		}
		if v.PidsLimit > 0 {
			config["PidsLimit"] = v.PidsLimit
		}
		body := map[string]any{
			"Image": v.Image, "Cmd": v.Command, "Labels": map[string]string{"io.dotger.managed": "true", "io.dotger.job": op.JobID},
			"ExposedPorts": ports, "HostConfig": config,
		}
		raw, err := s.engine.Mutate(ctx, "POST", "/containers/create?name="+url.QueryEscape(v.Name), body)
		if err != nil {
			return nil, err
		}
		var result struct {
			ID string `json:"Id"`
		}
		if json.Unmarshal(raw, &result) != nil || !idPattern.MatchString(result.ID) {
			return nil, &engine.Error{Code: "OUTCOME_UNKNOWN", Message: "생성 결과 ID를 확인할 수 없습니다.", Uncertain: true}
		}
		return json.Marshal(map[string]string{"id": result.ID, "name": v.Name, "status": "created"})
	case PullImage:
		return s.engine.Pull(ctx, v.Image)
	case CreateVolume:
		_, err := s.engine.Read(ctx, "/volumes/"+url.PathEscape(v.Name))
		if err == nil {
			return nil, &engine.Error{Code: "RESOURCE_CONFLICT", Message: "동일한 이름의 볼륨이 이미 있습니다."}
		}
		var e *engine.Error
		if !errors.As(err, &e) || e.Code != "RESOURCE_NOT_FOUND" {
			return nil, err
		}
		_, err = s.engine.Mutate(ctx, "POST", "/volumes/create", map[string]any{"Name": v.Name, "Driver": "local", "Labels": map[string]string{"io.dotger.managed": "true", "io.dotger.job": op.JobID}})
		if err != nil {
			return nil, err
		}
		return json.Marshal(map[string]string{"name": v.Name, "status": "created"})
	case CreateNetwork:
		raw, err := s.engine.Mutate(ctx, "POST", "/networks/create", map[string]any{"Name": v.Name, "Driver": "bridge", "Internal": v.Internal, "Labels": map[string]string{"io.dotger.managed": "true", "io.dotger.job": op.JobID}})
		if err != nil {
			return nil, err
		}
		var data struct {
			ID string `json:"Id"`
		}
		if json.Unmarshal(raw, &data) != nil || data.ID == "" {
			return nil, &engine.Error{Code: "OUTCOME_UNKNOWN", Message: "네트워크 생성 결과를 확인할 수 없습니다.", Uncertain: true}
		}
		return json.Marshal(map[string]string{"id": data.ID, "name": v.Name, "status": "created"})
	}
	managed, err := s.engine.Managed(ctx, op.TargetID)
	if err != nil {
		return nil, err
	}
	if !managed {
		return nil, &engine.Error{Code: "DENIED_EXTERNAL_RESOURCE", Message: "외부에서 생성한 컨테이너는 읽기 전용입니다. 호스트 관리자의 별도 채택이 필요합니다."}
	}
	action := strings.TrimPrefix(op.Operation, "container.")
	method := "POST"
	path := "/containers/" + url.PathEscape(op.TargetID) + "/" + action
	if action == "remove" {
		method = "DELETE"
		path = "/containers/" + url.PathEscape(op.TargetID) + "?force=false&v=false"
	}
	if action == "stop" || action == "restart" {
		path += "?t=10"
	}
	_, err = s.engine.Mutate(ctx, method, path, nil)
	if err != nil {
		return nil, err
	}
	return json.Marshal(map[string]string{"id": op.TargetID, "status": action})
}
