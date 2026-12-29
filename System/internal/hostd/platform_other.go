//go:build !windows && !linux

package hostd

import (
	"errors"
	"net"
	"os"
)

func lockFile(_ *os.File) error          { return errors.New("unsupported host OS") }
func syncDir(_ string) error             { return errors.New("unsupported host OS") }
func PeerUID(_ net.Conn) (uint32, error) { return 0, errors.New("unsupported host OS") }
