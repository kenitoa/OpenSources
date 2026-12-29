package backup

import (
	"bytes"
	"context"
	"crypto/hkdf"
	"crypto/hmac"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"io"
	"os"
	"path/filepath"
	"strings"

	"filippo.io/age"
)

type applicationCatalog struct {
	Format         string `json:"format"`
	SetID          string `json:"setId"`
	ProfileID      string `json:"profileId"`
	PlanDigest     string `json:"planDigest"`
	ManifestSHA256 string `json:"manifestSha256"`
	ManifestBytes  int64  `json:"manifestBytes"`
	Authentication string `json:"authentication"`
}

func (a *ApplicationRecovery) catalogMAC(c applicationCatalog) (string, error) {
	secret, e := a.privateFile(a.profile.IdentityFile, 4096)
	if e != nil {
		return "", errors.New("APPLICATION_IDENTITY_UNAVAILABLE")
	}
	key, e := hkdf.Key(sha256.New, bytes.TrimSpace(secret), nil, "dotger-application-catalog-authentication-v1", 32)
	if e != nil {
		return "", errors.New("APPLICATION_CATALOG_KEY_FAILED")
	}
	c.Authentication = ""
	raw, _ := json.Marshal(c)
	mac := hmac.New(sha256.New, key)
	_, _ = mac.Write(raw)
	return hex.EncodeToString(mac.Sum(nil)), nil
}
func (a *ApplicationRecovery) publishCatalog(set string, m ApplicationComponent) error {
	c := applicationCatalog{Format: "dotger-application-catalog-v1", SetID: set, ProfileID: a.profile.ID, PlanDigest: a.profile.planDigest(), ManifestSHA256: m.SHA256, ManifestBytes: m.CipherBytes}
	var e error
	c.Authentication, e = a.catalogMAC(c)
	if e != nil {
		return e
	}
	b, _ := json.Marshal(c)
	r, e := os.OpenRoot(filepath.Join(a.profile.RepositoryDir, "sets", set))
	if e != nil {
		return errors.New("APPLICATION_SET_UNAVAILABLE")
	}
	defer r.Close()
	f, e := r.OpenFile(".catalog-partial", os.O_WRONLY|os.O_CREATE|os.O_EXCL, 0600)
	if e != nil {
		return errors.New("APPLICATION_CATALOG_EXISTS")
	}
	if _, e = f.Write(b); e == nil {
		e = f.Sync()
	}
	if ce := f.Close(); e == nil {
		e = ce
	}
	if e != nil {
		return errors.New("APPLICATION_CATALOG_WRITE_FAILED")
	}
	if e = r.Link(".catalog-partial", "catalog.json"); e != nil {
		return errors.New("APPLICATION_CATALOG_PUBLISH_FAILED")
	}
	if e = r.Remove(".catalog-partial"); e != nil {
		return errors.New("APPLICATION_CATALOG_PUBLISH_UNCERTAIN")
	}
	return syncDir(filepath.Join(a.profile.RepositoryDir, "sets", set))
}
func (a *ApplicationRecovery) authenticateCatalog(r *os.Root, set string) error {
	b, e := readRegular(r, "catalog.json", 16<<10)
	if e != nil {
		return errors.New("APPLICATION_AUTHENTICATED_CATALOG_REQUIRED")
	}
	var c applicationCatalog
	if decodeApplicationJSON(b, &c) != nil || c.Format != "dotger-application-catalog-v1" || c.SetID != set || c.ProfileID != a.profile.ID || c.PlanDigest != a.profile.planDigest() || !shaPattern.MatchString(c.Authentication) || !shaPattern.MatchString(c.ManifestSHA256) || c.ManifestBytes < 1 || c.ManifestBytes > 2<<20 {
		return errors.New("APPLICATION_CATALOG_INVALID")
	}
	expected, e := a.catalogMAC(c)
	if e != nil {
		return e
	}
	got, _ := hex.DecodeString(c.Authentication)
	want, _ := hex.DecodeString(expected)
	if !hmac.Equal(got, want) {
		return errors.New("APPLICATION_CATALOG_AUTHENTICATION_FAILED")
	}
	f, e := a.componentReader(r, "manifest.age")
	if e != nil {
		return e
	}
	defer f.Close()
	h := sha256.New()
	n, e := io.Copy(h, io.LimitReader(f, c.ManifestBytes+1))
	if e != nil || n != c.ManifestBytes || hex.EncodeToString(h.Sum(nil)) != c.ManifestSHA256 {
		return errors.New("APPLICATION_MANIFEST_CIPHERTEXT_MISMATCH")
	}
	return nil
}

func (a *ApplicationRecovery) identity() ([]age.Identity, error) {
	b, e := a.privateFile(a.profile.IdentityFile, 4096)
	if e != nil {
		return nil, errors.New("APPLICATION_IDENTITY_UNAVAILABLE")
	}
	id, e := age.ParseX25519Identity(strings.TrimSpace(string(b)))
	if e != nil || id.Recipient().String() != a.profile.Recipient {
		return nil, errors.New("APPLICATION_IDENTITY_MISMATCH")
	}
	return []age.Identity{id}, nil
}
func (a *ApplicationRecovery) privateFile(p string, n int64) ([]byte, error) {
	if a.native {
		return rootPrivateFile(p, n)
	}
	f, e := os.Open(p)
	if e != nil {
		return nil, e
	}
	defer f.Close()
	return io.ReadAll(io.LimitReader(f, n+1))
}
func (a *ApplicationRecovery) sealComponent(ctx context.Context, set, id, kind string, produce func(io.Writer) error) (ApplicationComponent, error) {
	var out ApplicationComponent
	r, e := os.OpenRoot(filepath.Join(a.profile.RepositoryDir, "sets", set))
	if e != nil {
		return out, errors.New("APPLICATION_SET_UNAVAILABLE")
	}
	defer r.Close()
	name := kind + "-" + id + ".age"
	if kind == "manifest" {
		name = "manifest.age"
	}
	f, e := r.OpenFile(".partial-"+name, os.O_WRONLY|os.O_CREATE|os.O_EXCL, 0600)
	if e != nil {
		return out, errors.New("APPLICATION_COMPONENT_EXISTS")
	}
	defer f.Close()
	h := sha256.New()
	cw := &applicationCounter{w: io.MultiWriter(f, h), remaining: a.profile.MaxComponentBytes + (a.profile.MaxComponentBytes / 1024) + (1 << 20)}
	recipient, _ := age.ParseX25519Recipient(a.profile.Recipient)
	enc, e := age.Encrypt(cw, recipient)
	if e != nil {
		return out, errors.New("APPLICATION_ENCRYPTION_FAILED")
	}
	pw := &applicationCounter{w: enc, remaining: a.profile.MaxComponentBytes}
	e = produce(pw)
	if ce := enc.Close(); e == nil {
		e = ce
	}
	if e == nil {
		e = ctx.Err()
	}
	if e == nil {
		e = f.Sync()
	}
	if ce := f.Close(); e == nil {
		e = ce
	}
	if e != nil {
		return out, errors.New("APPLICATION_COMPONENT_WRITE_FAILED")
	}
	out = ApplicationComponent{ID: id, Kind: kind, File: name, SHA256: hex.EncodeToString(h.Sum(nil)), PlainBytes: pw.written, CipherBytes: cw.written}
	if e = a.verifyComponentRoot(ctx, r, ".partial-"+name, out, kind == "volume"); e != nil {
		return ApplicationComponent{}, e
	}
	if e = r.Link(".partial-"+name, name); e != nil {
		return ApplicationComponent{}, errors.New("APPLICATION_COMPONENT_PUBLISH_FAILED")
	}
	if e = r.Remove(".partial-" + name); e != nil {
		return ApplicationComponent{}, errors.New("APPLICATION_COMPONENT_PUBLISH_UNCERTAIN")
	}
	if e = syncDir(filepath.Join(a.profile.RepositoryDir, "sets", set)); e != nil {
		return ApplicationComponent{}, errors.New("APPLICATION_COMPONENT_SYNC_FAILED")
	}
	return out, nil
}

type applicationCounter struct {
	w                  io.Writer
	remaining, written int64
}

func (w *applicationCounter) Write(p []byte) (int, error) {
	if int64(len(p)) > w.remaining {
		return 0, errors.New("APPLICATION_SIZE_LIMIT")
	}
	n, e := w.w.Write(p)
	w.remaining -= int64(n)
	w.written += int64(n)
	return n, e
}
func (a *ApplicationRecovery) componentReader(r *os.Root, name string) (io.ReadCloser, error) {
	i, e := r.Lstat(name)
	if e != nil || !i.Mode().IsRegular() {
		return nil, errors.New("APPLICATION_COMPONENT_INVALID")
	}
	f, e := r.Open(name)
	if e != nil {
		return nil, errors.New("APPLICATION_COMPONENT_UNAVAILABLE")
	}
	return f, nil
}
func (a *ApplicationRecovery) verifyComponentRoot(ctx context.Context, r *os.Root, name string, c ApplicationComponent, volume bool) error {
	f, e := a.componentReader(r, name)
	if e != nil {
		return e
	}
	defer f.Close()
	h := sha256.New()
	lim := &io.LimitedReader{R: io.TeeReader(f, h), N: c.CipherBytes + 1}
	ids, e := a.identity()
	if e != nil {
		return e
	}
	clear, e := age.Decrypt(lim, ids...)
	if e != nil {
		return errors.New("APPLICATION_AUTHENTICATION_FAILED")
	}
	var read int64
	if volume {
		count := &applicationReadCounter{r: clear}
		m, e := validateVolumeTar(ctx, count, a.profile.MaxComponentBytes)
		if e != nil || m.ProjectID != a.profile.ProjectID {
			return errors.New("APPLICATION_VOLUME_AUTHENTICATION_FAILED")
		}
		read = count.n
	} else {
		read, e = io.Copy(io.Discard, &applicationContextReader{ctx: ctx, r: io.LimitReader(clear, c.PlainBytes+1)})
		if e != nil {
			return errors.New("APPLICATION_AUTHENTICATION_FAILED")
		}
	}
	// Decrypt consumes authenticated EOF; no ignored trailing ciphertext is allowed.
	if _, e = io.Copy(io.Discard, clear); e != nil {
		return errors.New("APPLICATION_AUTHENTICATION_FAILED")
	}
	if _, e = io.Copy(io.Discard, lim); e != nil || lim.N != 1 || read != c.PlainBytes || hex.EncodeToString(h.Sum(nil)) != c.SHA256 {
		return errors.New("APPLICATION_COMPONENT_DIGEST_MISMATCH")
	}
	return nil
}

type applicationReadCounter struct {
	r io.Reader
	n int64
}

func (r *applicationReadCounter) Read(p []byte) (int, error) {
	n, e := r.r.Read(p)
	r.n += int64(n)
	return n, e
}

type applicationContextReader struct {
	ctx context.Context
	r   io.Reader
}

func (r *applicationContextReader) Read(p []byte) (int, error) {
	if e := r.ctx.Err(); e != nil {
		return 0, e
	}
	return r.r.Read(p)
}
func (a *ApplicationRecovery) openClear(set string, c ApplicationComponent) (io.ReadCloser, error) {
	r, e := os.OpenRoot(filepath.Join(a.profile.RepositoryDir, "sets", set))
	if e != nil {
		return nil, e
	}
	defer r.Close()
	f, e := a.componentReader(r, c.File)
	if e != nil {
		return nil, e
	}
	ids, e := a.identity()
	if e != nil {
		f.Close()
		return nil, e
	}
	clear, e := age.Decrypt(f, ids...)
	if e != nil {
		f.Close()
		return nil, errors.New("APPLICATION_AUTHENTICATION_FAILED")
	}
	return &applicationClearReader{Reader: clear, close: f.Close}, nil
}

type applicationClearReader struct {
	io.Reader
	close func() error
}

func (r *applicationClearReader) Close() error { return r.close() }
func (a *ApplicationRecovery) readManifest(ctx context.Context, set string) (ApplicationManifest, error) {
	var m ApplicationManifest
	if !restoreID.MatchString(set) {
		return m, errors.New("APPLICATION_SET_ID_INVALID")
	}
	r, e := os.OpenRoot(filepath.Join(a.profile.RepositoryDir, "sets", set))
	if e != nil {
		return m, errors.New("APPLICATION_SET_UNAVAILABLE")
	}
	defer r.Close()
	m, e = a.manifestMetadata(r, set)
	if e != nil {
		return m, e
	}
	for _, c := range m.Components {
		if e = a.verifyComponentRoot(ctx, r, c.File, c, c.Kind == "volume"); e != nil {
			return m, e
		}
	}
	return m, nil
}

// Metadata authentication is bounded. Only readManifest verifies the complete
// encrypted component streams required for a restore.
func (a *ApplicationRecovery) manifestMetadata(r *os.Root, set string) (ApplicationManifest, error) {
	var m ApplicationManifest
	var e error
	if e = a.authenticateCatalog(r, set); e != nil {
		return m, e
	}
	f, e := a.componentReader(r, "manifest.age")
	if e != nil {
		return m, e
	}
	defer f.Close()
	ids, e := a.identity()
	if e != nil {
		return m, e
	}
	clear, e := age.Decrypt(f, ids...)
	if e != nil {
		return m, errors.New("APPLICATION_MANIFEST_AUTHENTICATION_FAILED")
	}
	b, e := io.ReadAll(io.LimitReader(clear, 1<<20+1))
	if e != nil || len(b) > 1<<20 || decodeApplicationJSON(b, &m) != nil {
		return m, errors.New("APPLICATION_MANIFEST_INVALID")
	}
	if m.Format != "dotger-application-set-v1" || m.SetID != set || m.ProfileID != a.profile.ID || m.ProjectID != a.profile.ProjectID || m.PlanDigest != a.profile.planDigest() || m.ComposeRevision != a.profile.ComposeRevision || m.DataEpoch != a.profile.DataEpoch || m.Consistency != "application-consistent-with-writers-fenced" || m.FrozenAt.IsZero() || m.CompletedAt.Before(m.FrozenAt) {
		return m, errors.New("APPLICATION_MANIFEST_PROFILE_MISMATCH")
	}
	expected := map[string]string{}
	for _, s := range a.profile.Services {
		if s.Database != nil {
			expected["database-"+s.ID+".age"] = "database"
		}
		if m.Services[s.ID] != s.Image {
			return m, errors.New("APPLICATION_IMAGE_MEMBERSHIP_MISMATCH")
		}
	}
	if len(m.Services) != len(a.profile.Services) {
		return m, errors.New("APPLICATION_IMAGE_MEMBERSHIP_MISMATCH")
	}
	for _, v := range a.profile.Volumes {
		if v.Kind == "files" {
			expected["volume-"+v.ID+".age"] = "volume"
		}
	}
	if len(expected) != len(m.Components) {
		return m, errors.New("APPLICATION_SET_MEMBERSHIP_INCOMPLETE")
	}
	seen := map[string]bool{}
	for _, c := range m.Components {
		if expected[c.File] != c.Kind || seen[c.File] || !applicationID.MatchString(c.ID) || c.File != c.Kind+"-"+c.ID+".age" || !shaPattern.MatchString(c.SHA256) || c.PlainBytes < 1 || c.PlainBytes > a.profile.MaxComponentBytes || c.CipherBytes < 1 || c.CipherBytes > a.profile.MaxComponentBytes+a.profile.MaxComponentBytes/1024+(1<<20) {
			return m, errors.New("APPLICATION_COMPONENT_MANIFEST_INVALID")
		}
		seen[c.File] = true
	}
	return m, nil
}
func (a *ApplicationRecovery) copySet(ctx context.Context, set string, importing bool) error {
	if a.profile.OffsiteDirectory == "" {
		return errors.New("APPLICATION_OFFSITE_NOT_REGISTERED")
	}
	src := filepath.Join(a.profile.RepositoryDir, "sets", set)
	dst := filepath.Join(a.profile.OffsiteDirectory, set)
	if importing {
		src, dst = dst, src
	}
	s, e := os.OpenRoot(src)
	if e != nil {
		return errors.New("APPLICATION_COPY_SOURCE_UNAVAILABLE")
	}
	defer s.Close()
	if e = os.Mkdir(dst, 0700); e != nil {
		return errors.New("APPLICATION_COPY_TARGET_EXISTS")
	}
	d, e := os.OpenRoot(dst)
	if e != nil {
		return errors.New("APPLICATION_COPY_TARGET_UNAVAILABLE")
	}
	defer d.Close()
	directory, e := s.Open(".")
	if e != nil {
		return errors.New("APPLICATION_COPY_INVENTORY_FAILED")
	}
	entries, e := directory.ReadDir(99)
	directory.Close()
	if e != nil && e != io.EOF {
		return errors.New("APPLICATION_COPY_INVENTORY_FAILED")
	}
	if len(entries) > 98 {
		return errors.New("APPLICATION_COPY_INVENTORY_INVALID")
	}
	// Manifest is copied last; an interrupted destination cannot be mistaken for
	// a complete set. No sync-with-delete, recursive deletion, or prune occurs.
	names := []string{}
	for _, i := range entries {
		if !i.Type().IsRegular() || (!strings.HasSuffix(i.Name(), ".age") && i.Name() != "catalog.json") || strings.HasPrefix(i.Name(), ".") {
			return errors.New("APPLICATION_COPY_INVENTORY_INVALID")
		}
		if i.Name() != "manifest.age" && i.Name() != "catalog.json" {
			names = append(names, i.Name())
		}
	}
	names = append(names, "manifest.age", "catalog.json")
	for _, name := range names {
		in, e := a.componentReader(s, name)
		if e != nil {
			return e
		}
		out, e := d.OpenFile(name, os.O_WRONLY|os.O_CREATE|os.O_EXCL, 0600)
		if e != nil {
			in.Close()
			return errors.New("APPLICATION_COPY_WRITE_FAILED")
		}
		h := sha256.New()
		n, e := io.Copy(io.MultiWriter(out, h), &applicationContextReader{ctx: ctx, r: io.LimitReader(in, a.profile.MaxComponentBytes+a.profile.MaxComponentBytes/1024+(1<<20)+1)})
		in.Close()
		if e == nil {
			e = out.Sync()
		}
		if ce := out.Close(); e == nil {
			e = ce
		}
		if e != nil {
			return errors.New("APPLICATION_COPY_WRITE_FAILED")
		}
		read, e := d.Open(name)
		if e != nil {
			return errors.New("APPLICATION_COPY_READBACK_FAILED")
		}
		rh := sha256.New()
		rn, re := io.Copy(rh, &applicationContextReader{ctx: ctx, r: read})
		read.Close()
		if re != nil || rn != n || !strings.EqualFold(hex.EncodeToString(h.Sum(nil)), hex.EncodeToString(rh.Sum(nil))) {
			return errors.New("APPLICATION_COPY_READBACK_FAILED")
		}
	}
	if e = syncDir(dst); e != nil {
		return errors.New("APPLICATION_COPY_SYNC_FAILED")
	}
	return syncDir(filepath.Dir(dst))
}
func (a *ApplicationRecovery) writeEvidence(e ApplicationEvidence) error {
	dir := filepath.Join(a.profile.RepositoryDir, "evidence")
	b, err := json.Marshal(e)
	if err != nil {
		return errors.New("APPLICATION_EVIDENCE_INVALID")
	}
	r, err := os.OpenRoot(dir)
	if err != nil {
		return errors.New("APPLICATION_EVIDENCE_UNAVAILABLE")
	}
	defer r.Close()
	name := e.SetID + ".json"
	tmp := ".write-" + e.SetID
	f, err := r.OpenFile(tmp, os.O_WRONLY|os.O_CREATE|os.O_EXCL, 0600)
	if err != nil {
		return errors.New("APPLICATION_EVIDENCE_BUSY")
	}
	if _, err = f.Write(b); err == nil {
		err = f.Sync()
	}
	if ce := f.Close(); err == nil {
		err = ce
	}
	if err != nil {
		return errors.New("APPLICATION_EVIDENCE_WRITE_FAILED")
	}
	if err = r.Rename(tmp, name); err != nil {
		return errors.New("APPLICATION_EVIDENCE_WRITE_FAILED")
	}
	if err = syncDir(dir); err != nil {
		return errors.New("APPLICATION_EVIDENCE_SYNC_FAILED")
	}
	return nil
}
func (a *ApplicationRecovery) Status(set string) (ApplicationEvidence, error) {
	var e ApplicationEvidence
	if !restoreID.MatchString(set) {
		return e, errors.New("APPLICATION_SET_ID_INVALID")
	}
	r, err := os.OpenRoot(filepath.Join(a.profile.RepositoryDir, "evidence"))
	if err != nil {
		return e, errors.New("APPLICATION_EVIDENCE_UNAVAILABLE")
	}
	defer r.Close()
	b, err := readRegular(r, set+".json", 2<<20)
	if err != nil || decodeApplicationJSON(b, &e) != nil || e.SetID != set || e.ProfileID != a.profile.ID {
		return e, errors.New("APPLICATION_EVIDENCE_UNAVAILABLE")
	}
	return e, nil
}
