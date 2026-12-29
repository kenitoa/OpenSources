package backup

import (
	"context"
	"encoding/json"
	"errors"
	"io"
	"os"
	"path/filepath"
	"strings"
)

// ImportArchive recovers a repository from an independently recovered ciphertext
// and its separately preserved key. The destination must be empty and private.
// The authenticated original repository identity is retained; no new random
// identity is substituted and no source service is opened or activated.
func ImportArchive(ctx context.Context, config Config, external string) (result Result, err error) {
	c, err := config.validate(false)
	if err != nil {
		return result, err
	}
	if !filepath.IsAbs(external) {
		return result, errors.New("external archive path must be absolute")
	}
	parent, err := canonicalDir(filepath.Dir(external))
	if err != nil {
		return result, err
	}
	if overlaps(parent, c.RepositoryDir) {
		return result, errors.New("external archive must be outside the empty recovery repository")
	}
	r, err := os.OpenRoot(parent)
	if err != nil {
		return result, err
	}
	b, err := readRegular(r, filepath.Base(external), c.MaxDatabaseBytes*2+1<<20)
	r.Close()
	if err != nil {
		return result, err
	}
	key, err := readKey(c.KeyFile)
	if err != nil {
		return result, err
	}
	p, err := unseal(key, b)
	if err != nil {
		return result, err
	}
	if !restoreID.MatchString(p.Manifest.ID) || !restoreID.MatchString(p.Manifest.RepositoryID) || p.Manifest.DatabaseBytes > c.MaxDatabaseBytes {
		return result, errors.New("authenticated archive exceeds recovery profile or has invalid identity")
	}
	root, err := os.OpenRoot(c.RepositoryDir)
	if err != nil {
		return result, err
	}
	defer root.Close()
	d, err := root.Open(".")
	if err != nil {
		return result, err
	}
	entries, err := d.ReadDir(1)
	d.Close()
	if err != nil && err != io.EOF {
		return result, err
	}
	if len(entries) != 0 {
		return result, errors.New("recovery repository must be empty")
	}
	unlock, err := lock(root)
	if err != nil {
		return result, err
	}
	defer func() {
		if e := unlock(); err == nil {
			err = e
		}
	}()
	// Even concurrent importers cannot publish without exclusively creating the
	// repository marker. A partial import remains unavailable for normal use.
	stage := ".import-" + p.Manifest.ID + ".db"
	f, err := root.OpenFile(stage, os.O_WRONLY|os.O_CREATE|os.O_EXCL, 0600)
	if err != nil {
		return result, err
	}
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
	defer func() {
		if e := root.Remove(stage); e != nil && !os.IsNotExist(e) && err == nil {
			err = e
		}
	}()
	versions, err := databaseCheck(ctx, filepath.Join(c.RepositoryDir, stage))
	if err != nil {
		return result, err
	}
	if strings.Join(versions, "\n") != strings.Join(p.Manifest.Migrations, "\n") {
		return result, errors.New("recovered schema differs from manifest")
	}
	name := p.Manifest.CreatedAt.UTC().Format("20060102T150405.000000000Z") + "-" + p.Manifest.ID + ".dgbak"
	f, err = root.OpenFile(name, os.O_WRONLY|os.O_CREATE|os.O_EXCL, 0600)
	if err != nil {
		return result, err
	}
	if _, err = f.Write(b); err == nil {
		err = f.Sync()
	}
	closeErr = f.Close()
	if err != nil {
		return result, err
	}
	if closeErr != nil {
		return result, closeErr
	}
	if err = syncDir(c.RepositoryDir); err != nil {
		return result, err
	}
	metadata, err := json.Marshal(repository{Format: format, ID: p.Manifest.RepositoryID})
	if err != nil {
		return result, err
	}
	f, err = root.OpenFile(marker, os.O_WRONLY|os.O_CREATE|os.O_EXCL, 0600)
	if err != nil {
		return result, err
	}
	if _, err = f.Write(metadata); err == nil {
		err = f.Sync()
	}
	closeErr = f.Close()
	if err != nil {
		return result, err
	}
	if closeErr != nil {
		return result, closeErr
	}
	if err = syncDir(c.RepositoryDir); err != nil {
		return result, err
	}
	return Result{Name: name, Manifest: p.Manifest, ArchiveSHA256: digest(b)}, nil
}
