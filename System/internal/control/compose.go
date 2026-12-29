package control

import (
	"context"
	"encoding/json"
	"errors"
	"math"
	"net/http"
	"time"

	"dotger.local/os/internal/compose"
	"dotger.local/os/internal/domain"
	"dotger.local/os/internal/security"
	"dotger.local/os/internal/store"
)

func (s *Server) composeSource(ctx context.Context, u domain.User, project, revision string) (store.ComposeRevision, []byte, error) {
	v, err := s.cfg.Store.ComposeRevision(ctx, u, project, revision)
	if err != nil {
		return v, nil, err
	}
	plain, err := s.cfg.Vault.Decrypt(v.Definition, "compose:"+v.ID)
	if err != nil {
		return v, nil, err
	}
	if security.Digest(string(plain)) != v.DefinitionHash {
		return v, nil, errors.New("Compose definition does not match revision")
	}
	return v, plain, nil
}

func (s *Server) composeRevisions(w http.ResponseWriter, r *http.Request, u domain.User, _ string) {
	limit, offset, ok := s.page(w, r)
	if !ok {
		return
	}
	items, err := s.cfg.Store.ComposeRevisions(r.Context(), u, r.PathValue("id"), limit, offset)
	if err != nil {
		s.fail(w, r, err)
		return
	}
	s.write(w, r, 200, items, map[string]any{"limit": limit, "offset": offset})
}
func (s *Server) composeDefinition(w http.ResponseWriter, r *http.Request, u domain.User, _ string) {
	if !s.admin(w, r, u) {
		return
	}
	project, revision := r.PathValue("id"), r.PathValue("revision")
	if revision == "last-applied" {
		applied, err := s.cfg.Store.LastAppliedCompose(r.Context(), u, project, math.MaxInt64)
		if err != nil {
			s.fail(w, r, err)
			return
		}
		if applied == nil {
			s.failure(w, r, 404, "COMPOSE_NOT_APPLIED", "No successful deployment is recorded")
			return
		}
		revision = applied.ID
	}
	v, plain, err := s.composeSource(r.Context(), u, project, revision)
	if err != nil {
		s.fail(w, r, err)
		return
	}
	s.write(w, r, 200, map[string]any{"revision": v, "definition": json.RawMessage(plain)}, nil)
}
func (s *Server) composeDeploy(w http.ResponseWriter, r *http.Request, u domain.User, _ string) {
	if !s.admin(w, r, u) {
		return
	}
	project := r.PathValue("id")
	if !compose.ProjectID.MatchString(project) {
		s.failure(w, r, 400, "INVALID_INPUT", "Invalid project identifier")
		return
	}
	if _, err := s.cfg.Store.Project(r.Context(), u, project); err != nil {
		s.fail(w, r, err)
		return
	}
	key := r.Header.Get("Idempotency-Key")
	if !keyPattern.MatchString(key) {
		s.failure(w, r, 400, "IDEMPOTENCY_KEY_REQUIRED", "Provide an 8-128 character Idempotency-Key")
		return
	}
	var input struct {
		Definition       json.RawMessage `json:"definition"`
		ExpectedSequence int64           `json:"expectedSequence"`
		ReviewedHash     *string         `json:"reviewedHash"`
		Action           string          `json:"action"`
	}
	if !s.decode(w, r, &input) {
		return
	}
	if input.ExpectedSequence < 0 || (input.Action != "apply" && input.Action != "stop") {
		s.failure(w, r, 400, "INVALID_INPUT", "Use apply/stop and the current nonnegative sequence")
		return
	}
	model, definition, err := s.parseComposeDocument(input.Definition)
	if err != nil {
		s.failure(w, r, 400, "COMPOSE_POLICY_DENIED", err.Error())
		return
	}
	if input.ReviewedHash == nil && (input.Definition[0] == '"' || model.PublishesPrivatePort()) {
		s.failure(w, r, 400, "COMPOSE_REVIEW_REQUIRED", "Review YAML and private port bindings before submitting the deployment")
		return
	}
	digest := security.Digest(string(definition))
	if input.ReviewedHash != nil && *input.ReviewedHash != digest {
		s.failure(w, r, 409, "COMPOSE_REVIEW_CHANGED", "The reviewed configuration has changed")
		return
	}
	operation := "compose." + input.Action
	id, revisionID := security.ID(), security.ID()
	payload, err := json.Marshal(compose.Operation{ProjectID: project, Definition: definition})
	if err != nil {
		s.fail(w, r, err)
		return
	}
	encrypted, err := s.cfg.Vault.Encrypt(payload, id)
	if err != nil {
		s.fail(w, r, err)
		return
	}
	stored, err := s.cfg.Vault.Encrypt(definition, "compose:"+revisionID)
	if err != nil {
		s.fail(w, r, err)
		return
	}
	v := store.ComposeRevision{ID: revisionID, ProjectID: project, Definition: stored, DefinitionHash: digest, Operation: operation}
	requestHash := security.Digest(operation + "\n" + project + "\n" + string(definition) + "\n" + jsonNumber(input.ExpectedSequence))
	v, job, created, err := s.cfg.Store.QueueCompose(r.Context(), u, v, domain.Job{ID: id, Operation: operation, TargetID: project, Payload: encrypted}, input.ExpectedSequence, key, requestHash, time.Now().UTC())
	if err != nil {
		s.fail(w, r, err)
		return
	}
	s.write(w, r, 202, map[string]any{"revision": v, "job": job}, map[string]any{"created": created})
}
func jsonNumber(n int64) string { raw, _ := json.Marshal(n); return string(raw) }
