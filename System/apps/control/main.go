package main

import (
	"context"
	"crypto/tls"
	"errors"
	"flag"
	"fmt"
	"log/slog"
	"net"
	"net/http"
	"os"
	"os/signal"
	"path/filepath"
	"strings"
	"sync"
	"syscall"
	"time"

	"dotger.local/os/internal/backup"
	"dotger.local/os/internal/bootguard"
	"dotger.local/os/internal/control"
	"dotger.local/os/internal/fleet"
	"dotger.local/os/internal/operations"
	"dotger.local/os/internal/security"
	"dotger.local/os/internal/store"
)

func main() {
	if err := run(); err != nil {
		slog.Error("control service stopped", "service", "dotger-control", "error", err.Error())
		os.Exit(1)
	}
}
func env(key, fallback string) string {
	if value := os.Getenv(key); value != "" {
		return value
	}
	return fallback
}
func run() error {
	for _, name := range []string{"DOTGER_UPDATE_ENABLED", "DOTGER_APPLICATION_RECOVERY_ENABLED", "DOTGER_FLEET_DEPLOYMENTS_ENABLED"} {
		if value := os.Getenv(name); value != "" && value != "0" && value != "1" {
			return fmt.Errorf("%s must be empty, 0 or 1", name)
		}
	}
	dataDir := flag.String("data-dir", env("DOTGER_DATA_DIR", ".local-data"), "private persistent state directory")
	publishIP := flag.String("publish-ip", env("DOTGER_PUBLISH_IP", ""), "Optional private IPv4 binding also required on hostd")
	listen := flag.String("listen", env("DOTGER_LISTEN", "127.0.0.1:8443"), "HTTPS management listen address")
	webDir := flag.String("web-dir", env("DOTGER_WEB_DIR", "apps/web/dist"), "built web application directory")
	brokerEndpoint := flag.String("broker-endpoint", env("DOTGER_BROKER_ENDPOINT", "http://127.0.0.1:9812"), "unix:// socket or development loopback broker")
	brokerTokenFile := flag.String("broker-token-file", env("DOTGER_BROKER_TOKEN_FILE", ""), "broker bearer token file")
	publicURL := flag.String("public-url", env("DOTGER_PUBLIC_URL", ""), "comma-separated explicit HTTPS management origins")
	cert := flag.String("tls-cert", env("DOTGER_TLS_CERT", ""), "TLS certificate chain PEM")
	key := flag.String("tls-key", env("DOTGER_TLS_KEY", ""), "TLS private key PEM")
	embeddedWorker := flag.Bool("worker", true, "run an embedded worker; disable when using dotger-worker")
	fleetDB := flag.String("fleet-db", env("DOTGER_FLEET_DB", ""), "Optional shared fleet SQLite database; disabled when empty")
	bootPolicy := flag.String("boot-policy", env("DOTGER_BOOT_POLICY_FILE", ""), "Root-owned boot policy checked before mutable state is opened")
	backupConfig := flag.String("backup-config", env("DOTGER_BACKUP_CONFIG", ""), "Private backup repository allowlist JSON; disabled when empty")
	updateService := flag.Bool("update-service", env("DOTGER_UPDATE_ENABLED", "") == "1", "Enable fixed protected updater RPC")
	applicationRecovery := flag.Bool("application-recovery", env("DOTGER_APPLICATION_RECOVERY_ENABLED", "") == "1", "Enable fixed protected application recovery RPC")
	fleetDeployments := flag.Bool("fleet-deployments", env("DOTGER_FLEET_DEPLOYMENTS_ENABLED", "") == "1", "Enable approved fleet artifact commands; device manager also requires --control-db")
	fleetCatalog := flag.String("fleet-deployment-catalog", env("DOTGER_FLEET_DEPLOYMENT_CATALOG", ""), "Optional root-provisioned local Compose deployment catalog")
	flag.Parse()
	if err := bootguard.CheckFile(*bootPolicy); err != nil {
		return err
	}
	if err := bootguard.CheckRestoreDirectory(*dataDir); err != nil {
		return err
	}
	logger := slog.New(slog.NewJSONHandler(os.Stdout, nil))
	slog.SetDefault(logger)
	if err := os.MkdirAll(*dataDir, 0700); err != nil {
		return err
	}
	host, _, err := net.SplitHostPort(*listen)
	if err != nil {
		return errors.New("listen must contain a host and port")
	}
	ip := net.ParseIP(host)
	loopback := (ip != nil && ip.IsLoopback()) || host == "localhost"
	if (*cert == "") != (*key == "") {
		return errors.New("configure both tls-cert and tls-key")
	}
	if *cert == "" {
		if !loopback {
			return errors.New("non-loopback listeners require explicit TLS certificate and public-url")
		}
		*cert, *key, err = control.LocalCertificate(*dataDir)
		if err != nil {
			return err
		}
	}
	origins := []string{}
	if *publicURL != "" {
		for _, origin := range strings.Split(*publicURL, ",") {
			origins = append(origins, strings.TrimSpace(origin))
		}
	} else {
		if !loopback {
			return errors.New("non-loopback listeners require an explicit public-url")
		}
		_, port, _ := net.SplitHostPort(*listen)
		origins = []string{"https://" + net.JoinHostPort(host, port), "https://localhost:" + port, "https://127.0.0.1:" + port}
	}
	db, err := store.Open(filepath.Join(*dataDir, "db", "control.db"))
	if err != nil {
		return err
	}
	defer db.Close()
	vault, err := security.OpenVault(filepath.Join(*dataDir, "identity", "secrets.key"))
	if err != nil {
		return err
	}
	token := ""
	if !strings.HasPrefix(*brokerEndpoint, "unix://") {
		if *brokerTokenFile == "" {
			*brokerTokenFile = filepath.Join(*dataDir, "config", "broker.token")
		}
		token, err = control.BrokerToken(*brokerTokenFile, true)
		if err != nil {
			return err
		}
	} else if *brokerTokenFile != "" {
		token, err = control.BrokerToken(*brokerTokenFile, false)
		if err != nil {
			return err
		}
	}
	broker, err := control.NewBroker(*brokerEndpoint, token)
	if err != nil {
		return err
	}
	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer stop()
	pairingFile, err := control.PreparePairing(ctx, db, *dataDir)
	if err != nil {
		return err
	}
	if pairingFile != "" {
		absolute, _ := filepath.Abs(pairingFile)
		fmt.Fprintf(os.Stderr, "First owner setup: read the local console pairing token from %s (expires in 15 minutes; restart to renew).\n", absolute)
	}
	var fleetManager *fleet.Manager
	var backupManager *backup.Manager
	if *backupConfig != "" {
		backupManager, err = backup.LoadManager(*backupConfig)
		if err != nil {
			return err
		}
	}
	if *fleetDB != "" {
		fleetStore, e := fleet.OpenStore(*fleetDB)
		if e != nil {
			return e
		}
		defer fleetStore.Close()
		fleetManager = fleet.NewManager(fleetStore, nil)
		fleetManager.DeploymentConfigured = *fleetDeployments
	}
	if *fleetDeployments && fleetManager == nil {
		return errors.New("fleet-deployments requires fleet-db")
	}
	var localDeployments *control.LocalDeploymentService
	if *fleetCatalog != "" {
		localDeployments, err = control.NewLocalDeploymentService(*fleetCatalog, db, vault, broker)
		if err != nil {
			return err
		}
	}
	var updater, recovery operations.Service
	if *updateService {
		updater = operations.Updater()
	}
	if *applicationRecovery {
		recovery = operations.Recovery()
	}
	app, err := control.NewServer(control.Config{DataDir: *dataDir, PublishIP: *publishIP, Store: db, Vault: vault, Broker: broker, Logger: logger, WebDir: *webDir, AllowedOrigins: origins, PairingFile: pairingFile, Fleet: fleetManager, Backup: backupManager, Updater: updater, ApplicationRecovery: recovery})
	if err != nil {
		return err
	}
	server := &http.Server{Addr: *listen, Handler: app, ReadHeaderTimeout: 5 * time.Second, ReadTimeout: 20 * time.Second, WriteTimeout: 60 * time.Second, IdleTimeout: 60 * time.Second, MaxHeaderBytes: 16 << 10, TLSConfig: &tls.Config{MinVersion: tls.VersionTLS13}}
	var wg sync.WaitGroup
	if *embeddedWorker {
		wg.Add(1)
		go func() {
			defer wg.Done()
			(&control.Worker{Store: db, Vault: vault, Broker: broker, Logger: logger, Backup: backupManager}).Run(ctx)
		}()
	}
	errCh := make(chan error, 2)
	if localDeployments != nil {
		wg.Add(1)
		go func() {
			defer wg.Done()
			if e := localDeployments.Serve(ctx); e != nil && ctx.Err() == nil {
				errCh <- e
			}
		}()
	}
	go func() {
		logger.Info("management service started", "service", "dotger-control", "version", control.Version, "listen", *listen, "origins", origins)
		errCh <- server.ListenAndServeTLS(*cert, *key)
	}()
	select {
	case err = <-errCh:
		stop()
	case <-ctx.Done():
	}
	shutdown, cancel := context.WithTimeout(context.Background(), 15*time.Second)
	defer cancel()
	if shutdownErr := server.Shutdown(shutdown); shutdownErr != nil {
		logger.Error("HTTP shutdown incomplete", "errorCode", "SHUTDOWN_TIMEOUT")
	}
	stop()
	wg.Wait()
	if errors.Is(err, http.ErrServerClosed) {
		return nil
	}
	return err
}
