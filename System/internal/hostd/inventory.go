package hostd

import (
	"encoding/json"
	"errors"
)

// Decode only the fields consumed by control and fleet. In particular, a port
// entry is not an arbitrary JSON payload and cannot carry extra engine fields.
type inventoryContainer struct {
	ID                   string `json:"Id"`
	Names                []string
	Image, State, Status string
	Created              int64
	Ports                []struct {
		IP          string `json:"IP,omitempty"`
		Type        string
		PrivatePort int
		PublicPort  int `json:"PublicPort,omitempty"`
	}
	Labels         map[string]string
	ProjectManaged bool
}

func filteredInventory(resource string, raw []byte) (any, error) {
	switch resource {
	case "containers":
		rows, err := inventoryRows[inventoryContainer](raw)
		if err != nil {
			return nil, err
		}
		for i := range rows {
			row := &rows[i]
			for name := range row.Labels {
				switch name {
				case "io.dotger.managed", "io.dotger.project", "io.dotger.service", "io.dotger.definition-sha256":
				default:
					delete(row.Labels, name)
				}
			}
			// Project members are mutable only through their Compose project.
			project := row.Labels["io.dotger.project"] != ""
			row.ProjectManaged = project && row.Labels["io.dotger.managed"] == "true"
			if project {
				row.Labels["io.dotger.managed"] = "false"
			}
		}
		return rows, nil
	case "images":
		return inventoryRows[struct {
			ID                    string `json:"Id"`
			RepoTags, RepoDigests []string
			Size, Created         int64
		}](raw)
	case "networks":
		return inventoryRows[struct {
			ID                   string `json:"Id"`
			Name, Driver, Scope  string
			Internal, EnableIPv6 bool
		}](raw)
	case "volumes":
		var data struct {
			Volumes []struct{ Name, Driver, Mountpoint, Scope, CreatedAt string }
		}
		if err := json.Unmarshal(raw, &data); err != nil {
			return nil, err
		}
		return map[string]any{"Volumes": nonNil(data.Volumes), "Warnings": []string{}}, nil
	default:
		return nil, errors.New("unsupported inventory")
	}
}
func nonNil[T any](values []T) []T {
	if values == nil {
		return []T{}
	}
	return values
}
func inventoryRows[T any](raw []byte) ([]T, error) {
	var rows []T
	err := json.Unmarshal(raw, &rows)
	return nonNil(rows), err
}
