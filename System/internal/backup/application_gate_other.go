//go:build !linux

package backup

import (
	"context"
	"errors"
)

func beginApplicationMaintenance(ctx context.Context, transaction string) (context.Context, func(bool) error, error) {
	return ctx, nil, errors.New("APPLICATION_ROOT_LINUX_REQUIRED")
}
func lockApplicationRegistry(string) (func(), error) {
	return nil, errors.New("APPLICATION_ROOT_LINUX_REQUIRED")
}
