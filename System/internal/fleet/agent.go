package fleet

import (
	"bytes"
	"context"
	"crypto/tls"
	"crypto/x509"
	"dotger.local/os/internal/maintenance"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/url"
	"os"
	"path/filepath"
	"sync"
	"time"
)

type Client struct {
	baseURL     string
	http        *http.Client
	dir         string
	mu          sync.RWMutex
	certificate *tls.Certificate
}

func NewClient(baseURL string, serverCA []byte, dir string) (*Client, error) {
	u, err := url.Parse(baseURL)
	if err != nil || u.Scheme != "https" || u.Host == "" || u.User != nil || (u.Path != "" && u.Path != "/") || u.RawQuery != "" || u.Fragment != "" {
		return nil, ErrInvalid
	}
	pool := x509.NewCertPool()
	if !pool.AppendCertsFromPEM(serverCA) {
		return nil, ErrInvalid
	}
	c := &Client{baseURL: u.Scheme + "://" + u.Host, dir: dir}
	tlsConfig := &tls.Config{MinVersion: tls.VersionTLS13, RootCAs: pool, GetClientCertificate: func(*tls.CertificateRequestInfo) (*tls.Certificate, error) {
		c.mu.RLock()
		defer c.mu.RUnlock()
		if c.certificate == nil {
			return &tls.Certificate{}, nil
		}
		return c.certificate, nil
	}}
	transport := &http.Transport{Proxy: nil, DialContext: (&net.Dialer{Timeout: 5 * time.Second}).DialContext, TLSClientConfig: tlsConfig, TLSHandshakeTimeout: 5 * time.Second, ResponseHeaderTimeout: 15 * time.Second, MaxIdleConns: 4, IdleConnTimeout: 30 * time.Second}
	c.http = &http.Client{Transport: transport, Timeout: 20 * time.Second, CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }}
	if identity, err := LoadIdentity(dir); err == nil {
		if err = c.setCertificate(identity); err != nil {
			return nil, err
		}
	} else if !errors.Is(err, os.ErrNotExist) {
		return nil, err
	}
	return c, nil
}
func (c *Client) Close() { c.http.CloseIdleConnections() }
func (c *Client) setCertificate(identity Identity) error {
	key, err := privateRead(filepath.Join(c.dir, "device.key"), 16<<10)
	if err != nil {
		return err
	}
	cert, err := tls.X509KeyPair([]byte(identity.Certificate), key)
	if err != nil {
		return err
	}
	c.mu.Lock()
	c.certificate = &cert
	c.mu.Unlock()
	c.http.CloseIdleConnections()
	return nil
}
func (c *Client) request(ctx context.Context, method, path string, input, output any) error {
	var body io.Reader
	if input != nil {
		raw, err := json.Marshal(input)
		if err != nil {
			return err
		}
		body = bytes.NewReader(raw)
	}
	req, err := http.NewRequestWithContext(ctx, method, c.baseURL+path, body)
	if err != nil {
		return err
	}
	req.Header.Set("Accept", "application/json")
	if input != nil {
		req.Header.Set("Content-Type", "application/json")
	}
	resp, err := c.http.Do(req)
	if err != nil {
		return errors.New("fleet manager transport unavailable")
	}
	defer resp.Body.Close()
	raw, err := io.ReadAll(io.LimitReader(resp.Body, (1<<20)+1))
	if err != nil || len(raw) > 1<<20 {
		return errors.New("fleet manager response invalid")
	}
	var envelope struct {
		Data  json.RawMessage `json:"data"`
		Error *struct {
			Code string `json:"code"`
		} `json:"error"`
	}
	if err = json.Unmarshal(raw, &envelope); err != nil {
		return errors.New("fleet manager response invalid")
	}
	if resp.StatusCode < 200 || resp.StatusCode >= 300 || envelope.Error != nil {
		code := "MANAGER_REJECTED"
		if envelope.Error != nil && errorCodePattern.MatchString(envelope.Error.Code) {
			code = envelope.Error.Code
		}
		return fmt.Errorf("fleet manager rejected request: %s", code)
	}
	if output != nil {
		return json.Unmarshal(envelope.Data, output)
	}
	return nil
}
func (c *Client) Enroll(ctx context.Context, deviceID, token, version string) (Identity, error) {
	csr, _, err := PrepareAgent(c.dir)
	if err != nil {
		return Identity{}, err
	}
	var identity Identity
	if err = c.request(ctx, "POST", "/fleet/v1/enroll", Enrollment{deviceID, token, csr, version}, &identity); err != nil {
		return Identity{}, err
	}
	if err = SaveIdentity(c.dir, identity); err != nil {
		return Identity{}, err
	}
	if err = c.setCertificate(identity); err != nil {
		return Identity{}, err
	}
	return identity, nil
}
func (c *Client) Renew(ctx context.Context) error {
	identity, err := LoadIdentity(c.dir)
	if err != nil {
		return err
	}
	if time.Until(identity.ExpiresAt) > 48*time.Hour {
		return nil
	}
	csr, _, err := PrepareAgent(c.dir)
	if err != nil {
		return err
	}
	var replacement Identity
	if err = c.request(ctx, "POST", "/fleet/v1/identity/renew", map[string]string{"csr": csr}, &replacement); err != nil {
		return err
	}
	if err = SaveIdentity(c.dir, replacement); err != nil {
		return err
	}
	return c.setCertificate(replacement)
}

type Executor interface {
	Inventory(context.Context) (Inventory, error)
	Execute(context.Context, Command) Result
}
type Agent struct {
	Client                    *Client
	Ledger                    *Ledger
	Executor                  Executor
	Identity                  Identity
	Version                   string
	lastDeploymentObservation time.Time
}

func (a *Agent) Heartbeat(ctx context.Context) error {
	if a.Client == nil || a.Executor == nil {
		return ErrInvalid
	}
	inventory, err := a.Executor.Inventory(ctx)
	if err != nil {
		return err
	}
	return a.Client.request(ctx, "POST", "/fleet/v1/heartbeat", Heartbeat{a.Version, inventory}, nil)
}

// Once retries result delivery only. It never retries a handed-off mutation.
func (a *Agent) Once(ctx context.Context) error {
	if a.Client == nil || a.Ledger == nil || a.Executor == nil {
		return ErrInvalid
	}
	if err := a.deliverResults(ctx); err != nil {
		return err
	}
	// A delegated root job owns maintenance. Observing it cannot hold a shared
	// mutation lease or its updater would wait for its own polling agent.
	observing, observeErr := a.observeDeployments(ctx)
	if observeErr != nil {
		return observeErr
	}
	if observing {
		return a.deliverResults(ctx)
	}
	if err := a.refreshDeploymentObservations(ctx); err != nil {
		return err
	}
	releaseAdmission, gateErr := maintenance.Acquire()
	if gateErr != nil {
		return gateErr
	}
	defer releaseAdmission()

	if a.Client == nil || a.Ledger == nil || a.Executor == nil {
		return ErrInvalid
	}
	pending, err := a.Ledger.pending(ctx, a.Identity.DeviceID, a.Identity.Generation)
	if err != nil {
		return err
	}
	for _, p := range pending {
		if err = a.Client.request(ctx, "POST", "/fleet/v1/commands/"+p.ID+"/result", p.Result, nil); err != nil {
			return err
		}
		if _, err = a.Ledger.db.ExecContext(ctx, "UPDATE agent_commands SET acknowledged=1 WHERE id=?", p.ID); err != nil {
			return err
		}
	}
	var command *Command
	if err = a.Client.request(ctx, "POST", "/fleet/v1/commands/claims", struct{}{}, &command); err != nil {
		return err
	}
	if command == nil {
		return nil
	}
	if command.DeviceID != a.Identity.DeviceID || command.Generation != a.Identity.Generation || command.State != "leased" || command.LeaseUntil == nil {
		return ErrInvalid
	}
	if IsDeployment(command.Operation) {
		executor, ok := a.Executor.(DeploymentExecutor)
		if !ok {
			return ErrInvalid
		}
		_, _, err := a.Ledger.beginDeployment(ctx, *command)
		if err != nil {
			return err
		}
		if time.Until(*command.LeaseUntil) < 30*time.Second {
			return a.Ledger.finish(ctx, command.ID, Result{State: "failed", ErrorCode: "COMMAND_DEADLINE_TOO_CLOSE"})
		}
		startCtx, cancel := context.WithTimeout(ctx, 12*time.Second)
		ack, startErr := executor.Start(startCtx, *command)
		cancel()
		if startErr == nil {
			if err = a.Ledger.acknowledgeDelegation(ctx, *command, ack); err != nil {
				return err
			}
		}
		// ACK loss leaves the prepublished intent; the next turn only queries.
		return nil
	}
	execute, result, err := a.Ledger.begin(ctx, *command)
	if err != nil {
		return err
	}
	if execute {
		if time.Until(*command.LeaseUntil) < 4*time.Minute {
			result = Result{State: "failed", ErrorCode: "COMMAND_DEADLINE_TOO_CLOSE"}
		} else {
			opCtx, cancel := context.WithTimeout(ctx, 4*time.Minute)
			result = a.Executor.Execute(opCtx, *command)
			cancel()
			if !validResult(result) {
				result = Result{State: "needs_attention", ErrorCode: "EXECUTOR_RESULT_INVALID"}
			}
		}
		finishCtx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
		err = a.Ledger.finish(finishCtx, command.ID, result)
		cancel()
		if err != nil {
			return err
		}
	}
	// If delivery fails, the durable row is resent next time without execution.
	if err = a.Client.request(ctx, "POST", "/fleet/v1/commands/"+command.ID+"/result", result, nil); err != nil {
		return err
	}
	_, err = a.Ledger.db.ExecContext(ctx, "UPDATE agent_commands SET acknowledged=1 WHERE id=?", command.ID)
	return err
}
