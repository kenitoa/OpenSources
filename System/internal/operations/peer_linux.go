//go:build linux

package operations

import (
	"golang.org/x/sys/unix"
	"net"
)

func verifyPeer(conn net.Conn) error {
	socket, ok := conn.(*net.UnixConn)
	if !ok {
		return ErrUnavailable
	}
	raw, err := socket.SyscallConn()
	if err != nil {
		return err
	}
	var credentials *unix.Ucred
	var checkErr error
	if err = raw.Control(func(fd uintptr) {
		credentials, checkErr = unix.GetsockoptUcred(int(fd), unix.SOL_SOCKET, unix.SO_PEERCRED)
	}); err != nil {
		return err
	}
	if checkErr != nil || credentials == nil || credentials.Uid != 0 {
		return ErrUnavailable
	}
	return nil
}
