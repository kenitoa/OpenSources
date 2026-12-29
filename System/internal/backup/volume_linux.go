//go:build linux

package backup

import (
	"bytes"
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"io"
	"net"
	"net/url"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"strings"
	"syscall"
	"time"

	"dotger.local/os/internal/engine"
	"dotger.local/os/internal/maintenance"
	"filippo.io/age"
	"golang.org/x/sys/unix"
)

var volumeName = regexp.MustCompile(`^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}$`)

func trustedRootDirectory(path string) (string, error) {
	if os.Geteuid() != 0 || !filepath.IsAbs(path) || filepath.Clean(path) != path {
		return "", errors.New("offline adapter requires root and clean absolute paths")
	}
	parts := strings.Split(strings.TrimPrefix(path, "/"), "/")
	current := "/"
	for _, part := range parts {
		current = filepath.Join(current, part)
		info, err := os.Lstat(current)
		if err != nil {
			return "", err
		}
		st, ok := info.Sys().(*syscall.Stat_t)
		if !ok || !info.IsDir() || st.Uid != 0 || (info.Mode().Perm()&0022 != 0 && info.Mode()&os.ModeSticky == 0) {
			return "", errors.New("untrusted operator directory")
		}
	}
	info, err := os.Stat(path)
	if err != nil || info.Mode().Perm()&0022 != 0 {
		return "", errors.New("operator directory is writable by another account")
	}
	return path, nil
}
func rootPrivateFile(path string, limit int64) ([]byte, error) {
	parent, err := trustedRootDirectory(filepath.Dir(path))
	if err != nil {
		return nil, err
	}
	r, err := os.OpenRoot(parent)
	if err != nil {
		return nil, err
	}
	defer r.Close()
	info, err := r.Lstat(filepath.Base(path))
	if err != nil {
		return nil, err
	}
	st, ok := info.Sys().(*syscall.Stat_t)
	if !ok || st.Uid != 0 || st.Nlink != 1 || info.Mode().Perm()&0077 != 0 {
		return nil, errors.New("operator file must be root-owned private and unlinked")
	}
	return readRegular(r, filepath.Base(path), limit)
}
func validateVolumeConfig(c VolumeConfig) error {
	if !volumeName.MatchString(c.Volume) || !restoreID.MatchString(c.ProjectID) || !filepath.IsAbs(c.Socket) || c.MaxBytes < 1<<20 || c.MaxBytes > 1<<40 {
		return errors.New("invalid local volume profile")
	}
	if _, err := trustedRootDirectory(c.DockerDataRoot); err != nil {
		return err
	}
	if _, err := canonicalDir(c.ArchiveDir); err != nil {
		return err
	}
	if _, err := trustedRootDirectory(c.ArchiveDir); err != nil {
		return err
	}
	if overlaps(c.DockerDataRoot, c.ArchiveDir) || within(c.ArchiveDir, c.IdentityFile) || within(c.DockerDataRoot, c.IdentityFile) {
		return errors.New("volume data, archives and recovery identity must be separate")
	}
	if !shaPattern.MatchString(c.TarSHA256) || !filepath.IsAbs(c.TarBinary) {
		return errors.New("pin the GNU tar executable")
	}
	info, err := os.Lstat(c.TarBinary)
	if err != nil {
		return err
	}
	st, ok := info.Sys().(*syscall.Stat_t)
	if !ok || !info.Mode().IsRegular() || st.Uid != 0 || info.Mode().Perm()&0022 != 0 {
		return errors.New("tar executable is untrusted")
	}
	f, err := os.Open(c.TarBinary)
	if err != nil {
		return err
	}
	h := sha256.New()
	_, err = io.Copy(h, io.LimitReader(f, 128<<20))
	f.Close()
	if err != nil {
		return err
	}
	if hex.EncodeToString(h.Sum(nil)) != c.TarSHA256 {
		return errors.New("tar executable digest differs")
	}
	if _, err = age.ParseX25519Recipient(c.Recipient); err != nil {
		return err
	}
	return nil
}
func volumeIdentity(root, name string) (string, uint64, uint64, error) {
	parent := filepath.Join(root, "volumes", name)
	if _, err := trustedRootDirectory(parent); err != nil {
		return "", 0, 0, err
	}
	source := filepath.Join(parent, "_data")
	info, err := os.Lstat(source)
	if err != nil {
		return "", 0, 0, err
	}
	st, ok := info.Sys().(*syscall.Stat_t)
	if !ok || !info.IsDir() {
		return "", 0, 0, errors.New("local volume data directory is invalid")
	}
	return source, uint64(st.Dev), st.Ino, nil
}
func saveRootExclusive(path string, b []byte) error {
	parent, err := trustedRootDirectory(filepath.Dir(path))
	if err != nil {
		return err
	}
	r, err := os.OpenRoot(parent)
	if err != nil {
		return err
	}
	defer r.Close()
	f, err := r.OpenFile(filepath.Base(path), os.O_WRONLY|os.O_CREATE|os.O_EXCL, 0600)
	if err != nil {
		return err
	}
	if _, err = f.Write(b); err == nil {
		err = f.Sync()
	}
	ce := f.Close()
	if err != nil {
		return err
	}
	if ce != nil {
		return ce
	}
	return syncDir(parent)
}

func PrepareVolume(ctx context.Context, c VolumeConfig) (VolumeReceipt, error) {
	var out VolumeReceipt
	if err := validateVolumeConfig(c); err != nil {
		return out, err
	}
	release, err := maintenance.Acquire()
	if err != nil {
		return out, err
	}
	defer release()
	raw, err := engine.New(c.Socket).Read(ctx, "/volumes/"+url.PathEscape(c.Volume))
	if err != nil {
		return out, err
	}
	var volume struct {
		Name       string            `json:"Name"`
		Driver     string            `json:"Driver"`
		Scope      string            `json:"Scope"`
		Mountpoint string            `json:"Mountpoint"`
		Options    map[string]string `json:"Options"`
		Labels     map[string]string `json:"Labels"`
	}
	if json.Unmarshal(raw, &volume) != nil || volume.Name != c.Volume || volume.Driver != "local" || volume.Scope != "local" || len(volume.Options) != 0 || volume.Labels["io.dotger.managed"] != "true" || volume.Labels["io.dotger.project"] != c.ProjectID {
		return out, errors.New("only managed project-owned local volumes without driver options are supported")
	}
	source, device, inode, err := volumeIdentity(c.DockerDataRoot, c.Volume)
	if err != nil {
		return out, err
	}
	if volume.Mountpoint != source {
		return out, errors.New("daemon volume path differs from registered data root")
	}
	entries, err := os.ReadDir(source)
	if err != nil {
		return out, err
	}
	out = VolumeReceipt{Format: "dotger-local-volume-receipt-v1", Volume: c.Volume, ProjectID: c.ProjectID, DockerDataRoot: c.DockerDataRoot, Source: source, Device: device, Inode: inode, EmptyAtPrepare: len(entries) == 0, CreatedAt: time.Now().UTC()}
	b, err := json.MarshalIndent(out, "", "  ")
	if err != nil {
		return out, err
	}
	return out, saveRootExclusive(c.ReceiptFile, b)
}
func loadVolumeReceipt(c VolumeConfig, path string) (VolumeReceipt, error) {
	var r VolumeReceipt
	b, err := rootPrivateFile(path, 64<<10)
	if err != nil {
		return r, err
	}
	if json.Unmarshal(b, &r) != nil || r.Format != "dotger-local-volume-receipt-v1" || !volumeName.MatchString(r.Volume) || r.ProjectID != c.ProjectID || r.DockerDataRoot != c.DockerDataRoot {
		return r, errors.New("receipt is invalid for this profile")
	}
	source, dev, ino, err := volumeIdentity(c.DockerDataRoot, r.Volume)
	if err != nil {
		return r, err
	}
	if r.Source != source || r.Device != dev || r.Inode != ino {
		return r, errors.New("volume directory identity changed after preparation")
	}
	return r, nil
}
func offlineDocker(socket string) error {
	// Closing management admission does not by itself prevent systemd socket
	// activation or Restart=always. Require root-owned masks as well as no
	// runtime processes. A root administrator can still deliberately bypass this.
	for _, unit := range []string{"docker.service", "docker.socket", "containerd.service"} {
		masked := false
		for _, parent := range []string{"/run/systemd/system", "/etc/systemd/system"} {
			p := filepath.Join(parent, unit)
			target, e := os.Readlink(p)
			if e != nil {
				continue
			}
			info, e := os.Lstat(p)
			if e != nil {
				continue
			}
			st, ok := info.Sys().(*syscall.Stat_t)
			if ok && st.Uid == 0 && target == "/dev/null" {
				masked = true
				break
			}
		}
		if !masked {
			return errors.New("offline volume access requires Docker service/socket and containerd to be runtime-masked")
		}
	}
	if info, err := os.Lstat(socket); err == nil {
		if info.Mode()&os.ModeSocket == 0 {
			return errors.New("Docker endpoint is not a socket")
		}
		conn, e := net.DialTimeout("unix", socket, time.Second)
		if e == nil {
			conn.Close()
			return errors.New("Docker socket still accepts connections")
		}
		if !errors.Is(e, syscall.ECONNREFUSED) && !errors.Is(e, os.ErrNotExist) {
			return errors.New("cannot establish stopped Docker socket")
		}
	} else if !os.IsNotExist(err) {
		return errors.New("cannot inspect Docker socket")
	}
	entries, err := os.ReadDir("/proc")
	if err != nil {
		return err
	}
	for _, entry := range entries {
		if entry.Name() == "" || entry.Name()[0] < '0' || entry.Name()[0] > '9' {
			continue
		}
		comm, e := os.ReadFile(filepath.Join("/proc", entry.Name(), "comm"))
		if os.IsNotExist(e) {
			continue
		}
		if e != nil {
			return errors.New("cannot establish stopped container runtime")
		}
		name := strings.TrimSpace(string(comm))
		if name == "dockerd" || name == "containerd" || name == "runc" || strings.HasPrefix(name, "containerd-shim") {
			return errors.New("Docker, containerd and all container shims must be stopped")
		}
	}
	return nil
}
func volumeIdentities(c VolumeConfig) ([]age.Identity, error) {
	b, err := rootPrivateFile(c.IdentityFile, 64<<10)
	if err != nil {
		return nil, err
	}
	identities, err := age.ParseIdentities(bytes.NewReader(b))
	if err != nil {
		return nil, err
	}
	if len(identities) != 1 {
		return nil, errors.New("use one dedicated volume recovery identity")
	}
	id, ok := identities[0].(*age.X25519Identity)
	if !ok || id.Recipient().String() != c.Recipient {
		return nil, errors.New("volume encryption identity and recipient differ")
	}
	return identities, nil
}
func volumeArchiveName(name string) bool {
	return len(name) < 160 && filepath.Base(name) == name && strings.HasSuffix(name, ".dgvol.age") && !regexp.MustCompile(`[^A-Za-z0-9_.-]`).MatchString(name)
}
func openVolumeArchive(c VolumeConfig, name string) (*os.File, error) {
	if !volumeArchiveName(name) {
		return nil, errors.New("invalid volume archive basename")
	}
	r, err := os.OpenRoot(c.ArchiveDir)
	if err != nil {
		return nil, err
	}
	defer r.Close()
	info, err := r.Lstat(name)
	if err != nil {
		return nil, err
	}
	if !info.Mode().IsRegular() || info.Size() > c.MaxBytes {
		return nil, errors.New("invalid/oversized volume ciphertext")
	}
	f, err := r.Open(name)
	if err != nil {
		return nil, err
	}
	current, err := f.Stat()
	if err != nil || !os.SameFile(current, info) {
		f.Close()
		return nil, errors.New("volume archive identity changed")
	}
	return f, nil
}

type limitedWriter struct {
	w io.Writer
	n int64
}

func (w *limitedWriter) Write(b []byte) (int, error) {
	if int64(len(b)) > w.n {
		return 0, errors.New("volume archive byte limit exceeded")
	}
	n, e := w.w.Write(b)
	w.n -= int64(n)
	return n, e
}

func ExportVolume(ctx context.Context, c VolumeConfig) (result VolumeResult, err error) {
	if err = validateVolumeConfig(c); err != nil {
		return result, err
	}
	release, err := maintenance.Exclusive(os.Getenv("DOTGER_MAINTENANCE_DIR"))
	if err != nil {
		return result, err
	}
	defer release()
	if err = offlineDocker(c.Socket); err != nil {
		return result, err
	}
	receipt, err := loadVolumeReceipt(c, c.ReceiptFile)
	if err != nil {
		return result, err
	}
	if receipt.Volume != c.Volume {
		return result, errors.New("source receipt differs from configured volume")
	}
	id, err := randomID()
	if err != nil {
		return result, err
	}
	manifest := VolumeManifest{Format: "dotger-local-volume-v1", ID: id, Volume: c.Volume, ProjectID: c.ProjectID, Consistency: "stopped-consistent", CreatedAt: time.Now().UTC()}
	meta, err := os.MkdirTemp(c.ArchiveDir, ".volume-meta-")
	if err != nil {
		return result, err
	}
	defer func() { os.Remove(filepath.Join(meta, "manifest.json")); os.Remove(meta) }()
	b, err := json.Marshal(manifest)
	if err != nil {
		return result, err
	}
	if err = os.WriteFile(filepath.Join(meta, "manifest.json"), b, 0600); err != nil {
		return result, err
	}
	root, err := os.OpenRoot(c.ArchiveDir)
	if err != nil {
		return result, err
	}
	defer root.Close()
	partial := ".volume-partial-" + id
	f, err := root.OpenFile(partial, os.O_WRONLY|os.O_CREATE|os.O_EXCL, 0600)
	if err != nil {
		return result, err
	}
	defer func() { root.Remove(partial) }()
	hash := sha256.New()
	recipient, _ := age.ParseX25519Recipient(c.Recipient)
	encrypted, err := age.Encrypt(&limitedWriter{w: io.MultiWriter(f, hash), n: c.MaxBytes}, recipient)
	if err != nil {
		f.Close()
		return result, err
	}
	args := []string{"--create", "--format=pax", "--numeric-owner", "--acls", "--xattrs", "--xattrs-include=*", "--one-file-system", "--transform=flags=rh;s,^\\./,data/,", "--transform=flags=rh;s,^\\.$,data,", "--file=-", "--directory", receipt.Source, ".", "--directory", meta, "manifest.json"}
	cmd := exec.CommandContext(ctx, c.TarBinary, args...)
	cmd.Env = []string{"PATH=/usr/bin:/bin", "LC_ALL=C"}
	cmd.Stdout = encrypted
	cmd.Stderr = io.Discard
	err = cmd.Run()
	if e := encrypted.Close(); err == nil {
		err = e
	}
	if err == nil {
		err = f.Sync()
	}
	ce := f.Close()
	if err != nil {
		return result, errors.New("volume export failed; source remains untouched")
	}
	if ce != nil {
		return result, ce
	}
	// Authenticate and validate the complete archive before final publication.
	f, err = root.Open(partial)
	if err != nil {
		return result, err
	}
	identities, err := volumeIdentities(c)
	if err != nil {
		f.Close()
		return result, err
	}
	decrypted, err := age.Decrypt(f, identities...)
	if err == nil {
		_, err = validateVolumeTar(ctx, decrypted, c.MaxBytes)
	}
	f.Close()
	if err != nil {
		return result, err
	}
	name := manifest.CreatedAt.Format("20060102T150405Z") + "-" + id + ".dgvol.age"
	if err = root.Link(partial, name); err != nil {
		return result, err
	}
	if err = syncDir(c.ArchiveDir); err != nil {
		return result, err
	}
	return VolumeResult{Archive: name, ArchiveSHA256: hex.EncodeToString(hash.Sum(nil)), Manifest: manifest, State: "local_volume_verified"}, nil
}
func VerifyVolume(ctx context.Context, c VolumeConfig, name string) (VolumeResult, error) {
	var out VolumeResult
	if err := validateVolumeConfig(c); err != nil {
		return out, err
	}
	f, err := openVolumeArchive(c, name)
	if err != nil {
		return out, err
	}
	defer f.Close()
	identities, err := volumeIdentities(c)
	if err != nil {
		return out, err
	}
	h := sha256.New()
	decrypted, err := age.Decrypt(io.TeeReader(f, h), identities...)
	if err != nil {
		return out, err
	}
	manifest, err := validateVolumeTar(ctx, decrypted, c.MaxBytes)
	if err != nil {
		return out, err
	}
	if manifest.ProjectID != c.ProjectID {
		return out, errors.New("archive belongs to another project")
	}
	return VolumeResult{Archive: name, ArchiveSHA256: hex.EncodeToString(h.Sum(nil)), Manifest: manifest, State: "volume_archive_verified"}, nil
}
func RestoreVolume(ctx context.Context, c VolumeConfig, name string) (result VolumeResult, err error) {
	if err = validateVolumeConfig(c); err != nil {
		return result, err
	}
	release, err := maintenance.Exclusive(os.Getenv("DOTGER_MAINTENANCE_DIR"))
	if err != nil {
		return result, err
	}
	defer release()
	if err = offlineDocker(c.Socket); err != nil {
		return result, err
	}
	target, err := loadVolumeReceipt(c, c.TargetReceiptFile)
	if err != nil {
		return result, err
	}
	if !target.EmptyAtPrepare || target.Volume == c.Volume {
		return result, errors.New("restore requires a separately prepared new empty named volume")
	}
	entries, err := os.ReadDir(target.Source)
	if err != nil {
		return result, err
	}
	if len(entries) != 0 {
		return result, errors.New("restore target is no longer empty")
	}
	result, err = VerifyVolume(ctx, c, name)
	if err != nil {
		return result, err
	}
	if err = saveRootExclusive(filepath.Join(target.Source, "RESTORE_INCOMPLETE"), []byte("Offline volume restore in progress; maintenance must remain active.\n")); err != nil {
		return result, err
	}
	f, err := openVolumeArchive(c, name)
	if err != nil {
		return result, err
	}
	defer f.Close()
	identities, err := volumeIdentities(c)
	if err != nil {
		return result, err
	}
	decrypted, err := age.Decrypt(f, identities...)
	if err != nil {
		return result, err
	}
	cmd := exec.CommandContext(ctx, c.TarBinary, "--extract", "--file=-", "--numeric-owner", "--same-owner", "--same-permissions", "--acls", "--xattrs", "--xattrs-include=*", "--keep-old-files", "--strip-components=1", "--directory", target.Source, "--", "data")
	cmd.Env = []string{"PATH=/usr/bin:/bin", "LC_ALL=C"}
	cmd.Stdin = decrypted
	cmd.Stdout = io.Discard
	cmd.Stderr = io.Discard
	if err = cmd.Run(); err != nil {
		return result, errors.New("volume extraction failed; preserve incomplete target and maintenance")
	}
	// Require a second full authenticated pass after extraction as well.
	if _, err = VerifyVolume(ctx, c, name); err != nil {
		return result, err
	}
	result.State = "detached_volume_review_required"
	report, err := json.MarshalIndent(result, "", "  ")
	if err != nil {
		return result, err
	}
	if err = saveRootExclusive(filepath.Join(target.Source, ".dotger-volume-review.json"), report); err != nil {
		return result, err
	}
	// syncfs covers file data, directories, ownership, ACL and xattr updates.
	dir, err := os.Open(target.Source)
	if err != nil {
		return result, err
	}
	defer dir.Close()
	if err = unix.Syncfs(int(dir.Fd())); err != nil {
		return result, err
	}
	if err = os.Remove(filepath.Join(target.Source, "RESTORE_INCOMPLETE")); err != nil {
		return result, err
	}
	if err = syncDir(target.Source); err != nil {
		return result, err
	}
	return result, nil
}
