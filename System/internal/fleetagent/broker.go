// Package fleetagent adapts typed fleet operations to the existing local host
// broker. The manager never chooses a socket, URL, Docker API path or command.
package fleetagent

import (
	"context"
	"errors"
	"strings"

	"dotger.local/os/internal/control"
	"dotger.local/os/internal/fleet"
)

type BrokerExecutor struct {
	Broker                *control.Broker
	AllowContainerActions bool
	ComposeDeployments    fleet.DeploymentExecutor
	OSDeployments         fleet.DeploymentExecutor
}

func (b *BrokerExecutor) deployment(operation string) fleet.DeploymentExecutor {
	if operation == "compose.apply" {
		return b.ComposeDeployments
	}
	if operation == "os.update" {
		return b.OSDeployments
	}
	return nil
}
func (b *BrokerExecutor) Start(ctx context.Context, c fleet.Command) (fleet.Delegation, error) {
	d := b.deployment(c.Operation)
	if d == nil {
		return fleet.Delegation{}, errors.New("LOCAL_POLICY_DENIED")
	}
	return d.Start(ctx, c)
}
func (b *BrokerExecutor) Observe(ctx context.Context, c fleet.Command, receipt fleet.Delegation) fleet.Result {
	d := b.deployment(c.Operation)
	if d == nil {
		return fleet.Result{State: "needs_attention", ErrorCode: "LOCAL_POLICY_DENIED"}
	}
	return d.Observe(ctx, c, receipt)
}

func (b *BrokerExecutor) Inventory(ctx context.Context) (fleet.Inventory, error) {
	status, err := b.Broker.Status(ctx)
	if err != nil {
		return fleet.Inventory{Containers: []fleet.Container{}}, nil
	}
	out := fleet.Inventory{EngineConnected: status.Connected, EngineVersion: status.Version, Containers: []fleet.Container{}}
	if !status.Connected {
		return out, nil
	}
	containers, err := b.Broker.Containers(ctx)
	if err != nil {
		return fleet.Inventory{}, err
	}
	if len(containers) > 2000 {
		return fleet.Inventory{}, errors.New("inventory exceeds device limit")
	}
	for _, c := range containers {
		name := ""
		if len(c.Names) > 0 {
			name = strings.TrimPrefix(c.Names[0], "/")
		}
		out.Containers = append(out.Containers, fleet.Container{ID: c.ID, Name: name, Image: c.Image, State: c.State, Managed: c.Managed})
	}
	return out, nil
}
func (b *BrokerExecutor) Execute(ctx context.Context, c fleet.Command) fleet.Result {
	if c.Operation == "inventory.refresh" {
		if _, err := b.Inventory(ctx); err != nil {
			return fleet.Result{State: "failed", ErrorCode: "INVENTORY_UNAVAILABLE"}
		}
		return fleet.Result{State: "succeeded"}
	}
	if !b.AllowContainerActions {
		return fleet.Result{State: "failed", ErrorCode: "LOCAL_POLICY_DENIED"}
	}
	switch c.Operation {
	case "container.start", "container.stop", "container.restart":
	default:
		return fleet.Result{State: "failed", ErrorCode: "LOCAL_POLICY_DENIED"}
	}
	err := b.Broker.Operate(ctx, "fleet_"+c.ID, c.Generation, c.Operation, c.TargetID, nil)
	if err == nil {
		return fleet.Result{State: "succeeded"}
	}
	result := fleet.Result{State: "failed", ErrorCode: "LOCAL_BROKER_REJECTED"}
	var brokerErr *control.BrokerError
	if errors.As(err, &brokerErr) && brokerErr.Uncertain {
		result.State = "needs_attention"
		result.ErrorCode = "LOCAL_BROKER_OUTCOME_UNKNOWN"
	}
	return result
}
