//go:build !linux && !windows

package fleet

import (
	"errors"
	"os"
)

func lockLedger(*os.File) error {
	return errors.New("fleet agent supports Linux production or Windows development")
}
