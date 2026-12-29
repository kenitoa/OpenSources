package backup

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
	"strconv"
	"strings"
	"time"

	"dotger.local/os/internal/engine"
)

type applicationEngine interface {
	Read(context.Context, string) (json.RawMessage, error)
	Mutate(context.Context, string, string, any) (json.RawMessage, error)
	Version(context.Context) (engine.Version, error)
}
type applicationDocker struct {
	engine applicationEngine
	dial   func(context.Context) (net.Conn, error)
}

func newApplicationDocker(socket string) *applicationDocker {
	return &applicationDocker{engine: engine.New(socket), dial: func(ctx context.Context) (net.Conn, error) {
		return (&net.Dialer{Timeout: 5 * time.Second}).DialContext(ctx, "unix", socket)
	}}
}

type applicationContainer struct {
	ID     string `json:"Id"`
	Image  string `json:"Image"`
	Config struct {
		Image       string            `json:"Image"`
		Labels      map[string]string `json:"Labels"`
		Env         []string          `json:"Env"`
		Cmd         []string          `json:"Cmd"`
		Entrypoint  []string          `json:"Entrypoint"`
		Healthcheck json.RawMessage   `json:"Healthcheck"`
	} `json:"Config"`
	State struct {
		Running    bool `json:"Running"`
		Paused     bool `json:"Paused"`
		Restarting bool `json:"Restarting"`
		OOMKilled  bool `json:"OOMKilled"`
		ExitCode   int  `json:"ExitCode"`
		Health     struct {
			Status string `json:"Status"`
		} `json:"Health"`
	} `json:"State"`
	HostConfig struct {
		Privileged     bool                       `json:"Privileged"`
		NetworkMode    string                     `json:"NetworkMode"`
		AutoRemove     bool                       `json:"AutoRemove"`
		ReadonlyRootfs bool                       `json:"ReadonlyRootfs"`
		Binds          []string                   `json:"Binds"`
		PortBindings   map[string]json.RawMessage `json:"PortBindings"`
		RestartPolicy  struct {
			Name string `json:"Name"`
		} `json:"RestartPolicy"`
	} `json:"HostConfig"`
	Mounts []struct {
		Type        string `json:"Type"`
		Name        string `json:"Name"`
		Source      string `json:"Source"`
		Destination string `json:"Destination"`
		RW          bool   `json:"RW"`
	} `json:"Mounts"`
	NetworkSettings struct {
		Networks map[string]json.RawMessage `json:"Networks"`
	} `json:"NetworkSettings"`
}

func (d *applicationDocker) inspect(ctx context.Context, id string) (applicationContainer, error) {
	var c applicationContainer
	b, e := d.engine.Read(ctx, "/containers/"+url.PathEscape(id)+"/json")
	if e != nil {
		return c, e
	}
	var witness struct {
		State *struct {
			Running   *bool
			ExitCode  *int
			OOMKilled *bool
		}
	}
	if json.Unmarshal(b, &witness) != nil || witness.State == nil || witness.State.Running == nil || witness.State.ExitCode == nil || witness.State.OOMKilled == nil || json.Unmarshal(b, &c) != nil || !containerIdentity.MatchString(c.ID) {
		return c, errors.New("APPLICATION_INSPECT_INVALID")
	}
	return c, nil
}
func (d *applicationDocker) mutate(ctx context.Context, method, path string, payload any) (json.RawMessage, error) {
	b, e := d.engine.Mutate(ctx, method, path, payload)
	if e != nil {
		return nil, errors.New("APPLICATION_ENGINE_OPERATION_FAILED")
	}
	return b, nil
}
func (d *applicationDocker) stop(ctx context.Context, id string, clean bool) error {
	if _, e := d.mutate(ctx, "POST", "/containers/"+url.PathEscape(id)+"/stop?t=30", nil); e != nil {
		return e
	}
	c, e := d.inspect(ctx, id)
	if e != nil {
		return errors.New("APPLICATION_STOP_OUTCOME_UNKNOWN")
	}
	if c.State.Running || c.State.Restarting || c.State.Paused || c.State.OOMKilled || (clean && c.State.ExitCode != 0) {
		return errors.New("APPLICATION_CLEAN_STOP_NOT_ESTABLISHED")
	}
	return nil
}
func (d *applicationDocker) start(ctx context.Context, id string) error {
	_, e := d.mutate(ctx, "POST", "/containers/"+url.PathEscape(id)+"/start", nil)
	return e
}

// exec uses Docker's attached stream directly. No shell, host subprocess,
// inherited environment, password argv, or stderr contents cross this boundary.
func (d *applicationDocker) exec(ctx context.Context, container string, argv, env []string, input io.Reader, output io.Writer) error {
	body := map[string]any{"AttachStdin": input != nil, "AttachStdout": true, "AttachStderr": true, "Tty": false, "Cmd": argv, "Env": env, "Privileged": false}
	b, e := d.mutate(ctx, "POST", "/containers/"+url.PathEscape(container)+"/exec", body)
	if e != nil {
		return e
	}
	var created struct {
		ID string `json:"Id"`
	}
	if json.Unmarshal(b, &created) != nil || !containerIdentity.MatchString(created.ID) {
		return errors.New("APPLICATION_EXEC_ID_INVALID")
	}
	v, e := d.engine.Version(ctx)
	if e != nil {
		return errors.New("APPLICATION_ENGINE_VERSION_INVALID")
	}
	minor, e := strconv.Atoi(strings.TrimPrefix(v.APIVersion, "1."))
	if e != nil || !strings.HasPrefix(v.APIVersion, "1.") || minor < 44 {
		return errors.New("APPLICATION_ENGINE_VERSION_UNSUPPORTED")
	}
	if minor > 52 {
		minor = 52
	}
	conn, e := d.dial(ctx)
	if e != nil {
		return errors.New("APPLICATION_EXEC_CONNECT_FAILED")
	}
	defer conn.Close()
	if deadline, ok := ctx.Deadline(); ok {
		_ = conn.SetDeadline(deadline)
	}
	closed := make(chan struct{})
	defer close(closed)
	go func() {
		select {
		case <-ctx.Done():
			_ = conn.Close()
		case <-closed:
		}
	}()
	start := []byte(`{"Detach":false,"Tty":false}`)
	req, e := http.NewRequestWithContext(ctx, "POST", fmt.Sprintf("http://docker/v1.%d/exec/%s/start", minor, created.ID), bytes.NewReader(start))
	if e != nil {
		return errors.New("APPLICATION_EXEC_REQUEST_INVALID")
	}
	req.Header.Set("Content-Type", "application/json")
	req.Header.Set("Connection", "Upgrade")
	req.Header.Set("Upgrade", "tcp")
	if e = req.Write(conn); e != nil {
		return errors.New("APPLICATION_EXEC_START_UNKNOWN")
	}
	r := bufio.NewReader(conn)
	res, e := http.ReadResponse(r, req)
	if e != nil {
		return errors.New("APPLICATION_EXEC_START_UNKNOWN")
	}
	if res.StatusCode != http.StatusSwitchingProtocols {
		res.Body.Close()
		return errors.New("APPLICATION_EXEC_UPGRADE_REQUIRED")
	}
	writeDone := make(chan error, 1)
	go func() {
		var e error
		if input != nil {
			_, e = io.Copy(conn, input)
		}
		if c, ok := conn.(interface{ CloseWrite() error }); ok {
			if ce := c.CloseWrite(); e == nil {
				e = ce
			}
		} else if input != nil && e == nil {
			e = errors.New("half-close unsupported")
		}
		writeDone <- e
	}()
	if output == nil {
		output = io.Discard
	}
	var header [8]byte
	var total int64
	for {
		_, e = io.ReadFull(r, header[:])
		if e == io.EOF {
			e = nil
			break
		}
		if e != nil {
			break
		}
		n := int64(binary.BigEndian.Uint32(header[4:]))
		if (header[0] != 1 && header[0] != 2) || header[1] != 0 || header[2] != 0 || header[3] != 0 || n > 32<<20 {
			e = errors.New("frame invalid")
			break
		}
		total += n
		if total > 1<<40 {
			e = errors.New("stream too large")
			break
		}
		w := io.Writer(io.Discard)
		if header[0] == 1 {
			w = output
		}
		_, e = io.CopyN(w, r, n)
		if e != nil {
			break
		}
	}
	if e != nil {
		_ = conn.Close()
		return errors.New("APPLICATION_EXEC_STREAM_FAILED")
	}
	if e = <-writeDone; e != nil {
		return errors.New("APPLICATION_EXEC_INPUT_FAILED")
	}
	b, e = d.engine.Read(ctx, "/exec/"+created.ID+"/json")
	if e != nil {
		return errors.New("APPLICATION_EXEC_OUTCOME_UNKNOWN")
	}
	var done struct {
		ID       string `json:"ID"`
		Running  *bool  `json:"Running"`
		ExitCode *int   `json:"ExitCode"`
	}
	if json.Unmarshal(b, &done) != nil || done.ID != created.ID || done.Running == nil || done.ExitCode == nil || *done.Running || *done.ExitCode != 0 {
		return errors.New("APPLICATION_DATABASE_COMMAND_FAILED")
	}
	return nil
}

func applicationDBCommand(s ApplicationService, operation, query string) ([]string, []string, error) {
	d := s.Database
	if d == nil {
		return nil, nil, errors.New("APPLICATION_DATABASE_REQUIRED")
	}
	if d.Kind == "postgresql" {
		env := []string{"PGPASSFILE=" + d.CredentialFile, "PGCONNECT_TIMEOUT=5"}
		base := []string{"--no-password", "--username=" + d.Username, "--dbname=" + d.Database}
		switch operation {
		case "dump":
			return append([]string{"pg_dump", "--format=custom", "--no-owner", "--no-privileges"}, base...), env, nil
		case "restore":
			return append([]string{"pg_restore", "--clean", "--if-exists", "--no-owner", "--no-privileges", "--exit-on-error"}, base...), env, nil
		case "query":
			return append(append([]string{"psql", "--quiet", "--no-psqlrc", "--tuples-only", "--no-align", "--set=ON_ERROR_STOP=1"}, base...), "--command=BEGIN READ ONLY; "+query+"; COMMIT;"), env, nil
		}
	}
	if d.Kind == "mysql" {
		base := []string{"--defaults-extra-file=" + d.CredentialFile, "--protocol=socket", "--user=" + d.Username}
		switch operation {
		case "dump":
			return append(append([]string{"mysqldump"}, base...), "--single-transaction", "--skip-lock-tables", "--no-tablespaces", "--set-gtid-purged=OFF", "--routines", "--events", "--triggers", "--hex-blob", "--databases", d.Database), nil, nil
		case "restore":
			return append(append([]string{"mysql"}, base...), "--binary-mode=1", d.Database), nil, nil
		case "query":
			return append(append([]string{"mysql"}, base...), "--batch", "--skip-column-names", d.Database, "--execute=START TRANSACTION READ ONLY; "+query+"; COMMIT;"), nil, nil
		}
	}
	return nil, nil, errors.New("APPLICATION_DATABASE_OPERATION_INVALID")
}
