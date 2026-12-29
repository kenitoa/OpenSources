package control

import (
	"context"
	"encoding/json"
	"errors"
	"io"
	"log/slog"
	"mime"
	"net"
	"net/http"
	"net/url"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"sync"
	"time"

	"dotger.local/os/internal/backup"
	"dotger.local/os/internal/domain"
	"dotger.local/os/internal/fleet"
	"dotger.local/os/internal/maintenance"
	"dotger.local/os/internal/operations"
	"dotger.local/os/internal/security"
	"dotger.local/os/internal/store"
)

const Version = "0.1.0-alpha.1"
const cookieName = "__Host-dotger-session"

type Config struct {
	PublishIP           string
	DataDir             string
	Updater             operations.Service
	ApplicationRecovery operations.Service
	Backup              *backup.Manager
	Fleet               *fleet.Manager
	Store               *store.Store
	Vault               *security.Vault
	Broker              *Broker
	Logger              *slog.Logger
	WebDir              string
	AllowedOrigins      []string
	PairingFile         string
}
type Server struct {
	cfg            Config
	mux            *http.ServeMux
	origins, hosts map[string]bool
	dummyHash      string
	hashSlots      chan struct{}
	limits         rateLimiter
	started        time.Time
	metrics        hostSampler
}
type apiError struct {
	Code    string `json:"code"`
	Message string `json:"message"`
}
type envelope struct {
	Data  any            `json:"data"`
	Error *apiError      `json:"error"`
	Meta  map[string]any `json:"meta"`
}

func NewServer(cfg Config) (*Server, error) {
	if cfg.PublishIP != "" && !domain.PrivateIPv4(cfg.PublishIP) {
		return nil, errors.New("publish-ip must be a private IPv4 address")
	}
	if cfg.Store == nil || cfg.Vault == nil || cfg.Broker == nil {
		return nil, errors.New("store, vault and broker are required")
	}
	if cfg.Logger == nil {
		cfg.Logger = slog.Default()
	}
	s := &Server{cfg: cfg, mux: http.NewServeMux(), origins: map[string]bool{}, hosts: map[string]bool{}, hashSlots: make(chan struct{}, 2), started: time.Now()}
	for _, origin := range cfg.AllowedOrigins {
		u, err := url.Parse(origin)
		if err != nil || u.Scheme != "https" || u.Host == "" || u.Path != "" || u.RawQuery != "" || u.Fragment != "" || u.User != nil {
			return nil, errors.New("allowed origins must be explicit HTTPS origins")
		}
		s.origins[strings.ToLower(origin)] = true
		s.hosts[strings.ToLower(u.Host)] = true
	}
	if len(s.origins) == 0 {
		return nil, errors.New("at least one allowed origin is required")
	}
	var err error
	s.dummyHash, err = security.HashPassword("dummy-non-account-" + security.ID())
	if err != nil {
		return nil, err
	}
	s.routes()
	return s, nil
}

func (s *Server) routes() {
	s.mux.HandleFunc("GET /api/v1/operations/{service}", s.auth(s.operationService))
	s.mux.HandleFunc("POST /api/v1/operations/{service}", s.auth(s.operationService))
	s.mux.HandleFunc("GET /api/v1/backup-repositories", s.auth(s.backupRepositories))
	s.mux.HandleFunc("GET /api/v1/backup-repositories/{id}/readiness", s.auth(s.backupReadiness))
	s.mux.HandleFunc("GET /api/v1/backup-repositories/{id}/archives", s.auth(s.backupArchives))
	s.mux.HandleFunc("GET /api/v1/backup-repositories/{id}/runs", s.auth(s.backupRuns))
	s.mux.HandleFunc("GET /api/v1/backup-policies", s.auth(s.backupPolicies))
	s.mux.HandleFunc("PUT /api/v1/backup-policies/{id}", s.auth(s.saveBackupPolicy))
	s.mux.HandleFunc("GET /api/v1/backups", s.auth(s.backupRuns))
	s.mux.HandleFunc("POST /api/v1/backups", s.auth(s.queueBackup))
	s.mux.HandleFunc("POST /api/v1/backups/{id}/reconciliations", s.auth(s.reconcileBackup))
	s.mux.HandleFunc("GET /api/v1/bootstrap", s.bootstrapStatus)
	s.mux.HandleFunc("POST /api/v1/bootstrap", s.bootstrap)
	s.mux.HandleFunc("POST /api/v1/sessions", s.login)
	s.mux.HandleFunc("GET /api/v1/session", s.auth(s.session))
	s.mux.HandleFunc("DELETE /api/v1/session", s.auth(s.logout))
	s.mux.HandleFunc("GET /api/v1/dashboard", s.auth(s.dashboard))
	s.mux.HandleFunc("GET /api/v1/engine/status", s.auth(s.engineStatus))
	s.mux.HandleFunc("GET /api/v1/storage", s.auth(s.storage))
	s.mux.HandleFunc("GET /api/v1/publications", s.auth(s.publications))
	s.mux.HandleFunc("GET /api/v1/containers", s.auth(s.containers))
	s.mux.HandleFunc("POST /api/v1/containers", s.auth(s.createContainer))
	s.mux.HandleFunc("GET /api/v1/containers/{id}/logs", s.auth(s.logs))
	s.mux.HandleFunc("GET /api/v1/containers/{id}/details", s.auth(s.containerDetails))
	s.mux.HandleFunc("POST /api/v1/containers/{id}/actions", s.auth(s.containerAction))
	s.mux.HandleFunc("GET /api/v1/images", s.auth(s.images))
	s.mux.HandleFunc("POST /api/v1/images/pulls", s.auth(s.pullImage))
	s.mux.HandleFunc("GET /api/v1/volumes", s.auth(s.volumes))
	s.mux.HandleFunc("POST /api/v1/volumes", s.auth(s.createVolume))
	s.mux.HandleFunc("GET /api/v1/networks", s.auth(s.networks))
	s.mux.HandleFunc("POST /api/v1/networks", s.auth(s.createNetwork))
	s.mux.HandleFunc("GET /api/v1/jobs", s.auth(s.jobs))
	s.mux.HandleFunc("GET /api/v1/jobs/{id}", s.auth(s.job))
	s.mux.HandleFunc("POST /api/v1/jobs/{id}/cancel", s.auth(s.cancelJob))
	s.mux.HandleFunc("GET /api/v1/audit-events", s.auth(s.auditEvents))
	s.mux.HandleFunc("GET /api/v1/users", s.auth(s.users))
	s.mux.HandleFunc("POST /api/v1/users", s.auth(s.createUser))
	s.mux.HandleFunc("GET /api/v1/projects", s.auth(s.projects))
	s.mux.HandleFunc("POST /api/v1/projects", s.auth(s.createProject))
	s.mux.HandleFunc("GET /api/v1/projects/{id}", s.auth(s.project))
	s.mux.HandleFunc("PATCH /api/v1/projects/{id}", s.auth(s.updateProject))
	s.mux.HandleFunc("DELETE /api/v1/projects/{id}", s.auth(s.deleteProject))
	s.mux.HandleFunc("GET /api/v1/projects/{id}/compose/revisions", s.auth(s.composeRevisions))
	s.mux.HandleFunc("GET /api/v1/projects/{id}/compose/revisions/{revision}", s.auth(s.composeDefinition))
	s.mux.HandleFunc("POST /api/v1/compose/preview", s.auth(s.composePreview))
	s.mux.HandleFunc("POST /api/v1/projects/{id}/compose/preview", s.auth(s.composePreview))
	s.mux.HandleFunc("POST /api/v1/projects/{id}/compose/deployments", s.auth(s.composeDeploy))
	s.mux.HandleFunc("/api/v1/fleet/{rest...}", s.auth(func(w http.ResponseWriter, r *http.Request, u domain.User, _ string) {
		if s.cfg.Fleet == nil {
			s.failure(w, r, 503, "FLEET_DISABLED", "Fleet management is not enabled on this host")
			return
		}
		s.cfg.Fleet.Management(w, r, u)
	}))
	s.mux.HandleFunc("GET /healthz", func(w http.ResponseWriter, r *http.Request) {
		if _, err := s.cfg.Store.Initialized(r.Context()); err != nil {
			s.fail(w, r, err)
			return
		}
		s.write(w, r, 200, map[string]string{"status": "ok", "version": Version}, nil)
	})
	s.mux.HandleFunc("/api/", func(w http.ResponseWriter, r *http.Request) {
		s.failure(w, r, 404, "RESOURCE_NOT_FOUND", "API endpoint was not found")
	})
	s.mux.HandleFunc("/", s.static)
}

type requestIDKey struct{}

func (s *Server) ServeHTTP(w http.ResponseWriter, r *http.Request) {
	started := time.Now()
	id := security.ID()
	r = r.WithContext(context.WithValue(r.Context(), requestIDKey{}, id))
	w.Header().Set("X-Request-ID", id)
	w.Header().Set("X-Content-Type-Options", "nosniff")
	w.Header().Set("Referrer-Policy", "no-referrer")
	w.Header().Set("X-Frame-Options", "DENY")
	w.Header().Set("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
	w.Header().Set("Content-Security-Policy", "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'")
	if r.TLS != nil {
		w.Header().Set("Strict-Transport-Security", "max-age=31536000")
	}
	rw := &statusWriter{ResponseWriter: w, status: 200}
	defer func() {
		if recovered := recover(); recovered != nil {
			s.cfg.Logger.Error("request panic", "service", "dotger-control", "requestId", id, "errorCode", "INTERNAL_ERROR")
			if !rw.wrote {
				s.failure(rw, r, 500, "INTERNAL_ERROR", "The request could not be completed")
			}
		}
		s.cfg.Logger.Info("request completed", "service", "dotger-control", "requestId", id, "method", r.Method, "path", r.URL.Path, "durationMs", time.Since(started).Milliseconds(), "status", rw.status)
	}()
	if !s.hosts[strings.ToLower(r.Host)] {
		s.failure(rw, r, 421, "INVALID_HOST", "Unrecognized management host")
		return
	}
	if r.TLS == nil {
		s.failure(rw, r, 400, "HTTPS_REQUIRED", "HTTPS is required")
		return
	}
	if len(r.URL.RawQuery) > 2048 {
		s.failure(rw, r, 400, "INVALID_INPUT", "Query is too long")
		return
	}
	r.Body = http.MaxBytesReader(rw, r.Body, 64<<10)
	s.mux.ServeHTTP(rw, r)
}

type statusWriter struct {
	http.ResponseWriter
	status int
	wrote  bool
}

func (w *statusWriter) WriteHeader(status int) {
	if !w.wrote {
		w.status = status
		w.wrote = true
		w.ResponseWriter.WriteHeader(status)
	}
}
func (w *statusWriter) Write(body []byte) (int, error) {
	if !w.wrote {
		w.WriteHeader(200)
	}
	return w.ResponseWriter.Write(body)
}

func (s *Server) write(w http.ResponseWriter, r *http.Request, status int, data any, meta map[string]any) {
	if meta == nil {
		meta = map[string]any{}
	}
	meta["requestId"], _ = r.Context().Value(requestIDKey{}).(string)
	w.Header().Set("Content-Type", "application/json; charset=utf-8")
	w.Header().Set("Cache-Control", "no-store")
	w.WriteHeader(status)
	if err := json.NewEncoder(w).Encode(envelope{Data: data, Meta: meta}); err != nil {
		s.cfg.Logger.Warn("response write failed", "service", "dotger-control", "errorCode", "RESPONSE_WRITE_FAILED")
	}
}
func (s *Server) failure(w http.ResponseWriter, r *http.Request, status int, code, message string) {
	id, _ := r.Context().Value(requestIDKey{}).(string)
	w.Header().Set("Content-Type", "application/json; charset=utf-8")
	w.Header().Set("Cache-Control", "no-store")
	w.WriteHeader(status)
	if err := json.NewEncoder(w).Encode(envelope{Error: &apiError{code, message}, Meta: map[string]any{"requestId": id}}); err != nil {
		s.cfg.Logger.Warn("error response write failed", "errorCode", "RESPONSE_WRITE_FAILED")
	}
}
func (s *Server) fail(w http.ResponseWriter, r *http.Request, err error) {
	switch {
	case errors.Is(err, maintenance.ErrActive):
		s.failure(w, r, 503, "MAINTENANCE_ACTIVE", "Runtime changes are closed for maintenance")
	case errors.Is(err, store.ErrNotFound):
		s.failure(w, r, 404, "RESOURCE_NOT_FOUND", "The resource was not found")
	case errors.Is(err, store.ErrConflict):
		s.failure(w, r, 409, "CONFLICT", "The request conflicts with the current state or idempotency key")
	case errors.Is(err, store.ErrForbidden):
		s.failure(w, r, 403, "FORBIDDEN", "This account is not allowed to perform this operation")
	default:
		var be *BrokerError
		if errors.As(err, &be) {
			s.failure(w, r, 503, be.Code, "The host operation is unavailable; inspect the job or host connection")
			return
		}
		s.cfg.Logger.Error("request failed", "service", "dotger-control", "errorCode", "INTERNAL_ERROR")
		s.failure(w, r, 500, "INTERNAL_ERROR", "The request could not be completed")
	}
}

func (s *Server) decode(w http.ResponseWriter, r *http.Request, out any) bool {
	content, _, err := mime.ParseMediaType(r.Header.Get("Content-Type"))
	if err != nil || content != "application/json" {
		s.failure(w, r, 415, "JSON_REQUIRED", "Use application/json")
		return false
	}
	decoder := json.NewDecoder(r.Body)
	decoder.DisallowUnknownFields()
	if err := decoder.Decode(out); err != nil {
		s.failure(w, r, 400, "INVALID_INPUT", "The JSON body is invalid or contains unsupported fields")
		return false
	}
	if err := decoder.Decode(new(any)); err != io.EOF {
		s.failure(w, r, 400, "INVALID_INPUT", "Provide one JSON object")
		return false
	}
	return true
}
func (s *Server) origin(w http.ResponseWriter, r *http.Request) bool {
	if !s.origins[strings.ToLower(r.Header.Get("Origin"))] {
		s.failure(w, r, 403, "INVALID_ORIGIN", "The request origin is not allowed")
		return false
	}
	return true
}

type authenticated func(http.ResponseWriter, *http.Request, domain.User, string)

func (s *Server) auth(next authenticated) http.HandlerFunc {
	return func(w http.ResponseWriter, r *http.Request) {
		cookie, err := r.Cookie(cookieName)
		if err != nil || len(cookie.Value) != 43 {
			s.failure(w, r, 401, "AUTHENTICATION_REQUIRED", "Sign in to continue")
			return
		}
		u, err := s.cfg.Store.Session(r.Context(), security.Digest(cookie.Value), time.Now().UTC())
		if err != nil {
			if errors.Is(err, store.ErrNotFound) {
				s.failure(w, r, 401, "AUTHENTICATION_REQUIRED", "Your session has expired; sign in again")
			} else {
				s.fail(w, r, err)
			}
			return
		}
		if r.Method != "GET" && r.Method != "HEAD" {
			if !s.origin(w, r) {
				return
			}
			if !security.Equal(r.Header.Get("X-CSRF-Token"), security.CSRF(cookie.Value)) {
				s.failure(w, r, 403, "INVALID_CSRF", "Refresh the session before submitting this request")
				return
			}
		}
		next(w, r, u, cookie.Value)
	}
}
func (s *Server) admin(w http.ResponseWriter, r *http.Request, u domain.User) bool {
	if !domain.CanAdmin(u.Role) {
		s.failure(w, r, 403, "FORBIDDEN", "Administrator permission is required")
		return false
	}
	return true
}
func (s *Server) operator(w http.ResponseWriter, r *http.Request, u domain.User) bool {
	if !domain.CanOperate(u.Role) {
		s.failure(w, r, 403, "FORBIDDEN", "Operator permission is required")
		return false
	}
	return true
}

func pagination(r *http.Request) (int, int, error) {
	return parsePage(r.URL.Query(), 100)
}
func parsePage(q url.Values, defaultLimit int) (int, int, error) {
	limit, offset := defaultLimit, 0
	var err error
	for key := range q {
		if key != "limit" && key != "offset" {
			return 0, 0, errors.New("unsupported pagination field")
		}
	}
	if value := q.Get("limit"); value != "" {
		limit, err = strconv.Atoi(value)
		if err != nil {
			return 0, 0, err
		}
	}
	if value := q.Get("offset"); value != "" {
		offset, err = strconv.Atoi(value)
		if err != nil {
			return 0, 0, err
		}
	}
	if limit < 1 || limit > 500 || offset < 0 || offset > 1000000 {
		return 0, 0, errors.New("invalid pagination")
	}
	return limit, offset, nil
}
func (s *Server) page(w http.ResponseWriter, r *http.Request) (int, int, bool) {
	limit, offset, err := pagination(r)
	if err != nil {
		s.failure(w, r, 400, "INVALID_INPUT", "Use limit 1-500 and offset 0-1000000")
		return 0, 0, false
	}
	return limit, offset, true
}

func (s *Server) static(w http.ResponseWriter, r *http.Request) {
	if r.Method != "GET" && r.Method != "HEAD" {
		s.failure(w, r, 405, "METHOD_NOT_ALLOWED", "Use GET or HEAD")
		return
	}
	if strings.HasPrefix(r.URL.Path, "/api") || strings.Contains(strings.ToLower(r.URL.RawPath), "%2e") || strings.Contains(strings.ToLower(r.URL.RawPath), "%2f") || strings.Contains(r.URL.Path, "\\") {
		s.failure(w, r, 404, "RESOURCE_NOT_FOUND", "The resource was not found")
		return
	}
	root, err := filepath.Abs(s.cfg.WebDir)
	if err != nil {
		s.fail(w, r, err)
		return
	}
	candidate := filepath.Join(root, filepath.FromSlash(strings.TrimPrefix(r.URL.Path, "/")))
	for _, part := range strings.Split(r.URL.Path, "/") {
		if strings.HasPrefix(part, ".") {
			s.failure(w, r, 404, "RESOURCE_NOT_FOUND", "The resource was not found")
			return
		}
	}
	info, err := os.Stat(candidate)
	if err != nil || info.IsDir() {
		if filepath.Ext(r.URL.Path) != "" && r.URL.Path != "/" {
			s.failure(w, r, 404, "RESOURCE_NOT_FOUND", "The resource was not found")
			return
		}
		candidate = filepath.Join(root, "index.html")
	}
	realPath, err := filepath.EvalSymlinks(candidate)
	if err != nil {
		s.failure(w, r, 503, "WEB_NOT_BUILT", "Build the management web application before starting the service")
		return
	}
	realRoot, err := filepath.EvalSymlinks(root)
	if err != nil {
		s.fail(w, r, err)
		return
	}
	relative, err := filepath.Rel(realRoot, realPath)
	if err != nil || relative == ".." || strings.HasPrefix(relative, ".."+string(filepath.Separator)) {
		s.failure(w, r, 404, "RESOURCE_NOT_FOUND", "The resource was not found")
		return
	}
	if strings.HasPrefix(r.URL.Path, "/assets/") {
		w.Header().Set("Cache-Control", "public, max-age=31536000, immutable")
	} else {
		w.Header().Set("Cache-Control", "no-store")
	}
	http.ServeFile(w, r, realPath)
}

type limitEntry struct {
	since time.Time
	count int
}
type rateLimiter struct {
	mu      sync.Mutex
	entries map[string]limitEntry
	global  limitEntry
}

func (l *rateLimiter) allow(ip string, now time.Time) bool {
	l.mu.Lock()
	defer l.mu.Unlock()
	if l.entries == nil {
		l.entries = map[string]limitEntry{}
	}
	if now.Sub(l.global.since) >= time.Minute {
		l.global = limitEntry{since: now}
	}
	entry := l.entries[ip]
	if now.Sub(entry.since) >= time.Minute {
		entry = limitEntry{since: now}
	}
	if entry.count >= 10 || l.global.count >= 60 {
		return false
	}
	entry.count++
	l.global.count++
	l.entries[ip] = entry
	if len(l.entries) > 4096 {
		for key, value := range l.entries {
			if now.Sub(value.since) >= time.Minute {
				delete(l.entries, key)
			}
		}
	}
	return true
}
func (s *Server) authLimit(w http.ResponseWriter, r *http.Request) bool {
	ip, _, err := net.SplitHostPort(r.RemoteAddr)
	if err != nil {
		ip = r.RemoteAddr
	}
	if !s.limits.allow(ip, time.Now()) {
		w.Header().Set("Retry-After", "60")
		s.failure(w, r, 429, "RATE_LIMITED", "Wait before trying again")
		return false
	}
	select {
	case s.hashSlots <- struct{}{}:
		return true
	default:
		w.Header().Set("Retry-After", "2")
		s.failure(w, r, 429, "RATE_LIMITED", "Authentication is busy; try again shortly")
		return false
	}
}
