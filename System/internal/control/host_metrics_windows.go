package control

import (
	"time"
	"unsafe"

	"golang.org/x/sys/windows"
)

var (
	kernel       = windows.NewLazySystemDLL("kernel32.dll")
	systemTimes  = kernel.NewProc("GetSystemTimes")
	memoryStatus = kernel.NewProc("GlobalMemoryStatusEx")
)

func platformMetrics(m *hostMetrics, dir string) counters {
	uptime := uint64(windows.DurationSinceBoot() / time.Second)
	m.Uptime = &uptime
	var status struct {
		length, load     uint32
		total, available uint64
		_                [5]uint64 // Remaining MEMORYSTATUSEX fields.
	}
	status.length = uint32(unsafe.Sizeof(status))
	if ok, _, _ := memoryStatus.Call(uintptr(unsafe.Pointer(&status))); ok != 0 {
		m.Memory = measuredCapacity(status.total, status.available)
	}
	if path, err := windows.UTF16PtrFromString(dir); dir != "" && err == nil {
		var available, total uint64
		if windows.GetDiskFreeSpaceEx(path, &available, &total, nil) == nil {
			m.Disk = measuredCapacity(total, available)
		}
	}
	var table *windows.MibIfTable2
	if windows.GetIfTable2Ex(windows.MibIfTableNormal, &table) == nil {
		defer windows.FreeMibTable(unsafe.Pointer(table))
		rows := unsafe.Slice(&table.Table[0], table.NumEntries)
		for i := range rows {
			row := &rows[i]
			if row.Type == windows.IF_TYPE_SOFTWARE_LOOPBACK {
				continue
			}
			if m.Network == nil {
				m.Network = &traffic{}
			}
			m.Network.Received += row.InOctets
			m.Network.Sent += row.OutOctets
		}
	}
	c := counters{network: m.Network}
	var idle, sys, user uint64
	if ok, _, _ := systemTimes.Call(uintptr(unsafe.Pointer(&idle)), uintptr(unsafe.Pointer(&sys)), uintptr(unsafe.Pointer(&user))); ok != 0 {
		c.total, c.idle = sys+user, idle
	}
	return c
}
