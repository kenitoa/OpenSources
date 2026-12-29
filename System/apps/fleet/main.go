package main

import (
	"context"
	"crypto/tls"
	"errors"
	"flag"
	"fmt"
	"log/slog"
	"net/http"
	"os"
	"os/signal"
	"syscall"
	"time"

	"dotger.local/os/internal/bootguard"
	"dotger.local/os/internal/fleet"
)

func run() error {
	listen := flag.String("listen", "127.0.0.1:9443", "Explicit HTTPS device listener")
	db := flag.String("db", "", "Fleet SQLite path, also configured in dotger-control")
	authority := flag.String("authority-dir", "", "Private device identity CA directory")
	cert := flag.String("tls-cert", "", "HTTPS server certificate with the correct DNS/IP SAN")
	key := flag.String("tls-key", "", "Private HTTPS server key")
	controlDB := flag.String("control-db", "", "Optional read-only current actor database; enables signed artifact deployments")
	artifactFile := flag.String("compose-artifact-digest", "", "Validate a public Compose artifact JSON and print its canonical catalog descriptor and SHA-256; read-only")
	recoveryEvidence := flag.String("quarantine-restored-state", "", "Offline Linux root recovery: archive evidence SHA-256; revokes every restored identity and never replays work")
	flag.Parse()
	if *artifactFile != "" {
		return artifactDigest(*artifactFile, os.Stdout)
	}
	if err := bootguard.CheckFile(os.Getenv("DOTGER_BOOT_POLICY_FILE")); err != nil {
		return err
	}
	if *recoveryEvidence != "" {
		if *db == "" {
			return errors.New("--db is required for offline fleet recovery")
		}
		if err := offlineRecoveryBoundary(); err != nil {
			return err
		}
		s, err := fleet.OpenStore(*db)
		if err != nil {
			return err
		}
		defer s.Close()
		count, err := s.QuarantineRestored(context.Background(), *recoveryEvidence, time.Now().UTC())
		if err != nil {
			return err
		}
		fmt.Printf("Quarantined %d restored identities. Re-enroll devices before starting command traffic.\n", count)
		return nil
	}
	if *db == "" || *authority == "" || *cert == "" || *key == "" {
		return errors.New("--db, --authority-dir, --tls-cert and --tls-key are required")
	}
	s, err := fleet.OpenStore(*db)
	if err != nil {
		return err
	}
	defer s.Close()
	a, err := fleet.OpenAuthority(*authority)
	if err != nil {
		return err
	}
	manager := fleet.NewManager(s, a)
	if *controlDB != "" {
		actors, e := fleet.OpenReadOnlyActors(*controlDB)
		if e != nil {
			return e
		}
		defer actors.Close()
		manager.DeploymentConfigured = true
		manager.ActorResolver = actors.Resolve
	}
	tlsConfig := a.TLSConfig()
	tlsConfig.NextProtos = []string{"http/1.1"}
	tlsConfig.MinVersion = tls.VersionTLS13
	server := &http.Server{Addr: *listen, Handler: manager.DeviceHandler(), TLSConfig: tlsConfig, ReadHeaderTimeout: 5 * time.Second, ReadTimeout: 20 * time.Second, WriteTimeout: 30 * time.Second, IdleTimeout: 30 * time.Second, MaxHeaderBytes: 16 << 10}
	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer stop()
	done := make(chan struct{})
	go func() {
		defer close(done)
		<-ctx.Done()
		shutdown, cancel := context.WithTimeout(context.Background(), 15*time.Second)
		defer cancel()
		_ = server.Shutdown(shutdown)
	}()
	slog.Info("device enrollment and mTLS listener starting", "service", "dotger-fleet", "listen", *listen)
	err = server.ListenAndServeTLS(*cert, *key)
	stop()
	<-done
	if errors.Is(err, http.ErrServerClosed) {
		return nil
	}
	return err
}
func main() {
	if err := run(); err != nil {
		slog.Error("fleet service stopped", "error", err.Error())
		os.Exit(1)
	}
}
