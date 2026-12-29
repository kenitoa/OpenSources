package hostd

import (
	"context"
	"encoding/json"
	"errors"
	"math"
	"net/http"
	"sort"
	"time"

	"dotger.local/os/internal/domain"
)

func nonnegative(v *int64) *int64 {
	if v == nil || *v < 0 {
		return nil
	}
	return v
}

func addSize(sum *int64, size *int64) *int64 {
	if sum == nil || nonnegative(size) == nil || math.MaxInt64-*sum < *size {
		return nil
	}
	*sum += *size
	return sum
}

func measuredStorage(raw []byte) (domain.StorageUsage, error) {
	var df struct {
		LayersSize *int64
		Containers []struct{ SizeRw *int64 }
		Volumes    []struct {
			Name      string
			UsageData struct{ Size, RefCount *int64 }
		}
		BuildCache []struct {
			Size          *int64
			InUse, Shared *bool
		}
	}
	if json.Unmarshal(raw, &df) != nil || len(df.Volumes) > 10000 || (df.LayersSize == nil && df.Containers == nil && df.Volumes == nil && df.BuildCache == nil) {
		return domain.StorageUsage{}, errors.New("unsupported storage observation")
	}
	out := domain.StorageUsage{Layers: nonnegative(df.LayersSize)}
	if df.Containers != nil {
		out.Writable = new(int64)
	}
	for _, c := range df.Containers {
		out.Writable = addSize(out.Writable, c.SizeRw)
	}
	if df.BuildCache != nil {
		out.Cache = new(int64)
		out.UnusedCache = new(int64)
	}
	for _, c := range df.BuildCache {
		out.Cache = addSize(out.Cache, c.Size)
		if c.InUse == nil || c.Shared == nil {
			out.UnusedCache = nil
		} else if !*c.InUse && !*c.Shared {
			out.UnusedCache = addSize(out.UnusedCache, c.Size)
		}
	}
	if df.Volumes != nil {
		out.Volumes = make([]domain.VolumeUsage, 0, len(df.Volumes))
	}
	for _, v := range df.Volumes {
		if v.Name == "" || len(v.Name) > 255 {
			return domain.StorageUsage{}, errors.New("invalid volume name")
		}
		out.Volumes = append(out.Volumes, domain.VolumeUsage{Name: v.Name, Size: nonnegative(v.UsageData.Size), References: nonnegative(v.UsageData.RefCount)})
	}
	sort.Slice(out.Volumes, func(i, j int) bool {
		a, b := out.Volumes[i], out.Volumes[j]
		if a.Size == nil && b.Size != nil {
			return false
		}
		if b.Size == nil && a.Size != nil {
			return true
		}
		if a.Size != nil && *a.Size != *b.Size {
			return *a.Size > *b.Size
		}
		return a.Name < b.Name
	})
	return out, nil
}

func (s *Server) storage(w http.ResponseWriter, r *http.Request) {
	if r.URL.RawQuery != "" {
		fail(w, 400, "INVALID_INPUT", "저장소 검사에는 추가 인수가 필요하지 않습니다.")
		return
	}
	if !s.storageBusy.CompareAndSwap(false, true) {
		fail(w, 429, "STORAGE_BUSY", "저장소를 분석하고 있습니다. 잠시 후 다시 시도하세요.")
		return
	}
	defer s.storageBusy.Store(false)
	ctx, cancel := context.WithTimeout(r.Context(), 15*time.Second)
	defer cancel()
	// Engine negotiation caps at v1.52. Setting verbose suppresses the
	// per-object legacy fields on that version.
	raw, err := s.engine.Read(ctx, "/system/df")
	if err != nil {
		s.engineError(w, err)
		return
	}
	result, err := measuredStorage(raw)
	if err != nil {
		fail(w, 502, "ENGINE_RESPONSE_INVALID", "Docker 저장소 사용량을 확인할 수 없습니다.")
		return
	}
	respond(w, 200, result, nil)
}
