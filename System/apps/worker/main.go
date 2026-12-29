package main

import (
	"context"
	"flag"
	"log/slog"
	"os"
	"os/signal"
	"path/filepath"
	"strings"
	"syscall"

	"dotger.local/os/internal/backup"
	"dotger.local/os/internal/bootguard"
	"dotger.local/os/internal/control"
	"dotger.local/os/internal/security"
	"dotger.local/os/internal/store"
)

func main() {
	if err := run(); err != nil {
		slog.Error("worker stopped", "service", "dotger-worker", "error", err.Error())
		os.Exit(1)
	}
}
func run() error {
	data := flag.String("data-dir", ".local-data", "private persistent control data directory")
	endpoint := flag.String("broker-endpoint", "http://127.0.0.1:9812", "broker endpoint")
	tokenFile := flag.String("broker-token-file", "", "broker bearer token file")
	bootPolicy := flag.String("boot-policy", os.Getenv("DOTGER_BOOT_POLICY_FILE"), "Root-owned boot policy checked before mutable state is opened")
	backupConfig := flag.String("backup-config", os.Getenv("DOTGER_BACKUP_CONFIG"), "Private backup repository allowlist JSON; disabled when empty")
	flag.Parse()
	if err := bootguard.CheckFile(*bootPolicy); err != nil {
		return err
	}
	if err := bootguard.CheckRestoreDirectory(*data); err != nil {
		return err
	}
	logger := slog.New(slog.NewJSONHandler(os.Stdout, nil))
	slog.SetDefault(logger)
	db, err := store.Open(filepath.Join(*data, "db", "control.db"))
	if err != nil {
		return err
	}
	defer db.Close()
	vault, err := security.OpenVault(filepath.Join(*data, "identity", "secrets.key"))
	if err != nil {
		return err
	}
	token := ""
	if !strings.HasPrefix(*endpoint, "unix://") {
		if *tokenFile == "" {
			*tokenFile = filepath.Join(*data, "config", "broker.token")
		}
		token, err = control.BrokerToken(*tokenFile, false)
		if err != nil {
			return err
		}
	} else if *tokenFile != "" {
		token, err = control.BrokerToken(*tokenFile, false)
		if err != nil {
			return err
		}
	}
	broker, err := control.NewBroker(*endpoint, token)
	if err != nil {
		return err
	}
	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer stop()
	var backupManager *backup.Manager
	if *backupConfig != "" {
		backupManager, err = backup.LoadManager(*backupConfig)
		if err != nil {
			return err
		}
	}
	(&control.Worker{Store: db, Vault: vault, Broker: broker, Logger: logger, Backup: backupManager}).Run(ctx)
	return nil
}
