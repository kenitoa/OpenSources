// Package operations is the unprivileged control-plane adapter for the two
// fixed root services. It cannot choose a device, command, URL or socket path.
package operations

import (
	"bufio"
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"io"
	"net"
	"regexp"
	"time"

	"dotger.local/os/internal/security"
)

var ErrUnavailable = errors.New("protected operation service unavailable")

type Rejected struct{ Code string }

func (e *Rejected) Error() string { return e.Code }

type Service interface {
	Call(context.Context, string, map[string]string) (json.RawMessage, error)
}

type Client struct{ socket string }

func Updater() *Client  { return &Client{socket: "/run/dotger-updater/control.sock"} }
func Recovery() *Client { return &Client{socket: "/run/dotger-recovery/control.sock"} }

var codePattern = regexp.MustCompile(`^[A-Z][A-Z0-9_]{0,79}$`)

func (c *Client) Call(ctx context.Context, operation string, parameters map[string]string) (json.RawMessage, error) {
	typed := make(map[string]any, len(parameters))
	for key, value := range parameters {
		typed[key] = value
	}
	return c.CallTyped(ctx, operation, typed)
}

// CallTyped retains the fixed root peer boundary while supporting bounded
// integer generations in the fleet delegation protocol.
func (c *Client) CallTyped(ctx context.Context, operation string, parameters map[string]any) (json.RawMessage, error) {
	if c.socket != "/run/dotger-updater/control.sock" && c.socket != "/run/dotger-recovery/control.sock" {
		return nil, ErrUnavailable
	}
	ctx, cancel := context.WithTimeout(ctx, 15*time.Second)
	defer cancel()
	conn, err := (&net.Dialer{Timeout: 3 * time.Second}).DialContext(ctx, "unix", c.socket)
	if err != nil {
		return nil, ErrUnavailable
	}
	defer conn.Close()
	if err = verifyPeer(conn); err != nil {
		return nil, ErrUnavailable
	}
	deadline, _ := ctx.Deadline()
	if err = conn.SetDeadline(deadline); err != nil {
		return nil, ErrUnavailable
	}
	requestID := security.ID()
	raw, err := json.Marshal(struct {
		SchemaVersion int            `json:"schemaVersion"`
		RequestID     string         `json:"requestId"`
		Operation     string         `json:"operation"`
		Parameters    map[string]any `json:"parameters"`
	}{1, requestID, operation, parameters})
	if err != nil || len(raw) > 16383 {
		return nil, ErrUnavailable
	}
	if _, err = io.Copy(conn, bytes.NewReader(append(raw, '\n'))); err != nil {
		return nil, ErrUnavailable
	}
	return readResponse(conn, requestID)
}

func readResponse(reader io.Reader, requestID string) (json.RawMessage, error) {
	line, err := bufio.NewReader(io.LimitReader(reader, (1<<20)+1)).ReadBytes('\n')
	if err != nil || len(line) > 1<<20 {
		return nil, ErrUnavailable
	}
	var response struct {
		Data  json.RawMessage `json:"data"`
		Error *struct {
			Code    string `json:"code"`
			Message string `json:"message"`
		} `json:"error"`
		Meta struct {
			RequestID string `json:"requestId"`
		} `json:"meta"`
	}
	decoder := json.NewDecoder(bytes.NewReader(line))
	decoder.DisallowUnknownFields()
	if decoder.Decode(&response) != nil || decoder.Decode(new(any)) != io.EOF || response.Meta.RequestID != requestID {
		return nil, ErrUnavailable
	}
	if response.Error != nil {
		if !codePattern.MatchString(response.Error.Code) {
			return nil, ErrUnavailable
		}
		return nil, &Rejected{Code: response.Error.Code}
	}
	if len(response.Data) == 0 || !json.Valid(response.Data) {
		return nil, ErrUnavailable
	}
	return response.Data, nil
}
