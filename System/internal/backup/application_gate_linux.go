//go:build linux

package backup

import (
	"context"
	"encoding/json"
	"errors"
	"golang.org/x/sys/unix"
	"os"
	"path/filepath"
	"syscall"
	"time"
)

func lockApplicationRegistry(config string) (func(), error) {
	b, e := rootPrivateFile(config, 1<<20)
	if e != nil {
		return nil, errors.New("APPLICATION_REGISTRY_UNAVAILABLE")
	}
	var c ApplicationRegistry
	if decodeApplicationJSON(b, &c) != nil {
		return nil, errors.New("APPLICATION_REGISTRY_INVALID")
	}
	if _, e = trustedRootDirectory(c.StateDir); e != nil {
		return nil, errors.New("APPLICATION_STATE_DIRECTORY_UNTRUSTED")
	}
	f, e := os.OpenFile(filepath.Join(c.StateDir, ".service.lock"), os.O_RDWR|os.O_CREATE|syscall.O_NOFOLLOW, 0600)
	if e != nil {
		return nil, errors.New("APPLICATION_SERVICE_LOCK_UNAVAILABLE")
	}
	i, e := f.Stat()
	if e != nil {
		f.Close()
		return nil, errors.New("APPLICATION_SERVICE_LOCK_UNAVAILABLE")
	}
	st, ok := i.Sys().(*syscall.Stat_t)
	if !ok || !i.Mode().IsRegular() || st.Uid != 0 || st.Nlink != 1 || i.Mode().Perm()&0077 != 0 {
		f.Close()
		return nil, errors.New("APPLICATION_SERVICE_LOCK_UNTRUSTED")
	}
	if e = unix.Flock(int(f.Fd()), unix.LOCK_EX|unix.LOCK_NB); e != nil {
		f.Close()
		return nil, errors.New("APPLICATION_STOP_RECOVERY_SERVICE_BEFORE_REVIEW")
	}
	return func() { f.Close() }, nil
}

// The RPC operator participates in the same permanent lock inodes and marker
// format as dotger-maintenance. It holds operation.lock and admission.lock for
// the entire workflow, including final exact-transaction resume.
func beginApplicationMaintenance(ctx context.Context, transaction string) (context.Context, func(bool) error, error) {
	dir := os.Getenv("DOTGER_MAINTENANCE_DIR")
	if !restoreID.MatchString(transaction) {
		return ctx, nil, errors.New("APPLICATION_MAINTENANCE_TRANSACTION_INVALID")
	}
	if _, e := trustedRootDirectory(dir); e != nil {
		return ctx, nil, errors.New("APPLICATION_MAINTENANCE_UNAVAILABLE")
	}
	root, e := os.OpenRoot(dir)
	if e != nil {
		return ctx, nil, errors.New("APPLICATION_MAINTENANCE_UNAVAILABLE")
	}
	openLock := func(name string) (*os.File, error) {
		f, e := root.OpenFile(name, os.O_RDONLY|syscall.O_NOFOLLOW, 0)
		if e != nil {
			return nil, e
		}
		i, e := f.Stat()
		if e != nil {
			f.Close()
			return nil, e
		}
		st, ok := i.Sys().(*syscall.Stat_t)
		if !ok || !i.Mode().IsRegular() || st.Uid != 0 || st.Nlink != 1 || i.Mode().Perm()&0022 != 0 {
			f.Close()
			return nil, errors.New("untrusted lock")
		}
		return f, nil
	}
	operation, e := openLock("operation.lock")
	if e != nil {
		root.Close()
		return ctx, nil, errors.New("APPLICATION_MAINTENANCE_UNAVAILABLE")
	}
	if e = unix.Flock(int(operation.Fd()), unix.LOCK_EX|unix.LOCK_NB); e != nil {
		operation.Close()
		root.Close()
		return ctx, nil, errors.New("APPLICATION_ANOTHER_MAINTENANCE_TRANSACTION")
	}
	var admission *os.File
	closeAll := func() {
		if admission != nil {
			admission.Close()
		}
		operation.Close()
		root.Close()
	}
	readMarker := func() (map[string]any, error) {
		i, e := root.Lstat("pending.json")
		if e != nil {
			return nil, e
		}
		st, ok := i.Sys().(*syscall.Stat_t)
		if !ok || st.Uid != 0 || st.Nlink != 1 || i.Mode().Perm()&0022 != 0 {
			return nil, errors.New("untrusted marker")
		}
		b, e := readRegular(root, "pending.json", 4096)
		if e != nil {
			return nil, e
		}
		var m map[string]any
		if decodeApplicationJSON(b, &m) != nil {
			return nil, errors.New("invalid marker")
		}
		return m, nil
	}
	publish := func(m map[string]any, replace bool) error {
		b, _ := json.Marshal(m)
		name := ".application-pending-" + transaction
		f, e := root.OpenFile(name, os.O_WRONLY|os.O_CREATE|os.O_EXCL, 0644)
		if e != nil {
			return e
		}
		if _, e = f.Write(b); e == nil {
			e = f.Sync()
		}
		if ce := f.Close(); e == nil {
			e = ce
		}
		if e != nil {
			return e
		}
		if replace {
			e = root.Rename(name, "pending.json")
		} else {
			e = root.Link(name, "pending.json")
			if e == nil {
				e = root.Remove(name)
			}
		}
		if e != nil {
			return e
		}
		return syncDir(dir)
	}
	marker, e := readMarker()
	if os.IsNotExist(e) {
		marker = map[string]any{"schemaVersion": 1, "transactionId": transaction, "createdAt": time.Now().Unix(), "phase": "DRAINING"}
		e = publish(marker, false)
	}
	if e != nil || marker["transactionId"] != transaction {
		closeAll()
		return ctx, nil, errors.New("APPLICATION_ANOTHER_MAINTENANCE_TRANSACTION")
	}
	admission, e = openLock("admission.lock")
	if e != nil {
		closeAll()
		return ctx, nil, errors.New("APPLICATION_MAINTENANCE_UNAVAILABLE")
	}
	drainUntil := time.Now().Add(240 * time.Second)
	for {
		e = unix.Flock(int(admission.Fd()), unix.LOCK_EX|unix.LOCK_NB)
		if e == nil {
			break
		}
		if e != unix.EWOULDBLOCK && e != unix.EAGAIN {
			closeAll()
			return ctx, nil, errors.New("APPLICATION_MAINTENANCE_DRAIN_FAILED")
		}
		if time.Now().After(drainUntil) {
			closeAll()
			return ctx, nil, errors.New("APPLICATION_MAINTENANCE_DRAIN_TIMEOUT")
		}
		select {
		case <-ctx.Done():
			closeAll()
			return ctx, nil, errors.New("APPLICATION_MAINTENANCE_DRAIN_CANCELLED")
		case <-time.After(50 * time.Millisecond):
		}
	}
	marker["phase"] = "DRAINED"
	marker["drainedAt"] = time.Now().Unix()
	if e = publish(marker, true); e != nil {
		closeAll()
		return ctx, nil, errors.New("APPLICATION_MAINTENANCE_PUBLISH_FAILED")
	}
	finish := func(resume bool) error {
		defer closeAll()
		if !resume {
			return nil
		}
		current, e := readMarker()
		if e != nil || current["transactionId"] != transaction || current["phase"] != "DRAINED" {
			return errors.New("APPLICATION_MAINTENANCE_RESUME_DENIED")
		}
		if e = root.Remove("pending.json"); e != nil {
			return errors.New("APPLICATION_MAINTENANCE_RESUME_FAILED")
		}
		if e = syncDir(dir); e != nil {
			return errors.New("APPLICATION_MAINTENANCE_RESUME_FAILED")
		}
		return nil
	}
	return context.WithValue(ctx, applicationHeldAdmissionKey{}, true), finish, nil
}
