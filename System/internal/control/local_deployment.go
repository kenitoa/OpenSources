package control

import (
	"context"
	"crypto/sha256"
	"crypto/x509"
	"encoding/hex"
	"encoding/json"
	"encoding/pem"
	"errors"
	"sort"
	"strings"
	"sync"
	"time"

	"dotger.local/os/internal/compose"
	"dotger.local/os/internal/domain"
	"dotger.local/os/internal/fleet"
	"dotger.local/os/internal/fleetdeploy"
	"dotger.local/os/internal/security"
	"dotger.local/os/internal/store"
)

const LocalDeploymentSocket = "/run/dotger-fleet-deployment/control.sock"

type LocalDeploymentService struct {
	catalog     fleetdeploy.Catalog
	certificate *x509.Certificate
	store       *store.Store
	vault       *security.Vault
	broker      *Broker
	proofMu     sync.Mutex
	proofSlots  map[string]bool
	proofLegacy int
}
type localDeploymentRequest struct {
	SchemaVersion int                       `json:"schemaVersion"`
	RequestID     string                    `json:"requestId"`
	Operation     string                    `json:"operation"`
	Authorization fleetdeploy.Authorization `json:"authorization"`
	ReferenceID   string                    `json:"referenceId,omitempty"`
}
type localDeploymentResponse struct {
	Data  any                   `json:"data"`
	Error *localDeploymentError `json:"error"`
	Meta  map[string]string     `json:"meta"`
}
type localDeploymentError struct {
	Code    string `json:"code"`
	Message string `json:"message"`
}

func NewLocalDeploymentService(catalogFile string, db *store.Store, vault *security.Vault, broker *Broker) (*LocalDeploymentService, error) {
	raw, e := readLocalDeploymentProvision(catalogFile, 8<<20)
	if e != nil {
		return nil, e
	}
	var catalog fleetdeploy.Catalog
	if e = fleetdeploy.Decode(raw, &catalog); e != nil {
		return nil, e
	}
	catalog, e = catalog.Validate()
	if e != nil {
		return nil, e
	}
	certBytes, e := readLocalDeploymentProvision(catalog.ManagerCertificateFile, 64<<10)
	if e != nil {
		return nil, e
	}
	block, rest := pem.Decode(certBytes)
	if block == nil || block.Type != "CERTIFICATE" || len(strings.TrimSpace(string(rest))) != 0 {
		return nil, errors.New("DEPLOYMENT_MANAGER_CERTIFICATE_INVALID")
	}
	certificate, e := x509.ParseCertificate(block.Bytes)
	if e != nil || fleetdeploy.CertificateSHA256(certificate) != catalog.ManagerCertificateSHA256 {
		return nil, errors.New("DEPLOYMENT_MANAGER_CERTIFICATE_PIN_MISMATCH")
	}
	if e = validateLocalDeploymentProofDirectory(catalog.ProofDirectory); e != nil {
		return nil, e
	}
	return newLocalDeploymentService(catalog, certificate, db, vault, broker)
}
func newLocalDeploymentService(catalog fleetdeploy.Catalog, certificate *x509.Certificate, db *store.Store, vault *security.Vault, broker *Broker) (*LocalDeploymentService, error) {
	if db == nil || vault == nil || broker == nil || certificate == nil {
		return nil, errors.New("DEPLOYMENT_LOCAL_DEPENDENCIES_REQUIRED")
	}
	validated, e := catalog.Validate()
	if e != nil || fleetdeploy.CertificateSHA256(certificate) != catalog.ManagerCertificateSHA256 {
		return nil, errors.New("DEPLOYMENT_CATALOG_INVALID")
	}
	s := &LocalDeploymentService{catalog: validated, certificate: certificate, store: db, vault: vault, broker: broker}
	if e = s.loadProofBudget(); e != nil {
		return nil, e
	}
	return s, nil
}
func localDeploymentIDs(claims fleetdeploy.Claims) (string, string) {
	raw := claims.DeviceID + "\n" + claims.CommandID + "\n" + jsonNumber(claims.Generation) + "\n" + claims.RequestSHA256
	job := security.Digest("dotger-fleet-compose-job-v1\n" + raw)[:32]
	revision := security.Digest("dotger-fleet-compose-revision-v1\n" + raw)[:32]
	return job, revision
}
func claimsCommand(c fleetdeploy.Claims) fleet.Command {
	return fleet.Command{ID: c.CommandID, DeviceID: c.DeviceID, Generation: c.Generation, Operation: c.Operation, TargetID: c.ArtifactSHA256}
}
func (s *LocalDeploymentService) authorize(ctx context.Context, authorization fleetdeploy.Authorization, allowExpired bool) (fleetdeploy.Claims, fleetdeploy.Artifact, domain.User, error) {
	claims, e := fleetdeploy.VerifyAuthorization(authorization, s.certificate, time.Now().UTC(), allowExpired)
	if e != nil {
		return claims, fleetdeploy.Artifact{}, domain.User{}, e
	}
	if claims.Operation != "compose.apply" || claims.DeviceID != s.catalog.DeviceID || claims.Generation != s.catalog.Generation || fleet.CommandDigest(claimsCommand(claims)) != claims.RequestSHA256 {
		return claims, fleetdeploy.Artifact{}, domain.User{}, fleetdeploy.ErrDenied
	}
	artifact, ok := s.catalog.Artifacts[claims.ArtifactSHA256]
	localActor := s.catalog.Actors[claims.ActorID]
	if !ok || localActor == "" {
		return claims, artifact, domain.User{}, fleetdeploy.ErrDenied
	}
	actor, e := s.store.UserByID(ctx, localActor)
	if e != nil {
		return claims, artifact, domain.User{}, e
	}
	if actor.ID == "" || !domain.CanAdmin(actor.Role) {
		return claims, artifact, actor, fleetdeploy.ErrDenied
	}
	if _, e = s.store.Project(ctx, actor, artifact.ProjectID); e != nil {
		return claims, artifact, actor, e
	}
	return claims, artifact, actor, nil
}
func (s *LocalDeploymentService) start(ctx context.Context, a fleetdeploy.Authorization) (fleet.Delegation, error) {
	claims, artifact, actor, e := s.authorize(ctx, a, false)
	if e != nil {
		return fleet.Delegation{}, e
	}
	jobID, revisionID := localDeploymentIDs(claims)
	if e = s.proofCapacity(jobID); e != nil {
		return fleet.Delegation{}, e
	}
	payload, e := json.Marshal(compose.Operation{ProjectID: artifact.ProjectID, Definition: artifact.Definition})
	if e != nil {
		return fleet.Delegation{}, e
	}
	encrypted, e := s.vault.Encrypt(payload, jobID)
	if e != nil {
		return fleet.Delegation{}, e
	}
	definition, e := s.vault.Encrypt(artifact.Definition, "compose:"+revisionID)
	if e != nil {
		return fleet.Delegation{}, e
	}
	definitionHash := fleetdeploy.DefinitionSHA256(artifact.Definition)
	v := store.ComposeRevision{ID: revisionID, ProjectID: artifact.ProjectID, Definition: definition, DefinitionHash: definitionHash, Operation: "compose.apply"}
	key := "fleet-compose-" + claims.DeviceID + "-" + claims.CommandID
	requestHash := security.Digest("fleet-compose-v1\n" + claims.RequestSHA256 + "\n" + claims.ArtifactSHA256 + "\n" + artifact.ProjectID + "\n" + definitionHash + "\n" + jsonNumber(artifact.ExpectedSequence))
	v, job, _, e := s.store.QueueComposeBoundSource(ctx, actor, v, domain.Job{ID: jobID, Operation: "compose.apply", TargetID: artifact.ProjectID, Payload: encrypted}, artifact.ExpectedSequence, artifact.ExpectedSourceDefinitionSHA256, key, requestHash, time.Now().UTC())
	if e != nil {
		return fleet.Delegation{}, e
	}
	if v.ID != revisionID || job.ID != jobID || v.DefinitionHash != definitionHash || v.Sequence != artifact.ExpectedSequence+1 {
		return fleet.Delegation{}, errors.New("DEPLOYMENT_COMMIT_BINDING_INVALID")
	}
	return fleet.Delegation{ReferenceID: job.ID, CommandID: claims.CommandID, DeviceID: claims.DeviceID, Generation: claims.Generation, RequestSHA256: claims.RequestSHA256, ArtifactSHA256: claims.ArtifactSHA256}, nil
}
func (s *LocalDeploymentService) observe(ctx context.Context, a fleetdeploy.Authorization, reference string) fleet.Result {
	claims, artifact, actor, e := s.authorize(ctx, a, true)
	if e != nil {
		return fleet.Result{State: "needs_attention", ErrorCode: "DEPLOYMENT_AUTHORIZATION_RECHECK_FAILED"}
	}
	jobID, revisionID := localDeploymentIDs(claims)
	if reference != "" && reference != jobID {
		return fleet.Result{State: "needs_attention", ErrorCode: "DEPLOYMENT_RECEIPT_MISMATCH"}
	}
	// This is a lookup of a committed tuple, including after a lost Start ACK.
	// No path here calls QueueCompose or starts another Docker operation.
	job, e := s.store.Job(ctx, actor, jobID)
	if e != nil {
		return fleet.Result{State: "needs_attention", ErrorCode: "DEPLOYMENT_COMMIT_NOT_FOUND"}
	}
	revision, e := s.store.ComposeRevision(ctx, actor, artifact.ProjectID, revisionID)
	if e != nil || job.ActorID != actor.ID || job.Operation != "compose.apply" || job.TargetID != artifact.ProjectID || revision.JobID != jobID || revision.Sequence != artifact.ExpectedSequence+1 || revision.DefinitionHash != fleetdeploy.DefinitionSHA256(artifact.Definition) {
		return fleet.Result{State: "needs_attention", ErrorCode: "DEPLOYMENT_COMMIT_BINDING_INVALID"}
	}
	plain, e := s.vault.Decrypt(revision.Definition, "compose:"+revisionID)
	if e != nil || fleetdeploy.DefinitionSHA256(plain) != revision.DefinitionHash {
		return fleet.Result{State: "needs_attention", ErrorCode: "DEPLOYMENT_STORED_DEFINITION_INVALID"}
	}
	switch job.State {
	case "queued", "running":
		return fleet.Result{State: "in_progress"}
	case "failed", "cancelled":
		return fleet.Result{State: "failed", ErrorCode: "LOCAL_COMPOSE_JOB_FAILED"}
	case "needs_attention":
		return fleet.Result{State: "needs_attention", ErrorCode: "LOCAL_COMPOSE_OUTCOME_UNKNOWN"}
	case "succeeded":
	default:
		return fleet.Result{State: "needs_attention", ErrorCode: "LOCAL_COMPOSE_STATE_INVALID"}
	}
	latest, e := s.store.ComposeRevisions(ctx, actor, artifact.ProjectID, 1, 0)
	if e != nil || len(latest) != 1 || latest[0].ID != revisionID || latest[0].Sequence != revision.Sequence || latest[0].DefinitionHash != revision.DefinitionHash {
		return fleet.Result{State: "needs_attention", ErrorCode: "DEPLOYMENT_GENERATION_SUPERSEDED"}
	}
	model, e := compose.Parse(artifact.Definition, nil, 16384, 16)
	if e != nil {
		return fleet.Result{State: "needs_attention", ErrorCode: "DEPLOYMENT_ARTIFACT_INVALID"}
	}
	var rows []struct {
		ID                   string `json:"Id"`
		Image, State, Status string
		ProjectManaged       bool
		Labels               map[string]string
	}
	if e = s.broker.request(ctx, "GET", "/v1/containers", nil, &rows); e != nil || len(rows) > 2000 {
		if time.Since(job.UpdatedAt) > 5*time.Minute {
			return fleet.Result{State: "needs_attention", ErrorCode: "DEPLOYMENT_RUNTIME_OBSERVATION_TIMEOUT"}
		}
		return fleet.Result{State: "in_progress"}
	}
	type member struct {
		ID      string `json:"id"`
		Service string `json:"service"`
		Image   string `json:"image"`
		Health  string `json:"health"`
	}
	members := []member{}
	seen := map[string]bool{}
	for _, row := range rows {
		if row.Labels["io.dotger.project"] != artifact.ProjectID {
			continue
		}
		name := row.Labels["io.dotger.service"]
		service, ok := model.Services[name]
		if !ok || seen[name] || !row.ProjectManaged || !fleetdeploy.SHA256.MatchString(row.ID) || row.Labels["io.dotger.definition-sha256"] != revision.DefinitionHash || row.Image != service.Image {
			return fleet.Result{State: "needs_attention", ErrorCode: "DEPLOYMENT_RUNTIME_MEMBERSHIP_MISMATCH"}
		}
		seen[name] = true
		if row.State != "running" || !strings.HasSuffix(row.Status, " (healthy)") {
			if time.Since(job.UpdatedAt) > 5*time.Minute {
				return fleet.Result{State: "needs_attention", ErrorCode: "DEPLOYMENT_APPLICATION_HEALTH_TIMEOUT"}
			}
			return fleet.Result{State: "in_progress"}
		}
		members = append(members, member{ID: row.ID, Service: name, Image: row.Image, Health: "healthy"})
	}
	if len(seen) != len(model.Services) {
		if time.Since(job.UpdatedAt) > 5*time.Minute {
			return fleet.Result{State: "needs_attention", ErrorCode: "DEPLOYMENT_APPLICATION_MEMBERS_MISSING"}
		}
		return fleet.Result{State: "in_progress"}
	}
	latest, e = s.store.ComposeRevisions(ctx, actor, artifact.ProjectID, 1, 0)
	if e != nil || len(latest) != 1 || latest[0].ID != revisionID || latest[0].DefinitionHash != revision.DefinitionHash {
		return fleet.Result{State: "needs_attention", ErrorCode: "DEPLOYMENT_GENERATION_SUPERSEDED"}
	}
	sort.Slice(members, func(i, j int) bool { return members[i].Service < members[j].Service })
	now := time.Now().UTC()
	proof := map[string]any{"schemaVersion": 1, "commandId": claims.CommandID, "deviceId": claims.DeviceID, "generation": claims.Generation, "artifactSha256": claims.ArtifactSHA256, "requestSha256": claims.RequestSHA256, "referenceId": jobID, "projectId": artifact.ProjectID, "revisionId": revisionID, "sequence": revision.Sequence, "definitionSha256": revision.DefinitionHash, "members": members, "observedAt": now.Unix()}
	raw, _ := json.Marshal(proof)
	sum := sha256.Sum256(raw)
	if e = s.persistProof(jobID, hex.EncodeToString(sum[:]), raw); e != nil {
		return fleet.Result{State: "needs_attention", ErrorCode: "DEPLOYMENT_PROOF_PERSISTENCE_FAILED"}
	}
	return fleet.Result{State: "succeeded", Evidence: &fleet.DeploymentEvidence{ArtifactSHA256: claims.ArtifactSHA256, RequestSHA256: claims.RequestSHA256, ReferenceID: jobID, Outcome: "HEALTHY", ObservedAt: now.Unix(), ProofSHA256: hex.EncodeToString(sum[:])}}
}
func (s *LocalDeploymentService) handle(ctx context.Context, r localDeploymentRequest) localDeploymentResponse {
	failure := func(code string) localDeploymentResponse {
		return localDeploymentResponse{Error: &localDeploymentError{Code: code, Message: "Local deployment policy or durable state requires review."}, Meta: map[string]string{"requestId": r.RequestID}}
	}
	if r.SchemaVersion != 1 || !fleetdeploy.ID.MatchString(r.RequestID) {
		return failure("DEPLOYMENT_RPC_INVALID")
	}
	switch r.Operation {
	case "start":
		if r.ReferenceID != "" {
			return failure("DEPLOYMENT_RPC_INVALID")
		}
		receipt, e := s.start(ctx, r.Authorization)
		if e != nil {
			code := "DEPLOYMENT_LOCAL_REJECTED"
			if errors.Is(e, store.ErrConflict) {
				code = "DEPLOYMENT_SEQUENCE_CONFLICT"
			} else if errors.Is(e, fleetdeploy.ErrDenied) || errors.Is(e, store.ErrForbidden) {
				code = "DEPLOYMENT_AUTHORIZATION_DENIED"
			}
			return failure(code)
		}
		return localDeploymentResponse{Data: receipt, Meta: map[string]string{"requestId": r.RequestID}}
	case "observe":
		return localDeploymentResponse{Data: s.observe(ctx, r.Authorization, r.ReferenceID), Meta: map[string]string{"requestId": r.RequestID}}
	default:
		return failure("DEPLOYMENT_OPERATION_DENIED")
	}
}
