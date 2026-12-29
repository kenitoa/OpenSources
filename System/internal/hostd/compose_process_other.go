//go:build !linux

package hostd

import "os/exec"

// Production Compose execution is Linux-only; retained for portable tests/builds.
func configureComposeProcess(_ *exec.Cmd) {}
