package fleet

import (
	"context"
	"crypto/ecdsa"
	"crypto/elliptic"
	"crypto/rand"
	"crypto/sha256"
	"crypto/tls"
	"crypto/x509"
	"crypto/x509/pkix"
	"encoding/hex"
	"encoding/pem"
	"errors"
	"math/big"
	"net/url"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"time"
)

type Authority struct {
	certificate *x509.Certificate
	key         *ecdsa.PrivateKey
	pem         string
}

func certificateDigest(der []byte) string {
	sum := sha256.Sum256(der)
	return hex.EncodeToString(sum[:])
}
func certificatePEM(der []byte) string {
	return string(pem.EncodeToMemory(&pem.Block{Type: "CERTIFICATE", Bytes: der}))
}
func serial() (*big.Int, error) { return rand.Int(rand.Reader, new(big.Int).Lsh(big.NewInt(1), 128)) }
func exclusiveFile(path string, contents []byte) error {
	f, err := os.OpenFile(path, os.O_WRONLY|os.O_CREATE|os.O_EXCL, 0600)
	if err != nil {
		return err
	}
	_, err = f.Write(contents)
	if err == nil {
		err = f.Sync()
	}
	closeErr := f.Close()
	if err != nil {
		return err
	}
	return closeErr
}

// OpenAuthority initializes only an empty directory. A missing half of an
// existing key pair is an error, never an excuse to replace a trust anchor.
func OpenAuthority(dir string) (*Authority, error) {
	if dir == "" {
		return nil, ErrInvalid
	}
	var err error
	dir, err = privateDirectory(dir)
	if err != nil {
		return nil, err
	}
	keyPath, certPath := filepath.Join(dir, "device-ca.key"), filepath.Join(dir, "device-ca.pem")
	keyBytes, keyErr := privateRead(keyPath, 16<<10)
	certBytes, certErr := privateRead(certPath, 16<<10)
	if errors.Is(keyErr, os.ErrNotExist) && errors.Is(certErr, os.ErrNotExist) {
		entries, err := os.ReadDir(dir)
		if err != nil {
			return nil, err
		}
		if len(entries) != 0 {
			return nil, errors.New("fleet authority initialization requires an empty directory")
		}
		key, err := ecdsa.GenerateKey(elliptic.P256(), rand.Reader)
		if err != nil {
			return nil, err
		}
		id, err := serial()
		if err != nil {
			return nil, err
		}
		now := time.Now().UTC()
		template := &x509.Certificate{SerialNumber: id, Subject: pkix.Name{CommonName: "Dotger fleet device identity CA"}, NotBefore: now.Add(-5 * time.Minute), NotAfter: now.AddDate(10, 0, 0), IsCA: true, BasicConstraintsValid: true, KeyUsage: x509.KeyUsageCertSign | x509.KeyUsageCRLSign, MaxPathLen: 0, MaxPathLenZero: true}
		der, err := x509.CreateCertificate(rand.Reader, template, template, &key.PublicKey, key)
		if err != nil {
			return nil, err
		}
		encoded, err := x509.MarshalPKCS8PrivateKey(key)
		if err != nil {
			return nil, err
		}
		keyBytes = pem.EncodeToMemory(&pem.Block{Type: "PRIVATE KEY", Bytes: encoded})
		certBytes = []byte(certificatePEM(der))
		if err = exclusiveFile(keyPath, keyBytes); err != nil {
			return nil, err
		}
		if err = exclusiveFile(certPath, certBytes); err != nil {
			return nil, err
		}
		if err = syncDirectory(dir); err != nil {
			return nil, err
		}
	} else if keyErr != nil || certErr != nil {
		return nil, errors.New("fleet authority key/certificate missing or unreadable; restore the original pair")
	}
	keyBlock, _ := pem.Decode(keyBytes)
	certBlock, _ := pem.Decode(certBytes)
	if keyBlock == nil || certBlock == nil {
		return nil, ErrInvalid
	}
	parsed, err := x509.ParsePKCS8PrivateKey(keyBlock.Bytes)
	if err != nil {
		return nil, err
	}
	key, ok := parsed.(*ecdsa.PrivateKey)
	if !ok {
		return nil, ErrInvalid
	}
	certificate, err := x509.ParseCertificate(certBlock.Bytes)
	if err != nil {
		return nil, err
	}
	public, ok := certificate.PublicKey.(*ecdsa.PublicKey)
	if !ok || !certificate.IsCA || certificate.KeyUsage&x509.KeyUsageCertSign == 0 || !public.Equal(&key.PublicKey) || time.Now().After(certificate.NotAfter) {
		return nil, ErrInvalid
	}
	return &Authority{certificate, key, string(certBytes)}, nil
}
func (a *Authority) PublicPEM() string { return a.pem }
func (a *Authority) TLSConfig() *tls.Config {
	pool := x509.NewCertPool()
	pool.AddCert(a.certificate)
	return &tls.Config{MinVersion: tls.VersionTLS13, ClientAuth: tls.VerifyClientCertIfGiven, ClientCAs: pool, SessionTicketsDisabled: true}
}
func (a *Authority) issue(id string, generation int64, csr *x509.CertificateRequest, now time.Time) ([]byte, error) {
	n, err := serial()
	if err != nil {
		return nil, err
	}
	uri, _ := url.Parse("spiffe://dotger/fleet/device/" + id + "/generation/" + strconv.FormatInt(generation, 10))
	end := now.Add(CertificateLifetime)
	if end.After(a.certificate.NotAfter) {
		return nil, errors.New("fleet CA expires before the requested device certificate")
	}
	template := &x509.Certificate{SerialNumber: n, Subject: pkix.Name{CommonName: "device-" + id}, NotBefore: now.Add(-time.Minute), NotAfter: end, KeyUsage: x509.KeyUsageDigitalSignature, ExtKeyUsage: []x509.ExtKeyUsage{x509.ExtKeyUsageClientAuth}, URIs: []*url.URL{uri}, BasicConstraintsValid: true}
	return x509.CreateCertificate(rand.Reader, template, a.certificate, csr.PublicKey, a.key)
}
func parseCSR(encoded string) (*x509.CertificateRequest, string, error) {
	if len(encoded) > 16<<10 {
		return nil, "", ErrInvalid
	}
	block, rest := pem.Decode([]byte(encoded))
	if block == nil || block.Type != "CERTIFICATE REQUEST" || len(strings.TrimSpace(string(rest))) != 0 {
		return nil, "", ErrInvalid
	}
	csr, err := x509.ParseCertificateRequest(block.Bytes)
	if err != nil {
		return nil, "", ErrInvalid
	}
	if err = csr.CheckSignature(); err != nil {
		return nil, "", ErrInvalid
	}
	key, ok := csr.PublicKey.(*ecdsa.PublicKey)
	if !ok || key.Curve != elliptic.P256() {
		return nil, "", ErrInvalid
	}
	return csr, certificateDigest(csr.RawSubjectPublicKeyInfo), nil
}
func identityFromCertificate(cert *x509.Certificate) (string, int64, error) {
	if len(cert.URIs) != 1 {
		return "", 0, ErrForbidden
	}
	u := cert.URIs[0]
	if u.Scheme != "spiffe" || u.Host != "dotger" || u.User != nil || u.RawQuery != "" || u.Fragment != "" {
		return "", 0, ErrForbidden
	}
	parts := strings.Split(strings.TrimPrefix(u.Path, "/"), "/")
	if len(parts) != 5 || parts[0] != "fleet" || parts[1] != "device" || !idPattern.MatchString(parts[2]) || parts[3] != "generation" {
		return "", 0, ErrForbidden
	}
	g, err := strconv.ParseInt(parts[4], 10, 64)
	if err != nil || g < 1 || strconv.FormatInt(g, 10) != parts[4] {
		return "", 0, ErrForbidden
	}
	return parts[2], g, nil
}
func (s *Store) renew(ctx context.Context, id string, generation int64, csr *x509.CertificateRequest, a *Authority, now time.Time) (Identity, error) {
	tx, err := s.transaction(ctx)
	if err != nil {
		return Identity{}, err
	}
	defer tx.Rollback()
	var existing string
	var expires int64
	err = tx.QueryRowContext(ctx, "SELECT certificate_pem,certificate_expires FROM fleet_devices WHERE id=? AND generation=? AND status='active'", id, generation).Scan(&existing, &expires)
	if err != nil {
		return Identity{}, ErrForbidden
	}
	block, _ := pem.Decode([]byte(existing))
	if block == nil {
		return Identity{}, ErrInvalid
	}
	current, err := x509.ParseCertificate(block.Bytes)
	if err != nil {
		return Identity{}, err
	}
	public, ok := current.PublicKey.(*ecdsa.PublicKey)
	if !ok || !public.Equal(csr.PublicKey) {
		return Identity{}, ErrForbidden
	}
	if expires > now.Add(48*time.Hour).Unix() {
		return Identity{id, generation, existing, a.pem, time.Unix(expires, 0).UTC()}, nil
	}
	der, err := a.issue(id, generation, csr, now)
	if err != nil {
		return Identity{}, err
	}
	encoded := certificatePEM(der)
	end := now.Add(CertificateLifetime)
	_, err = tx.ExecContext(ctx, "UPDATE fleet_devices SET previous_certificate_sha256=certificate_sha256,previous_certificate_until=?,certificate_sha256=?,certificate_pem=?,certificate_expires=? WHERE id=? AND generation=?", now.Add(15*time.Minute).Unix(), certificateDigest(der), encoded, end.Unix(), id, generation)
	if err != nil {
		return Identity{}, err
	}
	if err = audit(ctx, tx, "device:"+id, "fleet.identity.renew", id, "succeeded", now); err != nil {
		return Identity{}, err
	}
	if err = tx.Commit(); err != nil {
		return Identity{}, err
	}
	return Identity{id, generation, encoded, a.pem, end}, nil
}
