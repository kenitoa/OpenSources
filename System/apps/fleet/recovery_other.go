//go:build !linux

package main

import "errors"

func offlineRecoveryBoundary() error { return errors.New("offline fleet recovery requires Linux root") }
