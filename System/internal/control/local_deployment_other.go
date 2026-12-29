//go:build !linux

package control

import (
	"context"
	"errors"
)

func readLocalDeploymentProvision(string, int64) ([]byte, error) {
	return nil, errors.New("DEPLOYMENT_ROOT_PROVISIONED_LINUX_REQUIRED")
}
func (s *LocalDeploymentService) Serve(context.Context) error {
	return errors.New("DEPLOYMENT_ROOT_PROVISIONED_LINUX_REQUIRED")
}
func validateLocalDeploymentProofDirectory(string) error {
	return errors.New("DEPLOYMENT_ROOT_PROVISIONED_LINUX_REQUIRED")
}
func syncLocalDeploymentProofDirectory(string) error { return nil } // development fixtures only; production factory is Linux-only
