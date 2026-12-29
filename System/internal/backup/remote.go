package backup

import (
	"bytes"
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"runtime"
)

// RemoteConfig registers a pinned rclone installation and a preconfigured
// destination. Credentials remain in a private file; the web API cannot change
// these fields or supply flags. No pruning or remote credential deletion occurs.
type RemoteConfig struct {
	RcloneBinary string `json:"rcloneBinary"`
	BinarySHA256 string `json:"binarySha256"`
	ConfigFile   string `json:"configFile"`
	Destination  string `json:"destination"`
}

var remotePattern = regexp.MustCompile(`^[A-Za-z][A-Za-z0-9_-]{0,47}:[A-Za-z0-9][A-Za-z0-9_./-]{0,255}$`)
var shaPattern = regexp.MustCompile(`^[a-f0-9]{64}$`)

func LoadRemoteConfig(path string) (RemoteConfig, error) {
	var c RemoteConfig
	if !filepath.IsAbs(path) {
		return c, errors.New("remote config path must be absolute")
	}
	parent, err := canonicalDir(filepath.Dir(path))
	if err != nil {
		return c, err
	}
	r, err := os.OpenRoot(parent)
	if err != nil {
		return c, err
	}
	defer r.Close()
	b, err := readRegular(r, filepath.Base(path), 64<<10)
	if err != nil {
		return c, err
	}
	d := json.NewDecoder(bytes.NewReader(b))
	d.DisallowUnknownFields()
	if err = d.Decode(&c); err != nil {
		return c, err
	}
	if d.Decode(new(any)) != io.EOF {
		return c, errors.New("remote configuration has trailing data")
	}
	return c, c.validate()
}

func (c RemoteConfig) validate() error {
	if !filepath.IsAbs(c.RcloneBinary) || !filepath.IsAbs(c.ConfigFile) || !shaPattern.MatchString(c.BinarySHA256) || !remotePattern.MatchString(c.Destination) {
		return errors.New("remote requires absolute pinned rclone/config and a registered remote:path")
	}
	for _, segment := range regexp.MustCompile(`[:/]`).Split(c.Destination, -1) {
		if segment == ".." || segment == "." {
			return errors.New("remote traversal is not allowed")
		}
	}
	info, err := os.Lstat(c.RcloneBinary)
	if err != nil {
		return err
	}
	if !info.Mode().IsRegular() || info.Size() > 256<<20 {
		return errors.New("rclone must be a bounded regular executable")
	}
	f, err := os.Open(c.RcloneBinary)
	if err != nil {
		return err
	}
	h := sha256.New()
	_, err = io.Copy(h, f)
	f.Close()
	if err != nil {
		return err
	}
	if hex.EncodeToString(h.Sum(nil)) != c.BinarySHA256 {
		return errors.New("rclone executable digest differs from registry")
	}
	parent, err := canonicalDir(filepath.Dir(c.ConfigFile))
	if err != nil {
		return err
	}
	r, err := os.OpenRoot(parent)
	if err != nil {
		return err
	}
	defer r.Close()
	b, err := readRegular(r, filepath.Base(c.ConfigFile), 64<<10)
	if err != nil {
		return err
	}
	if len(b) == 0 {
		return errors.New("empty rclone configuration")
	}
	if runtime.GOOS != "windows" {
		i, err := r.Stat(filepath.Base(c.ConfigFile))
		if err != nil {
			return err
		}
		if i.Mode().Perm()&0077 != 0 {
			return errors.New("rclone configuration must be private")
		}
	}
	return nil
}

// Upload authenticates a local immutable archive, copies only ciphertext and
// downloads it into a fresh private directory for a full byte-hash readback.
// A successful result proves this transfer, not provider WORM or restore SLA.
func Upload(ctx context.Context, config Config, remote RemoteConfig, name, expected string) (err error) {
	if !validArchiveName(name) || !shaPattern.MatchString(expected) {
		return errors.New("invalid encrypted archive")
	}
	c, err := config.validate(false)
	if err != nil {
		return err
	}
	if err = remote.validate(); err != nil {
		return err
	}
	r, repo, err := openRepository(c.RepositoryDir)
	if err != nil {
		return err
	}
	defer r.Close()
	unlock, err := lock(r)
	if err != nil {
		return err
	}
	defer func() {
		if e := unlock(); err == nil {
			err = e
		}
	}()
	stage, err := os.MkdirTemp(c.RepositoryDir, ".remote-verify-")
	if err != nil {
		return err
	}
	defer func() {
		for _, p := range []string{"upload.dgbak", "readback.dgbak"} {
			if e := os.Remove(filepath.Join(stage, p)); e != nil && !os.IsNotExist(e) && err == nil {
				err = e
			}
		}
		if e := os.Remove(stage); e != nil && err == nil {
			err = e
		}
	}()
	local := filepath.Join(stage, "upload.dgbak")
	size, err := stageUpload(ctx, r, name, c.MaxDatabaseBytes*2+1<<20, local, expected)
	if err != nil {
		return err
	}
	destination := remote.Destination + "/" + repo.ID + "/" + name
	invoke := func(source, target string, immutable bool) error {
		args := []string{"copyto", source, target, "--config", remote.ConfigFile, "--retries", "1", "--low-level-retries", "1", "--contimeout", "15s", "--timeout", "60s", "--log-level", "ERROR"}
		if immutable {
			args = append(args, "--immutable")
		}
		cmd := exec.CommandContext(ctx, remote.RcloneBinary, args...)
		cmd.Dir = stage
		cmd.Env = []string{"PATH=/usr/bin:/bin", "HOME=" + stage}
		if runtime.GOOS == "windows" {
			cmd.Env = append(cmd.Env, "SystemRoot="+os.Getenv("SystemRoot"))
		}
		cmd.Stdout = io.Discard
		cmd.Stderr = io.Discard
		if cmd.Run() != nil {
			return errors.New("encrypted remote transfer/readback failed; inspect remote existence before retry")
		}
		return nil
	}
	if err = invoke(local, destination, true); err != nil {
		return err
	}
	// Release the staged ciphertext before the equally sized readback begins.
	if err = os.Remove(local); err != nil {
		return err
	}
	readback := filepath.Join(stage, "readback.dgbak")
	if err = invoke(destination, readback, false); err != nil {
		return err
	}
	opened, err := os.Open(readback)
	if err != nil {
		return err
	}
	defer opened.Close()
	info, err := opened.Stat()
	if err != nil || !info.Mode().IsRegular() || info.Size() != size {
		return errors.New("remote readback length differs")
	}
	h := sha256.New()
	if _, err = io.Copy(h, &applicationContextReader{ctx: ctx, r: io.LimitReader(opened, size+1)}); err != nil {
		return err
	}
	if hex.EncodeToString(h.Sum(nil)) != expected {
		return errors.New("remote readback digest differs")
	}
	return nil
}

func stageUpload(ctx context.Context, r *os.Root, name string, limit int64, local, expected string) (int64, error) {
	f, size, err := openRegular(r, name, limit)
	if err != nil {
		return 0, err
	}
	defer f.Close()
	out, err := os.OpenFile(local, os.O_WRONLY|os.O_CREATE|os.O_EXCL, 0600)
	if err != nil {
		return 0, err
	}
	h := sha256.New()
	n, copyErr := io.Copy(io.MultiWriter(out, h), &applicationContextReader{ctx: ctx, r: io.LimitReader(f, size+1)})
	if err = errors.Join(copyErr, out.Close(), ctx.Err()); err != nil {
		return 0, err
	}
	if n != size || hex.EncodeToString(h.Sum(nil)) != expected {
		return 0, errors.New("archive changed before transfer")
	}
	return size, nil
}
