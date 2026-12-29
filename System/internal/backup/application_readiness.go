package backup

import (
	"context"
	"os"
	"path/filepath"
	"time"
)

func (s *applicationRecoveryServer) readiness(req applicationRPCRequest) applicationRPCEnvelope {
	p := req.Parameters
	if !applicationID.MatchString(p.ProfileID) || (p.SetID != "" && !restoreID.MatchString(p.SetID)) || p.ReviewDigest != "" {
		return applicationFailure(req.RequestID, "APPLICATION_RPC_PARAMETERS_INVALID")
	}
	a := s.profiles[p.ProfileID]
	if a == nil {
		return applicationFailure(req.RequestID, "APPLICATION_PROFILE_OR_SET_NOT_FOUND")
	}
	// Serialize per profile without holding the journal mutex across Docker I/O.
	s.mu.Lock()
	if s.active[p.ProfileID] {
		s.mu.Unlock()
		return applicationFailure(req.RequestID, "APPLICATION_PROFILE_BUSY")
	}
	s.active[p.ProfileID] = true
	s.mu.Unlock()
	defer func() {
		s.mu.Lock()
		delete(s.active, p.ProfileID)
		s.mu.Unlock()
	}()
	repo := a.profile.RepositoryDir
	available := privateDirectory(repo) && privateDirectory(filepath.Join(repo, "sets")) && privateDirectory(filepath.Join(repo, "evidence"))
	_, keyErr := a.identity()
	checks := map[string]bool{"repository": available, "unlocked": false, "key": keyErr == nil}
	// Only references are archived. A replacement host needs the source
	// credential files separately. Never read their contents for this check.
	if len(a.profile.Secrets) != 0 {
		checks["secretFiles"] = true
		for _, secret := range a.profile.Secrets {
			info, err := os.Lstat(secret.File)
			if err != nil || !info.Mode().IsRegular() || info.Size() == 0 || info.Size() > 1<<20 {
				checks["secretFiles"] = false
				break
			}
		}
	}
	if available {
		_, err := os.Lstat(filepath.Join(repo, ".application-lock"))
		checks["unlocked"] = os.IsNotExist(err)
	}
	result := Readiness{TargetID: p.ProfileID, Checks: checks}
	if p.SetID == "" {
		if path := a.profile.OffsiteDirectory; path != "" {
			if a.native {
				_, err := validateApplicationDirectory(path)
				checks["offsite"] = err == nil
			} else {
				checks["offsite"] = privateDirectory(path)
			}
		}
		// Leave time for the reply within the protected socket's 10s deadline.
		ctx, cancel := context.WithTimeout(s.ctx, 6*time.Second)
		defer cancel()
		err := a.preflight(ctx, false)
		checks["source"] = err == nil
		if err != nil {
			result.Issue = sourceReadinessIssue(err)
		}
	} else {
		// A replacement host can recover a set without the original containers.
		result.TargetID = p.SetID
		checks["manifest"], checks["components"], checks["restorable"] = false, false, false
		if available {
			a.checkRestoreSet(p.SetID, checks)
		}
	}
	result.CheckedAt = time.Now().UTC()
	return applicationRPCEnvelope{Data: result, Meta: map[string]string{"requestId": req.RequestID}}
}

func (a *ApplicationRecovery) checkRestoreSet(set string, checks map[string]bool) {
	evidence, err := a.Status(set)
	if err != nil {
		return
	}
	checks["restorable"] = evidence.canRestore()
	dir := filepath.Join(a.profile.RepositoryDir, "sets", set)
	if !privateDirectory(dir) || !checks["key"] {
		return
	}
	r, err := os.OpenRoot(dir)
	if err != nil {
		return
	}
	defer r.Close()
	m, err := a.manifestMetadata(r, set)
	if err != nil {
		return
	}
	checks["manifest"] = true
	for _, c := range m.Components {
		if !regularFileAvailable(r, c.File, c.CipherBytes, true) {
			return
		}
	}
	checks["components"] = true
}

// Never forward Docker, filesystem or arbitrary error strings to the client.
func sourceReadinessIssue(err error) string {
	switch err.Error() {
	case "APPLICATION_EXTERNAL_NETWORK_WRITER", "APPLICATION_EXTERNAL_VOLUME_WRITER":
		return "externalWriter"
	case "APPLICATION_VOLUME_UNAVAILABLE", "APPLICATION_VOLUME_OWNERSHIP_INVALID", "APPLICATION_VOLUME_PATH_INVALID", "APPLICATION_VOLUME_PATH_UNTRUSTED":
		return "volume"
	case "APPLICATION_PINNED_IMAGE_UNAVAILABLE", "APPLICATION_IMAGE_REVISION_MISMATCH":
		return "image"
	case "APPLICATION_SOURCE_STATE_INVALID", "APPLICATION_SOURCE_INGRESS_OR_RESTART_UNSAFE":
		return "container"
	case "APPLICATION_NETWORK_MEMBERSHIP_MISMATCH", "APPLICATION_SET_MEMBERSHIP_INCOMPLETE", "APPLICATION_MOUNT_MEMBERSHIP_MISMATCH", "APPLICATION_MOUNT_REVISION_MISMATCH", "APPLICATION_COMMAND_REVISION_MISMATCH", "APPLICATION_ENV_REVISION_MISMATCH":
		return "profile"
	}
	return "unavailable"
}
