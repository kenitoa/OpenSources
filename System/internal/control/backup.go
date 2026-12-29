package control

import (
	"context"
	"encoding/json"
	"net/http"
	"strings"
	"time"

	"dotger.local/os/internal/backup"
	"dotger.local/os/internal/domain"
	"dotger.local/os/internal/maintenance"
	"dotger.local/os/internal/security"
	"dotger.local/os/internal/store"
)

func (s *Server) backupEnabled(w http.ResponseWriter, r *http.Request, u domain.User) bool {
	if !s.admin(w, r, u) {
		return false
	}
	if s.cfg.Backup == nil {
		s.failure(w, r, 503, "BACKUP_DISABLED", "Backup repositories are not configured on this host")
		return false
	}
	return true
}

func (s *Server) reconcileBackup(w http.ResponseWriter, r *http.Request, u domain.User, _ string) {
	release, err := maintenance.Acquire()
	if err != nil {
		s.fail(w, r, err)
		return
	}
	defer release()
	if !s.backupEnabled(w, r, u) {
		return
	}
	if u.Role != domain.Owner {
		s.failure(w, r, 403, "FORBIDDEN", "Owner permission is required for outcome reconciliation")
		return
	}
	var input struct {
		Outcome  string `json:"outcome,omitempty"`
		Archive  string `json:"archive"`
		Reviewed bool   `json:"reviewed"`
		Reason   string `json:"reason"`
	}
	if !s.decode(w, r, &input) {
		return
	}
	if !input.Reviewed || len(strings.TrimSpace(input.Reason)) < 10 || len(input.Reason) > 256 {
		s.failure(w, r, 400, "INVALID_INPUT", "Review the durable evidence and provide a 10..256 byte reason")
		return
	}
	if input.Outcome == "" {
		input.Outcome = "succeeded"
	}
	if input.Outcome != "succeeded" && input.Outcome != "failed" {
		s.failure(w, r, 400, "INVALID_INPUT", "Use a verified success or reviewed failure outcome")
		return
	}
	j, err := s.cfg.Store.Job(r.Context(), u, r.PathValue("id"))
	if err != nil {
		s.fail(w, r, err)
		return
	}
	if j.State != "needs_attention" || !strings.HasPrefix(j.Operation, "backup.") {
		s.failure(w, r, 409, "CONFLICT", "Only an unresolved backup operation can be reconciled")
		return
	}
	plain, err := s.cfg.Vault.Decrypt(j.Payload, j.ID)
	if err != nil {
		s.fail(w, r, err)
		return
	}
	var q backup.Request
	if json.Unmarshal(plain, &q) != nil || q.RunID != j.ID || j.Operation != "backup."+q.Action || j.TargetID != q.RepositoryID {
		s.failure(w, r, 409, "BACKUP_EVIDENCE_MISMATCH", "Original backup request cannot be authenticated")
		return
	}
	ctx, cancel := context.WithTimeout(r.Context(), 4*time.Minute)
	defer cancel()
	var evidence backup.Evidence
	if input.Outcome == "failed" {
		evidence, err = s.cfg.Backup.ReviewFailure(q)
	} else {
		evidence, err = s.cfg.Backup.Reconcile(ctx, q, input.Archive)
	}
	if err != nil {
		s.failure(w, r, 409, "BACKUP_EVIDENCE_MISMATCH", "Durable output does not establish this operation's result; preserve it for diagnosis")
		return
	}
	raw, err := json.Marshal(evidence)
	if err != nil {
		s.fail(w, r, err)
		return
	}
	if err = s.cfg.Store.ReconcileBackup(r.Context(), u, j.ID, j.Fence, input.Outcome, raw, security.Digest(input.Reason), time.Now().UTC()); err != nil {
		s.fail(w, r, err)
		return
	}
	s.write(w, r, 200, evidence, nil)
}
func (s *Server) backupRepositories(w http.ResponseWriter, r *http.Request, u domain.User, _ string) {
	if !s.backupEnabled(w, r, u) {
		return
	}
	s.write(w, r, 200, s.cfg.Backup.Repositories(), nil)
}

func (s *Server) backupReadiness(w http.ResponseWriter, r *http.Request, u domain.User, _ string) {
	if !s.backupEnabled(w, r, u) {
		return
	}
	if r.URL.RawQuery != "" {
		s.failure(w, r, 400, "INVALID_INPUT", "Only a registered repository ID is accepted")
		return
	}
	readiness, ok := s.cfg.Backup.Readiness(r.PathValue("id"))
	if !ok {
		s.failure(w, r, 404, "RESOURCE_NOT_FOUND", "Backup repository is not registered")
		return
	}
	s.write(w, r, 200, readiness, nil)
}

func (s *Server) backupArchives(w http.ResponseWriter, r *http.Request, u domain.User, _ string) {
	if !s.backupEnabled(w, r, u) {
		return
	}
	if !s.cfg.Backup.Has(r.PathValue("id")) {
		s.failure(w, r, 404, "RESOURCE_NOT_FOUND", "Backup repository is not registered")
		return
	}
	items, err := s.cfg.Backup.Archives(r.PathValue("id"))
	if err != nil {
		s.failure(w, r, 409, "BACKUP_INVENTORY_UNAVAILABLE", "Repository inventory cannot be read; review local repository state")
		return
	}
	s.write(w, r, 200, items, nil)
}
func (s *Server) backupPolicies(w http.ResponseWriter, r *http.Request, u domain.User, _ string) {
	if !s.backupEnabled(w, r, u) {
		return
	}
	items, err := s.cfg.Store.BackupPolicies(r.Context())
	if err != nil {
		s.fail(w, r, err)
		return
	}
	s.write(w, r, 200, items, nil)
}
func (s *Server) saveBackupPolicy(w http.ResponseWriter, r *http.Request, u domain.User, _ string) {
	if !s.backupEnabled(w, r, u) {
		return
	}
	id := r.PathValue("id")
	if !s.cfg.Backup.Has(id) {
		s.failure(w, r, 404, "RESOURCE_NOT_FOUND", "Backup repository is not registered")
		return
	}
	var input struct {
		Enabled         bool  `json:"enabled"`
		IntervalSeconds int   `json:"intervalSeconds"`
		Keep            int   `json:"keep"`
		ExpectedVersion int64 `json:"expectedVersion"`
	}
	if !s.decode(w, r, &input) {
		return
	}
	if input.IntervalSeconds < 60 || input.IntervalSeconds > 2678400 || input.Keep < 1 || input.Keep > 1000 || input.ExpectedVersion < 0 {
		s.failure(w, r, 400, "INVALID_INPUT", "Use interval 60..2678400 seconds, keep 1..1000 and current policy version")
		return
	}
	p, err := s.cfg.Store.SaveBackupPolicy(r.Context(), u, store.BackupPolicy{RepositoryID: id, Enabled: input.Enabled, IntervalSeconds: input.IntervalSeconds, Keep: input.Keep}, input.ExpectedVersion, time.Now().UTC())
	if err != nil {
		s.fail(w, r, err)
		return
	}
	s.write(w, r, 200, p, nil)
}
func (s *Server) backupRuns(w http.ResponseWriter, r *http.Request, u domain.User, _ string) {
	if !s.backupEnabled(w, r, u) {
		return
	}
	limit, offset, ok := s.page(w, r)
	if !ok {
		return
	}
	repository := r.PathValue("id")
	if repository != "" && !s.cfg.Backup.Has(repository) {
		s.failure(w, r, 404, "RESOURCE_NOT_FOUND", "Backup repository is not registered")
		return
	}
	items, err := s.cfg.Store.BackupRunsFor(r.Context(), repository, limit, offset)
	if err != nil {
		s.fail(w, r, err)
		return
	}
	s.write(w, r, 200, items, map[string]any{"limit": limit, "offset": offset})
}
func (s *Server) queueBackup(w http.ResponseWriter, r *http.Request, u domain.User, _ string) {
	if !s.backupEnabled(w, r, u) {
		return
	}
	key := r.Header.Get("Idempotency-Key")
	if !keyPattern.MatchString(key) {
		s.failure(w, r, 400, "IDEMPOTENCY_KEY_REQUIRED", "Provide an 8-128 character Idempotency-Key")
		return
	}
	var input struct {
		RepositoryID    string `json:"repositoryId"`
		Action          string `json:"action"`
		Archive         string `json:"archive,omitempty"`
		Reviewed        bool   `json:"reviewed"`
		ExpectedVersion *int64 `json:"expectedVersion,omitempty"`
	}
	if !s.decode(w, r, &input) {
		return
	}
	if input.Action == "restore" && (u.Role != domain.Owner || !input.Reviewed) {
		s.failure(w, r, 403, "RESTORE_REVIEW_REQUIRED", "Detached restore requires owner permission and explicit review")
		return
	}
	keep := 14
	var version int64
	policies, err := s.cfg.Store.BackupPolicies(r.Context())
	if err != nil {
		s.fail(w, r, err)
		return
	}
	for _, p := range policies {
		if p.RepositoryID == input.RepositoryID {
			keep = p.Keep
			version = p.Version
		}
	}
	if input.ExpectedVersion != nil && (input.Action != "create" || *input.ExpectedVersion < 0) {
		s.failure(w, r, 400, "INVALID_INPUT", "Policy version applies only to backup creation")
		return
	}
	id := security.ID()
	q := backup.Request{RunID: id, RepositoryID: input.RepositoryID, Action: input.Action, Archive: input.Archive, Keep: keep}
	if input.Action == "restore" {
		q.RestoreID = security.ID()
	}
	if err = s.cfg.Backup.Check(q); err != nil {
		s.failure(w, r, 400, "BACKUP_POLICY_DENIED", err.Error())
		return
	}
	// The server-generated restore ID is excluded from the request hash so that
	// a response lost after commit can replay its original detached destination.
	raw, err := json.Marshal(input)
	if err != nil {
		s.fail(w, r, err)
		return
	}
	hash := security.Digest(string(raw))
	payload, err := json.Marshal(q)
	if err != nil {
		s.fail(w, r, err)
		return
	}
	encrypted, err := s.cfg.Vault.Encrypt(payload, id)
	if err != nil {
		s.fail(w, r, err)
		return
	}
	j, created, err := s.cfg.Store.QueueManualBackup(r.Context(), u, domain.Job{ID: id, Operation: "backup." + q.Action, TargetID: q.RepositoryID, Payload: encrypted}, q.RepositoryID, q.Action, q.Archive, key, hash, version, input.ExpectedVersion, time.Now().UTC())
	if err != nil {
		s.fail(w, r, err)
		return
	}
	s.write(w, r, 202, j, map[string]any{"created": created})
}
