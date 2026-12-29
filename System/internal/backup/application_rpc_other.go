//go:build !linux

package backup

import (
	"context"
	"errors"
)

func ServeApplicationRecovery(context.Context, string) error {
	return errors.New("APPLICATION_ROOT_LINUX_REQUIRED")
}
