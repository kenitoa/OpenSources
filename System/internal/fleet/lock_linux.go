//go:build linux

package fleet

import (
	"os"
	"syscall"
)

func lockLedger(file *os.File) error {
	return syscall.Flock(int(file.Fd()), syscall.LOCK_EX|syscall.LOCK_NB)
}
