package hostd

import (
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"os"
	"path/filepath"
	"sync"
	"time"
)

type Entry struct {
	JobID       string          `json:"jobId"`
	Fence       int64           `json:"fence"`
	Fingerprint string          `json:"fingerprint"`
	Resource    string          `json:"resource"`
	State       string          `json:"state"`
	Result      json.RawMessage `json:"result,omitempty"`
	ErrorCode   string          `json:"errorCode,omitempty"`
	UpdatedAt   string          `json:"updatedAt"`
}
type Journal struct {
	mu               sync.Mutex
	path             string
	entries          map[string]Entry
	lock             *os.File
	resources        map[string]bool
	legacyQuarantine bool
}

func OpenJournal(dir string) (*Journal, error) {
	if err := os.MkdirAll(dir, 0700); err != nil {
		return nil, err
	}
	lock, err := os.OpenFile(filepath.Join(dir, "hostd.lock"), os.O_CREATE|os.O_RDWR, 0600)
	if err != nil {
		return nil, err
	}
	if err = lockFile(lock); err != nil {
		lock.Close()
		return nil, errors.New("호스트 작업 원장을 이미 다른 프로세스가 사용 중입니다.")
	}
	j := &Journal{path: filepath.Join(dir, "operations.json"), entries: map[string]Entry{}, lock: lock, resources: map[string]bool{}}
	b, err := os.ReadFile(j.path)
	if err != nil && !errors.Is(err, os.ErrNotExist) {
		lock.Close()
		return nil, err
	}
	if err == nil {
		if json.Unmarshal(b, &j.entries) != nil {
			lock.Close()
			return nil, errors.New("호스트 작업 원장이 손상되었습니다. 원본을 보존하고 복구하세요.")
		}
		if j.entries == nil {
			lock.Close()
			return nil, errors.New("작업 원장의 형식이 유효하지 않습니다.")
		}
		for k, v := range j.entries {
			if v.State == "running" {
				v.State = "needs_attention"
				v.ErrorCode = "OUTCOME_UNKNOWN"
				v.UpdatedAt = time.Now().UTC().Format(time.RFC3339Nano)
				j.entries[k] = v
			}
			if v.State == "needs_attention" {
				if v.Resource == "" {
					j.legacyQuarantine = true
				} else {
					j.resources[v.Resource] = true
				}
			}
		}
		if err = j.save(); err != nil {
			lock.Close()
			return nil, err
		}
	}
	return j, nil
}
func (j *Journal) Close() error { return j.lock.Close() }
func fingerprint(op Operation) string {
	b, _ := json.Marshal(struct {
		Operation  string
		Target     string
		Parameters json.RawMessage
	}{op.Operation, op.TargetID, op.Parameters})
	h := sha256.Sum256(b)
	return hex.EncodeToString(h[:])
}
func (j *Journal) save() error {
	b, err := json.MarshalIndent(j.entries, "", "  ")
	if err != nil {
		return err
	}
	f, err := os.CreateTemp(filepath.Dir(j.path), ".operations-*.tmp")
	if err != nil {
		return err
	}
	name := f.Name()
	defer os.Remove(name)
	if err = f.Chmod(0600); err == nil {
		_, err = f.Write(b)
	}
	if err == nil {
		err = f.Sync()
	}
	closeErr := f.Close()
	if err == nil {
		err = closeErr
	}
	if err != nil {
		return err
	}
	if err = os.Rename(name, j.path); err != nil {
		return err
	}
	return syncDir(filepath.Dir(j.path))
}
func (j *Journal) Begin(op Operation, resource string) (Entry, bool, error) {
	j.mu.Lock()
	defer j.mu.Unlock()
	if old, ok := j.entries[op.JobID]; ok {
		if old.Fingerprint != fingerprint(op) || op.Fence < old.Fence {
			return old, false, errors.New("IDEMPOTENCY_CONFLICT")
		}
		if old.State == "succeeded" || old.State == "failed" {
			return old, false, nil
		}
		if old.State == "needs_attention" {
			return old, false, errors.New("OUTCOME_UNKNOWN")
		}
		return old, false, errors.New("OPERATION_IN_PROGRESS")
	}
	if j.resources[resource] {
		return Entry{}, false, errors.New("RESOURCE_BUSY")
	}
	if j.legacyQuarantine {
		return Entry{}, false, errors.New("OUTCOME_UNKNOWN")
	}
	if len(j.entries) >= 100000 {
		return Entry{}, false, errors.New("JOURNAL_CAPACITY_REACHED")
	}
	e := Entry{JobID: op.JobID, Fence: op.Fence, Fingerprint: fingerprint(op), Resource: resource, State: "running", UpdatedAt: time.Now().UTC().Format(time.RFC3339Nano)}
	j.entries[op.JobID] = e
	if err := j.save(); err != nil {
		delete(j.entries, op.JobID)
		return Entry{}, false, err
	}
	j.resources[resource] = true
	return e, true, nil
}
func (j *Journal) Finish(op Operation, resource string, result json.RawMessage, code string, uncertain bool) error {
	j.mu.Lock()
	defer j.mu.Unlock()
	e, ok := j.entries[op.JobID]
	if !ok || e.Fence != op.Fence || e.Resource != resource || e.State != "running" {
		return errors.New("STALE_FENCE")
	}
	e.Result = result
	e.ErrorCode = code
	e.State = "succeeded"
	if code != "" {
		e.State = "failed"
	}
	if uncertain {
		e.State = "needs_attention"
	}
	e.UpdatedAt = time.Now().UTC().Format(time.RFC3339Nano)
	j.entries[op.JobID] = e
	if err := j.save(); err != nil {
		e.State = "needs_attention"
		e.ErrorCode = "OUTCOME_UNKNOWN"
		e.Result = nil
		j.entries[op.JobID] = e
		// Disk still contains the running intent if the terminal write failed.
		// Keep the same conservative state in memory and retain the resource lock.
		return err
	}
	if !uncertain {
		delete(j.resources, resource)
	}
	return nil
}
func (j *Journal) Get(id string) (Entry, bool) {
	j.mu.Lock()
	defer j.mu.Unlock()
	v, ok := j.entries[id]
	return v, ok
}
