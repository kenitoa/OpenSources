package control

import (
	"context"
	"encoding/json"
	"errors"
	"net/http"
	"regexp"
	"time"

	"dotger.local/os/internal/domain"
	"dotger.local/os/internal/operations"
	"dotger.local/os/internal/security"
)

var operationName = regexp.MustCompile(`^[a-zA-Z0-9][a-zA-Z0-9._-]{0,63}$`)
var operationID = regexp.MustCompile(`^(?:plan_|tx_)?[a-f0-9]{32}$`)
var operationDigest = regexp.MustCompile(`^[a-f0-9]{64}$`)

func validOperation(service, operation string, p map[string]string) bool {
	fields := map[string]*regexp.Regexp{}
	if service == "update" {
		switch operation {
		case "status", "reconcile":
		case "plan":
			fields["release"] = operationName
		case "apply", "cancel":
			fields["planId"] = operationID
			fields["planSha256"] = operationDigest
		default:
			return false
		}
	} else if service == "recovery" {
		switch operation {
		case "profiles", "status":
		case "readiness":
			fields["profileId"] = operationName
			if _, ok := p["setId"]; ok {
				fields["setId"] = operationID
			}
		case "create":
			fields["profileId"] = operationName
		case "verify", "restore":
			fields["setId"] = operationID
		case "activate":
			fields["setId"] = operationID
			fields["reviewDigest"] = operationDigest
		default:
			return false
		}
	} else {
		return false
	}
	if len(p) != len(fields) {
		return false
	}
	for name, pattern := range fields {
		if !pattern.MatchString(p[name]) {
			return false
		}
	}
	return true
}

func (s *Server) operationService(w http.ResponseWriter, r *http.Request, u domain.User, _ string) {
	if !s.admin(w, r, u) {
		return
	}
	service := r.PathValue("service")
	var client operations.Service
	if service == "update" {
		client = s.cfg.Updater
	} else if service == "recovery" {
		client = s.cfg.ApplicationRecovery
	}
	if client == nil {
		s.failure(w, r, 503, "OPERATION_SERVICE_DISABLED", "The protected service is not configured")
		return
	}
	operation := "status"
	parameters := map[string]string{}
	if r.Method == "POST" {
		var input struct {
			Operation  string            `json:"operation"`
			Parameters map[string]string `json:"parameters"`
			Reviewed   bool              `json:"reviewed"`
		}
		if !s.decode(w, r, &input) {
			return
		}
		operation, parameters = input.Operation, input.Parameters
		if parameters == nil {
			parameters = map[string]string{}
		}
		if (operation == "apply" || operation == "activate" || operation == "reconcile") && (!input.Reviewed || u.Role != domain.Owner) {
			s.failure(w, r, 403, "OWNER_REVIEW_REQUIRED", "The owner must review the exact plan or recovery evidence")
			return
		}
	}
	if len(r.URL.Query()) != 0 || !validOperation(service, operation, parameters) {
		s.failure(w, r, 400, "INVALID_INPUT", "Unsupported operation or parameters")
		return
	}
	intent := security.ID()
	if r.Method == "POST" {
		if err := s.cfg.Store.Audit(r.Context(), u.ID, service+"."+operation, intent, "intent", time.Now().UTC()); err != nil {
			s.fail(w, r, err)
			return
		}
	}
	data, err := client.Call(r.Context(), operation, parameters)
	outcome := "accepted"
	if err != nil {
		outcome = "unknown_or_rejected"
	}
	if r.Method == "POST" {
		ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
		auditErr := s.cfg.Store.Audit(ctx, u.ID, service+"."+operation, intent, outcome, time.Now().UTC())
		cancel()
		if auditErr != nil {
			s.failure(w, r, 503, "OPERATION_OUTCOME_REVIEW_REQUIRED", "Inspect durable service status before retrying")
			return
		}
	}
	if err != nil {
		var rejected *operations.Rejected
		if errors.As(err, &rejected) {
			s.failure(w, r, 409, rejected.Code, "Inspect the plan and durable service status")
			return
		}
		s.failure(w, r, 503, "OPERATION_OUTCOME_REVIEW_REQUIRED", "Inspect durable service status before retrying")
		return
	}
	if !json.Valid(data) {
		s.failure(w, r, 502, "INVALID_RESPONSE", "Protected service returned an invalid response")
		return
	}
	s.write(w, r, 200, data, nil)
}
