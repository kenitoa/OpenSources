//go:build linux

package maintenance

import (
	"os"
	"path/filepath"
	"strings"
	"sync"

	"golang.org/x/sys/unix"
)

// Open each path component with NOFOLLOW; never follow an attacker-controlled
// alias to a different lock inode. Root-writable sticky ancestors allow /tmp
// test directories without granting another user ownership of the gate itself.
func openDirectory(path string) (int, error) {
	if !filepath.IsAbs(path) || filepath.Clean(path) != path || path == "/" {
		return -1, ErrActive
	}
	fd, err := unix.Open("/", unix.O_RDONLY|unix.O_DIRECTORY|unix.O_CLOEXEC, 0)
	if err != nil {
		return -1, ErrActive
	}
	for _, part := range strings.Split(strings.TrimPrefix(path, "/"), "/") {
		next, e := unix.Openat(fd, part, unix.O_RDONLY|unix.O_DIRECTORY|unix.O_NOFOLLOW|unix.O_CLOEXEC, 0)
		unix.Close(fd)
		if e != nil {
			return -1, ErrActive
		}
		fd = next
		var st unix.Stat_t
		if unix.Fstat(fd, &st) != nil || st.Uid != 0 || (st.Mode&0022 != 0 && st.Mode&unix.S_ISVTX == 0) {
			unix.Close(fd)
			return -1, ErrActive
		}
	}
	var st unix.Stat_t
	if unix.Fstat(fd, &st) != nil || st.Mode&0022 != 0 {
		unix.Close(fd)
		return -1, ErrActive
	}
	return fd, nil
}

func acquire(dir string, exclusive bool) (func(), error) {
	if exclusive && os.Geteuid() != 0 {
		return nil, ErrActive
	}
	dfd, err := openDirectory(dir)
	if err != nil {
		return nil, err
	}
	defer unix.Close(dfd)
	fd, err := unix.Openat(dfd, "admission.lock", unix.O_RDONLY|unix.O_NOFOLLOW|unix.O_CLOEXEC, 0)
	if err != nil {
		return nil, ErrActive
	}
	closeFailure := func() (func(), error) { unix.Close(fd); return nil, ErrActive }
	var st unix.Stat_t
	if unix.Fstat(fd, &st) != nil || st.Mode&unix.S_IFMT != unix.S_IFREG || st.Uid != 0 || st.Mode&0022 != 0 || st.Nlink != 1 {
		return closeFailure()
	}
	mode := unix.LOCK_SH
	if exclusive {
		mode = unix.LOCK_EX
	}
	if unix.Flock(fd, mode|unix.LOCK_NB) != nil {
		return closeFailure()
	}
	var marker unix.Stat_t
	err = unix.Fstatat(dfd, "pending.json", &marker, unix.AT_SYMLINK_NOFOLLOW)
	if (!exclusive && err != unix.ENOENT) || (exclusive && (err != nil || marker.Uid != 0 || marker.Mode&unix.S_IFMT != unix.S_IFREG || marker.Mode&0022 != 0)) {
		return closeFailure()
	}
	var once sync.Once
	return func() { once.Do(func() { _ = unix.Flock(fd, unix.LOCK_UN); _ = unix.Close(fd) }) }, nil
}
