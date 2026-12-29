// Package backup creates authenticated management snapshots without starting the
// control service or modifying its database. It deliberately does not activate a restore.
package backup

import (
	"bytes"
	"context"
	"crypto/aes"
	"crypto/cipher"
	"crypto/hkdf"
	"crypto/rand"
	"crypto/sha256"
	"database/sql"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/url"
	"os"
	"path/filepath"
	"runtime"
	"sort"
	"strings"
	"time"

	"dotger.local/os/db/migrations"
	"dotger.local/os/internal/store"
	_ "modernc.org/sqlite"
)

const (
	format  = "dotger-management-backup-v1"
	magic   = "DOTGER-BACKUP-1\n"
	marker  = ".dotger-backup-repository.json"
	maxSize = int64(256 << 20)
)

// Config paths must be absolute. The repository and its key must be outside the
// source tree; only the fixed DB and vault paths below are included.
type Config struct {
	SourceDataDir    string `json:"sourceDataDir"`
	RepositoryDir    string `json:"repositoryDir"`
	KeyFile          string `json:"keyFile"`
	IntervalSeconds  int    `json:"intervalSeconds"`
	Keep             int    `json:"keep"`
	MaxDatabaseBytes int64  `json:"maxDatabaseBytes"`
}

type Manifest struct {
	Format          string            `json:"format"`
	ID              string            `json:"id"`
	RepositoryID    string            `json:"repositoryId"`
	CreatedAt       time.Time         `json:"createdAt"`
	DatabaseSHA256  string            `json:"databaseSha256"`
	DatabaseBytes   int64             `json:"databaseBytes"`
	VaultKeySHA256  string            `json:"vaultKeySha256"`
	Migrations      []string          `json:"migrations"`
	MigrationSHA256 map[string]string `json:"migrationSha256,omitempty"`
	Scope           string            `json:"scope"`
}

type payload struct {
	Manifest Manifest `json:"manifest"`
	Database []byte   `json:"database"`
	VaultKey []byte   `json:"vaultKey"`
}

type Result struct {
	Name          string   `json:"name"`
	Manifest      Manifest `json:"manifest"`
	ArchiveSHA256 string   `json:"archiveSha256"`
}

type RestoreResult struct {
	Manifest           Manifest `json:"manifest"`
	Target             string   `json:"target"`
	State              string   `json:"state"`
	QuarantinedJobs    int64    `json:"quarantinedJobs"`
	SourceMigrations   []string `json:"sourceMigrations,omitempty"`
	RestoredMigrations []string `json:"restoredMigrations,omitempty"`
}

type repository struct {
	Format string `json:"format"`
	ID     string `json:"id"`
}

func digest(b []byte) string { h := sha256.Sum256(b); return hex.EncodeToString(h[:]) }
func randomID() (string, error) {
	b := make([]byte, 16)
	_, err := rand.Read(b)
	return hex.EncodeToString(b), err
}

// GenerateKey never replaces a file and returns no secret material to callers.
func GenerateKey(path string) error {
	if !filepath.IsAbs(path) {
		return errors.New("key path must be absolute")
	}
	parent, err := canonicalDir(filepath.Dir(path))
	if err != nil {
		return err
	}
	r, err := os.OpenRoot(parent)
	if err != nil {
		return err
	}
	defer r.Close()
	b := make([]byte, 32)
	if _, err = rand.Read(b); err != nil {
		return err
	}
	f, err := r.OpenFile(filepath.Base(path), os.O_WRONLY|os.O_CREATE|os.O_EXCL, 0600)
	if err != nil {
		return err
	}
	if _, err = f.Write(b); err == nil {
		err = f.Sync()
	}
	closeErr := f.Close()
	if err != nil {
		return err
	}
	if closeErr != nil {
		return closeErr
	}
	return syncDir(parent)
}

func (c Config) validate(requireSource bool) (Config, error) {
	if c.MaxDatabaseBytes == 0 {
		c.MaxDatabaseBytes = 64 << 20
	}
	if c.Keep == 0 {
		c.Keep = 14
	}
	if c.Keep < 1 || c.Keep > 1000 || c.MaxDatabaseBytes < 4096 || c.MaxDatabaseBytes > maxSize {
		return c, errors.New("keep must be 1..1000 and database limit 4096..268435456")
	}
	if c.IntervalSeconds != 0 && (c.IntervalSeconds < 60 || c.IntervalSeconds > 31*86400) {
		return c, errors.New("interval must be 60..2678400 seconds")
	}
	var err error
	c.SourceDataDir, err = canonicalSource(c.SourceDataDir, requireSource)
	if err != nil {
		return c, fmt.Errorf("source: %w", err)
	}
	c.RepositoryDir, err = canonicalDir(c.RepositoryDir)
	if err != nil {
		return c, fmt.Errorf("repository: %w", err)
	}
	if !filepath.IsAbs(c.KeyFile) {
		return c, errors.New("key path must be absolute")
	}
	keyParent, err := canonicalDir(filepath.Dir(c.KeyFile))
	if err != nil {
		return c, err
	}
	c.KeyFile = filepath.Join(keyParent, filepath.Base(c.KeyFile))
	if overlaps(c.SourceDataDir, c.RepositoryDir) || within(c.SourceDataDir, c.KeyFile) || within(c.RepositoryDir, c.KeyFile) {
		return c, errors.New("source, repository and backup key must be separate")
	}
	return c, nil
}

func canonicalSource(path string, required bool) (string, error) {
	if required {
		return canonicalDir(path)
	}
	if !filepath.IsAbs(path) {
		return "", errors.New("source path must be absolute")
	}
	clean := filepath.Clean(path)
	ancestor := clean
	for {
		_, err := os.Lstat(ancestor)
		if err == nil {
			break
		}
		if !os.IsNotExist(err) || filepath.Dir(ancestor) == ancestor {
			return "", err
		}
		ancestor = filepath.Dir(ancestor)
	}
	if _, err := canonicalDir(ancestor); err != nil {
		return "", err
	}
	return clean, nil
}

func within(parent, child string) bool {
	rel, err := filepath.Rel(parent, child)
	return err == nil && (rel == "." || (rel != ".." && !strings.HasPrefix(rel, ".."+string(os.PathSeparator))))
}
func overlaps(a, b string) bool { return within(a, b) || within(b, a) }

// Source/repository parents are administrator-controlled. Reject links and
// reparse aliases up front; os.Root anchors subsequent archive/key operations.
func canonicalDir(path string) (string, error) {
	if !filepath.IsAbs(path) {
		return "", errors.New("directory path must be absolute")
	}
	clean := filepath.Clean(path)
	real, err := filepath.EvalSymlinks(clean)
	if err != nil {
		return "", err
	}
	if runtime.GOOS == "windows" {
		if !strings.EqualFold(clean, real) {
			return "", errors.New("directory aliases are not allowed")
		}
	} else if clean != real {
		return "", errors.New("directory symlinks are not allowed")
	}
	info, err := os.Stat(real)
	if err != nil {
		return "", err
	}
	if !info.IsDir() {
		return "", errors.New("not a directory")
	}
	if runtime.GOOS != "windows" && info.Mode().Perm()&0077 != 0 {
		return "", errors.New("directory must be private (mode 0700 or stricter)")
	}
	return real, nil
}

func openRegular(root *os.Root, name string, limit int64) (*os.File, int64, error) {
	info, err := root.Lstat(name)
	if err != nil {
		return nil, 0, err
	}
	if !info.Mode().IsRegular() || info.Size() < 0 || info.Size() > limit {
		return nil, 0, errors.New("expected bounded regular file without symlink")
	}
	f, err := root.Open(name)
	if err != nil {
		return nil, 0, err
	}
	opened, err := f.Stat()
	if err != nil || !opened.Mode().IsRegular() || !os.SameFile(info, opened) || opened.Size() != info.Size() {
		f.Close()
		return nil, 0, errors.New("file identity or size changed")
	}
	return f, opened.Size(), nil
}

func readRegular(root *os.Root, name string, limit int64) ([]byte, error) {
	f, size, err := openRegular(root, name, limit)
	if err != nil {
		return nil, err
	}
	defer f.Close()
	b := make([]byte, size)
	if _, err = io.ReadFull(f, b); err != nil {
		return nil, err
	}
	var probe [1]byte
	if n, err := f.Read(probe[:]); n != 0 || err != io.EOF {
		return nil, errors.New("file grew during read or could not be read completely")
	}
	return b, nil
}

func readKey(path string) ([]byte, error) {
	r, err := os.OpenRoot(filepath.Dir(path))
	if err != nil {
		return nil, err
	}
	defer r.Close()
	key, err := readRegular(r, filepath.Base(path), 32)
	if err != nil {
		return nil, err
	}
	if len(key) != 32 {
		return nil, errors.New("backup key must contain exactly 32 raw bytes")
	}
	info, err := r.Stat(filepath.Base(path))
	if err != nil {
		return nil, err
	}
	if runtime.GOOS != "windows" && info.Mode().Perm()&0077 != 0 {
		return nil, errors.New("key must be private (mode 0600 or stricter)")
	}
	return key, nil
}

func syncDir(path string) error {
	// Windows Go does not expose directory fsync; physical crash durability is a
	// Linux/filesystem acceptance item, not established by Windows unit tests.
	if runtime.GOOS != "linux" {
		return nil
	}
	f, err := os.Open(path)
	if err != nil {
		return err
	}
	defer f.Close()
	return f.Sync()
}

// InitRepository accepts only an empty, private directory. It never adopts or
// deletes unrelated data and never generates a replacement encryption key.
func InitRepository(path string) error {
	path, err := canonicalDir(path)
	if err != nil {
		return err
	}
	d, err := os.Open(path)
	if err != nil {
		return err
	}
	entries, err := d.Readdirnames(1)
	d.Close()
	if err != nil && err != io.EOF {
		return err
	}
	if len(entries) != 0 {
		return errors.New("repository initialization requires an empty directory")
	}
	id, err := randomID()
	if err != nil {
		return err
	}
	b, err := json.Marshal(repository{Format: format, ID: id})
	if err != nil {
		return err
	}
	r, err := os.OpenRoot(path)
	if err != nil {
		return err
	}
	defer r.Close()
	f, err := r.OpenFile(marker, os.O_CREATE|os.O_EXCL|os.O_WRONLY, 0600)
	if err != nil {
		return err
	}
	if _, err = f.Write(b); err == nil {
		err = f.Sync()
	}
	closeErr := f.Close()
	if err != nil {
		return err
	}
	if closeErr != nil {
		return closeErr
	}
	return syncDir(path)
}

func openRepository(path string) (*os.Root, repository, error) {
	r, err := os.OpenRoot(path)
	if err != nil {
		return nil, repository{}, err
	}
	b, err := readRegular(r, marker, 4096)
	var repo repository
	if err == nil {
		err = json.Unmarshal(b, &repo)
	}
	if err != nil || repo.Format != format || len(repo.ID) != 32 {
		r.Close()
		return nil, repo, errors.New("repository marker invalid; initialize a new empty repository explicitly")
	}
	return r, repo, nil
}

func lock(r *os.Root) (func() error, error) {
	if err := r.Mkdir(".backup-lock", 0700); err != nil {
		return nil, errors.New("repository busy or stale lock; verify no backup/restore process remains before manual recovery")
	}
	return func() error { return r.Remove(".backup-lock") }, nil
}

func sqlitePath(path string, readonly bool) string {
	p := filepath.ToSlash(path)
	if runtime.GOOS == "windows" {
		p = "/" + p
	}
	u := url.URL{Scheme: "file", Path: p}
	q := url.Values{}
	if readonly {
		q.Set("mode", "ro")
	} else {
		q.Set("mode", "rw")
	}
	u.RawQuery = q.Encode()
	return u.String()
}

func databaseCheck(ctx context.Context, path string) ([]string, error) {
	db, err := sql.Open("sqlite", sqlitePath(path, true))
	if err != nil {
		return nil, err
	}
	defer db.Close()
	db.SetMaxOpenConns(1)
	var integrity string
	if err = db.QueryRowContext(ctx, "PRAGMA integrity_check").Scan(&integrity); err != nil || integrity != "ok" {
		return nil, errors.New("snapshot integrity check failed")
	}
	rows, err := db.QueryContext(ctx, "PRAGMA foreign_key_check")
	if err != nil {
		return nil, err
	}
	bad := rows.Next()
	rowErr := rows.Err()
	rows.Close()
	if bad || rowErr != nil {
		return nil, errors.New("snapshot foreign key check failed")
	}
	rows, err = db.QueryContext(ctx, "SELECT version FROM schema_migrations ORDER BY version")
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	var versions []string
	for rows.Next() {
		var version string
		if err = rows.Scan(&version); err != nil {
			return nil, err
		}
		versions = append(versions, version)
	}
	if err = rows.Err(); err != nil {
		return nil, err
	}
	entries, err := migrations.Files.ReadDir(".")
	if err != nil {
		return nil, err
	}
	var expected []string
	for _, e := range entries {
		if strings.HasSuffix(e.Name(), ".sql") {
			expected = append(expected, e.Name())
		}
	}
	sort.Strings(expected)
	if len(versions) == 0 || len(versions) > len(expected) {
		return nil, errors.New("snapshot schema is not a known migration prefix")
	}
	for i, version := range versions {
		if version != expected[i] {
			return nil, errors.New("snapshot schema has unknown or missing migrations")
		}
	}
	return versions, nil
}

// Legacy archives contain version names only. New archives also authenticate the
// immutable canonical file hashes. Never invent hash evidence for old archives.
func migrationWitness(versions []string) (map[string]string, error) {
	out := map[string]string{}
	for _, name := range versions {
		b, err := migrations.Files.ReadFile(name)
		if err != nil {
			return nil, err
		}
		out[name] = digest(b)
	}
	return out, nil
}
func checkWitness(m Manifest) error {
	if m.MigrationSHA256 == nil {
		return nil
	}
	expected, err := migrationWitness(m.Migrations)
	if err != nil {
		return errors.New("unknown authenticated migration")
	}
	if len(expected) != len(m.MigrationSHA256) {
		return errors.New("migration witness count differs")
	}
	for name, hash := range expected {
		if m.MigrationSHA256[name] != hash {
			return errors.New("migration file witness differs from this release")
		}
	}
	return nil
}

func seal(key, plaintext []byte) ([]byte, error) {
	salt := make([]byte, 32)
	if _, err := rand.Read(salt); err != nil {
		return nil, err
	}
	derived, err := hkdf.Key(sha256.New, key, salt, format, 32)
	if err != nil {
		return nil, err
	}
	block, err := aes.NewCipher(derived)
	if err != nil {
		return nil, err
	}
	aead, err := cipher.NewGCMWithRandomNonce(block)
	if err != nil {
		return nil, err
	}
	header := append([]byte(magic), salt...)
	archive := make([]byte, 0, len(header)+len(plaintext)+aead.Overhead())
	return aead.Seal(append(archive, header...), nil, plaintext, header), nil
}

func unseal(key, archive []byte) (payload, error) {
	var p payload
	n := len(magic) + 32
	if len(archive) < n+28 || string(archive[:len(magic)]) != magic {
		return p, errors.New("invalid backup header")
	}
	derived, err := hkdf.Key(sha256.New, key, archive[len(magic):n], format, 32)
	if err != nil {
		return p, err
	}
	block, err := aes.NewCipher(derived)
	if err != nil {
		return p, err
	}
	aead, err := cipher.NewGCMWithRandomNonce(block)
	if err != nil {
		return p, err
	}
	plain, err := aead.Open(nil, nil, archive[n:], archive[:n])
	if err != nil {
		return p, errors.New("backup authentication failed")
	}
	dec := json.NewDecoder(bytes.NewReader(plain))
	dec.DisallowUnknownFields()
	if err = dec.Decode(&p); err != nil {
		return p, errors.New("invalid backup payload")
	}
	if dec.Decode(new(any)) != io.EOF {
		return p, errors.New("trailing backup payload")
	}
	if p.Manifest.Format != format || p.Manifest.Scope != "management-db-and-job-vault-only" || len(p.Manifest.ID) != 32 || p.Manifest.CreatedAt.IsZero() || p.Manifest.DatabaseBytes != int64(len(p.Database)) || p.Manifest.DatabaseSHA256 != digest(p.Database) || p.Manifest.VaultKeySHA256 != digest(p.VaultKey) || len(p.VaultKey) != 32 {
		return p, errors.New("backup manifest/content mismatch")
	}
	if err = checkWitness(p.Manifest); err != nil {
		return p, err
	}
	return p, nil
}

// Create uses SQLite VACUUM INTO, never a raw copy of a live WAL database.
func Create(ctx context.Context, config Config) (result Result, err error) {
	return create(ctx, config, "")
}

func create(ctx context.Context, config Config, operationID string) (result Result, err error) {
	c, err := config.validate(true)
	if err != nil {
		return result, err
	}
	key, err := readKey(c.KeyFile)
	if err != nil {
		return result, err
	}
	r, repo, err := openRepository(c.RepositoryDir)
	if err != nil {
		return result, err
	}
	defer r.Close()
	unlock, err := lock(r)
	if err != nil {
		return result, err
	}
	defer func() {
		if e := unlock(); err == nil {
			err = e
		}
	}()
	source, err := os.OpenRoot(c.SourceDataDir)
	if err != nil {
		return result, err
	}
	defer source.Close()
	vault, err := readRegular(source, "identity/secrets.key", 32)
	if err != nil {
		return result, err
	}
	if len(vault) != 32 || bytes.Equal(vault, key) {
		return result, errors.New("vault key invalid or reused as backup key")
	}
	if _, err = canonicalDir(filepath.Join(c.SourceDataDir, "db")); err != nil {
		return result, err
	}
	if _, err = canonicalDir(filepath.Join(c.SourceDataDir, "identity")); err != nil {
		return result, err
	}
	info, err := source.Lstat("db/control.db")
	if err != nil || !info.Mode().IsRegular() {
		return result, errors.New("source database must be an existing regular file")
	}
	if info.Size() > c.MaxDatabaseBytes {
		return result, errors.New("source database exceeds configured limit")
	}
	id, err := randomID()
	if operationID != "" {
		if !restoreID.MatchString(operationID) {
			return result, errors.New("invalid backup operation identity")
		}
		id = operationID
	}
	if err != nil {
		return result, err
	}
	// The job ID can be supplied again after a crash. Never reuse or remove
	// an incomplete snapshot that this invocation did not create.
	stage := ".snapshot-" + id + ".db"
	reserved, err := r.OpenFile(stage, os.O_WRONLY|os.O_CREATE|os.O_EXCL, 0600)
	if err != nil {
		return result, err
	}
	defer func() {
		if e := r.Remove(stage); err == nil && e != nil && !os.IsNotExist(e) {
			err = e
		}
	}()
	if err = reserved.Close(); err != nil {
		return result, err
	}
	db, err := sql.Open("sqlite", sqlitePath(filepath.Join(c.SourceDataDir, "db", "control.db"), true))
	if err != nil {
		return result, err
	}
	db.SetMaxOpenConns(1)
	_, err = db.ExecContext(ctx, "PRAGMA busy_timeout=10000; PRAGMA synchronous=FULL")
	if err == nil {
		var pages, pageSize int64
		err = db.QueryRowContext(ctx, "PRAGMA page_count").Scan(&pages)
		if err == nil {
			err = db.QueryRowContext(ctx, "PRAGMA page_size").Scan(&pageSize)
		}
		if err == nil && (pageSize <= 0 || pages > c.MaxDatabaseBytes/pageSize) {
			err = errors.New("logical SQLite database including WAL exceeds configured limit")
		}
	}
	if err == nil {
		_, err = db.ExecContext(ctx, "VACUUM INTO ?", filepath.Join(c.RepositoryDir, stage))
	}
	closeErr := db.Close()
	if err != nil {
		return result, fmt.Errorf("SQLite snapshot: %w", err)
	}
	if closeErr != nil {
		return result, closeErr
	}
	versions, err := databaseCheck(ctx, filepath.Join(c.RepositoryDir, stage))
	if err != nil {
		return result, err
	}
	database, err := readRegular(r, stage, c.MaxDatabaseBytes)
	if err != nil {
		return result, err
	}
	vaultAfter, err := readRegular(source, "identity/secrets.key", 32)
	if err != nil || !bytes.Equal(vault, vaultAfter) {
		return result, errors.New("vault key changed during snapshot; retry after key maintenance completes")
	}
	manifest := Manifest{Format: format, ID: id, RepositoryID: repo.ID, CreatedAt: time.Now().UTC(), DatabaseSHA256: digest(database), DatabaseBytes: int64(len(database)), VaultKeySHA256: digest(vault), Migrations: versions, Scope: "management-db-and-job-vault-only"}
	manifest.MigrationSHA256, err = migrationWitness(versions)
	if err != nil {
		return result, err
	}
	plain, err := json.Marshal(payload{Manifest: manifest, Database: database, VaultKey: vault})
	if err != nil {
		return result, err
	}
	archive, err := seal(key, plain)
	if err != nil {
		return result, err
	}
	name := manifest.CreatedAt.Format("20060102T150405.000000000Z") + "-" + id + ".dgbak"
	part := ".partial-" + id
	f, err := r.OpenFile(part, os.O_WRONLY|os.O_CREATE|os.O_EXCL, 0600)
	if err != nil {
		return result, err
	}
	defer func() {
		if e := r.Remove(part); err == nil && e != nil && !os.IsNotExist(e) {
			err = e
		}
	}()
	if _, err = f.Write(archive); err == nil {
		err = f.Sync()
	}
	closeErr = f.Close()
	if err != nil {
		return result, err
	}
	if closeErr != nil {
		return result, closeErr
	}
	if err = r.Link(part, name); err != nil {
		return result, err
	}
	if err = syncDir(c.RepositoryDir); err != nil {
		return result, err
	}
	result = Result{Name: name, Manifest: manifest, ArchiveSHA256: digest(archive)}
	return result, nil
}

func archivePayload(r *os.Root, key []byte, name string, limit int64, repoID string) (payload, []byte, error) {
	if filepath.Base(name) != name || !strings.HasSuffix(name, ".dgbak") {
		return payload{}, nil, errors.New("archive must be a repository basename ending .dgbak")
	}
	b, err := readRegular(r, name, limit*2+8192)
	if err != nil {
		return payload{}, nil, err
	}
	p, err := unseal(key, b)
	if err != nil {
		return p, nil, err
	}
	if p.Manifest.RepositoryID != repoID || int64(len(p.Database)) > limit {
		return p, nil, errors.New("archive belongs to another repository or exceeds limit")
	}
	return p, b, nil
}

func Verify(ctx context.Context, config Config, name string) (result Result, err error) {
	c, err := config.validate(false)
	if err != nil {
		return result, err
	}
	key, err := readKey(c.KeyFile)
	if err != nil {
		return result, err
	}
	r, repo, err := openRepository(c.RepositoryDir)
	if err != nil {
		return result, err
	}
	defer r.Close()
	unlock, err := lock(r)
	if err != nil {
		return result, err
	}
	defer func() {
		if e := unlock(); err == nil {
			err = e
		}
	}()
	p, b, err := archivePayload(r, key, name, c.MaxDatabaseBytes, repo.ID)
	if err != nil {
		return result, err
	}
	id, err := randomID()
	if err != nil {
		return result, err
	}
	stage := ".verify-" + id + ".db"
	f, err := r.OpenFile(stage, os.O_WRONLY|os.O_CREATE|os.O_EXCL, 0600)
	if err != nil {
		return result, err
	}
	defer func() {
		if e := r.Remove(stage); err == nil && e != nil {
			err = e
		}
	}()
	if _, err = f.Write(p.Database); err == nil {
		err = f.Sync()
	}
	closeErr := f.Close()
	if err != nil {
		return result, err
	}
	if closeErr != nil {
		return result, closeErr
	}
	versions, err := databaseCheck(ctx, filepath.Join(c.RepositoryDir, stage))
	if err != nil {
		return result, err
	}
	if strings.Join(versions, "\n") != strings.Join(p.Manifest.Migrations, "\n") {
		return result, errors.New("manifest schema mismatch")
	}
	return Result{Name: name, Manifest: p.Manifest, ArchiveSHA256: digest(b)}, nil
}

// Restore always reserves a new destination. It revokes saved login/pairing
// credentials and quarantines operations whose Docker side effects are unknown.
func Restore(ctx context.Context, config Config, name, target string) (result RestoreResult, err error) {
	c, err := config.validate(false)
	if err != nil {
		return result, err
	}
	if !filepath.IsAbs(target) {
		return result, errors.New("restore destination must be absolute")
	}
	parent, err := canonicalDir(filepath.Dir(target))
	if err != nil {
		return result, err
	}
	target = filepath.Join(parent, filepath.Base(filepath.Clean(target)))
	if overlaps(c.SourceDataDir, target) || overlaps(c.RepositoryDir, target) || within(target, c.KeyFile) {
		return result, errors.New("restore destination overlaps source, repository or backup key")
	}
	if _, e := os.Lstat(target); !os.IsNotExist(e) {
		return result, errors.New("restore destination must not exist")
	}
	key, err := readKey(c.KeyFile)
	if err != nil {
		return result, err
	}
	r, repo, err := openRepository(c.RepositoryDir)
	if err != nil {
		return result, err
	}
	defer r.Close()
	unlock, err := lock(r)
	if err != nil {
		return result, err
	}
	defer func() {
		if e := unlock(); err == nil {
			err = e
		}
	}()
	p, _, err := archivePayload(r, key, name, c.MaxDatabaseBytes, repo.ID)
	if err != nil {
		return result, err
	}
	if err = os.Mkdir(target, 0700); err != nil {
		return result, err
	}
	root, err := os.OpenRoot(target)
	if err != nil {
		return result, err
	}
	defer root.Close()
	incomplete := []byte("Restore is incomplete. Do not start services from this directory.\n")
	incompleteFile, err := root.OpenFile("RESTORE_INCOMPLETE", os.O_CREATE|os.O_EXCL|os.O_WRONLY, 0600)
	if err != nil {
		return result, err
	}
	_, err = incompleteFile.Write(incomplete)
	if err == nil {
		err = incompleteFile.Sync()
	}
	incompleteCloseErr := incompleteFile.Close()
	if err != nil {
		return result, err
	}
	if incompleteCloseErr != nil {
		return result, incompleteCloseErr
	}
	if err = syncDir(target); err != nil {
		return result, err
	}
	if err = syncDir(parent); err != nil {
		return result, err
	}
	for _, d := range []string{"db", "identity"} {
		if err = root.Mkdir(d, 0700); err != nil {
			return result, err
		}
	}
	for path, data := range map[string][]byte{"db/control.db": p.Database, "identity/secrets.key": p.VaultKey} {
		f, e := root.OpenFile(path, os.O_CREATE|os.O_EXCL|os.O_WRONLY, 0600)
		if e != nil {
			return result, e
		}
		_, e = f.Write(data)
		if e == nil {
			e = f.Sync()
		}
		ce := f.Close()
		if e != nil {
			return result, e
		}
		if ce != nil {
			return result, ce
		}
	}
	versions, err := databaseCheck(ctx, filepath.Join(target, "db", "control.db"))
	if err != nil {
		return result, err
	}
	if strings.Join(versions, "\n") != strings.Join(p.Manifest.Migrations, "\n") {
		return result, errors.New("manifest schema mismatch")
	}
	// Only this newly created, marker-blocked destination is migrated. Source and
	// authenticated historical archive bytes remain untouched.
	upgraded, err := store.Open(filepath.Join(target, "db", "control.db"))
	if err != nil {
		return result, err
	}
	if err = upgraded.Close(); err != nil {
		return result, err
	}
	db, err := sql.Open("sqlite", sqlitePath(filepath.Join(target, "db", "control.db"), false))
	if err != nil {
		return result, err
	}
	db.SetMaxOpenConns(1)
	if _, err = db.ExecContext(ctx, "PRAGMA synchronous=FULL; PRAGMA foreign_keys=ON"); err != nil {
		db.Close()
		return result, err
	}
	tx, err := db.BeginTx(ctx, nil)
	if err != nil {
		db.Close()
		return result, err
	}
	_, err = tx.ExecContext(ctx, "DELETE FROM sessions; DELETE FROM pairing")
	if err == nil {
		// A detached copy must not resume the original host's automatic writes.
		_, err = tx.ExecContext(ctx, "UPDATE backup_policies SET enabled=0")
	}
	var updated sql.Result
	if err == nil {
		updated, err = tx.ExecContext(ctx, "UPDATE jobs SET state='needs_attention',error_code='RESTORE_RECONCILIATION_REQUIRED',fence=fence+1,lease_until=NULL,updated_at=? WHERE state IN ('queued','running')", time.Now().UTC().Unix())
	}
	if err != nil {
		tx.Rollback()
		db.Close()
		return result, err
	}
	count, err := updated.RowsAffected()
	if err != nil {
		tx.Rollback()
		db.Close()
		return result, err
	}
	if err = tx.Commit(); err != nil {
		db.Close()
		return result, err
	}
	var checkpointBusy, checkpointLog, checkpointDone int
	if err = db.QueryRowContext(ctx, "PRAGMA wal_checkpoint(TRUNCATE)").Scan(&checkpointBusy, &checkpointLog, &checkpointDone); err != nil {
		db.Close()
		return result, err
	}
	if checkpointBusy != 0 || checkpointLog != checkpointDone {
		db.Close()
		return result, errors.New("restore checkpoint did not complete")
	}
	if err = db.Close(); err != nil {
		return result, err
	}
	restoredVersions, err := databaseCheck(ctx, filepath.Join(target, "db", "control.db"))
	if err != nil {
		return result, err
	}
	result = RestoreResult{Manifest: p.Manifest, Target: target, State: "detached_review_required", QuarantinedJobs: count, SourceMigrations: p.Manifest.Migrations, RestoredMigrations: restoredVersions}
	report, err := json.MarshalIndent(result, "", "  ")
	if err != nil {
		return result, err
	}
	f, err := root.OpenFile("RESTORE_REVIEW_REQUIRED.json", os.O_WRONLY|os.O_CREATE|os.O_EXCL, 0600)
	if err != nil {
		return result, err
	}
	_, err = f.Write(report)
	if err == nil {
		err = f.Sync()
	}
	closeErr := f.Close()
	if err != nil {
		return result, err
	}
	if closeErr != nil {
		return result, closeErr
	}
	for _, d := range []string{"db", "identity", "."} {
		if err = syncDir(filepath.Join(target, d)); err != nil {
			return result, err
		}
	}
	if err = root.Remove("RESTORE_INCOMPLETE"); err != nil {
		return result, err
	}
	if err = syncDir(target); err != nil {
		return result, err
	}
	if err = syncDir(parent); err != nil {
		return result, err
	}
	return result, nil
}

// Retain deletes only successfully authenticated backups in this repository.
// Invalid, foreign, partial and unrecognized files are preserved for diagnosis.
func Retain(config Config) ([]string, error) {
	return retain(context.Background(), config, nil)
}

func retain(ctx context.Context, config Config, published *Result) (removed []string, err error) {
	if err = ctx.Err(); err != nil {
		return nil, err
	}
	c, err := config.validate(false)
	if err != nil {
		return nil, err
	}
	key, err := readKey(c.KeyFile)
	if err != nil {
		return nil, err
	}
	r, repo, err := openRepository(c.RepositoryDir)
	if err != nil {
		return nil, err
	}
	defer r.Close()
	unlock, err := lock(r)
	if err != nil {
		return nil, err
	}
	defer func() {
		if e := unlock(); err == nil {
			err = e
		}
	}()
	entries, err := repositoryEntries(r)
	if err != nil {
		return nil, err
	}
	if len(entries) <= c.Keep {
		return nil, nil
	}
	type item struct {
		name string
		at   time.Time
	}
	var valid []item
	for _, name := range entries {
		if err = ctx.Err(); err != nil {
			return nil, err
		}
		p, ciphertext, e := archivePayload(r, key, name, c.MaxDatabaseBytes, repo.ID)
		if e != nil {
			continue
		}
		if published != nil && name == published.Name && digest(ciphertext) != published.ArchiveSHA256 {
			return nil, errors.New("published archive changed before retention")
		}
		valid = append(valid, item{name, p.Manifest.CreatedAt})
	}
	sort.Slice(valid, func(i, j int) bool {
		if valid[i].at.Equal(valid[j].at) {
			return valid[i].name > valid[j].name
		}
		return valid[i].at.After(valid[j].at)
	})
	// Clock rollback or a missing/corrupt new archive must not prune an
	// earlier good copy or report success after pruning this very backup.
	if published != nil {
		protected := false
		for _, candidate := range valid[:min(len(valid), c.Keep)] {
			if candidate.name == published.Name {
				protected = true
				break
			}
		}
		if !protected {
			return nil, errors.New("newly verified archive is not in the retained set")
		}
	}
	for i := c.Keep; i < len(valid); i++ {
		if err = ctx.Err(); err != nil {
			break
		}
		if err = r.Remove(valid[i].name); err != nil {
			break
		}
		removed = append(removed, valid[i].name)
	}
	if len(removed) > 0 {
		err = errors.Join(err, syncDir(c.RepositoryDir))
	}
	return removed, err
}

func verifyPublished(ctx context.Context, c Config, result Result) error {
	checked, err := Verify(ctx, c, result.Name)
	if err != nil {
		return err
	}
	if checked.ArchiveSHA256 != result.ArchiveSHA256 {
		return errors.New("published backup differs from the created snapshot")
	}
	return nil
}

// Schedule runs one backup at startup, then waits an interval after each result.
// There is no burst replay of missed intervals and no concurrent loop in one process.
func Schedule(ctx context.Context, config Config, report func(Result, error) error) (err error) {
	c, err := config.validate(true)
	if err != nil {
		return err
	}
	if c.IntervalSeconds == 0 {
		return errors.New("scheduler requires intervalSeconds")
	}
	r, _, err := openRepository(c.RepositoryDir)
	if err != nil {
		return err
	}
	defer r.Close()
	if err = r.Mkdir(".scheduler-lock", 0700); err != nil {
		return errors.New("scheduler already running or stale scheduler lock requires operator recovery")
	}
	defer func() {
		if closeErr := r.Remove(".scheduler-lock"); closeErr != nil {
			err = errors.Join(err, closeErr)
		}
	}()
	for {
		if err = ctx.Err(); err != nil {
			return err
		}
		result, e := Create(ctx, c)
		if e == nil {
			e = verifyPublished(ctx, c, result)
		}
		if e == nil {
			_, e = retain(ctx, c, &result)
		}
		if report != nil {
			if err = report(result, e); err != nil {
				return err
			}
		}
		timer := time.NewTimer(time.Duration(c.IntervalSeconds) * time.Second)
		select {
		case <-ctx.Done():
			timer.Stop()
			return ctx.Err()
		case <-timer.C:
		}
	}
}
