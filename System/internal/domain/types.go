package domain

import "time"

type Role string

const (
	Owner    Role = "owner"
	Admin    Role = "admin"
	Operator Role = "operator"
	Viewer   Role = "viewer"
)

func ValidRole(role Role) bool {
	return role == Owner || role == Admin || role == Operator || role == Viewer
}
func CanOperate(role Role) bool { return role == Owner || role == Admin || role == Operator }
func CanAdmin(role Role) bool   { return role == Owner || role == Admin }

type User struct {
	ID       string `json:"id"`
	Username string `json:"username"`
	Role     Role   `json:"role"`
}

type Project struct {
	ID          string    `json:"id"`
	Name        string    `json:"name"`
	Description string    `json:"description"`
	OwnerID     string    `json:"ownerId"`
	CreatedAt   time.Time `json:"createdAt"`
	UpdatedAt   time.Time `json:"updatedAt"`
}

type Job struct {
	ID        string    `json:"id"`
	ActorID   string    `json:"actorId"`
	Operation string    `json:"operation"`
	TargetID  string    `json:"targetId"`
	State     string    `json:"state"`
	Fence     int64     `json:"fence"`
	CreatedAt time.Time `json:"createdAt"`
	UpdatedAt time.Time `json:"updatedAt"`
	ErrorCode string    `json:"errorCode,omitempty"`
	Payload   []byte    `json:"-"`
}

type AuditEvent struct {
	ID        string    `json:"id"`
	ActorID   string    `json:"actorId"`
	Operation string    `json:"operation"`
	TargetID  string    `json:"targetId"`
	Outcome   string    `json:"outcome"`
	CreatedAt time.Time `json:"createdAt"`
}
