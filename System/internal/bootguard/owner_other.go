//go:build !linux

package bootguard

import "os"

// The production compatibility barrier is only supported on Linux. Windows
// development remains available with no configured policy file.
func trustedOwner(_ os.FileInfo) bool { return false }
