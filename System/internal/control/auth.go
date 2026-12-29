package control

import (
	"errors"
	"net/http"
	"os"
	"strings"
	"time"

	"dotger.local/os/internal/domain"
	"dotger.local/os/internal/security"
	"dotger.local/os/internal/store"
)

func (s *Server) bootstrapStatus(w http.ResponseWriter, r *http.Request) {
	ready, err := s.cfg.Store.Initialized(r.Context())
	if err != nil {
		s.fail(w, r, err)
		return
	}
	s.write(w, r, 200, map[string]any{"initialized": ready, "version": Version, "pairingRequired": !ready}, nil)
}
func setSessionCookie(w http.ResponseWriter, token string) {
	http.SetCookie(w, &http.Cookie{Name: cookieName, Value: token, Path: "/", Secure: true, HttpOnly: true, SameSite: http.SameSiteStrictMode, MaxAge: 12 * 60 * 60})
}
func (s *Server) bootstrap(w http.ResponseWriter, r *http.Request) {
	if !s.origin(w, r) || !s.authLimit(w, r) {
		return
	}
	defer func() { <-s.hashSlots }()
	var input struct {
		Username     string `json:"username"`
		Password     string `json:"password"`
		PairingToken string `json:"pairingToken"`
	}
	if !s.decode(w, r, &input) {
		return
	}
	input.Username = strings.ToLower(strings.TrimSpace(input.Username))
	ready, err := s.cfg.Store.Initialized(r.Context())
	if err != nil {
		s.fail(w, r, err)
		return
	}
	if ready {
		s.failure(w, r, 409, "ALREADY_INITIALIZED", "This installation already has an owner")
		return
	}
	if !usernamePattern.MatchString(input.Username) || security.ValidatePassword(input.Password) != nil {
		s.failure(w, r, 400, "INVALID_INPUT", "Use a 3-64 character lowercase username and a password of 12-1024 bytes")
		return
	}
	if !s.cfg.Store.PairingValid(r.Context(), security.Digest(input.PairingToken), time.Now().UTC()) {
		s.failure(w, r, 403, "INVALID_PAIRING_TOKEN", "The console pairing token is invalid or expired")
		return
	}
	hash, err := security.HashPassword(input.Password)
	if err != nil {
		s.fail(w, r, err)
		return
	}
	token, err := security.RandomToken()
	if err != nil {
		s.fail(w, r, err)
		return
	}
	u, err := s.cfg.Store.Bootstrap(r.Context(), input.Username, hash, security.Digest(input.PairingToken), security.Digest(token), time.Now().UTC())
	if errors.Is(err, store.ErrPairing) {
		s.failure(w, r, 403, "INVALID_PAIRING_TOKEN", "The console pairing token is invalid or expired")
		return
	}
	if err != nil {
		s.fail(w, r, err)
		return
	}
	if s.cfg.PairingFile != "" {
		if err := os.Remove(s.cfg.PairingFile); err != nil && !os.IsNotExist(err) {
			s.cfg.Logger.Warn("used pairing file could not be removed", "service", "dotger-control", "errorCode", "PAIRING_FILE_REMOVE_FAILED")
		}
	}
	setSessionCookie(w, token)
	s.write(w, r, 201, map[string]any{"user": u, "csrfToken": security.CSRF(token)}, nil)
}
func (s *Server) login(w http.ResponseWriter, r *http.Request) {
	if !s.origin(w, r) || !s.authLimit(w, r) {
		return
	}
	defer func() { <-s.hashSlots }()
	var input struct {
		Username string `json:"username"`
		Password string `json:"password"`
	}
	if !s.decode(w, r, &input) {
		return
	}
	if len(input.Username) > 64 || len(input.Password) > 1024 {
		s.failure(w, r, 401, "INVALID_CREDENTIALS", "The username or password is incorrect")
		return
	}
	u, hash, err := s.cfg.Store.Credentials(r.Context(), strings.ToLower(strings.TrimSpace(input.Username)))
	if err != nil && !errors.Is(err, store.ErrNotFound) {
		s.fail(w, r, err)
		return
	}
	missing := errors.Is(err, store.ErrNotFound)
	if missing {
		hash = s.dummyHash
	}
	valid := security.VerifyPassword(hash, input.Password)
	if !valid || missing {
		if err := s.cfg.Store.Audit(r.Context(), "anonymous", "session.login", "", "failed", time.Now().UTC()); err != nil {
			s.cfg.Logger.Error("authentication audit failed", "errorCode", "AUDIT_WRITE_FAILED")
		}
		s.failure(w, r, 401, "INVALID_CREDENTIALS", "The username or password is incorrect")
		return
	}
	token, err := security.RandomToken()
	if err != nil {
		s.fail(w, r, err)
		return
	}
	if err := s.cfg.Store.CreateSession(r.Context(), security.Digest(token), u.ID, time.Now().UTC()); err != nil {
		s.fail(w, r, err)
		return
	}
	setSessionCookie(w, token)
	s.write(w, r, 201, map[string]any{"user": u, "csrfToken": security.CSRF(token)}, nil)
}
func (s *Server) session(w http.ResponseWriter, r *http.Request, u domain.User, token string) {
	s.write(w, r, 200, map[string]any{"user": u, "csrfToken": security.CSRF(token)}, nil)
}
func (s *Server) logout(w http.ResponseWriter, r *http.Request, u domain.User, token string) {
	if err := s.cfg.Store.DeleteSession(r.Context(), security.Digest(token), u.ID, time.Now().UTC()); err != nil {
		s.fail(w, r, err)
		return
	}
	http.SetCookie(w, &http.Cookie{Name: cookieName, Value: "", Path: "/", Secure: true, HttpOnly: true, SameSite: http.SameSiteStrictMode, MaxAge: -1})
	s.write(w, r, 200, map[string]bool{"signedOut": true}, nil)
}
func (s *Server) users(w http.ResponseWriter, r *http.Request, u domain.User, _ string) {
	if !s.admin(w, r, u) {
		return
	}
	limit, offset, search, ok := s.listQuery(w, r, 500)
	if !ok {
		return
	}
	items, err := s.cfg.Store.SearchUsers(r.Context(), limit+1, offset, search)
	if err != nil {
		s.fail(w, r, err)
		return
	}
	writeList(s, w, r, items, limit, offset)
}
func (s *Server) createUser(w http.ResponseWriter, r *http.Request, u domain.User, _ string) {
	if !s.admin(w, r, u) || !s.authLimit(w, r) {
		return
	}
	defer func() { <-s.hashSlots }()
	var input struct {
		Username string      `json:"username"`
		Password string      `json:"password"`
		Role     domain.Role `json:"role"`
	}
	if !s.decode(w, r, &input) {
		return
	}
	input.Username = strings.ToLower(strings.TrimSpace(input.Username))
	if !usernamePattern.MatchString(input.Username) || security.ValidatePassword(input.Password) != nil || !domain.ValidRole(input.Role) || input.Role == domain.Owner {
		s.failure(w, r, 400, "INVALID_INPUT", "Provide a valid username, password and admin/operator/viewer role")
		return
	}
	if u.Role == domain.Admin && input.Role == domain.Admin {
		s.fail(w, r, store.ErrForbidden)
		return
	}
	hash, err := security.HashPassword(input.Password)
	if err != nil {
		s.fail(w, r, err)
		return
	}
	created, err := s.cfg.Store.CreateUser(r.Context(), u, input.Username, hash, input.Role, time.Now().UTC())
	if err != nil {
		s.fail(w, r, err)
		return
	}
	s.write(w, r, 201, created, nil)
}
