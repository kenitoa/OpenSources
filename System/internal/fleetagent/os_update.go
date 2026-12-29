package fleetagent

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"regexp"
	"time"

	"dotger.local/os/internal/fleet"
	"dotger.local/os/internal/fleetdeploy"
	"dotger.local/os/internal/operations"
)

// OSUpdateDeployment hands off once to the fixed root service. Observe never
// submits an update, including after ACK loss, process death or agent reboot.
type OSUpdateDeployment struct {
	AllowOSUpdates bool
	call           func(context.Context, string, map[string]any) (json.RawMessage, error)
}

var osCommandID = regexp.MustCompile(`^[a-f0-9]{32}$`)
var osBootID = regexp.MustCompile(`^[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}$`)
var osTransactionID = regexp.MustCompile(`^update_[a-f0-9]{32}$`)

type osUpdateReceipt struct {
	DelegationID     string                     `json:"delegationId"`
	DeviceID         string                     `json:"deviceId"`
	CommandID        string                     `json:"commandId"`
	Generation       int64                      `json:"generation"`
	RequestSHA256    string                     `json:"requestSha256"`
	ArtifactSHA256   string                     `json:"artifactSha256"`
	TransactionID    string                     `json:"transactionId,omitempty"`
	Phase            string                     `json:"phase"`
	ErrorCode        string                     `json:"errorCode,omitempty"`
	CreatedAt        int64                      `json:"createdAt,omitempty"`
	UpdatedAt        int64                      `json:"updatedAt,omitempty"`
	PlanID           string                     `json:"planId,omitempty"`
	PlanSHA256       string                     `json:"planSha256,omitempty"`
	TerminalProof    map[string]json.RawMessage `json:"terminalProof,omitempty"`
	ObservationProof map[string]json.RawMessage `json:"observationProof,omitempty"`
}

func osDelegation(c fleet.Command, reference string) fleet.Delegation {
	return fleet.Delegation{ReferenceID: reference, CommandID: c.ID, DeviceID: c.DeviceID, Generation: c.Generation,
		RequestSHA256: fleet.CommandDigest(c), ArtifactSHA256: c.TargetID}
}

func (e *OSUpdateDeployment) request(ctx context.Context, c fleet.Command, operation string) (osUpdateReceipt, error) {
	var receipt osUpdateReceipt
	if e == nil || !e.AllowOSUpdates || c.Operation != "os.update" || !osCommandID.MatchString(c.ID) || !osCommandID.MatchString(c.DeviceID) || c.Generation < 1 || !fleetdeploy.SHA256.MatchString(c.TargetID) {
		return receipt, errors.New("OS_UPDATE_LOCAL_POLICY_DENIED")
	}
	ctx, cancel := context.WithTimeout(ctx, 8*time.Second)
	defer cancel()
	call := e.call
	if call == nil {
		call = operations.Updater().CallTyped
	}
	parameters := map[string]any{"commandId": c.ID, "generation": c.Generation, "requestSha256": fleet.CommandDigest(c), "artifactSha256": c.TargetID}
	if operation == "delegate" {
		if c.Authorization == nil || c.Authorization.Claims.CommandID != c.ID || c.Authorization.Claims.DeviceID != c.DeviceID || c.Authorization.Claims.Generation != c.Generation || c.Authorization.Claims.Operation != "os.update" || c.Authorization.Claims.RequestSHA256 != fleet.CommandDigest(c) || c.Authorization.Claims.ArtifactSHA256 != c.TargetID {
			return receipt, errors.New("OS_UPDATE_MANAGER_AUTHORIZATION_REQUIRED")
		}
		parameters["authorization"] = c.Authorization
	}
	raw, err := call(ctx, operation, parameters)
	if err != nil {
		return receipt, errors.New("OS_UPDATE_LOCAL_HANDOFF_UNKNOWN")
	}
	if len(raw) > 65536 || fleetdeploy.Decode(raw, &receipt) != nil || receipt.DelegationID != "delegate_"+c.ID || receipt.DeviceID != c.DeviceID || receipt.CommandID != c.ID || receipt.Generation != c.Generation || receipt.RequestSHA256 != fleet.CommandDigest(c) || receipt.ArtifactSHA256 != c.TargetID {
		return osUpdateReceipt{}, errors.New("OS_UPDATE_LOCAL_RECEIPT_INVALID")
	}
	return receipt, nil
}

func (e *OSUpdateDeployment) Start(ctx context.Context, c fleet.Command) (fleet.Delegation, error) {
	r, err := e.request(ctx, c, "delegate")
	if err != nil {
		return fleet.Delegation{}, err
	}
	return osDelegation(c, r.DelegationID), nil
}

func (e *OSUpdateDeployment) Observe(ctx context.Context, c fleet.Command, d fleet.Delegation) fleet.Result {
	attention := func() fleet.Result {
		return fleet.Result{State: "needs_attention", ErrorCode: "OS_UPDATE_LOCAL_OBSERVATION_UNPROVEN"}
	}
	if d != osDelegation(c, d.ReferenceID) || (d.ReferenceID != "" && d.ReferenceID != "delegate_"+c.ID) {
		return attention()
	}
	r, err := e.request(ctx, c, "delegation_status")
	if err != nil {
		return attention()
	}
	switch r.Phase {
	case "BLESSED", "ROLLED_BACK":
		evidence, ok := validateOSProof(c, r)
		if !ok {
			return attention()
		}
		if r.Phase == "ROLLED_BACK" {
			return fleet.Result{State: "failed", ErrorCode: "OS_UPDATE_ROLLED_BACK", Evidence: evidence}
		}
		return fleet.Result{State: "succeeded", Evidence: evidence}
	case "DELEGATE_INTENT", "PLANNING", "PLANNED", "APPLY_QUEUED", "QUEUED", "DOWNLOADING", "VERIFIED", "DRAINING", "WRITE_INTENT", "READY_TO_SUBMIT", "RAUC_SUBMIT_INTENT", "SUBMITTED", "ROOT_VERIFIED", "PREPARED", "ARM_INTENT", "ARMED", "REBOOT_INTENT", "FINALIZING":
		if r.ErrorCode != "" || len(r.TerminalProof) != 0 || len(r.ObservationProof) != 0 {
			return attention()
		}
		return fleet.Result{State: "in_progress"}
	default:
		return attention()
	}
}

func validateOSProof(c fleet.Command, r osUpdateReceipt) (*fleet.DeploymentEvidence, bool) {
	// The terminal receipt is immutable; ongoing rollout observations carry a
	// new proof produced from current health of the same accepted boot.
	p := r.ObservationProof
	if len(r.TerminalProof) == 0 {
		return nil, false
	}
	keys := []string{"commandId", "generation", "requestSha256", "artifactSha256", "referenceId", "outcome", "transactionId", "bootId", "sourceBootId", "observedAt", "terminalSha256", "currentReleaseSha256", "rootHash", "ukiSha256", "proofSha256"}
	if r.ErrorCode != "" || len(p) != len(keys) {
		return nil, false
	}
	for _, key := range keys {
		if _, ok := p[key]; !ok {
			return nil, false
		}
	}
	stringValue := func(key string) string { var value string; _ = json.Unmarshal(p[key], &value); return value }
	var generation, observedAt int64
	if json.Unmarshal(p["generation"], &generation) != nil || json.Unmarshal(p["observedAt"], &observedAt) != nil {
		return nil, false
	}
	if stringValue("commandId") != c.ID || generation != c.Generation || stringValue("requestSha256") != fleet.CommandDigest(c) || stringValue("artifactSha256") != c.TargetID || stringValue("referenceId") != r.DelegationID || stringValue("outcome") != r.Phase || stringValue("transactionId") != r.TransactionID || !osTransactionID.MatchString(r.TransactionID) || !osBootID.MatchString(stringValue("bootId")) || !osBootID.MatchString(stringValue("sourceBootId")) || stringValue("bootId") == stringValue("sourceBootId") || observedAt < time.Now().Add(-time.Minute).Unix() || observedAt > time.Now().Add(time.Minute).Unix() {
		return nil, false
	}
	for _, key := range []string{"terminalSha256", "currentReleaseSha256", "rootHash", "ukiSha256", "proofSha256"} {
		if !fleetdeploy.SHA256.MatchString(stringValue(key)) {
			return nil, false
		}
	}
	// Reconstruct the same ASCII, sorted-key compact JSON used by the root.
	// All values have been restricted to IDs, digests, phase names and integers.
	canonical := make(map[string]any, len(p)-1)
	for _, key := range keys {
		if key == "proofSha256" {
			continue
		}
		if key == "generation" {
			canonical[key] = generation
		} else if key == "observedAt" {
			canonical[key] = observedAt
		} else {
			canonical[key] = stringValue(key)
		}
	}
	raw, err := json.Marshal(canonical)
	if err != nil {
		return nil, false
	}
	hash := sha256.Sum256(raw)
	if hex.EncodeToString(hash[:]) != stringValue("proofSha256") {
		return nil, false
	}
	return &fleet.DeploymentEvidence{ArtifactSHA256: c.TargetID, RequestSHA256: fleet.CommandDigest(c), ReferenceID: r.DelegationID,
		Outcome: r.Phase, BootID: stringValue("bootId"), ObservedAt: observedAt, ProofSHA256: stringValue("proofSha256")}, true
}

var _ fleet.DeploymentExecutor = (*OSUpdateDeployment)(nil)
