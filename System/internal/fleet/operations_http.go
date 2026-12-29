package fleet

import (
	"dotger.local/os/internal/domain"
	"net/http"
	"time"
)

func (m *Manager) operations(w http.ResponseWriter, r *http.Request, actor domain.User, path string, parts []string, now time.Time) bool {
	ctx := r.Context()
	if r.Method == "GET" && (path == "device-pages" || path == "command-pages" || path == "audit-pages" || path == "rollouts") {
		extra := ""
		if path == "command-pages" {
			extra = "deviceId"
		}
		limit, cursor, err := pageInput(r.URL.Query(), extra)
		if err != nil {
			failure(w, err)
			return true
		}
		var data any
		switch path {
		case "device-pages":
			data, err = m.Store.DevicePage(ctx, actor, limit, cursor, now)
		case "command-pages":
			data, err = m.Store.CommandPage(ctx, actor, r.URL.Query().Get("deviceId"), limit, cursor)
		case "audit-pages":
			data, err = m.Store.AuditPage(ctx, actor, limit, cursor)
		case "rollouts":
			data, err = m.Store.RolloutPage(ctx, actor, limit, cursor)
		}
		if err != nil {
			failure(w, err)
		} else {
			response(w, 200, data, "")
		}
		return true
	}
	if r.Method == "GET" && path == "operational-summary" {
		if len(r.URL.Query()) != 0 {
			failure(w, ErrInvalid)
			return true
		}
		data, err := m.Store.OperationalSummary(ctx, actor, now)
		data.DeploymentEnabled = m.DeploymentConfigured
		if err != nil {
			failure(w, err)
		} else {
			response(w, 200, data, "")
		}
		return true
	}
	if r.Method == "POST" && path == "rollouts" {
		var in RolloutInput
		if !decode(w, r, &in, 64<<10) {
			return true
		}
		if IsDeployment(in.Operation) && !m.DeploymentConfigured {
			failure(w, ErrForbidden)
			return true
		}
		v, err := m.Store.CreateRollout(ctx, actor, in, now)
		if err != nil {
			failure(w, err)
		} else {
			response(w, 201, v, "")
		}
		return true
	}
	if len(parts) == 2 && parts[0] == "rollouts" && r.Method == "GET" {
		v, err := m.Store.Rollout(ctx, actor, parts[1])
		if err != nil {
			failure(w, err)
		} else {
			response(w, 200, v, "")
		}
		return true
	}
	if len(parts) == 3 && parts[0] == "rollouts" && parts[2] == "actions" && r.Method == "POST" {
		var in struct {
			Action   string `json:"action"`
			Revision int64  `json:"revision"`
		}
		if !decode(w, r, &in, 1024) {
			return true
		}
		v, err := m.Store.RolloutAction(ctx, actor, parts[1], in.Action, in.Revision, now)
		if err != nil {
			failure(w, err)
		} else {
			response(w, 200, v, "")
		}
		return true
	}
	return false
}
