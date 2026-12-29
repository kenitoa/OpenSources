package main

import (
	"context"
	"crypto/rand"
	"encoding/hex"
	"errors"
	"flag"
	"log/slog"
	"net"
	"net/http"
	"os"
	"os/signal"
	"path/filepath"
	"runtime"
	"strconv"
	"strings"
	"syscall"
	"time"

	"dotger.local/os/internal/bootguard"
	"dotger.local/os/internal/domain"
	"dotger.local/os/internal/engine"
	"dotger.local/os/internal/hostd"
)

type peerListener struct {
	net.Listener
	allowed map[uint32]bool
}

func (l *peerListener) Accept() (net.Conn, error) {
	for {
		c, err := l.Listener.Accept()
		if err != nil {
			return nil, err
		}
		uid, err := hostd.PeerUID(c)
		if err == nil && l.allowed[uid] {
			return c, nil
		}
		_ = c.Close()
	}
}

func run() error {
	socket := flag.String("socket", "/run/dotger/hostd.sock", "Linux Unix socket path")
	dockerSocket := flag.String("docker-socket", "/var/run/docker.sock", "Docker Unix socket")
	data := flag.String("data-dir", "/data/privileged/hostd", "Durable operation journal directory")
	allowedUIDs := flag.String("allowed-uids", "0", "Comma separated allowed service UIDs")
	dev := flag.String("dev-listen", "", "Explicit loopback-only development TCP listener")
	tokenFile := flag.String("token-file", "", "Required private token file for development TCP")
	registries := flag.String("allowed-registries", "docker.io,ghcr.io", "Explicit image registry allowlist")
	operationTimeout := flag.Duration("operation-timeout", 30*time.Second, "Trusted host operation deadline (1s..3m); TCG development may use 120s")
	composeEnabled := flag.Bool("compose", false, "Enable the restricted local web Compose deployment profile (Linux only)")
	publishIP := flag.String("publish-ip", os.Getenv("DOTGER_PUBLISH_IP"), "Optional private IPv4 binding for explicitly published services")
	dockerBinary := flag.String("docker-binary", "/usr/bin/docker", "Trusted absolute Docker CLI binary used only when --compose is enabled")
	bootPolicy := flag.String("boot-policy", os.Getenv("DOTGER_BOOT_POLICY_FILE"), "Root-owned boot policy checked before mutable state is opened")
	flag.Parse()
	if err := bootguard.CheckFile(*bootPolicy); err != nil {
		return err
	}
	if *operationTimeout < time.Second || *operationTimeout > 3*time.Minute {
		return errors.New("operation-timeout must be between 1s and 3m")
	}
	logger := slog.New(slog.NewJSONHandler(os.Stdout, nil))
	journal, err := hostd.OpenJournal(*data)
	if err != nil {
		return err
	}
	defer journal.Close()
	if *publishIP != "" && (!domain.PrivateIPv4(*publishIP) || *dev != "" || runtime.GOOS != "linux") {
		return errors.New("publish-ip requires a private IPv4 address and a local Linux Unix socket")
	}
	policy := hostd.Policy{Registries: map[string]bool{}, MaxMemoryMiB: 16384, MaxCPUs: 16, PublishIP: *publishIP}
	for _, registry := range strings.Split(*registries, ",") {
		value := strings.TrimSpace(registry)
		if value == "" || strings.ContainsAny(value, "/\\@ ") {
			return errors.New("invalid registry allowlist")
		}
		policy.Registries[strings.ToLower(value)] = true
	}
	var listener net.Listener
	token := ""
	if *dev != "" {
		address, err := net.ResolveTCPAddr("tcp", *dev)
		if err != nil || address.IP == nil || !address.IP.IsLoopback() {
			return errors.New("development listener must be an explicit loopback IP")
		}
		if *tokenFile == "" {
			return errors.New("development TCP requires --token-file")
		}
		if err = os.MkdirAll(filepath.Dir(*tokenFile), 0700); err != nil {
			return err
		}
		b, err := os.ReadFile(*tokenFile)
		if errors.Is(err, os.ErrNotExist) {
			secret := make([]byte, 32)
			if _, err = rand.Read(secret); err != nil {
				return err
			}
			b = []byte(hex.EncodeToString(secret))
			if err = os.WriteFile(*tokenFile, b, 0600); err != nil {
				return err
			}
		} else if err != nil {
			return err
		}
		token = strings.TrimSpace(string(b))
		if len(token) < 32 {
			return errors.New("development token is too short")
		}
		listener, err = net.Listen("tcp", *dev)
		if err != nil {
			return err
		}
		logger.Warn("loopback development transport enabled; production requires Linux Unix peer credentials", "service", "dotger-hostd")
	} else {
		if runtime.GOOS != "linux" {
			return errors.New("production hostd requires Linux; use explicit --dev-listen for local development")
		}
		if err = os.MkdirAll(filepath.Dir(*socket), 0750); err != nil {
			return err
		}
		// Never remove a live or unexpected socket. A stale socket needs explicit
		// inspection, rather than racing another hostd instance.
		if _, err = os.Lstat(*socket); err == nil {
			return errors.New("socket already exists; inspect the active service or stale socket before restarting")
		}
		listener, err = net.Listen("unix", *socket)
		if err != nil {
			return err
		}
		defer os.Remove(*socket)
		if err = os.Chmod(*socket, 0660); err != nil {
			return err
		}
		allowed := map[uint32]bool{}
		for _, value := range strings.Split(*allowedUIDs, ",") {
			v, e := strconv.ParseUint(strings.TrimSpace(value), 10, 32)
			if e != nil {
				return errors.New("invalid allowed UID")
			}
			allowed[uint32(v)] = true
		}
		listener = &peerListener{listener, allowed}
	}
	defer listener.Close()
	hostServer := hostd.NewServer(engine.New(*dockerSocket), journal, policy, token, logger, *operationTimeout)
	if *composeEnabled {
		runner, e := hostd.NewComposeRunner(*dockerBinary, *dockerSocket, filepath.Join(*data, "compose-work"))
		if e != nil {
			return e
		}
		hostServer.SetComposer(runner)
	}
	server := &http.Server{Handler: hostServer.Handler(), ReadHeaderTimeout: 5 * time.Second, ReadTimeout: 15 * time.Second, WriteTimeout: 255 * time.Second, IdleTimeout: 30 * time.Second, MaxHeaderBytes: 16 << 10}
	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer stop()
	server.BaseContext = func(net.Listener) context.Context { return ctx }
	shutdownDone := make(chan struct{})
	go func() {
		defer close(shutdownDone)
		<-ctx.Done()
		shutdown, cancel := context.WithTimeout(context.Background(), 15*time.Second)
		defer cancel()
		_ = server.Shutdown(shutdown)
	}()
	logger.Info("host service listening", "service", "dotger-hostd", "transport", listener.Addr().Network())
	err = server.Serve(listener)
	if errors.Is(err, http.ErrServerClosed) {
		// Serve returns when the listener closes, before active handlers finish.
		// Keep the journal lock alive until bounded shutdown has completed.
		<-shutdownDone
		return nil
	}
	stop()
	<-shutdownDone
	return err
}
func main() {
	if err := run(); err != nil {
		slog.Error("host service stopped", "error", err.Error())
		os.Exit(1)
	}
}
