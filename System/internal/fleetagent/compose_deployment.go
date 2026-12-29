package fleetagent

import (
	"bufio"
	"context"
	"encoding/json"
	"errors"
	"net"
	"time"

	"dotger.local/os/internal/control"
	"dotger.local/os/internal/fleet"
	"dotger.local/os/internal/fleetdeploy"
	"dotger.local/os/internal/security"
)

type ComposeDeploymentExecutor struct {
	dial func(context.Context) (net.Conn, error)
}

func NewComposeDeploymentExecutor() *ComposeDeploymentExecutor {
	return &ComposeDeploymentExecutor{dial: func(ctx context.Context) (net.Conn, error) {
		return (&net.Dialer{Timeout: 3 * time.Second}).DialContext(ctx, "unix", control.LocalDeploymentSocket)
	}}
}
func (e *ComposeDeploymentExecutor) request(ctx context.Context, c fleet.Command, operation, reference string, target any) error {
	if c.Operation != "compose.apply" || c.Authorization == nil || c.Authorization.Claims.Operation != c.Operation || c.Authorization.Claims.CommandID != c.ID || c.Authorization.Claims.DeviceID != c.DeviceID || c.Authorization.Claims.Generation != c.Generation || c.Authorization.Claims.ArtifactSHA256 != c.TargetID || c.Authorization.Claims.RequestSHA256 != fleet.CommandDigest(c) {
		return errors.New("DEPLOYMENT_COMMAND_AUTHORIZATION_MISSING_OR_MISMATCH")
	}
	if e == nil || e.dial == nil {
		return errors.New("DEPLOYMENT_LOCAL_CLIENT_UNAVAILABLE")
	}
	ctx, cancel := context.WithTimeout(ctx, 10*time.Second)
	defer cancel()
	conn, err := e.dial(ctx)
	if err != nil {
		return errors.New("DEPLOYMENT_LOCAL_HANDOFF_UNKNOWN")
	}
	defer conn.Close()
	deadline, _ := ctx.Deadline()
	_ = conn.SetDeadline(deadline)
	closed := make(chan struct{})
	defer close(closed)
	go func() {
		select {
		case <-ctx.Done():
			_ = conn.Close()
		case <-closed:
		}
	}()
	requestID := security.ID()
	request := map[string]any{"schemaVersion": 1, "requestId": requestID, "operation": operation, "authorization": c.Authorization, "referenceId": reference}
	if err = json.NewEncoder(conn).Encode(request); err != nil {
		return errors.New("DEPLOYMENT_LOCAL_HANDOFF_UNKNOWN")
	}
	line, err := bufio.NewReaderSize(conn, 65537).ReadSlice('\n')
	if err != nil || len(line) > 65536 {
		return errors.New("DEPLOYMENT_LOCAL_HANDOFF_UNKNOWN")
	}
	var response struct {
		Data  json.RawMessage `json:"data"`
		Error *struct {
			Code    string `json:"code"`
			Message string `json:"message"`
		} `json:"error"`
		Meta map[string]string `json:"meta"`
	}
	if fleetdeploy.Decode(line, &response) != nil || response.Meta["requestId"] != requestID {
		return errors.New("DEPLOYMENT_LOCAL_RESPONSE_INVALID")
	}
	if response.Error != nil {
		return errors.New("DEPLOYMENT_LOCAL_POLICY_REJECTED")
	}
	if len(response.Data) == 0 || string(response.Data) == "null" || fleetdeploy.Decode(response.Data, target) != nil {
		return errors.New("DEPLOYMENT_LOCAL_RESPONSE_INVALID")
	}
	return nil
}
func (e *ComposeDeploymentExecutor) Start(ctx context.Context, c fleet.Command) (fleet.Delegation, error) {
	var receipt fleet.Delegation
	err := e.request(ctx, c, "start", "", &receipt)
	if err != nil {
		return receipt, err
	}
	if receipt.CommandID != c.ID || receipt.DeviceID != c.DeviceID || receipt.Generation != c.Generation || receipt.RequestSHA256 != fleet.CommandDigest(c) || receipt.ArtifactSHA256 != c.TargetID || !fleetdeploy.ID.MatchString(receipt.ReferenceID) {
		return fleet.Delegation{}, errors.New("DEPLOYMENT_LOCAL_RECEIPT_INVALID")
	}
	return receipt, nil
}
func (e *ComposeDeploymentExecutor) Observe(ctx context.Context, c fleet.Command, receipt fleet.Delegation) fleet.Result {
	if receipt.CommandID != c.ID || receipt.DeviceID != c.DeviceID || receipt.Generation != c.Generation || receipt.RequestSHA256 != fleet.CommandDigest(c) || receipt.ArtifactSHA256 != c.TargetID || (receipt.ReferenceID != "" && !fleetdeploy.ID.MatchString(receipt.ReferenceID)) {
		return fleet.Result{State: "needs_attention", ErrorCode: "DEPLOYMENT_LOCAL_RECEIPT_INVALID"}
	}
	var result fleet.Result
	if err := e.request(ctx, c, "observe", receipt.ReferenceID, &result); err != nil {
		return fleet.Result{State: "needs_attention", ErrorCode: "DEPLOYMENT_LOCAL_OBSERVATION_UNAVAILABLE"}
	}
	switch result.State {
	case "in_progress":
		if result.ErrorCode != "" || result.Evidence != nil {
			return fleet.Result{State: "needs_attention", ErrorCode: "DEPLOYMENT_LOCAL_RESULT_INVALID"}
		}
	case "succeeded":
		p := result.Evidence
		if result.ErrorCode != "" || p == nil || p.ArtifactSHA256 != c.TargetID || p.RequestSHA256 != fleet.CommandDigest(c) || (receipt.ReferenceID != "" && p.ReferenceID != receipt.ReferenceID) || !fleetdeploy.ID.MatchString(p.ReferenceID) || p.Outcome != "HEALTHY" || !fleetdeploy.SHA256.MatchString(p.ProofSHA256) || p.ObservedAt < 1 || p.ObservedAt > time.Now().Add(time.Minute).Unix() {
			return fleet.Result{State: "needs_attention", ErrorCode: "DEPLOYMENT_LOCAL_RESULT_INVALID"}
		}
	case "failed", "needs_attention":
		if result.ErrorCode == "" || result.Evidence != nil {
			return fleet.Result{State: "needs_attention", ErrorCode: "DEPLOYMENT_LOCAL_RESULT_INVALID"}
		}
	default:
		return fleet.Result{State: "needs_attention", ErrorCode: "DEPLOYMENT_LOCAL_RESULT_INVALID"}
	}
	return result
}
