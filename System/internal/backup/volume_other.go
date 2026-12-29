//go:build !linux

package backup

import (
	"context"
	"errors"
)

func PrepareVolume(context.Context, VolumeConfig) (VolumeReceipt, error) {
	return VolumeReceipt{}, errors.New("offline Docker volume backup is Linux-only")
}
func ExportVolume(context.Context, VolumeConfig) (VolumeResult, error) {
	return VolumeResult{}, errors.New("offline Docker volume backup is Linux-only")
}
func VerifyVolume(context.Context, VolumeConfig, string) (VolumeResult, error) {
	return VolumeResult{}, errors.New("offline Docker volume backup is Linux-only")
}
func RestoreVolume(context.Context, VolumeConfig, string) (VolumeResult, error) {
	return VolumeResult{}, errors.New("offline Docker volume restore is Linux-only")
}
func rootPrivateFile(string, int64) ([]byte, error) {
	return nil, errors.New("operator volume profiles are Linux-only")
}
