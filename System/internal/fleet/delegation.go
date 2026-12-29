package fleet

import (
	"context"
	"encoding/json"
	"regexp"
	"time"

	"dotger.local/os/internal/security"
)

type Delegation struct {
	ReferenceID    string `json:"referenceId"`
	CommandID      string `json:"commandId"`
	DeviceID       string `json:"deviceId"`
	Generation     int64  `json:"generation"`
	RequestSHA256  string `json:"requestSha256"`
	ArtifactSHA256 string `json:"artifactSha256"`
}

type DeploymentEvidence struct {
	ArtifactSHA256 string `json:"artifactSha256"`
	RequestSHA256  string `json:"requestSha256"`
	ReferenceID    string `json:"referenceId"`
	Outcome        string `json:"outcome"`
	BootID         string `json:"bootId,omitempty"`
	ObservedAt     int64  `json:"observedAt"`
	ProofSHA256    string `json:"proofSha256"`
}

// Start runs exactly once after a durable delegating intent. Observe is the
// only permitted action after ACK loss or restart and must never resubmit.
type DeploymentExecutor interface {
	Start(context.Context, Command) (Delegation, error)
	Observe(context.Context, Command, Delegation) Result
}

func IsDeployment(operation string) bool {
	return operation == "compose.apply" || operation == "os.update"
}

// CommandDigest preserves the existing agent journal encoding byte for byte.
// Handoff leases, current state and signatures are deliberately not authority.
func CommandDigest(c Command) string {
	raw, _ := json.Marshal(struct {
		ID, Device, Operation, Target string
		Generation                    int64
	}{c.ID, c.DeviceID, c.Operation, c.TargetID, c.Generation})
	return security.Digest(string(raw))
}

var referencePattern = regexp.MustCompile(`^(?:delegate_|update_|job_)?[a-f0-9]{32}$`)
var bootIDPattern = regexp.MustCompile(`^[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}$`)

func validDelegation(c Command, d Delegation, allowEmptyReference bool) bool {
	return IsDeployment(c.Operation) && d.CommandID == c.ID && d.DeviceID == c.DeviceID && d.Generation == c.Generation && d.RequestSHA256 == CommandDigest(c) && d.ArtifactSHA256 == c.TargetID && ((allowEmptyReference && d.ReferenceID == "") || referencePattern.MatchString(d.ReferenceID))
}

func validDeploymentResult(c Command, result Result, now time.Time) bool {
	if !IsDeployment(c.Operation) {
		return result.Evidence == nil && result.State != "in_progress"
	}
	if result.State == "in_progress" {
		return result.Evidence == nil && result.ErrorCode == ""
	}
	if result.State == "needs_attention" || (result.State == "failed" && result.Evidence == nil) {
		return validResult(result)
	}
	p := result.Evidence
	if p == nil || p.ArtifactSHA256 != c.TargetID || p.RequestSHA256 != CommandDigest(c) || !referencePattern.MatchString(p.ReferenceID) || !digestPattern.MatchString(p.ProofSHA256) || p.ObservedAt <= 0 || p.ObservedAt > now.Add(5*time.Minute).Unix() {
		return false
	}
	if c.Operation == "os.update" {
		return bootIDPattern.MatchString(p.BootID) && ((result.State == "succeeded" && p.Outcome == "BLESSED") || (result.State == "failed" && p.Outcome == "ROLLED_BACK"))
	}
	return result.State == "succeeded" && p.Outcome == "HEALTHY"
}
