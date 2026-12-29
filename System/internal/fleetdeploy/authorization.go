// Package fleetdeploy contains the signed, non-secret deployment contract shared
// by the authenticated manager, agent, and local control service.
package fleetdeploy

import (
	"crypto"
	"crypto/ecdsa"
	"crypto/rand"
	"crypto/sha256"
	"crypto/x509"
	"encoding/base64"
	"encoding/hex"
	"encoding/json"
	"errors"
	"regexp"
	"time"
)

var ID = regexp.MustCompile(`^[a-f0-9]{32}$`)
var SHA256 = regexp.MustCompile(`^[a-f0-9]{64}$`)
var ErrDenied = errors.New("DEPLOYMENT_AUTHORIZATION_DENIED")

type Claims struct {
	SchemaVersion  int    `json:"schemaVersion"`
	CommandID      string `json:"commandId"`
	DeviceID       string `json:"deviceId"`
	Generation     int64  `json:"generation"`
	Operation      string `json:"operation"`
	ArtifactSHA256 string `json:"artifactSha256"`
	ActorID        string `json:"actorId"`
	ActorRole      string `json:"actorRole"`
	RequestSHA256  string `json:"requestSha256"`
	IssuedAt       int64  `json:"issuedAt"`
	ExpiresAt      int64  `json:"expiresAt"`
}
type Authorization struct {
	Claims            Claims `json:"claims"`
	CertificateSHA256 string `json:"certificateSha256"`
	Signature         string `json:"signature"`
}

func CertificateSHA256(certificate *x509.Certificate) string {
	if certificate == nil {
		return ""
	}
	sum := sha256.Sum256(certificate.Raw)
	return hex.EncodeToString(sum[:])
}
func validClaims(c Claims) bool {
	return c.SchemaVersion == 1 && ID.MatchString(c.CommandID) && ID.MatchString(c.DeviceID) && c.Generation > 0 && (c.Operation == "compose.apply" || c.Operation == "os.update") && SHA256.MatchString(c.ArtifactSHA256) && ID.MatchString(c.ActorID) && (c.ActorRole == "owner" || c.ActorRole == "admin") && SHA256.MatchString(c.RequestSHA256) && c.IssuedAt > 0 && c.ExpiresAt > c.IssuedAt && c.ExpiresAt-c.IssuedAt <= 300
}
func authorizationDigest(c Claims) [32]byte {
	raw, _ := json.Marshal(c)
	return sha256.Sum256(append([]byte("dotger-fleet-compose-authorization-v1\x00"), raw...))
}
func SignAuthorization(signer crypto.Signer, certificate *x509.Certificate, claims Claims) (Authorization, error) {
	if signer == nil || certificate == nil || !validClaims(claims) {
		return Authorization{}, ErrDenied
	}
	public, ok := certificate.PublicKey.(*ecdsa.PublicKey)
	if !ok || !public.Equal(signer.Public()) {
		return Authorization{}, ErrDenied
	}
	hash := authorizationDigest(claims)
	signature, e := signer.Sign(rand.Reader, hash[:], crypto.SHA256)
	if e != nil {
		return Authorization{}, ErrDenied
	}
	return Authorization{Claims: claims, CertificateSHA256: CertificateSHA256(certificate), Signature: base64.StdEncoding.EncodeToString(signature)}, nil
}

// allowExpired is reserved for read-only observation of a locally committed,
// fingerprint-matching job. It never authorizes a new queue insertion.
func VerifyAuthorization(a Authorization, certificate *x509.Certificate, now time.Time, allowExpired bool) (Claims, error) {
	c := a.Claims
	if certificate == nil || !validClaims(c) || a.CertificateSHA256 != CertificateSHA256(certificate) || c.IssuedAt > now.Unix()+30 || (!allowExpired && c.ExpiresAt <= now.Unix()) || now.Before(certificate.NotBefore) || now.After(certificate.NotAfter) {
		return Claims{}, ErrDenied
	}
	public, ok := certificate.PublicKey.(*ecdsa.PublicKey)
	if !ok {
		return Claims{}, ErrDenied
	}
	signature, e := base64.StdEncoding.Strict().DecodeString(a.Signature)
	if e != nil || len(signature) > 256 {
		return Claims{}, ErrDenied
	}
	hash := authorizationDigest(c)
	if !ecdsa.VerifyASN1(public, hash[:], signature) {
		return Claims{}, ErrDenied
	}
	return c, nil
}
