//go:build linux

package control

import (
	"bufio"
	"context"
	"encoding/json"
	"errors"
	"io"
	"net"
	"os"
	"path/filepath"
	"strings"
	"syscall"
	"time"

	"dotger.local/os/internal/fleetdeploy"
	"golang.org/x/sys/unix"
)

func validateLocalDeploymentProofDirectory(path string) error {
	if !filepath.IsAbs(path) || filepath.Clean(path) != path {
		return errors.New("DEPLOYMENT_PROOF_DIRECTORY_INVALID")
	}
	current := "/"
	for _, part := range strings.Split(strings.TrimPrefix(path, "/"), "/") {
		current = filepath.Join(current, part)
		i, e := os.Lstat(current)
		if e != nil {
			return errors.New("DEPLOYMENT_PROOF_DIRECTORY_UNAVAILABLE")
		}
		st, ok := i.Sys().(*syscall.Stat_t)
		if !ok || !i.IsDir() || (st.Uid != 0 && st.Uid != 991) || i.Mode().Perm()&0022 != 0 {
			return errors.New("DEPLOYMENT_PROOF_DIRECTORY_UNTRUSTED")
		}
		if current == path && (st.Uid != 991 || i.Mode().Perm()&0077 != 0) {
			return errors.New("DEPLOYMENT_PROOF_DIRECTORY_UNTRUSTED")
		}
	}
	return nil
}
func syncLocalDeploymentProofDirectory(path string) error {
	directory, e := os.Open(path)
	if e != nil {
		return errors.New("DEPLOYMENT_PROOF_DIRECTORY_UNAVAILABLE")
	}
	defer directory.Close()
	if e = directory.Sync(); e != nil {
		return errors.New("DEPLOYMENT_PROOF_DIRECTORY_SYNC_FAILED")
	}
	return nil
}

func readLocalDeploymentProvision(path string, limit int64) ([]byte, error) {
	if !filepath.IsAbs(path) || filepath.Clean(path) != path {
		return nil, errors.New("DEPLOYMENT_PROVISION_PATH_INVALID")
	}
	current := "/"
	for _, part := range strings.Split(strings.TrimPrefix(filepath.Dir(path), "/"), "/") {
		current = filepath.Join(current, part)
		i, e := os.Lstat(current)
		if e != nil {
			return nil, errors.New("DEPLOYMENT_PROVISION_UNAVAILABLE")
		}
		st, ok := i.Sys().(*syscall.Stat_t)
		if !ok || !i.IsDir() || st.Uid != 0 || i.Mode().Perm()&0022 != 0 {
			return nil, errors.New("DEPLOYMENT_PROVISION_ANCESTOR_UNTRUSTED")
		}
	}
	f, e := os.OpenFile(path, os.O_RDONLY|syscall.O_NOFOLLOW, 0)
	if e != nil {
		return nil, errors.New("DEPLOYMENT_PROVISION_UNAVAILABLE")
	}
	defer f.Close()
	i, e := f.Stat()
	if e != nil {
		return nil, errors.New("DEPLOYMENT_PROVISION_UNAVAILABLE")
	}
	st, ok := i.Sys().(*syscall.Stat_t)
	if !ok || !i.Mode().IsRegular() || st.Uid != 0 || st.Nlink != 1 || i.Mode().Perm()&0022 != 0 || i.Size() > limit {
		return nil, errors.New("DEPLOYMENT_PROVISION_UNTRUSTED")
	}
	b, e := io.ReadAll(io.LimitReader(f, limit+1))
	if e != nil || int64(len(b)) > limit {
		return nil, errors.New("DEPLOYMENT_PROVISION_UNAVAILABLE")
	}
	return b, nil
}
func (s *LocalDeploymentService) Serve(ctx context.Context) error {
	parent := filepath.Dir(LocalDeploymentSocket)
	info, e := os.Lstat(parent)
	if e != nil || !info.IsDir() || info.Mode().Perm()&0022 != 0 {
		return errors.New("DEPLOYMENT_SOCKET_DIRECTORY_UNTRUSTED")
	}
	st, ok := info.Sys().(*syscall.Stat_t)
	if !ok || st.Uid != 991 {
		return errors.New("DEPLOYMENT_SOCKET_DIRECTORY_UNTRUSTED")
	}
	if _, e = os.Lstat(LocalDeploymentSocket); !os.IsNotExist(e) {
		return errors.New("DEPLOYMENT_SOCKET_ALREADY_EXISTS")
	}
	listener, e := net.ListenUnix("unix", &net.UnixAddr{Name: LocalDeploymentSocket, Net: "unix"})
	if e != nil {
		return errors.New("DEPLOYMENT_SOCKET_UNAVAILABLE")
	}
	defer listener.Close()
	if e = os.Chmod(LocalDeploymentSocket, 0600); e != nil {
		return errors.New("DEPLOYMENT_SOCKET_PERMISSIONS_FAILED")
	}
	go func() { <-ctx.Done(); _ = listener.Close() }()
	slots := make(chan struct{}, 8)
	for {
		conn, e := listener.AcceptUnix()
		if e != nil {
			if ctx.Err() != nil {
				return nil
			}
			return errors.New("DEPLOYMENT_SOCKET_UNAVAILABLE")
		}
		select {
		case slots <- struct{}{}:
			go func() {
				defer func() { <-slots; conn.Close() }()
				raw, e := conn.SyscallConn()
				if e != nil {
					return
				}
				allowed := false
				e = raw.Control(func(fd uintptr) {
					cred, e := unix.GetsockoptUcred(int(fd), unix.SOL_SOCKET, unix.SO_PEERCRED)
					allowed = e == nil && cred.Uid == 991
				})
				if e != nil || !allowed {
					return
				}
				_ = conn.SetDeadline(time.Now().Add(10 * time.Second))
				line, e := bufio.NewReaderSize(conn, 65537).ReadSlice('\n')
				if e != nil || len(line) > 65536 {
					return
				}
				var request localDeploymentRequest
				if fleetdeploy.Decode(line, &request) != nil {
					return
				}
				operation, cancel := context.WithTimeout(ctx, 8*time.Second)
				defer cancel()
				_ = json.NewEncoder(conn).Encode(s.handle(operation, request))
			}()
		default:
			conn.Close()
		}
	}
}
