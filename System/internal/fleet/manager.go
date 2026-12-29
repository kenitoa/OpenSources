package fleet

import (
	"context"
	"encoding/json"
	"errors"
	"io"
	"mime"
	"net"
	"net/http"
	"strings"
	"sync"
	"time"

	"dotger.local/os/internal/domain"
	"dotger.local/os/internal/maintenance"
)

type attempt struct {
	since time.Time
	count int
}
type Manager struct {
	DeploymentConfigured bool
	ActorResolver        func(context.Context, string) (domain.User, error)
	Store                *Store
	Authority            *Authority
	mu                   sync.Mutex
	attempts             map[string]attempt
	enrollSlots          chan struct{}
}

func NewManager(store *Store, authority *Authority) *Manager {
	return &Manager{Store: store, Authority: authority, attempts: map[string]attempt{}, enrollSlots: make(chan struct{}, 4)}
}
func response(w http.ResponseWriter, status int, data any, code string) {
	w.Header().Set("Content-Type", "application/json; charset=utf-8")
	w.Header().Set("Cache-Control", "no-store")
	w.Header().Set("X-Content-Type-Options", "nosniff")
	var problem any
	if code != "" {
		problem = map[string]string{"code": code, "message": strings.ReplaceAll(code, "_", " ")}
	}
	w.WriteHeader(status)
	_ = json.NewEncoder(w).Encode(map[string]any{"data": data, "error": problem, "meta": map[string]any{}})
}
func failure(w http.ResponseWriter, err error) {
	status, code := 500, "FLEET_INTERNAL_ERROR"
	switch {
	case errors.Is(err, maintenance.ErrActive):
		status, code = 503, "MAINTENANCE_ACTIVE"
	case errors.Is(err, ErrInvalid):
		status, code = 400, "INVALID_INPUT"
	case errors.Is(err, ErrForbidden):
		status, code = 403, "FORBIDDEN"
	case errors.Is(err, ErrNotFound):
		status, code = 404, "RESOURCE_NOT_FOUND"
	case errors.Is(err, ErrConflict):
		status, code = 409, "RESOURCE_CONFLICT"
	case errors.Is(err, ErrPairing):
		status, code = 403, "PAIRING_INVALID"
	case errors.Is(err, ErrOffline):
		status, code = 409, "DEVICE_OFFLINE_OR_QUARANTINED"
	}
	response(w, status, nil, code)
}
func decode(w http.ResponseWriter, r *http.Request, out any, limit int64) bool {
	media, _, err := mime.ParseMediaType(r.Header.Get("Content-Type"))
	if err != nil || media != "application/json" {
		failure(w, ErrInvalid)
		return false
	}
	r.Body = http.MaxBytesReader(w, r.Body, limit)
	dec := json.NewDecoder(r.Body)
	dec.DisallowUnknownFields()
	if dec.Decode(out) != nil || dec.Decode(new(any)) != io.EOF {
		failure(w, ErrInvalid)
		return false
	}
	return true
}

// Management must be called only after the host control server has validated
// its session, Host, Origin and (for unsafe methods) CSRF token. Actor is the
// database identity from that session, never an HTTP-supplied role or user ID.
func (m *Manager) Management(w http.ResponseWriter, r *http.Request, actor domain.User) {
	if m == nil || m.Store == nil {
		response(w, 503, nil, "FLEET_DISABLED")
		return
	}
	if actor.ID == "" || !domain.ValidRole(actor.Role) {
		failure(w, ErrForbidden)
		return
	}
	if r.URL.RawPath != "" || strings.Contains(r.URL.Path, "\\") || len(r.URL.RawQuery) > 1024 {
		failure(w, ErrInvalid)
		return
	}
	now := time.Now().UTC()
	path := strings.TrimPrefix(r.URL.Path, "/api/v1/fleet/")
	parts := strings.Split(path, "/")
	ctx := r.Context()
	if m.operations(w, r, actor, path, parts, now) {
		return
	}
	switch {
	case r.Method == "GET" && path == "devices":
		v, err := m.Store.Devices(ctx, actor, now)
		if err != nil {
			failure(w, err)
			return
		}
		response(w, 200, v, "")
	case r.Method == "POST" && path == "pairings":
		var in PairingInput
		if !decode(w, r, &in, 16<<10) {
			return
		}
		v, err := m.Store.IssuePairing(ctx, actor, in, now)
		if err != nil {
			failure(w, err)
			return
		}
		response(w, 201, v, "")
	case r.Method == "GET" && path == "grants":
		v, err := m.Store.Grants(ctx, actor)
		if err != nil {
			failure(w, err)
			return
		}
		response(w, 200, v, "")
	case r.Method == "POST" && path == "grants":
		var in Grant
		if !decode(w, r, &in, 16<<10) {
			return
		}
		if err := m.Store.SetGrant(ctx, actor, in, now); err != nil {
			failure(w, err)
			return
		}
		response(w, 200, map[string]bool{"updated": true}, "")
	case r.Method == "GET" && path == "commands":
		if len(r.URL.Query()) != 1 {
			failure(w, ErrInvalid)
			return
		}
		v, err := m.Store.Commands(ctx, actor, r.URL.Query().Get("deviceId"), now)
		if err != nil {
			failure(w, err)
			return
		}
		response(w, 200, v, "")
	case r.Method == "POST" && len(parts) == 3 && parts[0] == "devices" && parts[2] == "commands":
		var in CommandInput
		if !decode(w, r, &in, 16<<10) {
			return
		}
		if IsDeployment(in.Operation) && !m.DeploymentConfigured {
			failure(w, ErrForbidden)
			return
		}
		v, err := m.Store.Enqueue(ctx, actor, parts[1], in, now)
		if err != nil {
			failure(w, err)
			return
		}
		response(w, 202, v, "")
	case r.Method == "POST" && len(parts) == 3 && parts[0] == "devices" && parts[2] == "revoke":
		var in struct{}
		if !decode(w, r, &in, 1024) {
			return
		}
		if err := m.Store.Revoke(ctx, actor, parts[1], now); err != nil {
			failure(w, err)
			return
		}
		response(w, 200, map[string]bool{"revoked": true}, "")
	case r.Method == "POST" && len(parts) == 3 && parts[0] == "commands" && parts[2] == "resolution":
		var in struct {
			State    string `json:"state"`
			Evidence string `json:"evidence"`
		}
		if !decode(w, r, &in, 4096) {
			return
		}
		if err := m.Store.Resolve(ctx, actor, parts[1], in.State, in.Evidence, now); err != nil {
			failure(w, err)
			return
		}
		response(w, 200, map[string]bool{"resolved": true}, "")
	case r.Method == "GET" && path == "audit-events":
		v, err := m.Store.Audit(ctx, actor)
		if err != nil {
			failure(w, err)
			return
		}
		response(w, 200, v, "")
	default:
		response(w, 404, nil, "RESOURCE_NOT_FOUND")
	}
}
func (m *Manager) allowEnrollment(r *http.Request, now time.Time) bool {
	ip, _, err := net.SplitHostPort(r.RemoteAddr)
	if err != nil {
		ip = r.RemoteAddr
	}
	m.mu.Lock()
	defer m.mu.Unlock()
	for key, value := range m.attempts {
		if now.Sub(value.since) > time.Minute {
			delete(m.attempts, key)
		}
	}
	if len(m.attempts) >= 1000 {
		return false
	}
	v := m.attempts[ip]
	if v.since.IsZero() {
		v.since = now
	}
	v.count++
	m.attempts[ip] = v
	return v.count <= 10
}
func (m *Manager) DeviceHandler() http.Handler {
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if m == nil || m.Store == nil || m.Authority == nil {
			response(w, 503, nil, "FLEET_DISABLED")
			return
		}
		if r.TLS == nil {
			response(w, 400, nil, "HTTPS_REQUIRED")
			return
		}
		if r.Header.Get("Origin") != "" || r.URL.RawQuery != "" || r.URL.RawPath != "" || strings.Contains(r.URL.Path, "\\") {
			failure(w, ErrInvalid)
			return
		}
		now := time.Now().UTC()
		if r.Method == "GET" && r.URL.Path == "/healthz" {
			response(w, 200, map[string]string{"status": "ready", "service": "dotger-fleet"}, "")
			return
		}
		if r.Method == "POST" && r.URL.Path == "/fleet/v1/enroll" {
			if !m.allowEnrollment(r, now) {
				response(w, 429, nil, "RATE_LIMITED")
				return
			}
			select {
			case m.enrollSlots <- struct{}{}:
				defer func() { <-m.enrollSlots }()
			default:
				response(w, 429, nil, "RATE_LIMITED")
				return
			}
			var in Enrollment
			if !decode(w, r, &in, 24<<10) {
				return
			}
			if !idPattern.MatchString(in.DeviceID) || len(in.Token) != 43 || !versionPattern.MatchString(in.AgentVersion) {
				failure(w, ErrPairing)
				return
			}
			csr, spki, err := parseCSR(in.CSR)
			if err != nil {
				failure(w, err)
				return
			}
			expires := now.Add(CertificateLifetime)
			der, generation, err := m.Store.completeEnrollment(r.Context(), in, spki, expires, now, func(g int64) ([]byte, error) { return m.Authority.issue(in.DeviceID, g, csr, now) })
			if err != nil {
				failure(w, err)
				return
			}
			response(w, 201, Identity{in.DeviceID, generation, certificatePEM(der), m.Authority.pem, expires}, "")
			return
		}
		if len(r.TLS.PeerCertificates) == 0 || len(r.TLS.VerifiedChains) == 0 {
			failure(w, ErrForbidden)
			return
		}
		cert := r.TLS.PeerCertificates[0]
		id, generation, err := identityFromCertificate(cert)
		if err != nil {
			failure(w, err)
			return
		}
		chain := r.TLS.VerifiedChains[0]
		if len(chain) < 2 || certificateDigest(chain[len(chain)-1].Raw) != certificateDigest(m.Authority.certificate.Raw) {
			failure(w, ErrForbidden)
			return
		}
		if err = m.Store.authenticate(r.Context(), id, generation, certificateDigest(cert.Raw), now); err != nil {
			failure(w, err)
			return
		}
		switch {
		case r.Method == "GET" && r.URL.Path == "/fleet/v1/deployment-watches":
			v, e := m.Store.DeploymentWatches(r.Context(), id, generation)
			if e != nil {
				failure(w, e)
				return
			}
			response(w, 200, v, "")
		case r.Method == "POST" && r.URL.Path == "/fleet/v1/heartbeat":
			var in Heartbeat
			if !decode(w, r, &in, 512<<10) {
				return
			}
			if err = m.Store.Heartbeat(r.Context(), id, generation, in, now); err != nil {
				failure(w, err)
				return
			}
			response(w, 200, map[string]bool{"accepted": true}, "")
		case r.Method == "POST" && r.URL.Path == "/fleet/v1/commands/claims":
			var input struct{}
			if !decode(w, r, &input, 1024) {
				return
			}
			v, err := m.Store.Claim(r.Context(), id, generation, now)
			if errors.Is(err, ErrNotFound) {
				response(w, 200, nil, "")
				return
			}
			if err != nil {
				failure(w, err)
				return
			}
			if IsDeployment(v.Operation) {
				v, err = m.authorizeDeployment(r.Context(), v, now)
				if err != nil {
					failure(w, err)
					return
				}
			}
			response(w, 200, v, "")
		case r.Method == "POST" && strings.HasPrefix(r.URL.Path, "/fleet/v1/commands/") && strings.HasSuffix(r.URL.Path, "/observations"):
			commandID := strings.TrimSuffix(strings.TrimPrefix(r.URL.Path, "/fleet/v1/commands/"), "/observations")
			var in Result
			if !decode(w, r, &in, 4096) {
				return
			}
			if err = m.Store.ObserveDeployment(r.Context(), id, generation, commandID, in, now); err != nil {
				failure(w, err)
				return
			}
			response(w, 200, map[string]bool{"accepted": true}, "")
		case r.Method == "POST" && strings.HasPrefix(r.URL.Path, "/fleet/v1/commands/") && strings.HasSuffix(r.URL.Path, "/result"):
			commandID := strings.TrimSuffix(strings.TrimPrefix(r.URL.Path, "/fleet/v1/commands/"), "/result")
			var in Result
			if !decode(w, r, &in, 4096) {
				return
			}
			if err = m.Store.Complete(r.Context(), id, generation, commandID, in, now); err != nil {
				failure(w, err)
				return
			}
			response(w, 200, map[string]bool{"accepted": true}, "")
		case r.Method == "POST" && r.URL.Path == "/fleet/v1/identity/renew":
			var in struct {
				CSR string `json:"csr"`
			}
			if !decode(w, r, &in, 24<<10) {
				return
			}
			csr, _, err := parseCSR(in.CSR)
			if err != nil {
				failure(w, err)
				return
			}
			v, err := m.Store.renew(r.Context(), id, generation, csr, m.Authority, now)
			if err != nil {
				failure(w, err)
				return
			}
			response(w, 200, v, "")
		default:
			response(w, 404, nil, "RESOURCE_NOT_FOUND")
		}
	})
}
