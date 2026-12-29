//go:build windows

package hostd

import (
	"errors"
	"net"
	"os"
	"syscall"
	"unsafe"
)

var lockFileEx = syscall.NewLazyDLL("kernel32.dll").NewProc("LockFileEx")

func lockFile(f *os.File) error {
	var overlapped syscall.Overlapped
	result, _, err := lockFileEx.Call(f.Fd(), 3, 0, 1, 0, uintptr(unsafe.Pointer(&overlapped)))
	if result == 0 {
		return err
	}
	return nil
}

// Windows is a local development host only. Production directory fsync and
// Unix peer credential checks are exercised on Linux.
func syncDir(_ string) error             { return nil }
func PeerUID(_ net.Conn) (uint32, error) { return 0, errors.New("Unix peer credentials require Linux") }
