//go:build linux

package backup

import (
	"errors"
	"os"
	"path/filepath"
	"syscall"

	"golang.org/x/sys/unix"
)

func validateApplicationNative(c ApplicationProfile) error {
	if os.Geteuid() != 0 {
		return errors.New("APPLICATION_ROOT_LINUX_REQUIRED")
	}
	for _, p := range []string{c.RepositoryDir, c.DockerDataRoot, filepath.Dir(c.Socket)} {
		if _, e := trustedRootDirectory(p); e != nil {
			return errors.New("APPLICATION_ADMIN_PATH_UNTRUSTED")
		}
	}
	if c.OffsiteDirectory != "" {
		if _, e := trustedRootDirectory(c.OffsiteDirectory); e != nil {
			return errors.New("APPLICATION_OFFSITE_PATH_UNTRUSTED")
		}
	}
	volume := VolumeConfig{Volume: c.Volumes[0].Source, ProjectID: c.ProjectID, DockerDataRoot: c.DockerDataRoot, Socket: c.Socket, ArchiveDir: c.RepositoryDir, TarBinary: c.TarBinary, TarSHA256: c.TarSHA256, Recipient: c.Recipient, IdentityFile: c.IdentityFile, MaxBytes: c.MaxComponentBytes}
	if e := validateVolumeConfig(volume); e != nil {
		return errors.New("APPLICATION_NATIVE_PROFILE_INVALID")
	}
	for _, s := range c.Secrets {
		if _, e := trustedRootDirectory(filepath.Dir(s.File)); e != nil {
			return errors.New("APPLICATION_SECRET_REFERENCE_UNTRUSTED")
		}
		i, e := os.Lstat(s.File)
		if e != nil {
			return errors.New("APPLICATION_SECRET_REFERENCE_UNAVAILABLE")
		}
		st, ok := i.Sys().(*syscall.Stat_t)
		if !ok || !i.Mode().IsRegular() || st.Uid != 0 || st.Nlink != 1 || i.Mode().Perm()&0037 != 0 || i.Size() > 1<<20 {
			return errors.New("APPLICATION_SECRET_REFERENCE_UNTRUSTED")
		}
	}
	return nil
}
func syncApplicationFilesystem(p string) error {
	f, e := os.Open(p)
	if e != nil {
		return errors.New("APPLICATION_RESTORE_SYNC_FAILED")
	}
	defer f.Close()
	if e = unix.Syncfs(int(f.Fd())); e != nil {
		return errors.New("APPLICATION_RESTORE_SYNC_FAILED")
	}
	return nil
}
func validateApplicationDirectory(p string) (string, error) { return trustedRootDirectory(p) }
