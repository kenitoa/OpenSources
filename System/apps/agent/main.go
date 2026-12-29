package main

import (
	"context"
	"errors"
	"flag"
	"fmt"
	"log/slog"
	"os"
	"os/signal"
	"path/filepath"
	"strings"
	"syscall"
	"time"

	"dotger.local/os/internal/bootguard"
	"dotger.local/os/internal/control"
	"dotger.local/os/internal/fleet"
	"dotger.local/os/internal/fleetagent"
)

func run() error {
	mode := flag.String("mode", "prepare", "prepare, enroll or run")
	dir := flag.String("data-dir", "/data/system/fleet-agent", "Private identity and durable command journal directory")
	server := flag.String("server", "", "Explicit HTTPS manager device origin")
	serverCA := flag.String("server-ca", "", "Independently trusted manager HTTPS CA PEM")
	deviceID := flag.String("device-id", "", "Device ID returned by the owner pairing dialog")
	pairingFile := flag.String("pairing-file", "", "Private file containing the one-time token, never pass it as an argument")
	brokerEndpoint := flag.String("broker-endpoint", "unix:///run/dotger/hostd.sock", "Local protected Unix host broker")
	brokerTokenFile := flag.String("broker-token-file", "", "Private loopback development broker token file")
	allowActions := flag.Bool("allow-container-actions", false, "Local opt-in for managed-container start/stop/restart")
	allowCompose := flag.Bool("allow-compose-deployments", false, "Local opt-in for signed root-catalog Compose deployment")
	allowOS := flag.Bool("allow-os-updates", false, "Local opt-in for signed root-catalog OS update")
	flag.Parse()
	if err := bootguard.CheckFile(os.Getenv("DOTGER_BOOT_POLICY_FILE")); err != nil {
		return err
	}
	if *mode == "prepare" {
		_, fingerprint, err := fleet.PrepareAgent(*dir)
		if err != nil {
			return err
		}
		fmt.Printf("Public key SHA-256: %s\nCompare this fingerprint with the owner before pairing.\n", fingerprint)
		return nil
	}
	if *mode != "enroll" && *mode != "run" {
		return errors.New("mode must be prepare, enroll or run")
	}
	if *server == "" || *serverCA == "" {
		return errors.New("--server and --server-ca are required; verify CA fingerprint independently")
	}
	ca, err := os.ReadFile(*serverCA)
	if err != nil {
		return err
	}
	client, err := fleet.NewClient(*server, ca, *dir)
	if err != nil {
		return err
	}
	defer client.Close()
	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer stop()
	if *mode == "enroll" {
		if *pairingFile == "" || *deviceID == "" {
			return errors.New("--device-id and --pairing-file are required")
		}
		raw, err := os.ReadFile(*pairingFile)
		if err != nil {
			return err
		}
		token := strings.TrimSpace(string(raw))
		if len(token) != 43 {
			return errors.New("pairing token file is invalid")
		}
		identity, err := client.Enroll(ctx, *deviceID, token, "0.1.0-alpha.1")
		if err != nil {
			return err
		}
		fmt.Printf("Enrolled device %s generation %d. Remove the consumed pairing token file.\n", identity.DeviceID, identity.Generation)
		return nil
	}
	identity, err := fleet.LoadIdentity(*dir)
	if err != nil {
		return err
	}
	ledger, err := fleet.OpenLedger(filepath.Join(*dir, "commands.db"))
	if err != nil {
		return err
	}
	defer ledger.Close()
	brokerToken := ""
	if *brokerTokenFile != "" {
		raw, err := os.ReadFile(*brokerTokenFile)
		if err != nil {
			return err
		}
		brokerToken = strings.TrimSpace(string(raw))
	}
	broker, err := control.NewBroker(*brokerEndpoint, brokerToken)
	if err != nil {
		return err
	}
	executor := &fleetagent.BrokerExecutor{Broker: broker, AllowContainerActions: *allowActions}
	if *allowCompose {
		executor.ComposeDeployments = fleetagent.NewComposeDeploymentExecutor()
	}
	if *allowOS {
		executor.OSDeployments = &fleetagent.OSUpdateDeployment{AllowOSUpdates: true}
	}
	agent := &fleet.Agent{Client: client, Ledger: ledger, Executor: executor, Identity: identity, Version: "0.1.0-alpha.1"}
	heartbeatDone := make(chan struct{})
	go func() {
		defer close(heartbeatDone)
		failures := 0
		for {
			if err := agent.Heartbeat(ctx); err != nil && ctx.Err() == nil {
				failures++
				slog.Warn("heartbeat unavailable", "service", "dotger-agent", "errorCode", "HEARTBEAT_UNAVAILABLE")
			} else {
				failures = 0
			}
			timer := time.NewTimer(pollingDelay(15*time.Second, failures))
			select {
			case <-ctx.Done():
				timer.Stop()
				return
			case <-timer.C:
			}
		}
	}()
	failures := 0
	for {
		if err := client.Renew(ctx); err != nil && ctx.Err() == nil {
			slog.Warn("certificate renewal unavailable", "service", "dotger-agent", "errorCode", "IDENTITY_RENEWAL_UNAVAILABLE")
		}
		if err := agent.Once(ctx); err != nil && ctx.Err() == nil {
			failures++
			slog.Warn("command polling unavailable", "service", "dotger-agent", "errorCode", "COMMAND_POLL_UNAVAILABLE")
		} else {
			failures = 0
		}
		timer := time.NewTimer(pollingDelay(2*time.Second, failures))
		select {
		case <-ctx.Done():
			timer.Stop()
			<-heartbeatDone
			return nil
		case <-timer.C:
		}
	}
}
func main() {
	if err := run(); err != nil {
		slog.Error("device agent stopped", "error", err.Error())
		os.Exit(1)
	}
}
