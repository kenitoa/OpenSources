package backup

import (
	"context"
	"encoding/json"
	"errors"
	"net/url"
	"os"
	"path/filepath"
	"time"
)

type ApplicationJobReview struct {
	Job            ApplicationJob       `json:"job"`
	Evidence       *ApplicationEvidence `json:"evidence,omitempty"`
	EvidenceDigest string               `json:"evidenceDigest"`
}

func saveApplicationOperatorEvidence(path string, b []byte) error {
	r, e := os.OpenRoot(filepath.Dir(path))
	if e != nil {
		return e
	}
	defer r.Close()
	f, e := r.OpenFile(filepath.Base(path), os.O_WRONLY|os.O_CREATE|os.O_EXCL, 0600)
	if e != nil {
		return e
	}
	if _, e = f.Write(b); e == nil {
		e = f.Sync()
	}
	if ce := f.Close(); e == nil {
		e = ce
	}
	if e != nil {
		return e
	}
	return syncDir(filepath.Dir(path))
}
func (s *applicationRecoveryServer) jobReview(id string) (ApplicationJobReview, error) {
	j, ok := s.jobs[id]
	if !ok || !restoreID.MatchString(id) {
		return ApplicationJobReview{}, errors.New("APPLICATION_JOB_NOT_FOUND")
	}
	out := ApplicationJobReview{Job: applicationPublicJob(j)}
	if e, err := s.profiles[j.ProfileID].Status(j.SetID); err == nil {
		out.Evidence = &e
	}
	out.EvidenceDigest = applicationDigest(map[string]any{"job": j, "evidence": out.Evidence})
	return out, nil
}
func ReviewApplicationJob(ctx context.Context, config, id string) (ApplicationJobReview, error) {
	release, e := lockApplicationRegistry(config)
	if e != nil {
		return ApplicationJobReview{}, e
	}
	defer release()
	s, e := openApplicationRecoveryServer(ctx, config)
	if e != nil {
		return ApplicationJobReview{}, e
	}
	return s.jobReview(id)
}
func (a *ApplicationRecovery) originalGenerationHealthy(ctx context.Context) error {
	if e := a.checkNetworkWriters(ctx); e != nil {
		return e
	}
	for _, s := range a.profile.Services {
		c, e := a.docker.inspect(ctx, s.SourceContainer)
		if e != nil || !c.State.Running || c.Config.Labels["io.dotger.project"] != a.profile.ProjectID {
			return errors.New("APPLICATION_ORIGINAL_GENERATION_NOT_ESTABLISHED")
		}
		b, e := a.docker.engine.Read(ctx, "/images/"+url.PathEscape(s.Image)+"/json")
		var image struct {
			ID string `json:"Id"`
		}
		if e != nil || json.Unmarshal(b, &image) != nil || image.ID != c.Image {
			return errors.New("APPLICATION_ORIGINAL_IMAGE_CHANGED")
		}
		if e = a.healthy(ctx, s, c.ID, false); e != nil {
			return e
		}
	}
	return nil
}
func ReconcileApplicationJob(ctx context.Context, config, id, evidenceDigest, outcome, reasonDigest string) (ApplicationJobReview, error) {
	if !restoreID.MatchString(id) || !shaPattern.MatchString(evidenceDigest) || !shaPattern.MatchString(reasonDigest) || (outcome != "succeeded" && outcome != "failed") {
		return ApplicationJobReview{}, errors.New("APPLICATION_RECONCILIATION_INPUT_INVALID")
	}
	release, e := lockApplicationRegistry(config)
	if e != nil {
		return ApplicationJobReview{}, e
	}
	defer release()
	s, e := openApplicationRecoveryServer(ctx, config)
	if e != nil {
		return ApplicationJobReview{}, e
	}
	review, e := s.jobReview(id)
	if e != nil {
		return review, e
	}
	if review.EvidenceDigest != evidenceDigest || review.Job.State != "needs_attention" {
		return review, errors.New("APPLICATION_RECONCILIATION_STALE")
	}
	a := s.profiles[review.Job.ProfileID]
	if _, e = os.Lstat(filepath.Join(a.profile.RepositoryDir, ".application-lock")); !os.IsNotExist(e) {
		return review, errors.New("APPLICATION_ACTIVE_OR_STALE_OPERATION_LOCK")
	}
	ctx, cancel := context.WithTimeout(ctx, 2*time.Minute)
	defer cancel()
	// Fence control/worker/hostd mutations before observing either generation.
	// The service singleton alone does not protect runtime state from local jobs.
	_, finish, e := beginApplicationMaintenance(ctx, id)
	if e != nil {
		return review, e
	}
	resumed := false
	defer func() {
		if !resumed {
			_ = finish(false)
		}
	}()
	if outcome == "failed" {
		if e = a.originalGenerationHealthy(ctx); e != nil {
			return review, e
		}
	} else {
		m, e := a.readManifest(ctx, review.Job.SetID)
		if e != nil {
			return review, e
		}
		if review.Job.Operation != "verify" {
			if review.Evidence == nil || review.Evidence.OperationID != id {
				return review, errors.New("APPLICATION_OUTPUT_NOT_BOUND_TO_JOB")
			}
			want := map[string]string{"create": "backup_verified", "restore": "restore_ready_for_owner_review", "activate": "active"}[review.Job.Operation]
			if review.Evidence.State != want {
				return review, errors.New("APPLICATION_OUTPUT_NOT_TERMINAL_SUCCESS")
			}
			if review.Job.Operation == "create" {
				if e = a.originalGenerationHealthy(ctx); e != nil {
					return review, e
				}
			} else {
				for _, service := range a.profile.Services {
					container, e := a.docker.inspect(ctx, review.Evidence.Containers[service.ID])
					if e != nil || container.Config.Labels["io.dotger.restore"] != review.Job.SetID {
						return review, errors.New("APPLICATION_TARGET_IDENTITY_CHANGED")
					}
					if e = a.healthy(ctx, service, container.ID, false); e != nil {
						return review, e
					}
					if service.Database != nil {
						for _, component := range m.Components {
							if component.Kind != "database" || component.ID != service.ID {
								continue
							}
							for _, q := range service.Database.Checks {
								value, e := a.query(ctx, service, container.ID, q.Query)
								if e != nil || applicationDigest(value) != component.Checks[q.ID] {
									return review, errors.New("APPLICATION_BUSINESS_INVARIANT_MISMATCH")
								}
							}
						}
					}
				}
			}
		}
	}
	rid, e := randomID()
	if e != nil {
		return review, errors.New("APPLICATION_RECONCILIATION_ID_FAILED")
	}
	directory := filepath.Join(s.stateDir, "reconciliations")
	if e = os.Mkdir(directory, 0700); e != nil && !os.IsExist(e) {
		return review, errors.New("APPLICATION_RECONCILIATION_STORE_FAILED")
	}
	if _, e = validateApplicationDirectory(directory); e != nil {
		return review, e
	}
	record := map[string]any{"schemaVersion": 1, "reconciliationId": rid, "jobId": id, "priorJobDigest": applicationDigest(s.jobs[id]), "evidenceDigest": evidenceDigest, "outcome": outcome, "reasonDigest": reasonDigest, "actor": "root-local-operator", "reviewedAt": time.Now().UTC()}
	raw, _ := json.Marshal(record)
	if e = saveApplicationOperatorEvidence(filepath.Join(directory, rid+".json"), raw); e != nil {
		return review, errors.New("APPLICATION_RECONCILIATION_STORE_FAILED")
	}
	j := s.jobs[id]
	j.State = outcome
	j.ErrorCode = ""
	j.ReconciliationID = rid
	j.UpdatedAt = time.Now().UTC()
	if e = s.saveJob(j); e != nil {
		return review, e
	}
	s.jobs[id] = j
	if e = finish(true); e != nil {
		resumed = true
		j.State = "needs_attention"
		j.ErrorCode = "APPLICATION_MAINTENANCE_RESUME_REQUIRED"
		_ = s.saveJob(j)
		return review, e
	}
	resumed = true
	return s.jobReview(id)
}
