package domain

// Missing measurements are different from an empty resource. No host paths,
// command lines, credentials, mount sources or engine labels leave hostd.
type StorageUsage struct {
	Layers      *int64        `json:"layersBytes"`
	Writable    *int64        `json:"writableBytes"`
	Cache       *int64        `json:"cacheBytes"`
	UnusedCache *int64        `json:"unusedCacheBytes"`
	Volumes     []VolumeUsage `json:"volumes"`
}

type VolumeUsage struct {
	Name       string `json:"name"`
	Size       *int64 `json:"bytes"`
	References *int64 `json:"references"`
}
