// dotger-backup implements management snapshots, offline volumes, and registered
// application recovery. Application activation requires a verified review digest.
package main

import (
	"context"
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	"io"
	"os"
	"os/signal"
	"path/filepath"
	"strings"
	"syscall"
	"time"

	"dotger.local/os/internal/backup"
	"dotger.local/os/internal/security"
)

func main() {
	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer stop()
	if err := run(ctx, os.Args[1:], os.Stdout); err != nil && err != context.Canceled {
		fmt.Fprintln(os.Stderr, "backup:", err)
		os.Exit(1)
	}
}

func run(ctx context.Context, args []string, output io.Writer) error {
	if len(args) == 0 {
		return errors.New("usage: dotger-backup keygen|init|run|schedule|verify|restore|import|application-create|application-verify|application-restore|application-activate|application-import|application-status|application-serve [flags]")
	}
	f := flag.NewFlagSet(args[0], flag.ContinueOnError)
	f.SetOutput(output)
	configPath := f.String("config", "", "absolute path to backup JSON configuration")
	keyPath := f.String("key-file", "", "new absolute key file path (keygen only)")
	repository := f.String("repository", "", "existing empty private directory (init only)")
	archive := f.String("archive", "", "repository archive basename (verify/restore)")
	target := f.String("target", "", "new absolute detached restore directory")
	archiveFile := f.String("archive-file", "", "independently recovered encrypted archive (import only)")
	remoteConfig := f.String("remote-config", "", "private registered rclone profile (upload only)")
	setID := f.String("set-id", "", "32 lowercase hex application backup set identity")
	reviewDigest := f.String("review-digest", "", "verified owner-reviewed application restore digest")
	jobID := f.String("job-id", "", "application durable job identity (operator review only)")
	evidenceDigest := f.String("evidence-digest", "", "exact digest returned by application-job-review")
	outcome := f.String("outcome", "", "reviewed terminal succeeded or failed outcome")
	reasonDigest := f.String("reason-digest", "", "SHA-256 of separately retained operator review reason")
	if err := f.Parse(args[1:]); err != nil {
		return err
	}
	if f.NArg() != 0 {
		return errors.New("unexpected positional arguments")
	}
	if strings.HasPrefix(args[0], "application-") {
		if args[0] == "application-job-review" {
			result, err := backup.ReviewApplicationJob(ctx, *configPath, *jobID)
			if err != nil {
				return err
			}
			return json.NewEncoder(output).Encode(result)
		}
		if args[0] == "application-job-reconcile" {
			result, err := backup.ReconcileApplicationJob(ctx, *configPath, *jobID, *evidenceDigest, *outcome, *reasonDigest)
			if err != nil {
				return err
			}
			return json.NewEncoder(output).Encode(result)
		}
		if args[0] == "application-serve" {
			return backup.ServeApplicationRecovery(ctx, *configPath)
		}
		recovery, err := backup.OpenApplicationRecovery(*configPath)
		if err != nil {
			return err
		}
		var result backup.ApplicationEvidence
		switch args[0] {
		case "application-create":
			if *setID == "" {
				*setID = security.ID()
			}
			result, err = recovery.Create(ctx, *setID)
		case "application-verify":
			result, err = recovery.Verify(ctx, *setID)
		case "application-restore":
			result, err = recovery.Restore(ctx, *setID)
		case "application-activate":
			result, err = recovery.Activate(ctx, *setID, *reviewDigest)
		case "application-import":
			result, err = recovery.Import(ctx, *setID)
		case "application-status":
			result, err = recovery.Status(*setID)
		default:
			return errors.New("unknown application recovery command")
		}
		if err != nil {
			return err
		}
		return json.NewEncoder(output).Encode(result)
	}
	if args[0] == "volume-keygen" {
		if *keyPath == "" {
			return errors.New("--key-file required")
		}
		recipient, err := backup.GenerateVolumeIdentity(*keyPath)
		if err != nil {
			return err
		}
		return json.NewEncoder(output).Encode(map[string]string{"state": "volume_identity_created", "recipient": recipient})
	}
	if args[0] == "volume-prepare" || args[0] == "volume-export" || args[0] == "volume-verify" || args[0] == "volume-restore" {
		c, err := backup.LoadVolumeConfig(*configPath)
		if err != nil {
			return err
		}
		ctx, cancel := context.WithTimeout(ctx, 6*time.Hour)
		defer cancel()
		var result any
		switch args[0] {
		case "volume-prepare":
			result, err = backup.PrepareVolume(ctx, c)
		case "volume-export":
			result, err = backup.ExportVolume(ctx, c)
		case "volume-verify":
			result, err = backup.VerifyVolume(ctx, c, *archive)
		case "volume-restore":
			result, err = backup.RestoreVolume(ctx, c, *archive)
		}
		if err != nil {
			return err
		}
		return json.NewEncoder(output).Encode(result)
	}
	if args[0] == "keygen" {
		if *keyPath == "" {
			return errors.New("--key-file required")
		}
		if err := backup.GenerateKey(*keyPath); err != nil {
			return err
		}
		return json.NewEncoder(output).Encode(map[string]string{"state": "key_created", "instruction": "Preserve an independent offline copy; secret bytes are never printed."})
	}
	if args[0] == "init" {
		if *repository == "" {
			return errors.New("--repository required")
		}
		if err := backup.InitRepository(*repository); err != nil {
			return err
		}
		return json.NewEncoder(output).Encode(map[string]string{"state": "repository_initialized"})
	}
	if *configPath == "" {
		return errors.New("--config required")
	}
	if !filepath.IsAbs(*configPath) {
		return errors.New("--config must be an absolute path")
	}
	file, err := os.Open(*configPath)
	if err != nil {
		return err
	}
	defer file.Close()
	info, err := file.Stat()
	if err != nil {
		return err
	}
	if !info.Mode().IsRegular() || info.Size() > 16384 {
		return errors.New("configuration must be a regular file of at most 16 KiB")
	}
	decoder := json.NewDecoder(io.LimitReader(file, 16385))
	decoder.DisallowUnknownFields()
	var config backup.Config
	if err = decoder.Decode(&config); err != nil {
		return err
	}
	if decoder.Decode(new(any)) != io.EOF {
		return errors.New("configuration contains trailing data or exceeds 16 KiB")
	}
	encoder := json.NewEncoder(output)
	if args[0] == "schedule" {
		return backup.Schedule(ctx, config, func(result backup.Result, runErr error) error {
			if runErr != nil {
				return encoder.Encode(map[string]any{"at": time.Now().UTC(), "state": "failed", "error": runErr.Error()})
			}
			return encoder.Encode(result)
		})
	}
	ctx, cancel := context.WithTimeout(ctx, 15*time.Minute)
	defer cancel()
	switch args[0] {
	case "upload":
		remote, err := backup.LoadRemoteConfig(*remoteConfig)
		if err != nil {
			return err
		}
		result, err := backup.Verify(ctx, config, *archive)
		if err != nil {
			return err
		}
		if err = backup.Upload(ctx, config, remote, *archive, result.ArchiveSHA256); err != nil {
			return err
		}
		return encoder.Encode(map[string]any{"state": "remote_readback_verified", "archive": result.Name, "archiveSha256": result.ArchiveSHA256})
	case "import":
		result, err := backup.ImportArchive(ctx, config, *archiveFile)
		if err != nil {
			return err
		}
		return encoder.Encode(result)
	case "run":
		result, err := backup.Create(ctx, config)
		if err != nil {
			return err
		}
		if err = encoder.Encode(result); err != nil {
			return err
		}
		removed, err := backup.Retain(config)
		if err != nil {
			return err
		}
		return encoder.Encode(map[string]any{"state": "retention_complete", "removed": removed})
	case "verify":
		result, err := backup.Verify(ctx, config, *archive)
		if err != nil {
			return err
		}
		return encoder.Encode(result)
	case "restore":
		result, err := backup.Restore(ctx, config, *archive, *target)
		if err != nil {
			return err
		}
		return encoder.Encode(result)
	default:
		return errors.New("unknown command")
	}
}
