package control

import (
	"context"
	"crypto/ecdsa"
	"crypto/elliptic"
	"crypto/rand"
	"crypto/tls"
	"crypto/x509"
	"crypto/x509/pkix"
	"encoding/pem"
	"errors"
	"math/big"
	"net"
	"os"
	"path/filepath"
	"strings"
	"time"

	"dotger.local/os/internal/security"
	"dotger.local/os/internal/store"
)

func PreparePairing(ctx context.Context, db *store.Store, dataDir string) (string, error) {
	ready, err := db.Initialized(ctx)
	if err != nil {
		return "", err
	}
	path := filepath.Join(dataDir, "config", "pairing-token")
	if ready {
		if err := os.Remove(path); err != nil && !os.IsNotExist(err) {
			return "", err
		}
		return "", nil
	}
	token, err := security.RandomToken()
	if err != nil {
		return "", err
	}
	if err = os.MkdirAll(filepath.Dir(path), 0700); err != nil {
		return "", err
	}
	if err = os.WriteFile(path, []byte(token+"\n"), 0600); err != nil {
		return "", err
	}
	if err = db.SetPairing(ctx, security.Digest(token), time.Now().UTC().Add(15*time.Minute)); err != nil {
		return "", err
	}
	return path, nil
}

func BrokerToken(path string, create bool) (string, error) {
	data, err := os.ReadFile(path)
	if os.IsNotExist(err) && create {
		token, tokenErr := security.RandomToken()
		if tokenErr != nil {
			return "", tokenErr
		}
		if err = os.MkdirAll(filepath.Dir(path), 0700); err != nil {
			return "", err
		}
		file, openErr := os.OpenFile(path, os.O_CREATE|os.O_EXCL|os.O_WRONLY, 0600)
		if os.IsExist(openErr) {
			data, err = os.ReadFile(path)
		} else if openErr != nil {
			return "", openErr
		} else {
			_, err = file.WriteString(token + "\n")
			if closeErr := file.Close(); err == nil {
				err = closeErr
			}
			data = []byte(token)
		}
	}
	if err != nil {
		return "", err
	}
	token := strings.TrimSpace(string(data))
	if len(token) < 32 || strings.ContainsAny(token, "\r\n\t ") {
		return "", errors.New("broker token must contain at least 32 non-whitespace characters")
	}
	return token, nil
}

func LocalCertificate(dataDir string) (string, string, error) {
	certPath := filepath.Join(dataDir, "identity", "localhost.crt")
	keyPath := filepath.Join(dataDir, "identity", "localhost.key")
	if _, err := os.Stat(certPath); err == nil {
		if _, err = tls.LoadX509KeyPair(certPath, keyPath); err != nil {
			return "", "", err
		}
		return certPath, keyPath, nil
	} else if !os.IsNotExist(err) {
		return "", "", err
	}
	if _, err := os.Stat(keyPath); err == nil {
		return "", "", errors.New("certificate missing while private key exists; restore the certificate or configure explicit TLS files")
	}
	private, err := ecdsa.GenerateKey(elliptic.P256(), rand.Reader)
	if err != nil {
		return "", "", err
	}
	serial, err := rand.Int(rand.Reader, new(big.Int).Lsh(big.NewInt(1), 128))
	if err != nil {
		return "", "", err
	}
	now := time.Now().UTC()
	template := &x509.Certificate{SerialNumber: serial, Subject: pkix.Name{CommonName: "Dotger OS local development"}, NotBefore: now.Add(-5 * time.Minute), NotAfter: now.Add(90 * 24 * time.Hour), KeyUsage: x509.KeyUsageDigitalSignature, ExtKeyUsage: []x509.ExtKeyUsage{x509.ExtKeyUsageServerAuth}, DNSNames: []string{"localhost"}, IPAddresses: []net.IP{net.ParseIP("127.0.0.1"), net.ParseIP("::1")}, BasicConstraintsValid: true}
	der, err := x509.CreateCertificate(rand.Reader, template, template, &private.PublicKey, private)
	if err != nil {
		return "", "", err
	}
	keyDER, err := x509.MarshalPKCS8PrivateKey(private)
	if err != nil {
		return "", "", err
	}
	if err = os.MkdirAll(filepath.Dir(certPath), 0700); err != nil {
		return "", "", err
	}
	if err = os.WriteFile(keyPath, pem.EncodeToMemory(&pem.Block{Type: "PRIVATE KEY", Bytes: keyDER}), 0600); err != nil {
		return "", "", err
	}
	if err = os.WriteFile(certPath, pem.EncodeToMemory(&pem.Block{Type: "CERTIFICATE", Bytes: der}), 0600); err != nil {
		return "", "", err
	}
	return certPath, keyPath, nil
}
