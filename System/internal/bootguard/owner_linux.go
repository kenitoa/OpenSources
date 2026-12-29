package bootguard

import (
	"os"
	"syscall"
)

func trustedOwner(info os.FileInfo) bool {
	st, ok := info.Sys().(*syscall.Stat_t)
	return ok && st.Uid == 0 && (info.IsDir() || st.Nlink == 1) && info.Mode().Perm()&0022 == 0
}
