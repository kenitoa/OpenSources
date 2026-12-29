package hostd

import (
	"bytes"
	"dotger.local/os/internal/domain"
	"encoding/json"
	"errors"
	"io"
	"math"
	"regexp"
	"strconv"
	"strings"

	"dotger.local/os/internal/compose"
)

var namePattern = regexp.MustCompile(`^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,63}$`)
var idPattern = regexp.MustCompile(`^[a-f0-9]{12,64}$`)
var jobPattern = regexp.MustCompile(`^[a-zA-Z0-9_-]{8,128}$`)
var imagePattern = regexp.MustCompile(`^[a-zA-Z0-9][a-zA-Z0-9._/@:+-]{0,255}$`)

type Operation struct {
	JobID      string          `json:"jobId"`
	Fence      int64           `json:"fence"`
	Operation  string          `json:"operation"`
	TargetID   string          `json:"targetId,omitempty"`
	Parameters json.RawMessage `json:"parameters"`
}
type Port struct {
	HostIP        string `json:"hostIp,omitempty"`
	HostPort      int    `json:"hostPort"`
	ContainerPort int    `json:"containerPort"`
	Protocol      string `json:"protocol"`
}
type CreateContainer struct {
	Name           string   `json:"name"`
	Image          string   `json:"image"`
	Command        []string `json:"command,omitempty"`
	Ports          []Port   `json:"ports,omitempty"`
	MemoryMiB      int64    `json:"memoryMiB"`
	CPUs           float64  `json:"cpus"`
	ReadonlyRootfs bool     `json:"readonlyRootfs"`
	RestartPolicy  string   `json:"restartPolicy,omitempty"`
	PidsLimit      int64    `json:"pidsLimit,omitempty"`
}
type PullImage struct {
	Image string `json:"image"`
}
type CreateVolume struct {
	Name string `json:"name"`
}
type CreateNetwork struct {
	Name     string `json:"name"`
	Internal bool   `json:"internal"`
}
type Policy struct {
	PublishIP    string
	Registries   map[string]bool
	MaxMemoryMiB int64
	MaxCPUs      float64
}

func StrictJSON(b []byte, out any) error {
	dec := json.NewDecoder(bytes.NewReader(b))
	dec.DisallowUnknownFields()
	if err := dec.Decode(out); err != nil {
		return errors.New("요청 필드 또는 형식이 유효하지 않습니다.")
	}
	if err := dec.Decode(new(any)); err != io.EOF {
		return errors.New("하나의 JSON 객체가 필요합니다.")
	}
	return nil
}
func (p Policy) imageAllowed(image string) bool {
	if !imagePattern.MatchString(image) || strings.Contains(image, "..") {
		return false
	}
	first, _, slash := strings.Cut(image, "/")
	registry := "docker.io"
	if slash && (strings.ContainsAny(first, ".:") || first == "localhost") {
		registry = strings.ToLower(first)
	}
	return p.Registries[registry]
}

func (p Policy) Validate(op Operation) (any, string, error) {
	if !jobPattern.MatchString(op.JobID) || op.Fence < 1 {
		return nil, "", errors.New("작업 ID와 실행 세대가 필요합니다.")
	}
	switch op.Operation {
	case "compose.apply", "compose.stop":
		var v compose.Operation
		if err := StrictJSON(op.Parameters, &v); err != nil {
			return nil, "", err
		}
		if !compose.ProjectID.MatchString(v.ProjectID) || v.ProjectID != op.TargetID {
			return nil, "", errors.New("Compose project identity mismatch")
		}
		if _, err := compose.ParseWithPublishIP(v.Definition, p.Registries, p.MaxMemoryMiB, p.MaxCPUs, p.PublishIP); err != nil {
			return nil, "", err
		}
		return v, "compose:" + v.ProjectID, nil
	case "container.start", "container.stop", "container.restart", "container.remove":
		if !idPattern.MatchString(op.TargetID) {
			return nil, "", errors.New("고정된 컨테이너 ID가 필요합니다.")
		}
		if len(op.Parameters) > 0 && string(op.Parameters) != "null" {
			var empty struct{}
			if err := StrictJSON(op.Parameters, &empty); err != nil {
				return nil, "", err
			}
		}
		return nil, "container:" + op.TargetID, nil
	case "container.create":
		var v CreateContainer
		if err := StrictJSON(op.Parameters, &v); err != nil {
			return nil, "", err
		}
		if !namePattern.MatchString(v.Name) || compose.ReservedName(v.Name) || !p.imageAllowed(v.Image) {
			return nil, "", errors.New("이름 또는 허용된 레지스트리의 이미지 이름을 확인하세요.")
		}
		if v.MemoryMiB < 16 || v.MemoryMiB > p.MaxMemoryMiB || v.CPUs < 0.1 || v.CPUs > p.MaxCPUs || math.IsNaN(v.CPUs) || math.IsInf(v.CPUs, 0) {
			return nil, "", errors.New("메모리와 CPU를 허용 범위로 지정하세요.")
		}
		if !domain.ValidContainerLimits(v.RestartPolicy, v.PidsLimit) {
			return nil, "", errors.New("재시작 정책과 프로세스 제한을 확인하세요.")
		}
		if len(v.Command) > 64 || len(v.Ports) > 16 {
			return nil, "", errors.New("명령 인자 또는 포트 수가 너무 많습니다.")
		}
		for _, s := range v.Command {
			if len(s) > 4096 || strings.ContainsRune(s, 0) {
				return nil, "", errors.New("명령 인자가 유효하지 않습니다.")
			}
		}
		used := map[string]bool{}
		for _, port := range v.Ports {
			if !domain.AllowedPublishIP(port.HostIP, p.PublishIP) {
				return nil, "", errors.New("허용되지 않은 포트 게시 주소입니다.")
			}
			if port.HostPort < 1024 || port.HostPort > 65535 || port.ContainerPort < 1 || port.ContainerPort > 65535 || (port.Protocol != "tcp" && port.Protocol != "udp") {
				return nil, "", errors.New("포트와 프로토콜을 확인하세요. 기본 프로필은 1024 이상 호스트 포트를 사용합니다.")
			}
			key := strconv.Itoa(port.HostPort) + port.Protocol
			if used[key] {
				return nil, "", errors.New("중복 호스트 포트입니다.")
			}
			used[key] = true
		}
		return v, "container-name:" + v.Name, nil
	case "image.pull":
		var v PullImage
		if err := StrictJSON(op.Parameters, &v); err != nil {
			return nil, "", err
		}
		if !p.imageAllowed(v.Image) {
			return nil, "", errors.New("허용된 레지스트리의 이미지 이름이 필요합니다.")
		}
		return v, "image:" + v.Image, nil
	case "volume.create":
		var v CreateVolume
		if err := StrictJSON(op.Parameters, &v); err != nil {
			return nil, "", err
		}
		if !namePattern.MatchString(v.Name) || compose.ReservedName(v.Name) {
			return nil, "", errors.New("볼륨 이름이 유효하지 않습니다.")
		}
		return v, "volume:" + v.Name, nil
	case "network.create":
		var v CreateNetwork
		if err := StrictJSON(op.Parameters, &v); err != nil {
			return nil, "", err
		}
		if !namePattern.MatchString(v.Name) || compose.ReservedName(v.Name) || v.Name == "host" || v.Name == "bridge" || v.Name == "none" {
			return nil, "", errors.New("예약되지 않은 네트워크 이름이 필요합니다.")
		}
		return v, "network:" + v.Name, nil
	default:
		return nil, "", errors.New("이 호스트 서비스에서 지원하지 않는 작업입니다.")
	}
}
