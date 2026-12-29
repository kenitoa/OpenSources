//go:build !linux

package operations

import "net"

func verifyPeer(net.Conn) error { return ErrUnavailable }
