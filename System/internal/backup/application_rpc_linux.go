//go:build linux

package backup

import (
	"bufio"
	"context"
	"encoding/json"
	"errors"
	"net"
	"os"
	"strings"
	"time"

	"golang.org/x/sys/unix"
)

// ServeApplicationRecovery exposes only registered typed operations to the
// existing unprivileged control UID. It never exposes an Engine proxy or shell.
func ServeApplicationRecovery(ctx context.Context, config string) error {
	if os.Geteuid() != 0 {
		return errors.New("APPLICATION_ROOT_LINUX_REQUIRED")
	}
	release, e := lockApplicationRegistry(config)
	if e != nil {
		return e
	}
	defer release()
	s, e := openApplicationRecoveryServer(ctx, config)
	if e != nil {
		return e
	}
	// /run is recreated at boot. Re-establish a closed barrier from a durable
	// interrupted job BEFORE dependent control/worker services are admitted.
	for _, j := range s.jobs {
		if j.State != "needs_attention" {
			continue
		}
		unsafe := j.ErrorCode == "APPLICATION_PROCESS_RESTART_OUTCOME_UNKNOWN" || j.ErrorCode == "APPLICATION_JOB_PERSISTENCE_FAILED" || j.ErrorCode == "APPLICATION_MAINTENANCE_RESUME_REQUIRED"
		if a := s.profiles[j.ProfileID]; a != nil {
			if state, err := a.Status(j.SetID); err == nil && (state.State == "source_resume_required" || state.State == "activation_needs_attention") {
				unsafe = true
			}
		}
		if unsafe {
			drain, cancel := context.WithTimeout(ctx, 240*time.Second)
			_, finish, err := beginApplicationMaintenance(drain, j.JobID)
			cancel()
			if err == nil {
				_ = finish(false)
			} else if err.Error() != "APPLICATION_ANOTHER_MAINTENANCE_TRANSACTION" {
				return err
			}
			break
		}
	}
	if _, e = trustedRootDirectory("/run/dotger-recovery"); e != nil {
		return errors.New("APPLICATION_SOCKET_DIRECTORY_UNTRUSTED")
	}
	// Refuse an existing endpoint, including a stale socket. A second daemon or
	// an unknown crashed operation must be diagnosed explicitly.
	if _, e = os.Lstat(ApplicationRecoverySocket); !os.IsNotExist(e) {
		return errors.New("APPLICATION_SOCKET_ALREADY_EXISTS")
	}
	listener, e := net.ListenUnix("unix", &net.UnixAddr{Name: ApplicationRecoverySocket, Net: "unix"})
	if e != nil {
		return errors.New("APPLICATION_SOCKET_LISTEN_FAILED")
	}
	defer listener.Close()
	if e = os.Chown(ApplicationRecoverySocket, 0, 991); e != nil {
		return errors.New("APPLICATION_SOCKET_OWNERSHIP_FAILED")
	}
	if e = os.Chmod(ApplicationRecoverySocket, 0660); e != nil {
		return errors.New("APPLICATION_SOCKET_PERMISSIONS_FAILED")
	}
	// Type=notify holds ordered runtime units until interrupted-job admission
	// recovery and the protected endpoint have both completed successfully.
	if e = notifyApplicationRecoveryReady(); e != nil {
		return e
	}
	go func() { <-ctx.Done(); _ = listener.Close() }()
	slots := make(chan struct{}, 8)
	for {
		conn, e := listener.AcceptUnix()
		if e != nil {
			if ctx.Err() != nil {
				s.wg.Wait()
				return nil
			}
			return errors.New("APPLICATION_SOCKET_ACCEPT_FAILED")
		}
		select {
		case slots <- struct{}{}:
			go func() {
				defer func() { <-slots; conn.Close() }()
				_ = conn.SetDeadline(time.Now().Add(10 * time.Second))
				raw, e := conn.SyscallConn()
				if e != nil {
					return
				}
				allowed := false
				var peerErr error
				e = raw.Control(func(fd uintptr) {
					var cred *unix.Ucred
					cred, peerErr = unix.GetsockoptUcred(int(fd), unix.SOL_SOCKET, unix.SO_PEERCRED)
					allowed = peerErr == nil && cred.Uid == 991
				})
				if e != nil || !allowed {
					return
				}
				r := bufio.NewReaderSize(conn, 65537)
				line, e := r.ReadSlice('\n')
				if e != nil || len(line) > 65536 {
					return
				}
				var req applicationRPCRequest
				if decodeApplicationJSON(line, &req) != nil {
					_ = json.NewEncoder(conn).Encode(applicationFailure("", "APPLICATION_RPC_INVALID"))
					return
				}
				_ = json.NewEncoder(conn).Encode(s.handle(req))
			}()
		default:
			conn.Close()
		}
	}
}

func notifyApplicationRecoveryReady() error {
	address := os.Getenv("NOTIFY_SOCKET")
	if address == "" {
		return nil // Explicit root CLI use without a systemd notification socket.
	}
	if len(address) < 2 || len(address) > 107 || strings.ContainsRune(address, '\x00') || (address[0] != '/' && address[0] != '@') {
		return errors.New("APPLICATION_READY_NOTIFICATION_FAILED")
	}
	connection, e := net.DialUnix("unixgram", nil, &net.UnixAddr{Name: address, Net: "unixgram"})
	if e != nil {
		return errors.New("APPLICATION_READY_NOTIFICATION_FAILED")
	}
	defer connection.Close()
	if e = connection.SetWriteDeadline(time.Now().Add(2 * time.Second)); e != nil {
		return errors.New("APPLICATION_READY_NOTIFICATION_FAILED")
	}
	message := []byte("READY=1\nSTATUS=Registered recovery state and admission checked")
	if n, e := connection.Write(message); e != nil || n != len(message) {
		return errors.New("APPLICATION_READY_NOTIFICATION_FAILED")
	}
	return nil
}
