package security

import (
	"crypto/aes"
	"crypto/cipher"
	"crypto/rand"
	"crypto/sha256"
	"crypto/subtle"
	"encoding/base64"
	"encoding/hex"
	"errors"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"runtime"
	"strings"

	"golang.org/x/crypto/argon2"
)

const passwordMemory = 64 * 1024

func RandomToken() (string, error) {
	buf := make([]byte, 32)
	if _, err := rand.Read(buf); err != nil {
		return "", err
	}
	return base64.RawURLEncoding.EncodeToString(buf), nil
}

func ID() string {
	b := make([]byte, 16)
	if _, err := rand.Read(b); err != nil {
		panic("operating system random source failed")
	}
	return hex.EncodeToString(b)
}

func Digest(value string) string { h := sha256.Sum256([]byte(value)); return hex.EncodeToString(h[:]) }
func Equal(a, b string) bool     { return subtle.ConstantTimeCompare([]byte(a), []byte(b)) == 1 }
func CSRF(session string) string { return Digest("dotger-csrf-v1:" + session) }

func ValidatePassword(password string) error {
	if len(password) < 12 || len(password) > 1024 {
		return errors.New("password must contain between 12 and 1024 bytes")
	}
	return nil
}

func HashPassword(password string) (string, error) {
	if err := ValidatePassword(password); err != nil {
		return "", err
	}
	salt := make([]byte, 16)
	if _, err := rand.Read(salt); err != nil {
		return "", err
	}
	key := argon2.IDKey([]byte(password), salt, 3, passwordMemory, 2, 32)
	return fmt.Sprintf("$argon2id$v=19$m=65536,t=3,p=2$%s$%s", base64.RawStdEncoding.EncodeToString(salt), base64.RawStdEncoding.EncodeToString(key)), nil
}

func VerifyPassword(encoded, password string) bool {
	if len(password) > 1024 {
		return false
	}
	parts := strings.Split(encoded, "$")
	if len(parts) != 6 || parts[1] != "argon2id" || parts[2] != "v=19" || parts[3] != "m=65536,t=3,p=2" {
		return false
	}
	salt, err := base64.RawStdEncoding.DecodeString(parts[4])
	if err != nil || len(salt) != 16 {
		return false
	}
	expected, err := base64.RawStdEncoding.DecodeString(parts[5])
	if err != nil || len(expected) != 32 {
		return false
	}
	actual := argon2.IDKey([]byte(password), salt, 3, passwordMemory, 2, 32)
	return subtle.ConstantTimeCompare(expected, actual) == 1
}

type Vault struct{ aead cipher.AEAD }

var errVaultKeyAbsent = errors.New("secret key does not exist")

func OpenVault(path string) (*Vault, error) {
	return openVault(path, syncKeyDirectory)
}

func openVault(path string, syncDirectory func(string) error) (*Vault, error) {
	key, err := readDurableKey(path, syncDirectory)
	if errors.Is(err, errVaultKeyAbsent) {
		key, err = publishDurableKey(path, syncDirectory)
	}
	if err != nil {
		return nil, err
	}
	if len(key) != 32 {
		return nil, errors.New("invalid secret key length")
	}
	block, err := aes.NewCipher(key)
	if err != nil {
		return nil, err
	}
	aead, err := cipher.NewGCM(block)
	if err != nil {
		return nil, err
	}
	return &Vault{aead: aead}, nil
}

// Existing key files are never regenerated. Opening without truncation permits
// fsync before use, including keys created by earlier application versions.
func readDurableKey(path string, syncDirectory func(string) error) (key []byte, err error) {
	file, err := os.OpenFile(path, os.O_RDWR, 0)
	if err != nil {
		if os.IsNotExist(err) {
			return nil, fmt.Errorf("%w: %s", errVaultKeyAbsent, path)
		}
		return nil, err
	}
	defer func() {
		if closeErr := file.Close(); err == nil {
			err = closeErr
		}
	}()
	info, err := file.Stat()
	if err != nil {
		return nil, err
	}
	if !info.Mode().IsRegular() {
		return nil, errors.New("secret key must be a regular file")
	}
	key, err = io.ReadAll(io.LimitReader(file, 33))
	if err != nil {
		return nil, err
	}
	if len(key) != 32 {
		return nil, errors.New("invalid secret key length; preserve the existing file and restore its original key")
	}
	if err = file.Sync(); err != nil {
		return nil, err
	}
	if err = syncDirectory(filepath.Dir(path)); err != nil {
		return nil, err
	}
	return key, nil
}

// The final name is published only after all key bytes have reached stable
// storage. Hard-link creation is exclusive: competing initializers can only
// read a complete winner, and cannot overwrite an established identity.
func publishDurableKey(path string, syncDirectory func(string) error) (key []byte, err error) {
	dir := filepath.Dir(path)
	if err = os.MkdirAll(dir, 0700); err != nil {
		return nil, err
	}
	file, err := os.CreateTemp(dir, ".secrets-key-*.tmp")
	if err != nil {
		return nil, err
	}
	name := file.Name()
	closed := false
	defer func() {
		if !closed {
			if closeErr := file.Close(); err == nil {
				err = closeErr
			}
		}
		if removeErr := os.Remove(name); err == nil && removeErr != nil && !os.IsNotExist(removeErr) {
			err = removeErr
		}
	}()
	key = make([]byte, 32)
	if _, err = rand.Read(key); err != nil {
		return nil, err
	}
	if err = file.Chmod(0600); err != nil {
		return nil, err
	}
	var written int
	written, err = file.Write(key)
	if err != nil {
		return nil, err
	}
	if written != len(key) {
		return nil, io.ErrShortWrite
	}
	if err = file.Sync(); err != nil {
		return nil, err
	}
	err = file.Close()
	closed = true
	if err != nil {
		return nil, err
	}
	if err = os.Link(name, path); err != nil && !os.IsExist(err) {
		return nil, err
	}
	// Winners and losers both sync the final file and its directory. A loser
	// may observe the link before its creator has synced the directory entry.
	return readDurableKey(path, syncDirectory)
}

func syncKeyDirectory(path string) error {
	// Production uses Linux/ext4. Windows development flushes the key file,
	// but the Go directory-handle fsync operation is not supported on Windows.
	if runtime.GOOS != "linux" {
		return nil
	}
	dir, err := os.Open(path)
	if err != nil {
		return err
	}
	syncErr := dir.Sync()
	closeErr := dir.Close()
	if syncErr != nil {
		return syncErr
	}
	return closeErr
}

func (v *Vault) Encrypt(plaintext []byte, context string) ([]byte, error) {
	nonce := make([]byte, v.aead.NonceSize())
	if _, err := rand.Read(nonce); err != nil {
		return nil, err
	}
	return v.aead.Seal(nonce, nonce, plaintext, []byte(context)), nil
}

func (v *Vault) Decrypt(ciphertext []byte, context string) ([]byte, error) {
	if len(ciphertext) < v.aead.NonceSize() {
		return nil, errors.New("invalid ciphertext")
	}
	return v.aead.Open(nil, ciphertext[:v.aead.NonceSize()], ciphertext[v.aead.NonceSize():], []byte(context))
}
