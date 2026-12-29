package backup

import (
	"archive/tar"
	"context"
	"encoding/json"
	"errors"
	"io"
	"path"
	"strings"
	"time"
)

// VolumeConfig is root-only operator configuration. This narrow adapter only
// supports local Docker volumes while maintenance excludes the entire daemon.
// It never stops a daemon itself and never overwrites a populated target.
type VolumeConfig struct {
	Volume            string `json:"volume"`
	ProjectID         string `json:"projectId"`
	DockerDataRoot    string `json:"dockerDataRoot"`
	Socket            string `json:"socket"`
	ReceiptFile       string `json:"receiptFile"`
	TargetReceiptFile string `json:"targetReceiptFile,omitempty"`
	ArchiveDir        string `json:"archiveDir"`
	TarBinary         string `json:"tarBinary"`
	TarSHA256         string `json:"tarSha256"`
	Recipient         string `json:"recipient"`
	IdentityFile      string `json:"identityFile"`
	MaxBytes          int64  `json:"maxBytes"`
}
type VolumeReceipt struct {
	Format         string    `json:"format"`
	Volume         string    `json:"volume"`
	ProjectID      string    `json:"projectId"`
	DockerDataRoot string    `json:"dockerDataRoot"`
	Source         string    `json:"source"`
	Device         uint64    `json:"device"`
	Inode          uint64    `json:"inode"`
	EmptyAtPrepare bool      `json:"emptyAtPrepare"`
	CreatedAt      time.Time `json:"createdAt"`
}
type VolumeManifest struct {
	Format      string    `json:"format"`
	ID          string    `json:"id"`
	Volume      string    `json:"volume"`
	ProjectID   string    `json:"projectId"`
	Consistency string    `json:"consistency"`
	CreatedAt   time.Time `json:"createdAt"`
}
type VolumeResult struct {
	Archive       string         `json:"archive"`
	ArchiveSHA256 string         `json:"archiveSha256"`
	Manifest      VolumeManifest `json:"manifest"`
	State         string         `json:"state"`
}

// validateVolumeTar authenticates the complete plaintext structure before any
// extraction. Only data/, one manifest and bounded safe PAX metadata are allowed.
// Links cannot escape data/, special files and privilege metadata are rejected.
func validateVolumeTar(ctx context.Context, r io.Reader, limit int64) (VolumeManifest, error) {
	var manifest VolumeManifest
	tr := tar.NewReader(io.LimitReader(r, limit+1))
	seen := map[string]byte{}
	var total int64
	found := false
	for {
		if err := ctx.Err(); err != nil {
			return manifest, err
		}
		h, err := tr.Next()
		if err == io.EOF {
			break
		}
		if err != nil {
			return manifest, err
		}
		name := strings.TrimSuffix(h.Name, "/")
		if strings.Contains(name, "\\") || path.IsAbs(name) || path.Clean(name) != name || strings.HasPrefix(name, "../") {
			return manifest, errors.New("unsafe volume archive path")
		}
		if _, ok := seen[name]; ok {
			return manifest, errors.New("duplicate volume archive member")
		}
		seen[name] = h.Typeflag
		if name == "manifest.json" {
			if found || h.Typeflag != tar.TypeReg || h.Size > 64<<10 {
				return manifest, errors.New("invalid volume manifest")
			}
			b, err := io.ReadAll(io.LimitReader(tr, 64<<10+1))
			if err != nil {
				return manifest, err
			}
			if err = json.Unmarshal(b, &manifest); err != nil {
				return manifest, err
			}
			found = true
			continue
		}
		if name != "data" && !strings.HasPrefix(name, "data/") {
			return manifest, errors.New("archive contains an unapproved root member")
		}
		if name == "data" && h.Typeflag != tar.TypeDir {
			return manifest, errors.New("data root must be a directory")
		}
		for parent := path.Dir(name); parent != "."; parent = path.Dir(parent) {
			if kind, ok := seen[parent]; ok && kind != tar.TypeDir {
				return manifest, errors.New("archive member has a nondirectory parent")
			}
		}
		if name == "data/RESTORE_INCOMPLETE" || name == "data/.dotger-volume-review.json" {
			return manifest, errors.New("source contains unresolved restore markers")
		}
		if h.Size < 0 || h.Size > limit-total {
			return manifest, errors.New("volume archive size limit exceeded")
		}
		total += h.Size
		if h.Mode&06000 != 0 {
			return manifest, errors.New("setuid/setgid volume entries are unsupported")
		}
		switch h.Typeflag {
		case tar.TypeReg, tar.TypeDir:
		case tar.TypeSymlink:
			for _, part := range strings.Split(h.Linkname, "/") {
				if part == ".." {
					return manifest, errors.New("parent-traversing volume symlinks are unsupported")
				}
			}
			link := path.Clean(path.Join(path.Dir(name), h.Linkname))
			if path.IsAbs(h.Linkname) || strings.Contains(h.Linkname, "\\") || (link != "data" && !strings.HasPrefix(link, "data/")) {
				return manifest, errors.New("volume symlink escapes data root")
			}
		case tar.TypeLink:
			link := path.Clean(h.Linkname)
			if !strings.HasPrefix(link, "data/") || strings.Contains(h.Linkname, "\\") || path.IsAbs(h.Linkname) || seen[link] != tar.TypeReg {
				return manifest, errors.New("hardlink must refer to a prior regular data member")
			}
		default:
			return manifest, errors.New("special/sparse volume members are unsupported")
		}
		for key := range h.PAXRecords {
			if strings.HasPrefix(key, "GNU.sparse") || strings.Contains(key, "security.capability") || strings.Contains(key, "security.selinux") {
				return manifest, errors.New("unsupported privileged/sparse metadata")
			}
		}
		if _, err = io.Copy(io.Discard, tr); err != nil {
			return manifest, err
		}
	}
	// tar's two zero end blocks do not authenticate the encryption stream's EOF.
	// Consume the remaining bounded padding and require the caller's AEAD EOF.
	var padding int64
	b := make([]byte, 32<<10)
	for {
		n, err := r.Read(b)
		padding += int64(n)
		if padding > 1<<20 {
			return manifest, errors.New("excess archive trailer")
		}
		for _, v := range b[:n] {
			if v != 0 {
				return manifest, errors.New("nonzero archive trailer")
			}
		}
		if err == io.EOF {
			break
		}
		if err != nil {
			return manifest, err
		}
	}
	if !found || manifest.Format != "dotger-local-volume-v1" || !restoreID.MatchString(manifest.ID) || !restoreID.MatchString(manifest.ProjectID) || manifest.Consistency != "stopped-consistent" || manifest.CreatedAt.IsZero() {
		return manifest, errors.New("volume manifest is missing or invalid")
	}
	return manifest, nil
}
