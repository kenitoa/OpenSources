// Package maintenance coordinates runtime mutations with offline OS maintenance.
// The stable lock is shared by Go services and the root-only Python operator.
package maintenance

import (
	"errors"
	"os"
)

var ErrActive = errors.New("runtime maintenance admission is closed")

// Acquire holds admission until the returned function is called. An empty
// configuration retains the development profile's existing behavior.
func Acquire() (func(), error) {
	dir := os.Getenv("DOTGER_MAINTENANCE_DIR")
	if dir == "" {
		return func() {}, nil
	}
	return acquire(dir, false)
}

// Exclusive is for root offline adapters, after enter has closed admission and
// drained all shared leases. It never implicitly creates or clears the marker.
func Exclusive(dir string) (func(), error) {
	if dir == "" {
		return nil, ErrActive
	}
	return acquire(dir, true)
}
