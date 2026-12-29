// Package fleet implements device identity, scoped authorization and an
// outbound-only, at-most-once command handoff. It never exposes a Docker socket.
package fleet

import (
	"errors"
	"regexp"
	"time"

	"dotger.local/os/internal/domain"
	"dotger.local/os/internal/fleetdeploy"
)

var (
	ErrNotFound  = errors.New("fleet resource not found")
	ErrForbidden = errors.New("fleet access denied")
	ErrConflict  = errors.New("fleet resource conflict")
	ErrInvalid   = errors.New("invalid fleet input")
	ErrPairing   = errors.New("invalid, expired or consumed pairing")
	ErrOffline   = errors.New("device is offline or quarantined")
)

const (
	PairingLifetime     = 10 * time.Minute
	CertificateLifetime = 7 * 24 * time.Hour
	OnlineWindow        = 90 * time.Second
	CommandLease        = 5 * time.Minute
)

var idPattern = regexp.MustCompile(`^[a-f0-9]{32}$`)
var digestPattern = regexp.MustCompile(`^[a-f0-9]{64}$`)
var versionPattern = regexp.MustCompile(`^[a-zA-Z0-9][a-zA-Z0-9.+_-]{0,63}$`)
var idemPattern = regexp.MustCompile(`^[a-zA-Z0-9_-]{16,128}$`)
var errorCodePattern = regexp.MustCompile(`^[A-Z][A-Z0-9_]{0,79}$`)

type Device struct {
	ID                   string     `json:"id"`
	Name                 string     `json:"name"`
	Generation           int64      `json:"generation"`
	Status               string     `json:"status"`
	Online               bool       `json:"online"`
	LastSeenAt           *time.Time `json:"lastSeenAt"`
	AgentVersion         string     `json:"agentVersion"`
	CertificateSHA256    string     `json:"certificateSha256,omitempty"`
	CertificateExpiresAt *time.Time `json:"certificateExpiresAt"`
	Inventory            Inventory  `json:"inventory"`
}

// Inventory deliberately excludes environment values, logs, registry secrets,
// volume host paths, arbitrary inspect output and workload command lines.
type Inventory struct {
	EngineConnected bool        `json:"engineConnected"`
	EngineVersion   string      `json:"engineVersion"`
	Containers      []Container `json:"containers"`
}
type Container struct {
	ID      string `json:"id"`
	Name    string `json:"name"`
	Image   string `json:"image"`
	State   string `json:"state"`
	Managed bool   `json:"managed"`
}
type Heartbeat struct {
	AgentVersion string    `json:"agentVersion"`
	Inventory    Inventory `json:"inventory"`
}
type PairingInput struct {
	DeviceID        string `json:"deviceId,omitempty"`
	Name            string `json:"name"`
	PublicKeySHA256 string `json:"publicKeySha256"`
}
type Pairing struct {
	DeviceID   string    `json:"deviceId"`
	Generation int64     `json:"generation"`
	Token      string    `json:"token"`
	ExpiresAt  time.Time `json:"expiresAt"`
}
type Enrollment struct {
	DeviceID     string `json:"deviceId"`
	Token        string `json:"token"`
	CSR          string `json:"csr"`
	AgentVersion string `json:"agentVersion"`
}
type Identity struct {
	DeviceID    string    `json:"deviceId"`
	Generation  int64     `json:"generation"`
	Certificate string    `json:"certificate"`
	CA          string    `json:"ca"`
	ExpiresAt   time.Time `json:"expiresAt"`
}
type Grant struct {
	DeviceID string `json:"deviceId"`
	UserID   string `json:"userId"`
	Role     string `json:"role"`
}
type CommandInput struct {
	Operation      string `json:"operation"`
	TargetID       string `json:"targetId,omitempty"`
	IdempotencyKey string `json:"idempotencyKey"`
}
type Command struct {
	ActorID       string                     `json:"actorId,omitempty"`
	Authorization *fleetdeploy.Authorization `json:"authorization,omitempty"`
	Evidence      *DeploymentEvidence        `json:"evidence,omitempty"`
	ID            string                     `json:"id"`
	DeviceID      string                     `json:"deviceId"`
	Generation    int64                      `json:"generation"`
	Operation     string                     `json:"operation"`
	TargetID      string                     `json:"targetId,omitempty"`
	State         string                     `json:"state"`
	LeaseUntil    *time.Time                 `json:"leaseUntil"`
	CreatedAt     time.Time                  `json:"createdAt"`
	UpdatedAt     time.Time                  `json:"updatedAt"`
	ErrorCode     string                     `json:"errorCode,omitempty"`
}
type Result struct {
	State     string              `json:"state"`
	ErrorCode string              `json:"errorCode,omitempty"`
	Evidence  *DeploymentEvidence `json:"evidence,omitempty"`
}
type Audit struct {
	ID        string    `json:"id"`
	ActorID   string    `json:"actorId"`
	Operation string    `json:"operation"`
	TargetID  string    `json:"targetId"`
	Outcome   string    `json:"outcome"`
	CreatedAt time.Time `json:"createdAt"`
}

func administrative(actor domain.User) bool { return actor.ID != "" && domain.CanAdmin(actor.Role) }
func validCommand(v CommandInput) bool {
	if !idemPattern.MatchString(v.IdempotencyKey) {
		return false
	}
	switch v.Operation {
	case "inventory.refresh":
		return v.TargetID == ""
	case "container.start", "container.stop", "container.restart", "compose.apply", "os.update":
		return digestPattern.MatchString(v.TargetID)
	default:
		return false
	}
}
func validResult(v Result) bool {
	if v.State != "succeeded" && v.State != "failed" && v.State != "needs_attention" && v.State != "in_progress" {
		return false
	}
	if v.State == "succeeded" || v.State == "in_progress" {
		return v.ErrorCode == ""
	}
	return errorCodePattern.MatchString(v.ErrorCode)
}
