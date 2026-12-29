package main

import (
	"crypto/rand"
	"math/big"
	"time"
)

// Bounded full jitter prevents a fleet reconnecting after an outage from
// synchronizing all polling/renewal requests. Only transport polling is retried.
func pollingDelay(base time.Duration, failures int) time.Duration {
	if failures < 0 {
		failures = 0
	}
	if failures > 5 {
		failures = 5
	}
	maximum := base * time.Duration(1<<failures)
	if maximum > time.Minute {
		maximum = time.Minute
	}
	minimum := maximum / 2
	if minimum < base {
		minimum = base
	}
	width := maximum - minimum
	if width <= 0 {
		width = base / 4
	}
	value, err := rand.Int(rand.Reader, big.NewInt(int64(width)+1))
	if err != nil {
		return maximum
	}
	return minimum + time.Duration(value.Int64())
}
