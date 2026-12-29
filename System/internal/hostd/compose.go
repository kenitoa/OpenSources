package hostd

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"io"
	"net/url"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"strings"

	"dotger.local/os/internal/compose"
	"dotger.local/os/internal/engine"
)

type Composer interface {
	Run(context.Context, string, compose.Operation, []byte) error
}
type ComposeRunner struct{ binary, socket, workRoot string }

// NewComposeRunner is configured only by the trusted host service startup flags.
// No browser request can select a binary, socket, directory or CLI argument.
func NewComposeRunner(binary, socket, workRoot string) (*ComposeRunner, error) {
	if runtime.GOOS != "linux" || !filepath.IsAbs(binary) || !filepath.IsAbs(socket) || !filepath.IsAbs(workRoot) {
		return nil, &engine.Error{Code: "COMPOSE_UNAVAILABLE", Message: "Compose execution requires explicit absolute Linux host paths"}
	}
	if err := os.MkdirAll(workRoot, 0700); err != nil {
		return nil, err
	}
	if err := os.Chmod(workRoot, 0700); err != nil {
		return nil, err
	}
	return &ComposeRunner{binary: binary, socket: socket, workRoot: workRoot}, nil
}
func (c *ComposeRunner) Run(ctx context.Context, operation string, v compose.Operation, document []byte) error {
	work, err := os.MkdirTemp(c.workRoot, "operation-")
	if err != nil {
		return &engine.Error{Code: "COMPOSE_UNAVAILABLE", Message: "Cannot create private Compose workspace"}
	}
	defer os.RemoveAll(work)
	config := filepath.Join(work, "config")
	if err = os.Mkdir(config, 0700); err != nil {
		return err
	}
	base := []string{"--host", "unix://" + c.socket, "compose", "--ansi", "never", "--project-name", compose.ProjectName(v.ProjectID), "--project-directory", work, "--env-file", "/dev/null", "-f", "-"}
	run := func(args []string) error {
		cmd := exec.CommandContext(ctx, c.binary, args...)
		cmd.Dir = work
		cmd.Env = []string{"PATH=/usr/bin:/bin", "HOME=" + work, "DOCKER_CONFIG=" + config, "COMPOSE_DISABLE_ENV_FILE=1", "COMPOSE_PARALLEL_LIMIT=2", "LANG=C.UTF-8"}
		cmd.Stdin = bytes.NewReader(document)
		cmd.Stdout = io.Discard
		cmd.Stderr = io.Discard
		configureComposeProcess(cmd)
		return cmd.Run()
	}
	if err = run(append(append([]string{}, base...), "config", "--quiet", "--no-interpolate", "--no-env-resolution")); err != nil {
		return &engine.Error{Code: "COMPOSE_VALIDATION_FAILED", Message: "The installed Compose plugin could not validate the supported project; inspect the host toolchain"}
	}
	args := append([]string{}, base...)
	if operation == "compose.apply" {
		args = append(args, "up", "--detach", "--no-build", "--pull", "missing", "--remove-orphans", "--wait", "--wait-timeout", "120")
	} else if operation == "compose.stop" {
		args = append(args, "stop", "--timeout", "10")
	} else {
		return &engine.Error{Code: "COMPOSE_POLICY_DENIED", Message: "Unsupported Compose operation"}
	}
	if err = run(args); err != nil {
		return &engine.Error{Code: "OUTCOME_UNKNOWN", Message: "Compose may have changed some services; inspect the project before issuing another deployment", Uncertain: true}
	}
	return nil
}
func (s *Server) SetComposer(c Composer) { s.composer = c }

func (s *Server) executeCompose(ctx context.Context, op Operation, v compose.Operation) (json.RawMessage, error) {
	if s.composer == nil {
		return nil, &engine.Error{Code: "COMPOSE_UNAVAILABLE", Message: "Web Compose execution has not been enabled by the host administrator"}
	}
	m, err := compose.ParseWithPublishIP(v.Definition, s.policy.Registries, s.policy.MaxMemoryMiB, s.policy.MaxCPUs, s.policy.PublishIP)
	if err != nil {
		return nil, &engine.Error{Code: "COMPOSE_POLICY_DENIED", Message: "Compose host policy denied the project"}
	}
	// Never adopt a pre-existing Compose namespace or named volume implicitly.
	filters, _ := json.Marshal(map[string][]string{"label": {"com.docker.compose.project=" + compose.ProjectName(v.ProjectID)}})
	raw, err := s.engine.Read(ctx, "/containers/json?all=1&filters="+url.QueryEscape(string(filters)))
	if err != nil {
		return nil, err
	}
	var rows []struct {
		Labels map[string]string `json:"Labels"`
	}
	if json.Unmarshal(raw, &rows) != nil {
		return nil, &engine.Error{Code: "ENGINE_RESPONSE_INVALID", Message: "Cannot verify project ownership"}
	}
	for _, row := range rows {
		if row.Labels["io.dotger.managed"] != "true" || row.Labels["io.dotger.project"] != v.ProjectID {
			return nil, &engine.Error{Code: "DENIED_EXTERNAL_RESOURCE", Message: "An unmanaged container occupies the Compose namespace"}
		}
	}
	for name := range m.Volumes {
		raw, err = s.engine.Read(ctx, "/volumes/"+url.PathEscape(compose.ProjectName(v.ProjectID)+"_"+name))
		if err != nil {
			var ee *engine.Error
			if errors.As(err, &ee) && ee.Code == "RESOURCE_NOT_FOUND" {
				continue
			}
			return nil, err
		}
		var volume struct {
			Labels map[string]string `json:"Labels"`
		}
		if json.Unmarshal(raw, &volume) != nil {
			return nil, &engine.Error{Code: "ENGINE_RESPONSE_INVALID", Message: "Cannot verify volume ownership"}
		}
		if volume.Labels["io.dotger.managed"] != "true" || volume.Labels["io.dotger.project"] != v.ProjectID {
			return nil, &engine.Error{Code: "DENIED_EXTERNAL_RESOURCE", Message: "An unmanaged volume occupies the Compose namespace"}
		}
	}
	raw, err = s.engine.Read(ctx, "/networks/"+url.PathEscape(compose.ProjectName(v.ProjectID)+"_default"))
	if err == nil {
		var network struct {
			Labels map[string]string `json:"Labels"`
		}
		if json.Unmarshal(raw, &network) != nil {
			return nil, &engine.Error{Code: "ENGINE_RESPONSE_INVALID", Message: "Cannot verify network ownership"}
		}
		if network.Labels["io.dotger.managed"] != "true" || network.Labels["io.dotger.project"] != v.ProjectID {
			return nil, &engine.Error{Code: "DENIED_EXTERNAL_RESOURCE", Message: "An unmanaged network occupies the Compose namespace"}
		}
	} else {
		var ee *engine.Error
		if !errors.As(err, &ee) || ee.Code != "RESOURCE_NOT_FOUND" {
			return nil, err
		}
	}
	document, err := m.Render(v.ProjectID)
	if err != nil {
		return nil, err
	}
	// The queue can outlive a review. Recheck current port ownership before
	// starting Compose, so known conflicts do not cause a partial recreation.
	if op.Operation == "compose.apply" && m.HasPublishedPorts() {
		raw, err := s.engine.Read(ctx, "/containers/json")
		if err != nil {
			return nil, err
		}
		var inventory []compose.ContainerPorts
		if json.Unmarshal(raw, &inventory) != nil || inventory == nil {
			return nil, &engine.Error{Code: "ENGINE_RESPONSE_INVALID", Message: "Cannot verify published ports"}
		}
		if len(m.PortConflicts(v.ProjectID, inventory)) > 0 {
			return nil, &engine.Error{Code: "RESOURCE_CONFLICT", Message: "A published port is in use by another container"}
		}
	}
	if err = s.composer.Run(ctx, op.Operation, v, document); err != nil {
		return nil, err
	}
	return json.Marshal(map[string]string{"projectId": v.ProjectID, "status": strings.TrimPrefix(op.Operation, "compose.")})
}
