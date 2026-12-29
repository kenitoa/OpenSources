package fleetdeploy

import (
	"bytes"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"io"
	"path/filepath"
	"regexp"
	"sort"

	"dotger.local/os/internal/compose"
)

// Catalog is public root-owned provisioning. It contains no credentials,
// environment values, arbitrary commands or registry authentication material.
type Catalog struct {
	SchemaVersion            int                 `json:"schemaVersion"`
	DeviceID                 string              `json:"deviceId"`
	Generation               int64               `json:"generation"`
	ManagerCertificateFile   string              `json:"managerCertificateFile"`
	ManagerCertificateSHA256 string              `json:"managerCertificateSha256"`
	ProofDirectory           string              `json:"proofDirectory"`
	ProofCommandLimit        int                 `json:"proofCommandLimit,omitempty"`
	Actors                   map[string]string   `json:"actors"`
	Artifacts                map[string]Artifact `json:"artifacts"`
}
type Artifact struct {
	ProjectID                      string          `json:"projectId"`
	ExpectedSequence               int64           `json:"expectedSequence"`
	ExpectedSourceDefinitionSHA256 string          `json:"expectedSourceDefinitionSha256"`
	Definition                     json.RawMessage `json:"definition"`
}

var pinnedImage = regexp.MustCompile(`^[a-zA-Z0-9][a-zA-Z0-9._:/-]{0,220}@sha256:[a-f0-9]{64}$`)

func CanonicalArtifact(in Artifact) (Artifact, compose.Model, error) {
	if !ID.MatchString(in.ProjectID) || in.ExpectedSequence < 0 || (in.ExpectedSequence == 0 && in.ExpectedSourceDefinitionSHA256 != "") || (in.ExpectedSequence > 0 && !SHA256.MatchString(in.ExpectedSourceDefinitionSHA256)) {
		return Artifact{}, compose.Model{}, errors.New("DEPLOYMENT_ARTIFACT_INVALID")
	}
	m, e := compose.Parse(in.Definition, nil, 16384, 16)
	if e != nil {
		return Artifact{}, m, errors.New("DEPLOYMENT_ARTIFACT_POLICY_DENIED")
	}
	for _, s := range m.Services {
		if !pinnedImage.MatchString(s.Image) || len(s.Environment) != 0 || len(s.Command) != 0 {
			return Artifact{}, m, errors.New("DEPLOYMENT_ARTIFACT_REQUIRES_PINNED_SECRET_FREE_IMAGE")
		}
	}
	canonical, e := json.Marshal(m)
	if e != nil {
		return Artifact{}, m, errors.New("DEPLOYMENT_ARTIFACT_INVALID")
	}
	in.Definition = canonical
	return in, m, nil
}
func ArtifactSHA256(in Artifact) (string, error) {
	canonical, _, e := CanonicalArtifact(in)
	if e != nil {
		return "", e
	}
	raw, _ := json.Marshal(canonical)
	sum := sha256.Sum256(raw)
	return hex.EncodeToString(sum[:]), nil
}
func DefinitionSHA256(canonical []byte) string {
	sum := sha256.Sum256(canonical)
	return hex.EncodeToString(sum[:])
}
func (c Catalog) Validate() (Catalog, error) {
	if c.ProofCommandLimit == 0 {
		c.ProofCommandLimit = 4096
	}
	if c.SchemaVersion != 1 || !ID.MatchString(c.DeviceID) || c.Generation < 1 || !SHA256.MatchString(c.ManagerCertificateSHA256) || !filepath.IsAbs(c.ProofDirectory) || filepath.Clean(c.ProofDirectory) != c.ProofDirectory || c.ProofDirectory == string(filepath.Separator) || len(c.Actors) == 0 || len(c.Actors) > 128 || len(c.Artifacts) == 0 || len(c.Artifacts) > 128 {
		return Catalog{}, errors.New("DEPLOYMENT_CATALOG_INVALID")
	}
	if c.ProofCommandLimit < 1 || c.ProofCommandLimit > 10000 {
		return Catalog{}, errors.New("DEPLOYMENT_PROOF_BUDGET_INVALID")
	}
	for remote, local := range c.Actors {
		if !ID.MatchString(remote) || !ID.MatchString(local) {
			return Catalog{}, errors.New("DEPLOYMENT_ACTOR_MAPPING_INVALID")
		}
	}
	out := c
	out.Artifacts = map[string]Artifact{}
	for digest, artifact := range c.Artifacts {
		canonical, _, e := CanonicalArtifact(artifact)
		if e != nil {
			return Catalog{}, e
		}
		actual, e := ArtifactSHA256(canonical)
		if e != nil || !SHA256.MatchString(digest) || actual != digest {
			return Catalog{}, errors.New("DEPLOYMENT_ARTIFACT_DIGEST_MISMATCH")
		}
		out.Artifacts[digest] = canonical
	}
	return out, nil
}
func Decode(raw []byte, v any) error {
	if len(raw) > 8<<20 || uniqueJSON(raw) != nil {
		return errors.New("DEPLOYMENT_JSON_INVALID")
	}
	d := json.NewDecoder(bytes.NewReader(raw))
	d.DisallowUnknownFields()
	if d.Decode(v) != nil || d.Decode(new(any)) != io.EOF {
		return errors.New("DEPLOYMENT_JSON_INVALID")
	}
	return nil
}
func uniqueJSON(raw []byte) error {
	d := json.NewDecoder(bytes.NewReader(raw))
	d.UseNumber()
	var value func(int) error
	value = func(depth int) error {
		if depth > 32 {
			return errors.New("depth")
		}
		token, e := d.Token()
		if e != nil {
			return e
		}
		delim, ok := token.(json.Delim)
		if !ok {
			return nil
		}
		switch delim {
		case '{':
			keys := map[string]bool{}
			for d.More() {
				token, e := d.Token()
				if e != nil {
					return e
				}
				key, ok := token.(string)
				if !ok || keys[key] {
					return errors.New("duplicate")
				}
				keys[key] = true
				if e = value(depth + 1); e != nil {
					return e
				}
			}
			end, e := d.Token()
			if e != nil || end != json.Delim('}') {
				return errors.New("object")
			}
		case '[':
			for d.More() {
				if e = value(depth + 1); e != nil {
					return e
				}
			}
			end, e := d.Token()
			if e != nil || end != json.Delim(']') {
				return errors.New("array")
			}
		default:
			return errors.New("delimiter")
		}
		return nil
	}
	if e := value(0); e != nil {
		return e
	}
	if _, e := d.Token(); e != io.EOF {
		return errors.New("trailing")
	}
	return nil
}
func ServiceNames(m compose.Model) []string {
	out := make([]string, 0, len(m.Services))
	for name := range m.Services {
		out = append(out, name)
	}
	sort.Strings(out)
	return out
}
