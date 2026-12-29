package control

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/url"
	"strings"
	"time"
)

type BrokerError struct {
	Code      string
	Uncertain bool
}

func (e *BrokerError) Error() string { return "host broker: " + e.Code }

type Broker struct {
	endpoint, token string
	http            *http.Client
}

func NewBroker(endpoint, token string) (*Broker, error) {
	b := &Broker{token: token}
	// Operation response headers may arrive only after Docker has finished.
	// Request contexts and the total client timeout own that budget; a separate
	// header timer must not turn a completed long mutation into an unknown result.
	transport := &http.Transport{Proxy: nil, DialContext: (&net.Dialer{Timeout: 5 * time.Second}).DialContext, MaxIdleConns: 8, IdleConnTimeout: 30 * time.Second}
	if strings.HasPrefix(endpoint, "unix://") {
		socket := strings.TrimPrefix(endpoint, "unix://")
		if socket == "" {
			return nil, errors.New("empty broker socket")
		}
		transport.DialContext = func(ctx context.Context, _, _ string) (net.Conn, error) {
			return (&net.Dialer{Timeout: 5 * time.Second}).DialContext(ctx, "unix", socket)
		}
		b.endpoint = "http://hostd"
	} else {
		u, err := url.Parse(endpoint)
		if err != nil || u.Scheme != "http" || u.User != nil || u.RawQuery != "" || u.Fragment != "" || u.Path != "" {
			return nil, errors.New("broker must be a unix socket or development loopback HTTP origin")
		}
		ip := net.ParseIP(u.Hostname())
		if (ip == nil || !ip.IsLoopback()) && u.Hostname() != "localhost" {
			return nil, errors.New("TCP broker is restricted to loopback")
		}
		b.endpoint = strings.TrimSuffix(endpoint, "/")
		if token == "" {
			return nil, errors.New("development TCP broker requires a token")
		}
	}
	b.http = &http.Client{Transport: transport, Timeout: 4 * time.Minute, CheckRedirect: func(_ *http.Request, _ []*http.Request) error { return http.ErrUseLastResponse }}
	return b, nil
}

func (b *Broker) request(ctx context.Context, method, path string, input, output any) error {
	if method == http.MethodGet {
		var cancel context.CancelFunc
		ctx, cancel = context.WithTimeout(ctx, 10*time.Second)
		defer cancel()
	}
	var body io.Reader
	if input != nil {
		raw, err := json.Marshal(input)
		if err != nil {
			return err
		}
		body = bytes.NewReader(raw)
	}
	req, err := http.NewRequestWithContext(ctx, method, b.endpoint+path, body)
	if err != nil {
		return err
	}
	req.Header.Set("Authorization", "Bearer "+b.token)
	req.Header.Set("Accept", "application/json")
	if input != nil {
		req.Header.Set("Content-Type", "application/json")
	}
	resp, err := b.http.Do(req)
	if err != nil {
		return &BrokerError{Code: "BROKER_UNAVAILABLE", Uncertain: method == http.MethodPost}
	}
	defer resp.Body.Close()
	var envelope struct {
		Data  json.RawMessage `json:"data"`
		Error *struct {
			Code string `json:"code"`
		} `json:"error"`
	}
	responseBody, readErr := io.ReadAll(io.LimitReader(resp.Body, (8<<20)+1))
	if readErr != nil || len(responseBody) > 8<<20 {
		return &BrokerError{Code: "BROKER_INVALID_RESPONSE", Uncertain: method == http.MethodPost}
	}
	if err = json.Unmarshal(responseBody, &envelope); err != nil {
		return &BrokerError{Code: "BROKER_INVALID_RESPONSE", Uncertain: method == http.MethodPost}
	}
	if envelope.Error != nil {
		code := safeBrokerCode(envelope.Error.Code)
		return &BrokerError{Code: code, Uncertain: code == "OUTCOME_UNKNOWN" || code == "OPERATION_IN_PROGRESS"}
	}
	if resp.StatusCode < 200 || resp.StatusCode >= 300 {
		return &BrokerError{Code: "BROKER_REJECTED", Uncertain: method == http.MethodPost && resp.StatusCode >= 500}
	}
	if len(envelope.Data) == 0 || bytes.Equal(bytes.TrimSpace(envelope.Data), []byte("null")) {
		return &BrokerError{Code: "BROKER_INVALID_RESPONSE", Uncertain: method == http.MethodPost}
	}
	if output != nil {
		if err = json.Unmarshal(envelope.Data, output); err != nil {
			return &BrokerError{Code: "BROKER_INVALID_RESPONSE", Uncertain: method == http.MethodPost}
		}
	}
	return nil
}

func safeBrokerCode(code string) string {
	if len(code) == 0 || len(code) > 80 {
		return "BROKER_REJECTED"
	}
	for _, ch := range code {
		if (ch < 'A' || ch > 'Z') && ch != '_' && (ch < '0' || ch > '9') {
			return "BROKER_REJECTED"
		}
	}
	return code
}

type EngineStatus struct {
	ComposeEnabled *bool  `json:"composeEnabled,omitempty"`
	PublishIP      string `json:"publishIp,omitempty"`
	Connected      bool   `json:"connected"`
	Version        string `json:"version"`
	APIVersion     string `json:"apiVersion"`
	ErrorCode      string `json:"errorCode,omitempty"`
}
type Container struct {
	ID      string   `json:"id"`
	Names   []string `json:"names"`
	Image   string   `json:"image"`
	State   string   `json:"state"`
	Status  string   `json:"status"`
	Created int64    `json:"created"`
	Ports   []Port   `json:"ports"`
	Managed bool     `json:"managed"`
}
type Port struct {
	PrivatePort int    `json:"privatePort"`
	PublicPort  int    `json:"publicPort,omitempty"`
	Type        string `json:"type"`
	IP          string `json:"ip,omitempty"`
}
type Image struct {
	ID      string   `json:"id"`
	Tags    []string `json:"tags"`
	Size    int64    `json:"size"`
	Created int64    `json:"created"`
}
type Volume struct {
	Name       string `json:"name"`
	Driver     string `json:"driver"`
	Mountpoint string `json:"mountpoint"`
	Scope      string `json:"scope"`
}
type Network struct {
	ID       string `json:"id"`
	Name     string `json:"name"`
	Driver   string `json:"driver"`
	Scope    string `json:"scope"`
	Internal bool   `json:"internal"`
}

func (b *Broker) Status(ctx context.Context) (EngineStatus, error) {
	var status EngineStatus
	err := b.request(ctx, "GET", "/v1/status", nil, &status)
	if err != nil {
		status.ErrorCode = "BROKER_UNAVAILABLE"
	}
	return status, err
}
func (b *Broker) Containers(ctx context.Context) ([]Container, error) {
	var raw []struct {
		ID                   string `json:"Id"`
		Names                []string
		Image, State, Status string
		Created              int64
		Ports                []Port
		Labels               map[string]string
	}
	if err := b.request(ctx, "GET", "/v1/containers", nil, &raw); err != nil {
		return nil, err
	}
	out := make([]Container, 0, len(raw))
	for _, r := range raw {
		ports := r.Ports
		if ports == nil {
			ports = []Port{}
		}
		names := r.Names
		if names == nil {
			names = []string{}
		}
		out = append(out, Container{ID: r.ID, Names: names, Image: r.Image, State: r.State, Status: r.Status, Created: r.Created, Ports: ports, Managed: r.Labels["io.dotger.managed"] == "true"})
	}
	return out, nil
}
func (b *Broker) Images(ctx context.Context) ([]Image, error) {
	var raw []struct {
		ID            string `json:"Id"`
		RepoTags      []string
		Size, Created int64
	}
	if err := b.request(ctx, "GET", "/v1/images", nil, &raw); err != nil {
		return nil, err
	}
	out := make([]Image, 0, len(raw))
	for _, r := range raw {
		tags := r.RepoTags
		if tags == nil {
			tags = []string{}
		}
		out = append(out, Image{ID: r.ID, Tags: tags, Size: r.Size, Created: r.Created})
	}
	return out, nil
}
func (b *Broker) Volumes(ctx context.Context) ([]Volume, error) {
	var raw struct {
		Volumes []Volume
	}
	if err := b.request(ctx, "GET", "/v1/volumes", nil, &raw); err != nil {
		return nil, err
	}
	if raw.Volumes == nil {
		return []Volume{}, nil
	}
	return raw.Volumes, nil
}
func (b *Broker) Networks(ctx context.Context) ([]Network, error) {
	var raw []Network
	if err := b.request(ctx, "GET", "/v1/networks", nil, &raw); err != nil {
		return nil, err
	}
	if raw == nil {
		return []Network{}, nil
	}
	return raw, nil
}
func (b *Broker) Logs(ctx context.Context, id string, tail int) ([]string, error) {
	var raw struct {
		Lines []string `json:"lines"`
	}
	err := b.request(ctx, "GET", fmt.Sprintf("/v1/containers/%s/logs?tail=%d", url.PathEscape(id), tail), nil, &raw)
	if raw.Lines == nil {
		raw.Lines = []string{}
	}
	return raw.Lines, err
}
func (b *Broker) Operate(ctx context.Context, id string, fence int64, operation, target string, parameters json.RawMessage) error {
	return b.request(ctx, "POST", "/v1/operations", struct {
		JobID      string          `json:"jobId"`
		Fence      int64           `json:"fence"`
		Operation  string          `json:"operation"`
		TargetID   string          `json:"targetId"`
		Parameters json.RawMessage `json:"parameters"`
	}{id, fence, operation, target, parameters}, nil)
}
