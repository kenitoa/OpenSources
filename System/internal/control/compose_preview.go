package control

import (
	"context"
	"encoding/json"
	"errors"
	"maps"
	"net/http"
	"slices"
	"time"

	"dotger.local/os/internal/compose"
	"dotger.local/os/internal/compose/yamlimport"
	"dotger.local/os/internal/domain"
	"dotger.local/os/internal/security"
	"dotger.local/os/internal/store"
)

func (s *Server) parseComposeDocument(raw []byte) (compose.Model, []byte, error) {
	// A JSON object is the original closed profile. YAML travels as a JSON
	// string so the browser never parses the document or rewrites keys.
	if len(raw) != 0 && raw[0] == '"' {
		var source string
		if err := json.Unmarshal(raw, &source); err != nil {
			return compose.Model{}, nil, err
		}
		normalized, err := yamlimport.Normalize([]byte(source))
		if err != nil {
			return compose.Model{}, nil, err
		}
		raw = normalized
	}
	model, err := compose.ParseWithPublishIP(raw, nil, 16384, 16, s.cfg.PublishIP)
	if err != nil {
		return model, nil, err
	}
	definition, err := json.Marshal(model)
	// hostd revalidates the canonical document, whose escaped representation
	// may exceed the input size even when the source fit the editor.
	if len(definition) > compose.MaxDefinitionBytes {
		return model, nil, compose.ErrDefinitionSize
	}
	return model, definition, err
}

// Never embed compose.Service here. Environment values and commands are private
// even when the administrator requests a preview.
type reviewedService struct {
	Name      string          `json:"name"`
	Change    string          `json:"change"`
	Image     string          `json:"image"`
	MemoryMiB int64           `json:"memoryMiB"`
	CPUs      float64         `json:"cpus"`
	ReadOnly  bool            `json:"readOnly"`
	Ports     []compose.Port  `json:"ports,omitempty"`
	Mounts    []compose.Mount `json:"mounts,omitempty"`
	DependsOn []string        `json:"dependsOn,omitempty"`
}

type deploymentPreview struct {
	HostMemory       *capacity              `json:"hostMemory,omitempty"`
	DataDisk         *capacity              `json:"dataDisk,omitempty"`
	ExpectedSequence int64                  `json:"expectedSequence"`
	AppliedSequence  int64                  `json:"appliedSequence"`
	DefinitionHash   string                 `json:"definitionHash"`
	Services         []reviewedService      `json:"services"`
	RemovedServices  []string               `json:"removedServices,omitempty"`
	RemovedVolumes   []string               `json:"removedVolumes,omitempty"`
	PortsChecked     bool                   `json:"portsChecked"`
	PortConflicts    []compose.PortConflict `json:"portConflicts,omitempty"`
}

// Diagnostics must not prevent offline drafts. Don't read the engine at all
// when a project publishes no ports. Never include the raw inventory in a review.
func (s *Server) checkComposePorts(ctx context.Context, project string, model compose.Model, preview *deploymentPreview) {
	if !model.HasPublishedPorts() {
		return
	}
	ctx, cancel := context.WithTimeout(ctx, 4*time.Second)
	defer cancel()
	status, err := s.cfg.Broker.Status(ctx)
	if err != nil || !status.Connected {
		return
	}
	var inventory []compose.ContainerPorts
	if err := s.cfg.Broker.request(ctx, http.MethodGet, "/v1/containers", nil, &inventory); err != nil {
		return
	}
	preview.PortsChecked = true
	preview.PortConflicts = model.PortConflicts(project, inventory)
}

func serviceChange(before compose.Model, name string, current compose.Service) string {
	old, exists := before.Services[name]
	if !exists {
		return "added"
	}
	if old.Image == current.Image && old.MemoryMiB == current.MemoryMiB && old.CPUs == current.CPUs &&
		old.ReadOnly == current.ReadOnly && slices.Equal(old.Ports, current.Ports) &&
		slices.Equal(old.Volumes, current.Volumes) && slices.Equal(old.DependsOn, current.DependsOn) &&
		slices.Equal(old.Command, current.Command) && maps.Equal(old.Environment, current.Environment) {
		return "unchanged"
	}
	return "changed"
}

func (s *Server) composePreview(w http.ResponseWriter, r *http.Request, u domain.User, _ string) {
	if !s.admin(w, r, u) {
		return
	}
	project := r.PathValue("id")
	// The catalog route has no project yet. Never fall back to a different
	// project if a supplied ID is missing or inaccessible.
	var latest []store.ComposeRevision
	if project != "" {
		items, err := s.cfg.Store.ComposeRevisions(r.Context(), u, project, 1, 0)
		if err != nil {
			s.fail(w, r, err)
			return
		}
		latest = items
	}
	var preview deploymentPreview
	var before compose.Model
	if len(latest) != 0 {
		head := latest[0]
		switch head.State {
		case "queued", "running", "needs_attention":
			s.fail(w, r, store.ErrConflict)
			return
		}
		preview.ExpectedSequence = head.Sequence
	}

	var raw json.RawMessage
	if !s.decode(w, r, &raw) {
		return
	}
	model, definition, err := s.parseComposeDocument(raw)
	if err != nil {
		code := "COMPOSE_POLICY_DENIED"
		var policy *compose.PolicyError
		if errors.As(err, &policy) {
			code = policy.Code
		}
		s.failure(w, r, 400, code, "Check the supported Compose profile")
		return
	}
	preview.DefinitionHash = security.Digest(string(definition))
	if preview.ExpectedSequence > 0 {
		applied, err := s.cfg.Store.LastAppliedCompose(r.Context(), u, project, preview.ExpectedSequence)
		if err != nil {
			s.fail(w, r, err)
			return
		}
		if applied != nil {
			_, source, err := s.composeSource(r.Context(), u, project, applied.ID)
			if err == nil {
				err = json.Unmarshal(source, &before)
			}
			if err != nil {
				s.fail(w, r, err)
				return
			}
			preview.AppliedSequence = applied.Sequence
		}
	}
	for _, name := range slices.Sorted(maps.Keys(model.Services)) {
		service := model.Services[name]
		preview.Services = append(preview.Services, reviewedService{
			Name: name, Change: serviceChange(before, name, service), Image: service.Image,
			MemoryMiB: service.MemoryMiB, CPUs: service.CPUs, ReadOnly: service.ReadOnly,
			Ports: service.Ports, Mounts: service.Volumes, DependsOn: service.DependsOn,
		})
	}
	for name := range before.Services {
		if _, found := model.Services[name]; !found {
			preview.RemovedServices = append(preview.RemovedServices, name)
		}
	}
	for name := range before.Volumes {
		if _, found := model.Volumes[name]; !found {
			preview.RemovedVolumes = append(preview.RemovedVolumes, name)
		}
	}
	slices.Sort(preview.RemovedServices)
	slices.Sort(preview.RemovedVolumes)
	// This point-in-time observation does not reserve resources or change the
	// dashboard's CPU/traffic sampling interval.
	var metrics hostMetrics
	platformMetrics(&metrics, s.cfg.DataDir)
	preview.HostMemory, preview.DataDisk = metrics.Memory, metrics.Disk
	s.checkComposePorts(r.Context(), project, model, &preview)
	s.write(w, r, 200, preview, nil)
}
