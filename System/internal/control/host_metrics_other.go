//go:build !linux && !windows

package control

func platformMetrics(*hostMetrics, string) counters { return counters{} }
