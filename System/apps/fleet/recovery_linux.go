//go:build linux

package main

import (
	"errors"
	"os"
	"path/filepath"
	"strconv"
	"strings"
)

// Recovery is offline and root-only. Refuse any visible control/fleet process;
// inability to inspect /proc also refuses recovery instead of guessing.
func offlineRecoveryBoundary() error {
	if os.Geteuid() != 0 {
		return errors.New("offline fleet recovery requires Linux root")
	}
	entries, err := os.ReadDir("/proc")
	if err != nil {
		return err
	}
	for _, entry := range entries {
		pid, err := strconv.Atoi(entry.Name())
		if err != nil || pid == os.Getpid() {
			continue
		}
		exe, err := os.Readlink(filepath.Join("/proc", entry.Name(), "exe"))
		if errors.Is(err, os.ErrNotExist) {
			continue
		}
		if err != nil {
			return errors.New("cannot establish offline fleet recovery boundary")
		}
		name := strings.TrimSuffix(filepath.Base(exe), " (deleted)")
		if name == "dotger-fleet" || name == "dotger-control" {
			return errors.New("stop fleet and control services before offline recovery")
		}
	}
	return nil
}
