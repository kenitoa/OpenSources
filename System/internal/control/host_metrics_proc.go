package control

import (
	"bufio"
	"io"
	"strconv"
	"strings"
)

// Keep parsing independent of the Linux sampler so missing and malformed
// procfs values can also be exercised on development hosts.
func memoryAndSwap(r io.Reader) (memory, swap *capacity) {
	var total, available, swapTotal, swapFree uint64
	var haveAvailable, haveSwapTotal, haveSwapFree bool
	scanner := bufio.NewScanner(io.LimitReader(r, 32<<10))
	for scanner.Scan() {
		line := scanner.Text()
		name, raw, ok := strings.Cut(line, ":")
		if !ok || (name != "MemTotal" && name != "MemAvailable" && name != "SwapTotal" && name != "SwapFree") {
			continue
		}
		value, ok := strings.CutSuffix(strings.TrimSpace(raw), " kB")
		if !ok {
			continue
		}
		n, err := strconv.ParseUint(strings.TrimSpace(value), 10, 54)
		if err != nil {
			continue
		}
		switch name {
		case "MemTotal":
			total = n * 1024
		case "MemAvailable":
			available, haveAvailable = n*1024, true
		case "SwapTotal":
			swapTotal, haveSwapTotal = n*1024, true
		case "SwapFree":
			swapFree, haveSwapFree = n*1024, true
		}
		if total > 0 && haveAvailable && haveSwapTotal && haveSwapFree {
			break
		}
	}
	if haveAvailable {
		memory = measuredCapacity(total, available)
	}
	// A measured 0/0 means swap is disabled. Missing fields remain unknown.
	if haveSwapTotal && haveSwapFree && swapFree <= swapTotal {
		swap = &capacity{Total: swapTotal, Available: swapFree}
	}
	return memory, swap
}

func procMemoryPressure(r io.Reader) *memoryPressure {
	var pressure memoryPressure
	scanner := bufio.NewScanner(io.LimitReader(r, 2048))
	for scanner.Scan() {
		fields := strings.Fields(scanner.Text())
		if len(fields) < 2 || (fields[0] != "some" && fields[0] != "full") {
			continue
		}
		for _, field := range fields[1:] {
			raw, ok := strings.CutPrefix(field, "avg10=")
			if !ok {
				continue
			}
			value, err := strconv.ParseFloat(raw, 64)
			if err == nil && value >= 0 && value <= 100 {
				if fields[0] == "some" {
					pressure.Some = &value
				} else {
					pressure.Full = &value
				}
			}
			break
		}
	}
	if pressure.Some == nil && pressure.Full == nil {
		return nil
	}
	return &pressure
}
