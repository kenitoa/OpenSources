package control

import (
	"bufio"
	"io"
	"os"
	"strconv"
	"strings"

	"golang.org/x/sys/unix"
)

func platformMetrics(m *hostMetrics, dir string) counters {
	var cpu counters
	var info unix.Sysinfo_t
	if unix.Sysinfo(&info) == nil && info.Uptime >= 0 {
		uptime := uint64(info.Uptime)
		m.Uptime = &uptime
	}
	var fs unix.Statfs_t
	if dir != "" && unix.Statfs(dir, &fs) == nil && fs.Bsize > 0 {
		block := uint64(fs.Bsize)
		m.Disk = measuredCapacity(fs.Blocks*block, fs.Bavail*block)
		m.Inodes = measuredCapacity(fs.Files, fs.Ffree)
	}
	if f, err := os.Open("/proc/stat"); err == nil {
		cpu.total, cpu.idle = cpuTimes(f)
		f.Close()
	}
	if f, err := os.Open("/proc/meminfo"); err == nil {
		m.Memory, m.Swap = memoryAndSwap(f)
		f.Close()
	}
	if f, err := os.Open("/proc/pressure/memory"); err == nil {
		m.MemoryPressure = procMemoryPressure(f)
		f.Close()
	}
	if f, err := os.Open("/proc/net/dev"); err == nil {
		m.Network = networkTraffic(f)
		f.Close()
	}
	cpu.network = m.Network
	return cpu
}

func cpuTimes(r io.Reader) (uint64, uint64) {
	scanner := bufio.NewScanner(r)
	if !scanner.Scan() {
		return 0, 0
	}
	fields := strings.Fields(scanner.Text())
	if len(fields) < 9 || fields[0] != "cpu" {
		return 0, 0
	}
	// Guest time is already included in user/nice. Treat iowait as non-busy.
	var total, idle uint64
	for i, value := range fields[1:9] {
		ticks, err := strconv.ParseUint(value, 10, 64)
		if err != nil {
			return 0, 0
		}
		total += ticks
		if i == 3 || i == 4 {
			idle += ticks
		}
	}
	return total, idle
}

func networkTraffic(r io.Reader) *traffic {
	scanner := bufio.NewScanner(r)
	var net traffic
	var found bool
	for scanner.Scan() {
		name, body, ok := strings.Cut(scanner.Text(), ":")
		if !ok || strings.TrimSpace(name) == "lo" {
			continue
		}
		f := strings.Fields(body)
		if len(f) < 16 {
			return nil
		}
		rx, er := strconv.ParseUint(f[0], 10, 64)
		tx, et := strconv.ParseUint(f[8], 10, 64)
		if er != nil || et != nil {
			return nil
		}
		net.Received += rx
		net.Sent += tx
		found = true
	}
	if !found || scanner.Err() != nil {
		return nil
	}
	return &net
}
