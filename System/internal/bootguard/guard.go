// Package bootguard checks the DATA compatibility barrier before services open
// SQLite, journals, or Docker. It does not authenticate an EFI image or attest a
// machine. A production image must make this policy mandatory in its unit files.
package bootguard

import (
	"bytes"
	"encoding/json"
	"errors"
	"io"
	"os"
	"path/filepath"
	"regexp"
	"slices"
)

const maxDocument = 64 << 10

var identifier = regexp.MustCompile(`^[A-Za-z0-9_.-]{1,128}$`)
var transaction = regexp.MustCompile(`^[A-Za-z0-9_-]{8,128}$`)

// CheckRestoreDirectory prevents an incomplete or detached restore from being
// started simply by pointing a service at it. Promotion is an operator recovery
// procedure after the source service is stopped and the restored state reviewed.
func CheckRestoreDirectory(dir string) error {
	for _, name := range []string{"RESTORE_INCOMPLETE", "RESTORE_REVIEW_REQUIRED.json"} {
		_, err := os.Lstat(filepath.Join(dir, name))
		if err == nil {
			return errors.New("RESTORE_REVIEW_REQUIRED")
		}
		if !errors.Is(err, os.ErrNotExist) {
			return errors.New("RESTORE_STATE_UNREADABLE")
		}
	}
	return nil
}

type Policy struct {
	SchemaVersion     int    `json:"schemaVersion"`
	Release           string `json:"release"`
	Epoch             int64  `json:"epoch"`
	OSIntent          string `json:"osIntent"`
	DataIntent        string `json:"dataIntent"`
	RequireSecureBoot bool   `json:"requireSecureBoot"`
}

type Intent struct {
	SchemaVersion      int      `json:"schemaVersion"`
	TransactionID      string   `json:"transactionId"`
	State              string   `json:"state"`
	SourceEpoch        int64    `json:"sourceEpoch"`
	TargetEpoch        int64    `json:"targetEpoch"`
	TargetRelease      string   `json:"targetRelease"`
	CompatibleReleases []string `json:"compatibleReleases,omitempty"`
}

// Evaluate returns NORMAL_RUNTIME only for identical, committed target intents.
// A matching prepared intent grants no normal service start capability.
func Evaluate(a, b Intent, release string, epoch int64) string {
	for _, v := range []Intent{a, b} {
		if v.SchemaVersion != 1 || !transaction.MatchString(v.TransactionID) ||
			v.SourceEpoch < 1 || v.TargetEpoch < v.SourceEpoch || !identifier.MatchString(v.TargetRelease) ||
			(v.State != "prepared" && v.State != "committed") {
			return "BLOCKED_INVALID_INTENT"
		}
		if len(v.CompatibleReleases) > 0 {
			if len(v.CompatibleReleases) > 2 || v.SourceEpoch != v.TargetEpoch || v.State != "committed" || !slices.Contains(v.CompatibleReleases, v.TargetRelease) {
				return "BLOCKED_INVALID_INTENT"
			}
			seen := map[string]bool{}
			for _, id := range v.CompatibleReleases {
				if !identifier.MatchString(id) || seen[id] {
					return "BLOCKED_INVALID_INTENT"
				}
				seen[id] = true
			}
		}
	}
	ac, bc := a, b
	ac.CompatibleReleases, bc.CompatibleReleases = nil, nil
	if ac.SchemaVersion != bc.SchemaVersion || ac.TransactionID != bc.TransactionID || ac.State != bc.State || ac.SourceEpoch != bc.SourceEpoch || ac.TargetEpoch != bc.TargetEpoch || ac.TargetRelease != bc.TargetRelease || !slices.Equal(a.CompatibleReleases, b.CompatibleReleases) {
		return "BLOCKED_INTENT_MISMATCH"
	}
	compatible := a.TargetRelease == release || (a.State == "committed" && a.SourceEpoch == a.TargetEpoch && slices.Contains(a.CompatibleReleases, release))
	if !compatible || a.TargetEpoch != epoch {
		return "BLOCKED_INCOMPATIBLE_RELEASE"
	}
	if a.State == "prepared" {
		return "MIGRATION_ONLY"
	}
	return "NORMAL_RUNTIME"
}

// CheckFile preserves the existing development mode when path is empty. The
// production service MUST supply a policy path in a root-controlled unit; an
// absent or invalid configured policy is always fatal.
func CheckFile(path string) error {
	if path == "" {
		return nil
	}
	return checkFile(path, trustedOwner, firmwareEnforcing)
}

func checkFile(path string, owner func(os.FileInfo) bool, secureBoot func() bool) error {
	var policy Policy
	if err := readDocument(path, &policy, owner); err != nil {
		return err
	}
	if policy.SchemaVersion != 1 || !identifier.MatchString(policy.Release) || policy.Epoch < 1 ||
		policy.OSIntent == policy.DataIntent || !filepath.IsAbs(policy.OSIntent) || !filepath.IsAbs(policy.DataIntent) {
		return errors.New("BOOT_POLICY_INVALID")
	}
	if policy.RequireSecureBoot && !secureBoot() {
		return errors.New("SECURE_BOOT_ENFORCEMENT_UNCONFIRMED")
	}
	var a, b Intent
	if err := readDocument(policy.OSIntent, &a, owner); err != nil {
		return err
	}
	if err := readDocument(policy.DataIntent, &b, owner); err != nil {
		return err
	}
	state := Evaluate(a, b, policy.Release, policy.Epoch)
	if state != "NORMAL_RUNTIME" {
		return errors.New(state)
	}
	return nil
}

func readDocument(path string, target any, owner func(os.FileInfo) bool) error {
	if !filepath.IsAbs(path) || filepath.Clean(path) != path {
		return errors.New("BOOT_DOCUMENT_ABSOLUTE_PATH_REQUIRED")
	}
	for current := path; ; current = filepath.Dir(current) {
		info, err := os.Lstat(current)
		if err != nil || info.Mode()&os.ModeSymlink != 0 || !owner(info) {
			return errors.New("BOOT_DOCUMENT_PATH_UNSAFE")
		}
		if current == filepath.Dir(current) {
			break
		}
	}
	before, err := os.Lstat(path)
	if err != nil || !before.Mode().IsRegular() || before.Size() > maxDocument || !owner(before) {
		return errors.New("BOOT_DOCUMENT_NOT_TRUSTED")
	}
	f, err := os.Open(path)
	if err != nil {
		return errors.New("BOOT_DOCUMENT_UNREADABLE")
	}
	defer f.Close()
	after, err := f.Stat()
	if err != nil || !os.SameFile(before, after) || !owner(after) {
		return errors.New("BOOT_DOCUMENT_CHANGED")
	}
	raw, err := io.ReadAll(io.LimitReader(f, maxDocument+1))
	if err != nil || len(raw) > maxDocument {
		return errors.New("BOOT_DOCUMENT_TOO_LARGE")
	}
	// encoding/json normally accepts duplicate keys, which is inappropriate for
	// the intent barrier. Reject duplicates at every object level first.
	if err := uniqueJSON(raw); err != nil {
		return errors.New("BOOT_DOCUMENT_JSON_INVALID")
	}
	var fields map[string]json.RawMessage
	if err := json.Unmarshal(raw, &fields); err != nil {
		return errors.New("BOOT_DOCUMENT_SCHEMA_INVALID")
	}
	var required []string
	switch target.(type) {
	case *Policy:
		required = []string{"schemaVersion", "release", "epoch", "osIntent", "dataIntent", "requireSecureBoot"}
	case *Intent:
		required = []string{"schemaVersion", "transactionId", "state", "sourceEpoch", "targetEpoch", "targetRelease"}
	}
	for _, key := range required {
		value, ok := fields[key]
		if !ok || bytes.Equal(bytes.TrimSpace(value), []byte("null")) {
			return errors.New("BOOT_DOCUMENT_FIELD_REQUIRED")
		}
	}
	dec := json.NewDecoder(bytes.NewReader(raw))
	dec.DisallowUnknownFields()
	if err := dec.Decode(target); err != nil {
		return errors.New("BOOT_DOCUMENT_SCHEMA_INVALID")
	}
	if err := dec.Decode(new(any)); err != io.EOF {
		return errors.New("BOOT_DOCUMENT_JSON_INVALID")
	}
	return nil
}

func uniqueJSON(raw []byte) error {
	d := json.NewDecoder(bytes.NewReader(raw))
	var value func() error
	value = func() error {
		t, err := d.Token()
		if err != nil {
			return err
		}
		delim, ok := t.(json.Delim)
		if !ok {
			return nil
		}
		switch delim {
		case '{':
			seen := map[string]bool{}
			for d.More() {
				key, err := d.Token()
				if err != nil {
					return err
				}
				name, ok := key.(string)
				if !ok || seen[name] {
					return errors.New("duplicate field")
				}
				seen[name] = true
				if err := value(); err != nil {
					return err
				}
			}
		case '[':
			for d.More() {
				if err := value(); err != nil {
					return err
				}
			}
		default:
			return errors.New("unexpected delimiter")
		}
		_, err = d.Token()
		return err
	}
	if err := value(); err != nil {
		return err
	}
	if _, err := d.Token(); err != io.EOF {
		return errors.New("trailing value")
	}
	return nil
}

func firmwareEnforcing() bool {
	const base = "/sys/firmware/efi/efivars/"
	const suffix = "-8be4df61-93ca-11d2-aa0d-00e098032b8c"
	read := func(name string) (byte, bool) {
		f, err := os.Open(base + name + suffix)
		if err != nil {
			return 0, false
		}
		defer f.Close()
		raw, err := io.ReadAll(io.LimitReader(f, 6))
		if err != nil || len(raw) != 5 || raw[4] > 1 {
			return 0, false
		}
		return raw[4], true
	}
	secure, a := read("SecureBoot")
	setup, b := read("SetupMode")
	audit, c := read("AuditMode")
	// This gate deliberately requires observable AuditMode. Models lacking it
	// need a reviewed profile implementation, rather than silently weakening it.
	return a && b && c && secure == 1 && setup == 0 && audit == 0
}
