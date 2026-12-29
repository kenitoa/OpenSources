package backup

import (
	"context"
	"encoding/json"
	"errors"
	"io"
	"os"
	"path/filepath"
	"slices"
	"sort"
	"strings"
	"sync"
	"time"
)

const ApplicationRecoverySocket = "/run/dotger-recovery/control.sock"

const (
	maxApplicationJobs = 10000
	visibleJobs        = 32
	visibleSets        = 16
)

type ApplicationRegistry struct {
	StateDir string               `json:"stateDir"`
	Profiles []ApplicationProfile `json:"profiles"`
}
type applicationRPCParameters struct {
	ProfileID    string `json:"profileId,omitempty"`
	SetID        string `json:"setId,omitempty"`
	ReviewDigest string `json:"reviewDigest,omitempty"`
}
type applicationRPCRequest struct {
	SchemaVersion int                      `json:"schemaVersion"`
	RequestID     string                   `json:"requestId"`
	Operation     string                   `json:"operation"`
	Parameters    applicationRPCParameters `json:"parameters"`
}
type ApplicationJob struct {
	JobID            string    `json:"jobId"`
	ProfileID        string    `json:"profileId"`
	SetID            string    `json:"setId"`
	Operation        string    `json:"operation"`
	State            string    `json:"state"`
	ErrorCode        string    `json:"errorCode,omitempty"`
	CreatedAt        time.Time `json:"createdAt"`
	UpdatedAt        time.Time `json:"updatedAt"`
	Fingerprint      string    `json:"fingerprint,omitempty"`
	ReconciliationID string    `json:"reconciliationId,omitempty"`
}
type applicationRPCEnvelope struct {
	Data  any                  `json:"data"`
	Error *applicationRPCError `json:"error"`
	Meta  map[string]string    `json:"meta"`
}
type applicationRPCError struct {
	Code    string `json:"code"`
	Message string `json:"message"`
}
type applicationRecoveryServer struct {
	mu       sync.Mutex
	stateDir string
	profiles map[string]*ApplicationRecovery
	active   map[string]bool
	jobs     map[string]ApplicationJob
	ctx      context.Context
	wg       sync.WaitGroup
}

func openApplicationRecoveryServer(ctx context.Context, config string) (*applicationRecoveryServer, error) {
	b, e := rootPrivateFile(config, 1<<20)
	if e != nil {
		return nil, errors.New("APPLICATION_REGISTRY_UNAVAILABLE")
	}
	var c ApplicationRegistry
	if e = decodeApplicationJSON(b, &c); e != nil {
		return nil, e
	}
	if len(c.Profiles) < 1 || len(c.Profiles) > 32 {
		return nil, errors.New("APPLICATION_REGISTRY_INVALID")
	}
	if _, e = validateApplicationDirectory(c.StateDir); e != nil {
		return nil, errors.New("APPLICATION_STATE_DIRECTORY_UNTRUSTED")
	}
	s := &applicationRecoveryServer{ctx: ctx, stateDir: c.StateDir, profiles: map[string]*ApplicationRecovery{}, active: map[string]bool{}, jobs: map[string]ApplicationJob{}}
	for _, p := range c.Profiles {
		if overlaps(c.StateDir, p.RepositoryDir) || overlaps(c.StateDir, p.DockerDataRoot) || within(c.StateDir, p.IdentityFile) {
			return nil, errors.New("APPLICATION_STATE_DIRECTORY_OVERLAP")
		}
		if s.profiles[p.ID] != nil {
			return nil, errors.New("APPLICATION_PROFILE_DUPLICATE")
		}
		a, e := openApplicationRecovery(p, newApplicationDocker(p.Socket), true)
		if e != nil {
			return nil, e
		}
		for _, existing := range s.profiles {
			if overlaps(existing.profile.RepositoryDir, p.RepositoryDir) || existing.profile.ProjectID == p.ProjectID {
				return nil, errors.New("APPLICATION_PROFILE_OVERLAP")
			}
		}
		s.profiles[p.ID] = a
	}
	r, e := os.Open(c.StateDir)
	if e != nil {
		return nil, errors.New("APPLICATION_STATE_UNAVAILABLE")
	}
	defer r.Close()
	entries, e := r.ReadDir(maxApplicationJobs + 1)
	if e != nil && e != io.EOF {
		return nil, errors.New("APPLICATION_STATE_UNAVAILABLE")
	}
	if len(entries) > maxApplicationJobs {
		return nil, errors.New("APPLICATION_JOB_HISTORY_LIMIT")
	}
	for _, entry := range entries {
		if !strings.HasSuffix(entry.Name(), ".json") {
			continue
		}
		name := strings.TrimSuffix(entry.Name(), ".json")
		if !restoreID.MatchString(name) {
			return nil, errors.New("APPLICATION_JOB_HISTORY_INVALID")
		}
		b, e := rootPrivateFile(filepath.Join(c.StateDir, entry.Name()), 16<<10)
		if e != nil {
			return nil, errors.New("APPLICATION_JOB_HISTORY_INVALID")
		}
		var j ApplicationJob
		if decodeApplicationJSON(b, &j) != nil || j.JobID != name || s.profiles[j.ProfileID] == nil {
			return nil, errors.New("APPLICATION_JOB_HISTORY_INVALID")
		}
		if j.State == "queued" || j.State == "running" {
			j.State = "needs_attention"
			j.ErrorCode = "APPLICATION_PROCESS_RESTART_OUTCOME_UNKNOWN"
			j.UpdatedAt = time.Now().UTC()
			if e = s.saveJob(j); e != nil {
				return nil, e
			}
		}
		s.jobs[j.JobID] = j
	}
	return s, nil
}
func (s *applicationRecoveryServer) saveJob(j ApplicationJob) error {
	b, _ := json.Marshal(j)
	r, e := os.OpenRoot(s.stateDir)
	if e != nil {
		return errors.New("APPLICATION_JOB_STORE_FAILED")
	}
	defer r.Close()
	name := j.JobID + ".json"
	tmp := ".write-" + j.JobID
	f, e := r.OpenFile(tmp, os.O_WRONLY|os.O_CREATE|os.O_EXCL, 0600)
	if e != nil {
		return errors.New("APPLICATION_JOB_STORE_FAILED")
	}
	if _, e = f.Write(b); e == nil {
		e = f.Sync()
	}
	if ce := f.Close(); e == nil {
		e = ce
	}
	if e != nil {
		return errors.New("APPLICATION_JOB_STORE_FAILED")
	}
	if e = r.Rename(tmp, name); e != nil {
		return errors.New("APPLICATION_JOB_STORE_FAILED")
	}
	if e = syncDir(s.stateDir); e != nil {
		return errors.New("APPLICATION_JOB_STORE_FAILED")
	}
	return nil
}
func applicationPublicJob(j ApplicationJob) ApplicationJob { j.Fingerprint = ""; return j }

// Unresolved work must stay visible when unrelated profiles keep finishing jobs.
func compareJobs(a, b ApplicationJob) int {
	pending := func(j ApplicationJob) bool {
		return j.State == "queued" || j.State == "running" || j.State == "needs_attention"
	}
	if pending(a) != pending(b) {
		if pending(a) {
			return -1
		}
		return 1
	}
	if !a.UpdatedAt.Equal(b.UpdatedAt) {
		return b.UpdatedAt.Compare(a.UpdatedAt)
	}
	return strings.Compare(a.JobID, b.JobID)
}

func compareSets(a, b ApplicationEvidence) int {
	if !a.StartedAt.Equal(b.StartedAt) {
		return b.StartedAt.Compare(a.StartedAt)
	}
	if a.ProfileID != b.ProfileID {
		return strings.Compare(a.ProfileID, b.ProfileID)
	}
	return strings.Compare(a.SetID, b.SetID)
}

// Keep just the prefix returned by the RPC. A large installation can have
// 32,000 receipts, each with a manifest and application checks.
func insertVisible[T any](items []T, item T, compare func(T, T) int, limit int) []T {
	index, _ := slices.BinarySearchFunc(items, item, compare)
	if index >= limit {
		return items
	}
	if len(items) == limit {
		items = items[:limit-1]
	}
	return slices.Insert(items, index, item)
}

func applicationFailure(requestID, code string) applicationRPCEnvelope {
	return applicationRPCEnvelope{Error: &applicationRPCError{Code: code, Message: "Application recovery requires review of its durable result."}, Meta: map[string]string{"requestId": requestID}}
}
func (s *applicationRecoveryServer) handle(req applicationRPCRequest) applicationRPCEnvelope {
	if req.SchemaVersion != 1 || !restoreID.MatchString(req.RequestID) {
		return applicationFailure(req.RequestID, "APPLICATION_RPC_INVALID")
	}
	p := req.Parameters
	if req.Operation == "readiness" {
		return s.readiness(req)
	}
	if req.Operation == "profiles" || req.Operation == "status" {
		if p.ProfileID != "" || p.SetID != "" || p.ReviewDigest != "" {
			return applicationFailure(req.RequestID, "APPLICATION_RPC_PARAMETERS_INVALID")
		}
		if req.Operation == "profiles" {
			profiles := []map[string]any{}
			for _, a := range s.profiles {
				profiles = append(profiles, map[string]any{"id": a.profile.ID, "name": a.profile.Name, "scope": "application-database-and-files", "planDigest": a.profile.planDigest(), "composeRevision": a.profile.ComposeRevision, "dataEpoch": a.profile.DataEpoch, "offsiteConfigured": a.profile.OffsiteDirectory != ""})
			}
			sort.Slice(profiles, func(i, j int) bool { return profiles[i]["id"].(string) < profiles[j]["id"].(string) })
			return applicationRPCEnvelope{Data: map[string]any{"profiles": profiles}, Meta: map[string]string{"requestId": req.RequestID}}
		}
		s.mu.Lock()
		jobs := make([]ApplicationJob, 0, visibleJobs)
		truncated := len(s.jobs) > visibleJobs
		for _, j := range s.jobs {
			jobs = insertVisible(jobs, applicationPublicJob(j), compareJobs, visibleJobs)
		}
		s.mu.Unlock()
		sets := make([]ApplicationEvidence, 0, visibleSets)
		for _, a := range s.profiles {
			e := a.walkEvidence(func(v ApplicationEvidence) {
				truncated = truncated || len(sets) == visibleSets
				sets = insertVisible(sets, v, compareSets, visibleSets)
			})
			if e != nil {
				return applicationFailure(req.RequestID, "APPLICATION_STATUS_UNAVAILABLE")
			}
		}
		// The unprivileged control client accepts at most one MiB. A profile
		// with many business witnesses must not make status permanently unreadable.
		for len(sets) > 0 {
			encoded, _ := json.Marshal(map[string]any{"sets": sets, "jobs": jobs, "truncated": truncated})
			if len(encoded) <= 900<<10 {
				break
			}
			sets = sets[:len(sets)-1]
			truncated = true
		}
		return applicationRPCEnvelope{Data: map[string]any{"sets": sets, "jobs": jobs, "truncated": truncated}, Meta: map[string]string{"requestId": req.RequestID}}
	}
	if req.Operation != "create" && req.Operation != "verify" && req.Operation != "restore" && req.Operation != "activate" {
		return applicationFailure(req.RequestID, "APPLICATION_OPERATION_DENIED")
	}
	if req.Operation == "create" {
		if !applicationID.MatchString(p.ProfileID) || p.SetID != "" || p.ReviewDigest != "" {
			return applicationFailure(req.RequestID, "APPLICATION_RPC_PARAMETERS_INVALID")
		}
		p.SetID = req.RequestID
	} else {
		if p.ProfileID != "" || !restoreID.MatchString(p.SetID) || (req.Operation == "activate" && !shaPattern.MatchString(p.ReviewDigest)) || (req.Operation != "activate" && p.ReviewDigest != "") {
			return applicationFailure(req.RequestID, "APPLICATION_RPC_PARAMETERS_INVALID")
		}
	}
	s.mu.Lock()
	defer s.mu.Unlock()
	fingerprint := applicationDigest(map[string]any{"operation": req.Operation, "parameters": req.Parameters})
	if old, ok := s.jobs[req.RequestID]; ok {
		if old.Fingerprint != fingerprint {
			return applicationFailure(req.RequestID, "APPLICATION_REQUEST_ID_CONFLICT")
		}
		return applicationRPCEnvelope{Data: applicationPublicJob(old), Meta: map[string]string{"requestId": req.RequestID}}
	}
	// Reserve space for the reconciliation directory and an atomic rename.
	if len(s.jobs) >= maxApplicationJobs-2 {
		return applicationFailure(req.RequestID, "APPLICATION_JOB_HISTORY_LIMIT")
	}
	a := s.profiles[p.ProfileID]
	var current ApplicationEvidence
	if req.Operation != "create" {
		for _, candidate := range s.profiles {
			if state, e := candidate.Status(p.SetID); e == nil {
				if a != nil {
					return applicationFailure(req.RequestID, "APPLICATION_SET_ID_AMBIGUOUS")
				}
				a = candidate
				current = state
			}
		}
	}
	if a == nil {
		return applicationFailure(req.RequestID, "APPLICATION_PROFILE_OR_SET_NOT_FOUND")
	}
	if req.Operation == "restore" && !current.canRestore() {
		return applicationFailure(req.RequestID, "APPLICATION_RESTORE_REVIEW_REQUIRED")
	}
	if req.Operation == "activate" && (current.State != "restore_ready_for_owner_review" || current.ReviewDigest != p.ReviewDigest) {
		return applicationFailure(req.RequestID, "APPLICATION_REVIEW_STALE_OR_UNREADY")
	}
	if s.active[a.profile.ID] {
		return applicationFailure(req.RequestID, "APPLICATION_PROFILE_BUSY")
	}
	for _, old := range s.jobs {
		if old.ProfileID == a.profile.ID && old.State == "needs_attention" {
			return applicationFailure(req.RequestID, "APPLICATION_UNRESOLVED_JOB_REQUIRES_OPERATOR")
		}
	}
	now := time.Now().UTC()
	job := ApplicationJob{JobID: req.RequestID, ProfileID: a.profile.ID, SetID: p.SetID, Operation: req.Operation, State: "queued", CreatedAt: now, UpdatedAt: now, Fingerprint: fingerprint}
	if e := s.saveJob(job); e != nil {
		return applicationFailure(req.RequestID, "APPLICATION_JOB_STORE_FAILED")
	}
	s.jobs[job.JobID] = job
	s.active[a.profile.ID] = true
	s.wg.Add(1)
	go func() { defer s.wg.Done(); s.execute(a, job, p.ReviewDigest) }()
	return applicationRPCEnvelope{Data: applicationPublicJob(job), Meta: map[string]string{"requestId": req.RequestID}}
}
func (s *applicationRecoveryServer) execute(a *ApplicationRecovery, j ApplicationJob, review string) {
	s.mu.Lock()
	j.State = "running"
	j.UpdatedAt = time.Now().UTC()
	e := s.saveJob(j)
	if e == nil {
		s.jobs[j.JobID] = j
	}
	s.mu.Unlock()
	ctx, cancel := a.operationContext(context.WithValue(s.ctx, applicationJobIDKey{}, j.JobID))
	defer cancel()
	var finish func(bool) error
	var outcome ApplicationEvidence
	if e == nil && a.native && j.Operation != "verify" {
		ctx, finish, e = beginApplicationMaintenance(ctx, j.JobID)
	}
	if e == nil {
		switch j.Operation {
		case "create":
			outcome, e = a.Create(ctx, j.SetID)
		case "verify":
			outcome, e = a.Verify(ctx, j.SetID)
		case "restore":
			outcome, e = a.Restore(ctx, j.SetID)
		case "activate":
			outcome, e = a.Activate(ctx, j.SetID, review)
		}
	}
	s.mu.Lock()
	defer s.mu.Unlock()
	defer delete(s.active, a.profile.ID)
	j.UpdatedAt = time.Now().UTC()
	j.State = "succeeded"
	if e != nil {
		j.State = "needs_attention"
		j.ErrorCode = "APPLICATION_OPERATION_REVIEW_REQUIRED"
	}
	persisted := s.saveJob(j) == nil
	if !persisted {
		j.State = "needs_attention"
		j.ErrorCode = "APPLICATION_JOB_PERSISTENCE_FAILED"
	}
	if finish != nil {
		safe := persisted && (e == nil || outcome.State == "backup_needs_attention" || outcome.State == "restore_needs_attention" || outcome.State == "activation_rolled_back")
		if finish(safe) != nil {
			j.State = "needs_attention"
			j.ErrorCode = "APPLICATION_MAINTENANCE_RESUME_REQUIRED"
			_ = s.saveJob(j)
		}
	}
	s.jobs[j.JobID] = j
}
