// Package yamlimport is the unprivileged YAML boundary. Only the canonical
// Compose JSON profile is sent to the encrypted queue and the host service.
package yamlimport

import (
	"encoding/json"
	"regexp"
	"strconv"
	"strings"
	"unicode/utf8"

	"dotger.local/os/internal/compose"
	"go.yaml.in/yaml/v4"
	"go.yaml.in/yaml/v4/plugin/loaderlimits"
)

var (
	badYAML       = &compose.PolicyError{Code: "COMPOSE_YAML", Message: "Provide one bounded UTF-8 YAML mapping without anchors, aliases or tags"}
	duplicate     = &compose.PolicyError{Code: "COMPOSE_DUPLICATE", Message: "Duplicate YAML key"}
	secret        = &compose.PolicyError{Code: "COMPOSE_SECRET", Message: "Credentials and external secret sources are not supported"}
	invalidMemory = &compose.PolicyError{Code: "COMPOSE_YAML_MEMORY", Message: "Specify one memory limit in whole MiB"}
	invalidPort   = &compose.PolicyError{Code: "COMPOSE_PORT", Message: "Use an explicit published port and container target"}
	invalidVolume = &compose.PolicyError{Code: "COMPOSE_VOLUME", Message: "Use a declared named volume"}
	invalidEnv    = &compose.PolicyError{Code: "COMPOSE_ENVIRONMENT", Message: "Use explicit environment values"}
	unsupported   = &compose.PolicyError{Code: "COMPOSE_FORMAT", Message: "Unsupported Compose option or value"}
	memory        = regexp.MustCompile(`(?i)^([1-9][0-9]{0,12})(b|kb?|mb?|gb?)?$`)
	shortPort     = regexp.MustCompile(`^(?:([0-9.]+):)?([1-9][0-9]{0,4}):([1-9][0-9]{0,4})(?:/(tcp|udp))?$`)
	decimal       = regexp.MustCompile(`^(0|[1-9][0-9]*)(\.[0-9]+)?$`)
	sensitiveKey  = regexp.MustCompile(`(?i)(^|[_-])(password|passwd|passphrase|secret|token|private[_-]?key|api[_-]?key|access[_-]?key|credentials?)([_-]|$)`)
	credential    = regexp.MustCompile(`(?i)(://[^/\s:@]+:[^/\s@]+@|-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----|^bearer[ ]+)`)
)

// Normalize converts only supported shorthand. Unknown fields remain in the
// output for compose.ParseWithPublishIP to reject. No YAML is passed to Docker.
func Normalize(raw []byte) ([]byte, error) {
	if len(raw) == 0 || len(raw) > compose.MaxDefinitionBytes {
		return nil, compose.ErrDefinitionSize
	}
	if !utf8.Valid(raw) {
		return nil, badYAML
	}
	var document yaml.Node
	limits := loaderlimits.New(loaderlimits.DepthValue(12), loaderlimits.AliasValue(0))
	if err := yaml.Load(raw, &document, yaml.WithPlugin(limits)); err != nil || len(document.Content) != 1 {
		return nil, badYAML
	}
	value, err := read(document.Content[0])
	if err != nil {
		return nil, err
	}
	root, ok := value.(map[string]any)
	if !ok {
		return nil, badYAML
	}
	if hasSecrets(root) {
		return nil, secret
	}
	if volumes, ok := root["volumes"].(map[string]any); ok {
		for name, value := range volumes {
			// An empty declaration ("data:") is the default named volume.
			if value == nil {
				volumes[name] = struct{}{}
			}
		}
	}
	services, ok := root["services"].(map[string]any)
	if !ok || len(services) == 0 || len(services) > 16 {
		return nil, &compose.PolicyError{Code: "COMPOSE_COUNTS", Message: "Use 1-16 services"}
	}
	for _, value := range services {
		service, ok := value.(map[string]any)
		if !ok {
			return nil, unsupported
		}
		if err := normalizeService(service); err != nil {
			return nil, err
		}
	}
	return json.Marshal(root)
}

// Inspect the node tree directly so keys cannot merge, aliases cannot expand,
// and numeric-looking identifiers are never silently coerced.
func read(n *yaml.Node) (any, error) {
	if n.Anchor != "" || n.Kind == yaml.AliasNode || n.Style&yaml.TaggedStyle != 0 {
		return nil, badYAML
	}
	switch n.Kind {
	case yaml.MappingNode:
		if len(n.Content) > 128 {
			return nil, badYAML
		}
		values := make(map[string]any, len(n.Content)/2)
		for i := 0; i < len(n.Content); i += 2 {
			key := n.Content[i]
			if key.Kind != yaml.ScalarNode || key.ShortTag() != "!!str" || key.Anchor != "" ||
				key.Style&yaml.TaggedStyle != 0 || key.Value == "<<" || len(key.Value) > 128 {
				return nil, badYAML
			}
			if _, found := values[key.Value]; found {
				return nil, duplicate
			}
			value, err := read(n.Content[i+1])
			if err != nil {
				return nil, err
			}
			values[key.Value] = value
		}
		return values, nil
	case yaml.SequenceNode:
		if len(n.Content) > 64 {
			return nil, badYAML
		}
		values := make([]any, len(n.Content))
		for i, item := range n.Content {
			value, err := read(item)
			if err != nil {
				return nil, err
			}
			values[i] = value
		}
		return values, nil
	case yaml.ScalarNode:
		switch n.ShortTag() {
		case "!!str":
			if credential.MatchString(n.Value) {
				return nil, secret
			}
			return n.Value, nil
		case "!!int", "!!float":
			if decimal.MatchString(n.Value) {
				return json.Number(n.Value), nil
			}
		case "!!bool":
			return strings.EqualFold(n.Value, "true"), nil
		case "!!null":
			return nil, nil
		}
	}
	return nil, badYAML
}

func hasSecrets(fields map[string]any) bool {
	for _, field := range []string{"secrets", "configs", "env_file"} {
		if _, exists := fields[field]; exists {
			return true
		}
	}
	return false
}

func normalizeService(service map[string]any) error {
	if hasSecrets(service) {
		return secret
	}
	if restart, exists := service["restart"]; exists {
		if restart != "unless-stopped" {
			return unsupported
		}
		// The trusted renderer enforces this exact policy on every service.
		delete(service, "restart")
	}
	if limit, exists := service["mem_limit"]; exists {
		if _, conflict := service["x-dotger-memory-mib"]; conflict {
			return invalidMemory
		}
		mib, err := memoryMiB(limit)
		if err != nil {
			return err
		}
		service["x-dotger-memory-mib"] = mib
		delete(service, "mem_limit")
	}
	if cpu, ok := service["cpus"].(string); ok {
		if !decimal.MatchString(cpu) {
			return unsupported
		}
		service["cpus"] = json.Number(cpu)
	}
	if command, ok := service["command"].([]any); ok {
		if len(command) == 0 {
			return unsupported
		}
		for _, item := range command {
			arg, ok := item.(string)
			if !ok {
				return unsupported
			}
			key, _, assigned := strings.Cut(arg, "=")
			if (assigned || strings.HasPrefix(key, "-")) && sensitiveKey.MatchString(key) {
				return secret
			}
		}
	}
	if env, exists := service["environment"]; exists {
		values, err := environment(env)
		if err != nil {
			return err
		}
		service["environment"] = values
	}
	if ports, ok := service["ports"].([]any); ok {
		for i, item := range ports {
			p, err := port(item)
			if err != nil {
				return err
			}
			ports[i] = p
		}
	}
	if mounts, ok := service["volumes"].([]any); ok {
		for i, item := range mounts {
			m, err := mount(item)
			if err != nil {
				return err
			}
			mounts[i] = m
		}
	}
	return nil
}

func memoryMiB(limit any) (int64, error) {
	var text string
	switch v := limit.(type) {
	case string:
		text = v
	case json.Number:
		text = v.String()
	}
	match := memory.FindStringSubmatch(text)
	if match == nil {
		return 0, invalidMemory
	}
	n, err := strconv.ParseInt(match[1], 10, 64)
	if err != nil {
		return 0, invalidMemory
	}
	divisor := int64(1024 * 1024)
	switch strings.ToLower(match[2]) {
	case "k", "kb":
		divisor = 1024
	case "m", "mb":
		divisor = 1
	case "g", "gb":
		divisor, n = 1, n*1024
	}
	if n%divisor != 0 {
		return 0, invalidMemory
	}
	return n / divisor, nil
}

func environment(raw any) (map[string]string, error) {
	values := map[string]string{}
	switch fields := raw.(type) {
	case map[string]any:
		for key, value := range fields {
			if sensitiveKey.MatchString(key) {
				return nil, secret
			}
			switch v := value.(type) {
			case string:
				values[key] = v
			case json.Number:
				values[key] = v.String()
			case bool:
				values[key] = strconv.FormatBool(v)
			default:
				return nil, invalidEnv
			}
		}
	case []any:
		for _, item := range fields {
			pair, ok := item.(string)
			key, value, explicit := strings.Cut(pair, "=")
			if !ok || !explicit {
				return nil, invalidEnv
			}
			if sensitiveKey.MatchString(key) {
				return nil, secret
			}
			if _, found := values[key]; found {
				return nil, duplicate
			}
			values[key] = value
		}
	default:
		return nil, invalidEnv
	}
	return values, nil
}

func port(raw any) (map[string]any, error) {
	p, ok := raw.(map[string]any)
	if !ok {
		text, ok := raw.(string)
		match := shortPort.FindStringSubmatch(text)
		if !ok || match == nil {
			return nil, invalidPort
		}
		p = map[string]any{"published": match[2], "target": match[3]}
		if match[1] != "" {
			p["host_ip"] = match[1]
		}
		if match[4] != "" {
			p["protocol"] = match[4]
		}
	}
	if _, has := p["protocol"]; !has {
		p["protocol"] = "tcp"
	}
	for _, field := range []string{"published", "target"} {
		if s, ok := p[field].(string); ok {
			if !decimal.MatchString(s) || strings.Contains(s, ".") {
				return nil, invalidPort
			}
			p[field] = json.Number(s)
		}
	}
	return p, nil
}

func mount(raw any) (any, error) {
	if fields, ok := raw.(map[string]any); ok {
		if kind, exists := fields["type"]; exists {
			if kind != "volume" {
				return nil, invalidVolume
			}
			delete(fields, "type")
		}
		return fields, nil
	}
	text, ok := raw.(string)
	parts := strings.SplitN(text, ":", 3)
	if !ok || len(parts) < 2 || (len(parts) == 3 && parts[2] != "ro" && parts[2] != "rw") {
		return nil, invalidVolume
	}
	return compose.Mount{Source: parts[0], Target: parts[1], ReadOnly: len(parts) == 3 && parts[2] == "ro"}, nil
}
