//go:build !linux

package backup

import "errors"

func validateApplicationNative(ApplicationProfile) error {
	return errors.New("APPLICATION_ROOT_LINUX_REQUIRED")
}
func syncApplicationFilesystem(string) error { return errors.New("APPLICATION_ROOT_LINUX_REQUIRED") }
func validateApplicationDirectory(string) (string, error) {
	return "", errors.New("APPLICATION_ROOT_LINUX_REQUIRED")
}
