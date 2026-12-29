package main

import (
	"encoding/json"
	"errors"
	"io"
	"os"

	"dotger.local/os/internal/fleetdeploy"
)

// artifactDigest validates the same restricted model as the node catalog.
// It has no store, signer, network or provisioning side effect.
func artifactDigest(path string, out io.Writer) error {
	f, err := os.Open(path)
	if err != nil {
		return errors.New("artifact file unavailable")
	}
	defer f.Close()
	info, err := f.Stat()
	if err != nil || !info.Mode().IsRegular() || info.Size() > 8<<20 {
		return errors.New("artifact file invalid")
	}
	raw, err := io.ReadAll(io.LimitReader(f, (8<<20)+1))
	if err != nil || len(raw) > 8<<20 {
		return errors.New("artifact file invalid")
	}
	var input fleetdeploy.Artifact
	if fleetdeploy.Decode(raw, &input) != nil {
		return errors.New("artifact JSON invalid")
	}
	canonical, _, err := fleetdeploy.CanonicalArtifact(input)
	if err != nil {
		return err
	}
	digest, err := fleetdeploy.ArtifactSHA256(canonical)
	if err != nil {
		return err
	}
	return json.NewEncoder(out).Encode(struct {
		SHA256   string               `json:"artifactSha256"`
		Artifact fleetdeploy.Artifact `json:"artifact"`
	}{digest, canonical})
}
