package fleet

import (
	"context"
	"crypto/ecdsa"
	"crypto/elliptic"
	"crypto/rand"
	"crypto/x509"
	"crypto/x509/pkix"
	"database/sql"
	"encoding/json"
	"encoding/pem"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"runtime"
	"time"

	"dotger.local/os/internal/security"
)

func syncDirectory(path string) error {
	if runtime.GOOS != "linux" {
		return nil
	}
	dir, err := os.Open(path)
	if err != nil {
		return err
	}
	err = dir.Sync()
	closeErr := dir.Close()
	if err != nil {
		return err
	}
	return closeErr
}
func atomicPrivate(path string, raw []byte) error {
	dir, err := privateDirectory(filepath.Dir(path))
	if err != nil {
		return err
	}
	path = filepath.Join(dir, filepath.Base(path))
	f, err := os.CreateTemp(dir, ".fleet-*.tmp")
	if err != nil {
		return err
	}
	name := f.Name()
	defer os.Remove(name)
	if err = f.Chmod(0600); err == nil {
		_, err = f.Write(raw)
	}
	if err == nil {
		err = f.Sync()
	}
	closeErr := f.Close()
	if err != nil {
		return err
	}
	if closeErr != nil {
		return closeErr
	}
	if err = os.Rename(name, path); err != nil {
		return err
	}
	return syncDirectory(dir)
}

// PrepareAgent never replaces an existing private key. The CSR fingerprint is
// public and is what the owner compares while issuing a pairing token.
func PrepareAgent(dir string) (csrPEM, publicKeySHA256 string, err error) {
	dir, err = privateDirectory(dir)
	if err != nil {
		return "", "", err
	}
	path := filepath.Join(dir, "device.key")
	raw, err := privateRead(path, 16<<10)
	if errors.Is(err, os.ErrNotExist) {
		if _, identityErr := os.Stat(filepath.Join(dir, "identity.json")); !errors.Is(identityErr, os.ErrNotExist) {
			return "", "", errors.New("identity exists without its original device key")
		}
		key, e := ecdsa.GenerateKey(elliptic.P256(), rand.Reader)
		if e != nil {
			return "", "", e
		}
		der, e := x509.MarshalPKCS8PrivateKey(key)
		if e != nil {
			return "", "", e
		}
		raw = pem.EncodeToMemory(&pem.Block{Type: "PRIVATE KEY", Bytes: der})
		if e = exclusiveFile(path, raw); e != nil {
			return "", "", e
		}
		if e = syncDirectory(dir); e != nil {
			return "", "", e
		}
	} else if err != nil {
		return "", "", err
	}
	key, err := loadAgentKey(dir)
	if err != nil {
		return "", "", err
	}
	der, err := x509.CreateCertificateRequest(rand.Reader, &x509.CertificateRequest{Subject: pkix.Name{CommonName: "Dotger device enrollment request"}}, key)
	if err != nil {
		return "", "", err
	}
	csr, err := x509.ParseCertificateRequest(der)
	if err != nil {
		return "", "", err
	}
	csrPEM = string(pem.EncodeToMemory(&pem.Block{Type: "CERTIFICATE REQUEST", Bytes: der}))
	publicKeySHA256 = certificateDigest(csr.RawSubjectPublicKeyInfo)
	if err = atomicPrivate(filepath.Join(dir, "device.csr"), []byte(csrPEM)); err != nil {
		return "", "", err
	}
	return csrPEM, publicKeySHA256, nil
}
func loadAgentKey(dir string) (*ecdsa.PrivateKey, error) {
	var err error
	dir, err = privateDirectory(dir)
	if err != nil {
		return nil, err
	}
	path := filepath.Join(dir, "device.key")
	info, err := os.Lstat(path)
	if err != nil {
		return nil, err
	}
	if !info.Mode().IsRegular() || (runtime.GOOS != "windows" && info.Mode().Perm()&0077 != 0) {
		return nil, ErrInvalid
	}
	raw, err := privateRead(path, 16<<10)
	if err != nil {
		return nil, err
	}
	block, _ := pem.Decode(raw)
	if block == nil {
		return nil, ErrInvalid
	}
	key, err := x509.ParsePKCS8PrivateKey(block.Bytes)
	if err != nil {
		return nil, err
	}
	ec, ok := key.(*ecdsa.PrivateKey)
	if !ok || ec.Curve != elliptic.P256() {
		return nil, ErrInvalid
	}
	return ec, nil
}
func LoadIdentity(dir string) (Identity, error) {
	var err error
	dir, err = privateDirectory(dir)
	if err != nil {
		return Identity{}, err
	}
	raw, err := privateRead(filepath.Join(dir, "identity.json"), 64<<10)
	if err != nil {
		return Identity{}, err
	}
	if len(raw) > 64<<10 {
		return Identity{}, ErrInvalid
	}
	var identity Identity
	if err = json.Unmarshal(raw, &identity); err != nil {
		return Identity{}, err
	}
	if !idPattern.MatchString(identity.DeviceID) || identity.Generation < 1 {
		return Identity{}, ErrInvalid
	}
	return identity, nil
}
func SaveIdentity(dir string, identity Identity) error {
	key, err := loadAgentKey(dir)
	if err != nil {
		return err
	}
	block, _ := pem.Decode([]byte(identity.Certificate))
	caBlock, _ := pem.Decode([]byte(identity.CA))
	if block == nil || caBlock == nil {
		return ErrInvalid
	}
	cert, err := x509.ParseCertificate(block.Bytes)
	if err != nil {
		return ErrInvalid
	}
	ca, err := x509.ParseCertificate(caBlock.Bytes)
	if err != nil || !ca.IsCA {
		return ErrInvalid
	}
	public, ok := cert.PublicKey.(*ecdsa.PublicKey)
	if !ok || !public.Equal(&key.PublicKey) {
		return ErrInvalid
	}
	id, generation, err := identityFromCertificate(cert)
	if err != nil || id != identity.DeviceID || generation != identity.Generation {
		return ErrInvalid
	}
	pool := x509.NewCertPool()
	pool.AddCert(ca)
	if _, err = cert.Verify(x509.VerifyOptions{Roots: pool, KeyUsages: []x509.ExtKeyUsage{x509.ExtKeyUsageClientAuth}}); err != nil {
		return err
	}
	if previous, err := LoadIdentity(dir); err == nil {
		// Same-generation renewal must not replace the device CA. Re-enrollment
		// to a different manager requires a fresh, explicitly provisioned directory.
		if previous.DeviceID != identity.DeviceID || previous.Generation > identity.Generation || previous.CA != identity.CA {
			return ErrConflict
		}
	} else if !errors.Is(err, os.ErrNotExist) {
		return err
	}
	identity.ExpiresAt = cert.NotAfter
	raw, err := json.MarshalIndent(identity, "", "  ")
	if err != nil {
		return err
	}
	return atomicPrivate(filepath.Join(dir, "identity.json"), append(raw, '\n'))
}

type Ledger struct {
	db   *sql.DB
	lock *os.File
}

func OpenLedger(path string) (*Ledger, error) {
	dir, err := privateDirectory(filepath.Dir(path))
	if err != nil {
		return nil, err
	}
	path = filepath.Join(dir, filepath.Base(path))
	if info, err := os.Lstat(path); err == nil && !info.Mode().IsRegular() {
		return nil, ErrInvalid
	} else if err != nil && !os.IsNotExist(err) {
		return nil, err
	}
	lock, err := os.OpenFile(path+".lock", os.O_CREATE|os.O_RDWR, 0600)
	if err != nil {
		return nil, err
	}
	if err = lockLedger(lock); err != nil {
		_ = lock.Close()
		return nil, errors.New("agent command journal is already open in another process")
	}
	opened := false
	defer func() {
		if !opened {
			_ = lock.Close()
		}
	}()
	db, err := sql.Open("sqlite", path)
	if err != nil {
		return nil, err
	}
	db.SetMaxOpenConns(1)
	for _, statement := range []string{"PRAGMA journal_mode=WAL", "PRAGMA synchronous=FULL", "PRAGMA busy_timeout=10000", `CREATE TABLE IF NOT EXISTS agent_commands(id TEXT PRIMARY KEY,device_id TEXT NOT NULL,generation INTEGER NOT NULL,request_hash TEXT NOT NULL,state TEXT NOT NULL,error_code TEXT NOT NULL DEFAULT '',acknowledged INTEGER NOT NULL DEFAULT 0,created_at INTEGER NOT NULL)`} {
		if _, err = db.Exec(statement); err != nil {
			_ = db.Close()
			return nil, err
		}
	}
	if err = initializeDelegations(db); err != nil {
		_ = db.Close()
		return nil, err
	}
	var mode, version string
	var synchronous int
	if err = db.QueryRow("PRAGMA journal_mode").Scan(&mode); err != nil || mode != "wal" {
		_ = db.Close()
		return nil, errors.New("agent ledger requires WAL mode")
	}
	if err = db.QueryRow("PRAGMA synchronous").Scan(&synchronous); err != nil || synchronous != 2 {
		_ = db.Close()
		return nil, errors.New("agent ledger requires FULL durability")
	}
	if err = db.QueryRow("SELECT sqlite_version()").Scan(&version); err != nil {
		_ = db.Close()
		return nil, err
	}
	var major, minor, patch int
	if n, _ := fmt.Sscanf(version, "%d.%d.%d", &major, &minor, &patch); n != 3 || major < 3 || (major == 3 && (minor < 53 || (minor == 53 && patch < 4))) {
		_ = db.Close()
		return nil, errors.New("agent ledger requires SQLite 3.53.4 or later")
	}
	if _, err = db.Exec("UPDATE agent_commands SET state='needs_attention',error_code='AGENT_RESTART_DURING_EXECUTION' WHERE state='started'"); err != nil {
		_ = db.Close()
		return nil, err
	}
	if err = os.Chmod(path, 0600); err != nil {
		_ = db.Close()
		return nil, err
	}
	opened = true
	return &Ledger{db: db, lock: lock}, nil
}
func (l *Ledger) Close() error {
	dbErr := l.db.Close()
	lockErr := l.lock.Close()
	if dbErr != nil {
		return dbErr
	}
	return lockErr
}
func (l *Ledger) begin(ctx context.Context, c Command) (bool, Result, error) {
	if !idPattern.MatchString(c.ID) || !idPattern.MatchString(c.DeviceID) || c.Generation < 1 || !validCommand(CommandInput{c.Operation, c.TargetID, "agent_validation_key"}) {
		return false, Result{}, ErrInvalid
	}
	hash := CommandDigest(c)
	res, err := l.db.ExecContext(ctx, "INSERT INTO agent_commands(id,device_id,generation,request_hash,state,created_at) VALUES(?,?,?,?,'started',?) ON CONFLICT(id) DO NOTHING", c.ID, c.DeviceID, c.Generation, hash, time.Now().UTC().Unix())
	if err != nil {
		return false, Result{}, err
	}
	n, err := res.RowsAffected()
	if err != nil {
		return false, Result{}, err
	}
	if n == 1 {
		return true, Result{}, nil
	}
	var existing, state, code string
	if err = l.db.QueryRowContext(ctx, "SELECT request_hash,state,error_code FROM agent_commands WHERE id=?", c.ID).Scan(&existing, &state, &code); err != nil {
		return false, Result{}, err
	}
	if !security.Equal(existing, hash) {
		return false, Result{}, ErrConflict
	}
	if state == "started" {
		return false, Result{State: "needs_attention", ErrorCode: "DUPLICATE_EXECUTION_UNCERTAIN"}, nil
	}
	return false, Result{State: state, ErrorCode: code}, nil
}
func (l *Ledger) finish(ctx context.Context, id string, result Result) error {
	if !validResult(result) {
		return ErrInvalid
	}
	proof := ""
	if result.Evidence != nil {
		raw, _ := json.Marshal(result.Evidence)
		proof = string(raw)
	}
	_, err := l.db.ExecContext(ctx, "UPDATE agent_commands SET state=?,error_code=?,result_proof_json=?,acknowledged=0 WHERE id=?", result.State, result.ErrorCode, proof, id)
	return err
}

type PendingResult struct {
	ID     string
	Result Result
}

func (l *Ledger) pending(ctx context.Context, id string, generation int64) ([]PendingResult, error) {
	rows, err := l.db.QueryContext(ctx, "SELECT id,state,error_code,result_proof_json FROM agent_commands WHERE device_id=? AND generation=? AND state NOT IN('started','delegating','delegated') AND acknowledged=0 ORDER BY created_at,id LIMIT 100", id, generation)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	out := []PendingResult{}
	for rows.Next() {
		var v PendingResult
		var proof string
		if err = rows.Scan(&v.ID, &v.Result.State, &v.Result.ErrorCode, &proof); err != nil {
			return nil, err
		}
		if proof != "" {
			if err = json.Unmarshal([]byte(proof), &v.Result.Evidence); err != nil {
				return nil, err
			}
		}
		out = append(out, v)
	}
	return out, rows.Err()
}
