package backup

import (
	"bytes"
	"encoding/json"
	"errors"
	"io"
	"os"
	"path/filepath"

	"filippo.io/age"
)

func LoadVolumeConfig(path string) (VolumeConfig, error) {
	var c VolumeConfig
	b, err := rootPrivateFile(path, 64<<10)
	if err != nil {
		return c, err
	}
	d := json.NewDecoder(bytes.NewReader(b))
	d.DisallowUnknownFields()
	if err = d.Decode(&c); err != nil {
		return c, err
	}
	if d.Decode(new(any)) != io.EOF {
		return c, errors.New("volume configuration has trailing data")
	}
	return c, nil
}
func GenerateVolumeIdentity(path string) (string, error) {
	if !filepath.IsAbs(path) {
		return "", errors.New("identity path must be absolute")
	}
	parent, err := canonicalDir(filepath.Dir(path))
	if err != nil {
		return "", err
	}
	r, err := os.OpenRoot(parent)
	if err != nil {
		return "", err
	}
	defer r.Close()
	id, err := age.GenerateX25519Identity()
	if err != nil {
		return "", err
	}
	f, err := r.OpenFile(filepath.Base(path), os.O_WRONLY|os.O_CREATE|os.O_EXCL, 0600)
	if err != nil {
		return "", err
	}
	if _, err = f.WriteString(id.String() + "\n"); err == nil {
		err = f.Sync()
	}
	ce := f.Close()
	if err != nil {
		return "", err
	}
	if ce != nil {
		return "", ce
	}
	if err = syncDir(parent); err != nil {
		return "", err
	}
	return id.Recipient().String(), nil
}
