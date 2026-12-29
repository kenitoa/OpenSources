package control

import (
	"bytes"
	"encoding/json"
	"errors"
	"io"
	"os"
	"strings"

	"dotger.local/os/internal/fleetdeploy"
	"dotger.local/os/internal/security"
)

const localDeploymentProofLimit = 32 << 10

// Two records per command bound ongoing observations: the first successful
// observation is immutable; the latest one is replaced atomically. No path
// removes original records, including the previous digest-named format.
func (s *LocalDeploymentService) loadProofBudget() error {
	directory, err := os.Open(s.catalog.ProofDirectory)
	if err != nil {
		return errors.New("DEPLOYMENT_PROOF_DIRECTORY_UNAVAILABLE")
	}
	defer directory.Close()
	entries, err := directory.ReadDir(2*s.catalog.ProofCommandLimit + 2)
	if err != nil && err != io.EOF {
		return errors.New("DEPLOYMENT_PROOF_DIRECTORY_UNAVAILABLE")
	}
	if len(entries) > 2*s.catalog.ProofCommandLimit {
		return errors.New("DEPLOYMENT_PROOF_BUDGET_EXHAUSTED")
	}
	s.proofSlots = map[string]bool{}
	latest := map[string]bool{}
	for _, entry := range entries {
		info, err := entry.Info()
		if err != nil || !info.Mode().IsRegular() || info.Size() > 256<<10 {
			return errors.New("DEPLOYMENT_PROOF_STATE_REQUIRES_REVIEW")
		}
		name := entry.Name()
		switch {
		case strings.HasPrefix(name, "initial-") && strings.HasSuffix(name, ".json"):
			id := strings.TrimSuffix(strings.TrimPrefix(name, "initial-"), ".json")
			if !fleetdeploy.ID.MatchString(id) || info.Size() > localDeploymentProofLimit {
				return errors.New("DEPLOYMENT_PROOF_STATE_REQUIRES_REVIEW")
			}
			s.proofSlots[id] = true
		case strings.HasPrefix(name, "latest-") && strings.HasSuffix(name, ".json"):
			id := strings.TrimSuffix(strings.TrimPrefix(name, "latest-"), ".json")
			if !fleetdeploy.ID.MatchString(id) || info.Size() > localDeploymentProofLimit {
				return errors.New("DEPLOYMENT_PROOF_STATE_REQUIRES_REVIEW")
			}
			latest[id] = true
		case strings.HasSuffix(name, ".json") && fleetdeploy.SHA256.MatchString(strings.TrimSuffix(name, ".json")):
			// Legacy immutable proof files are preserved and consume one slot each.
			s.proofLegacy++
		default:
			// A crash-left partial record is evidence, never silently cleaned up.
			return errors.New("DEPLOYMENT_PROOF_STATE_REQUIRES_REVIEW")
		}
	}
	for id := range latest {
		if !s.proofSlots[id] {
			return errors.New("DEPLOYMENT_PROOF_STATE_REQUIRES_REVIEW")
		}
	}
	if len(s.proofSlots)+s.proofLegacy > s.catalog.ProofCommandLimit {
		return errors.New("DEPLOYMENT_PROOF_BUDGET_EXHAUSTED")
	}
	return nil
}

func (s *LocalDeploymentService) proofCapacity(reference string) error {
	s.proofMu.Lock()
	defer s.proofMu.Unlock()
	if !s.proofSlots[reference] && len(s.proofSlots)+s.proofLegacy >= s.catalog.ProofCommandLimit {
		return errors.New("DEPLOYMENT_PROOF_BUDGET_EXHAUSTED")
	}
	return nil
}

func readLocalDeploymentProof(root *os.Root, name string) ([]byte, error) {
	info, err := root.Lstat(name)
	if err != nil || !info.Mode().IsRegular() || info.Size() > localDeploymentProofLimit {
		return nil, errors.New("DEPLOYMENT_PROOF_CONFLICT")
	}
	f, err := root.OpenFile(name, os.O_RDWR, 0)
	if err != nil {
		return nil, err
	}
	defer f.Close()
	raw, err := io.ReadAll(io.LimitReader(f, localDeploymentProofLimit+1))
	if err != nil || len(raw) > localDeploymentProofLimit || f.Sync() != nil {
		return nil, errors.New("DEPLOYMENT_PROOF_CONFLICT")
	}
	return raw, nil
}

func sameLocalDeploymentProofBinding(a, b []byte, reference string) bool {
	var left, right map[string]json.RawMessage
	if json.Unmarshal(a, &left) != nil || json.Unmarshal(b, &right) != nil {
		return false
	}
	var storedReference string
	if json.Unmarshal(left["referenceId"], &storedReference) != nil || storedReference != reference {
		return false
	}
	for _, key := range []string{"schemaVersion", "commandId", "deviceId", "generation", "artifactSha256", "requestSha256", "referenceId", "projectId", "revisionId", "sequence", "definitionSha256"} {
		if len(left[key]) == 0 || !bytes.Equal(left[key], right[key]) {
			return false
		}
	}
	var before, after int64
	return json.Unmarshal(left["observedAt"], &before) == nil && json.Unmarshal(right["observedAt"], &after) == nil && before > 0 && after >= before
}

func writeLocalDeploymentProof(root *os.Root, name string, raw []byte) error {
	f, err := root.OpenFile(name, os.O_WRONLY|os.O_CREATE|os.O_EXCL, 0600)
	if err != nil {
		return errors.New("DEPLOYMENT_PROOF_WRITE_FAILED")
	}
	if _, err = f.Write(raw); err == nil {
		err = f.Sync()
	}
	if closeErr := f.Close(); err == nil {
		err = closeErr
	}
	if err != nil {
		return errors.New("DEPLOYMENT_PROOF_WRITE_FAILED")
	}
	return nil
}

func (s *LocalDeploymentService) persistProof(reference, digest string, raw []byte) error {
	if !fleetdeploy.ID.MatchString(reference) || !fleetdeploy.SHA256.MatchString(digest) || len(raw) > localDeploymentProofLimit || security.Digest(string(raw)) != digest || !sameLocalDeploymentProofBinding(raw, raw, reference) {
		return errors.New("DEPLOYMENT_PROOF_INVALID")
	}
	s.proofMu.Lock()
	defer s.proofMu.Unlock()
	if !s.proofSlots[reference] && len(s.proofSlots)+s.proofLegacy >= s.catalog.ProofCommandLimit {
		return errors.New("DEPLOYMENT_PROOF_BUDGET_EXHAUSTED")
	}
	root, err := os.OpenRoot(s.catalog.ProofDirectory)
	if err != nil {
		return errors.New("DEPLOYMENT_PROOF_DIRECTORY_UNAVAILABLE")
	}
	defer root.Close()
	initialName, latestName := "initial-"+reference+".json", "latest-"+reference+".json"
	if s.proofSlots[reference] {
		initial, err := readLocalDeploymentProof(root, initialName)
		if err != nil || !sameLocalDeploymentProofBinding(initial, raw, reference) {
			return errors.New("DEPLOYMENT_PROOF_CONFLICT")
		}
	} else {
		// Charge the slot before writing; partial failures stay charged and fail closed.
		s.proofSlots[reference] = true
		if err = writeLocalDeploymentProof(root, initialName, raw); err != nil {
			return err
		}
		if err = syncLocalDeploymentProofDirectory(s.catalog.ProofDirectory); err != nil {
			return err
		}
	}
	if _, err = root.Lstat(latestName); err == nil {
		latest, err := readLocalDeploymentProof(root, latestName)
		if err != nil || !sameLocalDeploymentProofBinding(latest, raw, reference) {
			return errors.New("DEPLOYMENT_PROOF_CONFLICT")
		}
		if bytes.Equal(latest, raw) {
			return syncLocalDeploymentProofDirectory(s.catalog.ProofDirectory)
		}
	} else if !os.IsNotExist(err) {
		return errors.New("DEPLOYMENT_PROOF_CONFLICT")
	}
	// A single fixed partial name bounds even repeated interrupted writes. Its
	// existence stops further writes until an operator reviews the retained state.
	partial := latestName + ".partial"
	if err = writeLocalDeploymentProof(root, partial, raw); err != nil {
		return err
	}
	if err = root.Rename(partial, latestName); err != nil {
		return errors.New("DEPLOYMENT_PROOF_REPLACE_FAILED")
	}
	return syncLocalDeploymentProofDirectory(s.catalog.ProofDirectory)
}
