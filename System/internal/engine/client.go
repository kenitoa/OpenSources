// Package engine is the bounded Docker HTTP adapter. It never accepts a daemon
// URL from an end-user request, nor exposes a generic Docker proxy.
package engine

import (
	"bufio"
	"bytes"
	"context"
	"encoding/binary"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/url"
	"regexp"
	"strconv"
	"strings"
	"time"
)

const maxResponse = 16 << 20

var apiPattern = regexp.MustCompile(`^1\.[0-9]{2,3}$`)

type Error struct {
	Code      string
	Message   string
	Uncertain bool
}

func (e *Error) Error() string { return e.Message }

type Version struct {
	Version       string `json:"Version"`
	APIVersion    string `json:"ApiVersion"`
	MinAPIVersion string `json:"MinAPIVersion"`
	OS            string `json:"Os"`
	Arch          string `json:"Arch"`
}
type Client struct {
	http *http.Client
	base string
}

func New(socket string) *Client {
	// Every production call has a bounded request context. A shorter transport
	// header timeout would abandon a still-running Docker mutation prematurely.
	tr := &http.Transport{MaxIdleConns: 8, IdleConnTimeout: 30 * time.Second}
	tr.DialContext = func(ctx context.Context, _, _ string) (net.Conn, error) {
		return (&net.Dialer{Timeout: 5 * time.Second}).DialContext(ctx, "unix", socket)
	}
	return NewHTTP(&http.Client{Transport: tr, CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }}, "http://docker")
}

// NewHTTP allows a transport to be supplied for integration tests. Production
// configuration only constructs New with an explicitly configured local socket.
func NewHTTP(client *http.Client, base string) *Client {
	return &Client{http: client, base: strings.TrimRight(base, "/")}
}

func (c *Client) request(ctx context.Context, method, path string, payload any) ([]byte, error) {
	var body io.Reader
	if payload != nil {
		b, err := json.Marshal(payload)
		if err != nil {
			return nil, err
		}
		body = bytes.NewReader(b)
	}
	req, err := http.NewRequestWithContext(ctx, method, c.base+path, body)
	if err != nil {
		return nil, err
	}
	req.Header.Set("Content-Type", "application/json")
	res, err := c.http.Do(req)
	if err != nil {
		return nil, &Error{Code: "ENGINE_UNAVAILABLE", Message: "Docker Engine에 연결할 수 없습니다.", Uncertain: method != "GET"}
	}
	defer res.Body.Close()
	b, err := io.ReadAll(io.LimitReader(res.Body, maxResponse+1))
	if err != nil || len(b) > maxResponse {
		return nil, &Error{Code: "ENGINE_RESPONSE_INVALID", Message: "Engine 응답을 안전하게 읽을 수 없습니다.", Uncertain: method != "GET"}
	}
	if res.StatusCode == http.StatusNotModified && method == "POST" && (strings.HasSuffix(strings.Split(path, "?")[0], "/start") || strings.HasSuffix(strings.Split(path, "?")[0], "/stop")) {
		return []byte(`{}`), nil
	}
	if res.StatusCode < 200 || res.StatusCode >= 300 {
		code := "ENGINE_OPERATION_FAILED"
		message := "Docker 작업이 거부되었습니다."
		switch res.StatusCode {
		case 404:
			code = "RESOURCE_NOT_FOUND"
			message = "요청한 Docker 리소스가 없습니다."
		case 409:
			code = "RESOURCE_CONFLICT"
			message = "현재 리소스 상태와 충돌합니다."
		case 400:
			code = "ENGINE_INPUT_REJECTED"
			message = "Docker Engine이 입력을 거부했습니다."
		case 401, 403:
			code = "REGISTRY_AUTH_REQUIRED"
			message = "리소스 접근 권한을 확인하세요."
		}
		// Daemon error bodies may contain paths, registry credentials or other inputs.
		return nil, &Error{Code: code, Message: message, Uncertain: res.StatusCode >= 500 && method != "GET"}
	}
	return b, nil
}

func (c *Client) Version(ctx context.Context) (Version, error) {
	var v Version
	b, err := c.request(ctx, "GET", "/version", nil)
	if err != nil {
		return v, err
	}
	if json.Unmarshal(b, &v) != nil || !apiPattern.MatchString(v.APIVersion) {
		return v, &Error{Code: "ENGINE_RESPONSE_INVALID", Message: "Engine 버전 응답이 유효하지 않습니다."}
	}
	return v, nil
}

func (c *Client) versioned(ctx context.Context) (string, error) {
	v, err := c.Version(ctx)
	if err != nil {
		return "", err
	}
	max, _ := strconv.Atoi(strings.TrimPrefix(v.APIVersion, "1."))
	min := 0
	if v.MinAPIVersion != "" {
		if !apiPattern.MatchString(v.MinAPIVersion) {
			return "", &Error{Code: "API_VERSION_UNSUPPORTED", Message: "Engine API 범위를 확인할 수 없습니다."}
		}
		min, _ = strconv.Atoi(strings.TrimPrefix(v.MinAPIVersion, "1."))
	}
	const supportedMax = 52
	const supportedMin = 44
	selected := max
	if selected > supportedMax {
		selected = supportedMax
	}
	if selected < supportedMin || min > selected {
		return "", &Error{Code: "API_VERSION_UNSUPPORTED", Message: "지원하는 Engine API 범위가 겹치지 않습니다."}
	}
	return "/v1." + strconv.Itoa(selected), nil
}

func (c *Client) Read(ctx context.Context, path string) (json.RawMessage, error) {
	prefix, err := c.versioned(ctx)
	if err != nil {
		return nil, err
	}
	b, err := c.request(ctx, "GET", prefix+path, nil)
	if err != nil {
		return nil, err
	}
	if !json.Valid(b) {
		return nil, &Error{Code: "ENGINE_RESPONSE_INVALID", Message: "Engine JSON 응답이 유효하지 않습니다."}
	}
	return json.RawMessage(b), nil
}

func (c *Client) Mutate(ctx context.Context, method, path string, body any) (json.RawMessage, error) {
	prefix, err := c.versioned(ctx)
	if err != nil {
		return nil, err
	}
	b, err := c.request(ctx, method, prefix+path, body)
	if err != nil {
		return nil, err
	}
	if len(bytes.TrimSpace(b)) == 0 {
		return json.RawMessage(`{}`), nil
	}
	if !json.Valid(b) {
		return nil, &Error{Code: "ENGINE_RESPONSE_INVALID", Message: "Engine 변경 결과가 유효하지 않습니다.", Uncertain: true}
	}
	return json.RawMessage(b), nil
}

func (c *Client) Pull(ctx context.Context, image string) (json.RawMessage, error) {
	prefix, err := c.versioned(ctx)
	if err != nil {
		return nil, err
	}
	req, err := http.NewRequestWithContext(ctx, "POST", c.base+prefix+"/images/create?fromImage="+url.QueryEscape(image), nil)
	if err != nil {
		return nil, err
	}
	res, err := c.http.Do(req)
	if err != nil {
		return nil, &Error{Code: "ENGINE_UNAVAILABLE", Message: "이미지 다운로드 결과를 확인할 수 없습니다.", Uncertain: true}
	}
	defer res.Body.Close()
	if res.StatusCode < 200 || res.StatusCode >= 300 {
		return nil, &Error{Code: "IMAGE_PULL_FAILED", Message: "이미지를 다운로드할 수 없습니다. 이미지 이름과 접근 권한을 확인하세요."}
	}
	limited := &io.LimitedReader{R: res.Body, N: (64 << 20) + 1}
	scan := bufio.NewScanner(limited)
	scan.Buffer(make([]byte, 4096), 1<<20)
	events := 0
	for scan.Scan() {
		events++
		var event struct {
			Error       string `json:"error"`
			ErrorDetail struct {
				Message string `json:"message"`
			} `json:"errorDetail"`
		}
		if json.Unmarshal(scan.Bytes(), &event) != nil {
			return nil, &Error{Code: "ENGINE_RESPONSE_INVALID", Message: "다운로드 진행 응답이 유효하지 않습니다.", Uncertain: true}
		}
		if event.Error != "" || event.ErrorDetail.Message != "" {
			return nil, &Error{Code: "IMAGE_PULL_FAILED", Message: "이미지 다운로드가 실패했습니다. 이름·권한·저장 공간을 확인하세요."}
		}
	}
	if scan.Err() != nil || limited.N == 0 || events == 0 {
		return nil, &Error{Code: "OUTCOME_UNKNOWN", Message: "다운로드 연결이 끊겼습니다. 실제 이미지 상태를 확인하세요.", Uncertain: true}
	}
	result, _ := json.Marshal(map[string]string{"image": image, "status": "pulled"})
	return result, nil
}

func (c *Client) Managed(ctx context.Context, id string) (bool, error) {
	b, err := c.Read(ctx, "/containers/"+url.PathEscape(id)+"/json")
	if err != nil {
		return false, err
	}
	var inspect struct {
		Config struct {
			Labels map[string]string `json:"Labels"`
		} `json:"Config"`
	}
	if json.Unmarshal(b, &inspect) != nil {
		return false, errors.New("invalid inspect response")
	}
	// Compose owns the service lifecycle as one serialized project. Per-container
	// mutations would bypass that project fence and desynchronize desired state.
	return inspect.Config.Labels["io.dotger.managed"] == "true" && inspect.Config.Labels["io.dotger.project"] == "", nil
}

func (c *Client) Logs(ctx context.Context, id string, tail int) ([]string, error) {
	prefix, err := c.versioned(ctx)
	if err != nil {
		return nil, err
	}
	b, err := c.request(ctx, "GET", fmt.Sprintf("%s/containers/%s/logs?stdout=1&stderr=1&timestamps=1&tail=%d", prefix, url.PathEscape(id), tail), nil)
	if err != nil {
		return nil, err
	}
	var output bytes.Buffer
	for len(b) >= 8 && b[0] <= 2 && b[1] == 0 && b[2] == 0 && b[3] == 0 {
		n := int(binary.BigEndian.Uint32(b[4:8]))
		if n > len(b)-8 {
			return nil, &Error{Code: "ENGINE_RESPONSE_INVALID", Message: "로그 프레임이 잘렸습니다."}
		}
		output.Write(b[8 : 8+n])
		b = b[8+n:]
	}
	output.Write(b)
	if output.Len() > 512<<10 {
		data := output.Bytes()
		output.Reset()
		output.Write(data[len(data)-(512<<10):])
	}
	text := strings.ToValidUTF8(output.String(), "�")
	text = strings.TrimSuffix(text, "\n")
	if text == "" {
		return []string{}, nil
	}
	lines := strings.Split(text, "\n")
	if len(lines) > tail {
		lines = lines[len(lines)-tail:]
	}
	return lines, nil
}
