#!/usr/bin/env python3
"""Persist restart policies, stop managed workloads, and restore after blessing.

Uses the supported Docker API over a local Unix socket. No daemon file edits,
Docker prune, shell hooks, force-stop, automatic unknown replay or volume removal.
"""
import argparse
from contextlib import closing
import http.client
import json
import os
from pathlib import Path
import re
import socket
import sqlite3
import time
from urllib.parse import urlencode

import dotger_image as image


class UnixConnection(http.client.HTTPConnection):
    def __init__(self, path):
        super().__init__("localhost", timeout=120)
        self.path = str(path)

    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(self.path)


class Docker:
    def __init__(self, socket_path):
        self.socket_path = socket_path
        self.prefix = ""
        version = self.call("GET", "/version")
        image.require(re.fullmatch(r"1\.[0-9]+", version["ApiVersion"]), "INVALID_ENGINE_VERSION")
        maximum = int(version["ApiVersion"].split(".")[1])
        minimum = int(version.get("MinAPIVersion", "1.24").split(".")[1])
        image.require(minimum <= 52 and maximum >= 44, "UNSUPPORTED_ENGINE_API")
        self.prefix = "/v1." + str(min(maximum, 52))

    def call(self, method, path, body=None):
        connection = UnixConnection(self.socket_path)
        raw = None if body is None else json.dumps(body).encode()
        try:
            connection.request(method, self.prefix + path, body=raw,
                               headers={} if raw is None else {"Content-Type": "application/json"})
            response = connection.getresponse()
            content = response.read(4 * image.MIB + 1)
            image.require(len(content) <= 4 * image.MIB, "ENGINE_RESPONSE_LIMIT")
            image.require(response.status in (200, 201, 204, 304), "ENGINE_CALL_FAILED:" + str(response.status))
            return json.loads(content) if content else None
        finally:
            connection.close()

    def inventory(self):
        info = self.call("GET", "/info")
        image.require(info.get("Swarm", {}).get("LocalNodeState") == "inactive", "SWARM_MAINTENANCE_UNSUPPORTED")
        containers = self.call("GET", "/containers/json?all=1")
        image.require(isinstance(containers, list) and len(containers) <= 1000, "WORKLOAD_COUNT_LIMIT")
        result = []
        for container in containers:
            ident = container.get("Id")
            image.require(isinstance(ident, str) and re.fullmatch(r"[a-f0-9]{64}", ident), "FULL_CONTAINER_ID_REQUIRED")
            image.require(container.get("Labels", {}).get("io.dotger.managed") == "true", "UNMANAGED_CONTAINER_REQUIRES_SEPARATE_PLAN")
            inspected = self.call("GET", "/containers/" + ident + "/json")
            image.require(inspected["Config"]["Labels"].get("io.dotger.managed") == "true", "CONTAINER_OWNERSHIP_CHANGED")
            state = inspected["State"]
            image.require(not state["Paused"] and not state["Restarting"], "WORKLOAD_NOT_STABLE")
            policy = inspected["HostConfig"]["RestartPolicy"]
            image.require(set(policy) == {"Name", "MaximumRetryCount"} and policy["Name"] in ("no", "always", "unless-stopped", "on-failure")
                          and type(policy["MaximumRetryCount"]) is int and policy["MaximumRetryCount"] >= 0, "UNSUPPORTED_RESTART_POLICY")
            result.append({"id": ident, "image": inspected["Image"], "created": inspected["Created"],
                           "wasRunning": state["Running"], "restartPolicy": policy, "phase": "SAVED"})
        return result


def mutation_counts(control_db, hostd_journal, fleet_db=None, agent_journal=None, *, transaction=None):
    def count(path, table, state_column, active_states):
        path = Path(path)
        image.require(path.is_file() and not path.is_symlink(), "LEDGER_REQUIRED")
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=5)) as database:
            active = database.execute("SELECT count(*) FROM " + table + " WHERE " + state_column + " IN (" +
                                      ','.join('?' for _ in active_states) + ')', active_states).fetchone()[0]
            unknown = database.execute("SELECT count(*) FROM " + table + " WHERE " + state_column + "='needs_attention'").fetchone()[0]
        return active, unknown
    active, unknown = count(control_db, "jobs", "state", ("running",))
    host = image.json_read(hostd_journal)
    for entry in host.values():
        image.require(isinstance(entry, dict) and entry.get("state") in ("running", "succeeded", "failed", "needs_attention"), "INVALID_HOSTD_LEDGER")
        active += entry["state"] == "running"
        unknown += entry["state"] == "needs_attention"
    if fleet_db is not None:
        # A co-hosted manager's leased command remains active. No manager-wide
        # exemption is inferred from an agent's command fingerprint.
        fleet_active, fleet_unknown = count(fleet_db, "fleet_commands", "state", ("leased",))
        active += fleet_active; unknown += fleet_unknown
    if agent_journal is not None:
        agent_active, agent_unknown = count(agent_journal, "agent_commands", "state", ("started", "delegating", "delegated"))
        if transaction is not None:
            import update_delegation
            import update_store
            job_path = update_delegation.executor.job_path()
            # Only the root executor's genuine, correlated delegation can
            # exclude itself. A caller's JSON or transaction string cannot.
            if job_path.exists():
                job = update_store.read(job_path)
                if job.get('transactionId') == transaction and job.get('delegationId'):
                    proof = update_delegation.admission_for(transaction)
                    image.require(Path(agent_journal).resolve() == update_delegation.AGENT_LEDGER.resolve(),
                                  'DELEGATION_FIXED_AGENT_LEDGER_REQUIRED')
                    image.require(agent_active >= 1, 'DELEGATION_AGENT_COMMAND_REQUIRED')
                    agent_active -= 1
        active += agent_active; unknown += agent_unknown
    return active, unknown


def stop_workloads(state, transaction, *args, **kwargs):
    with image.maintenance_lease(transaction):
        return _stop_workloads(state, transaction, *args, **kwargs)


def _stop_workloads(state, transaction, control_db, hostd_journal, docker_socket="/run/docker.sock", fleet_db=None, agent_db=None, *, client=None):
    state = image.private_directory(state, root_required=True)
    system = Path(control_db).parent.parent
    if fleet_db is None and (system / "fleet/fleet.db").exists():
        fleet_db = system / "fleet/fleet.db"
    if agent_db is None and (system / "fleet-agent/commands.db").exists():
        agent_db = system / "fleet-agent/commands.db"
    active, unknown = mutation_counts(control_db, hostd_journal, fleet_db, agent_db, transaction=transaction)
    image.require(active == 0 and unknown == 0, "ACTIVE_OR_UNKNOWN_MUTATIONS")
    client = client or Docker(docker_socket)
    path = state / (transaction + ".workloads.json")
    image.require(not path.exists(), "WORKLOAD_TRANSACTION_ALREADY_EXISTS_NO_AUTOMATIC_RETRY")
    record = {"schemaVersion": 1, "transactionId": transaction, "phase": "SAVED",
              "containers": client.inventory(), "createdAt": int(time.time())}
    image.atomic_json(path, record)
    try:
        for item in record["containers"]:
            item["phase"] = "POLICY_WRITE_INTENT"; image.atomic_json(path, record, replace=True)
            client.call("POST", "/containers/" + item["id"] + "/update", {"RestartPolicy": {"Name": "no", "MaximumRetryCount": 0}})
            item["phase"] = "POLICY_DISABLED"; image.atomic_json(path, record, replace=True)
        for item in record["containers"]:
            if item["wasRunning"]:
                item["phase"] = "STOP_INTENT"; image.atomic_json(path, record, replace=True)
                client.call("POST", "/containers/" + item["id"] + "/stop?" + urlencode({"t": 30}))
            inspected = client.call("GET", "/containers/" + item["id"] + "/json")
            image.require(not inspected["State"]["Running"] and inspected["HostConfig"]["RestartPolicy"]["Name"] == "no", "WORKLOAD_STOP_OR_POLICY_UNVERIFIED")
            item["phase"] = "STOPPED"; image.atomic_json(path, record, replace=True)
        active, unknown = mutation_counts(control_db, hostd_journal, fleet_db, agent_db, transaction=transaction)
        image.require(active == 0 and unknown == 0, "MUTATION_LEDGER_CHANGED")
        record["phase"] = "STOPPED"; image.atomic_json(path, record, replace=True)
        receipt = {"transactionId": transaction, "newMutationsBlocked": True, "activeJobs": 0, "unknownJobs": 0,
                   "workloadsStopped": True, "createdAt": int(time.time()), "workloadsFile": path.name,
                   "workloadsSha256": image.sha(path), "dockerSocket": str(docker_socket),
                   "ledgers": {"control": str(control_db), "hostd": str(hostd_journal),
                               "fleet": None if fleet_db is None else str(fleet_db), "agent": None if agent_db is None else str(agent_db)}}
        image.atomic_json(state / (transaction + ".maintenance.json"), receipt)
        return receipt
    except BaseException:
        record["phase"] = "NEEDS_ATTENTION"
        image.atomic_json(path, record, replace=True)
        raise


def verify_stopped(state, transaction, receipt, *, client=None):
    path = Path(state) / (transaction + ".workloads.json")
    image.require(receipt["workloadsFile"] == path.name and image.sha(path) == receipt["workloadsSha256"], "WORKLOAD_RECEIPT_CHANGED")
    record = image.json_read(path)
    image.require(record["phase"] == "STOPPED" and record["transactionId"] == transaction
                  and all(row["phase"] == "STOPPED" for row in record["containers"]), "STOPPED_POLICIES_REQUIRED")
    ledgers = receipt["ledgers"]
    active, unknown = mutation_counts(ledgers["control"], ledgers["hostd"], ledgers["fleet"], ledgers["agent"], transaction=transaction)
    image.require(active == 0 and unknown == 0, "ACTIVE_OR_UNKNOWN_MUTATIONS")
    client = client or Docker(receipt["dockerSocket"])
    current = client.inventory()
    image.require({row["id"] for row in current} == {row["id"] for row in record["containers"]}, "WORKLOAD_SET_CHANGED")
    for row in current:
        image.require(not row["wasRunning"] and row["restartPolicy"]["Name"] == "no", "WORKLOAD_RESTARTED_OR_POLICY_CHANGED")


def restore_workloads(state, transaction, docker_socket="/run/docker.sock", *, client=None, admission=None):
    if admission is None:
        with image.maintenance_lease(transaction):
            return _restore_workloads(state, transaction, docker_socket, client=client)
    return _restore_workloads(state, transaction, docker_socket, client=client)


def restore_after_rollback(state, transaction, observation, *, admission, client=None):
    """Only an actual local rollback observation may admit this terminal phase."""
    import live_executor
    image.require(type(observation) is live_executor.RollbackObservation
                  and observation._authority is live_executor._ROLLBACK_AUTHORITY
                  and observation.transaction == transaction and admission is not None,
                  "ACTUAL_ROLLBACK_OBSERVATION_REQUIRED")
    renewed = live_executor.rollback_observation(transaction)
    image.require(renewed == observation, "ROLLBACK_OBSERVATION_CHANGED")
    return _restore_workloads(state, transaction, client=client, rollback=observation)


def _restore_workloads(state, transaction, docker_socket="/run/docker.sock", *, client=None, rollback=None):
    state = image.private_directory(state, root_required=True)
    blessed = image.json_read(state / (transaction + ".json"))
    permitted = blessed["phase"] in ("BLESSED", "ABORTED")
    if rollback is not None:
        import live_executor
        permitted = (type(rollback) is live_executor.RollbackObservation
                     and rollback._authority is live_executor._ROLLBACK_AUTHORITY
                     and rollback.transaction == transaction and blessed['phase'] == 'ROLLED_BACK'
                     and image.sha(state / (transaction + '.json')) == rollback.terminal_sha256)
    image.require(blessed["transactionId"] == transaction and permitted, "DURABLE_BLESS_OR_SAFE_ABORT_REQUIRED")
    path = state / (transaction + ".workloads.json")
    record = image.json_read(path)
    image.require(record["transactionId"] == transaction and record["phase"] in ("STOPPED", "RESTORED"), "STOPPED_OR_RESTORED_WORKLOAD_RECORD_REQUIRED")
    client = client or Docker(docker_socket)
    current = client.inventory()
    image.require({row["id"] for row in current} == {row["id"] for row in record["containers"]}, "WORKLOAD_SET_CHANGED")
    if record["phase"] == "RESTORED":
        for item in record["containers"]:
            inspected = client.call("GET", "/containers/" + item["id"] + "/json")
            image.require(item["phase"] == "RESTORED" and (inspected["Image"], inspected["Created"]) == (item["image"], item["created"])
                          and inspected["HostConfig"]["RestartPolicy"] == item["restartPolicy"], "RESTORED_WORKLOAD_CHANGED_REVIEW_REQUIRED")
        return record
    image.require(all(item["phase"] == "STOPPED" for item in record["containers"]), "PARTIAL_RESTORE_REQUIRES_REVIEW")
    record["phase"] = "RESTORING"; image.atomic_json(path, record, replace=True)
    try:
        for item in record["containers"]:
            inspected = client.call("GET", "/containers/" + item["id"] + "/json")
            image.require((inspected["Image"], inspected["Created"]) == (item["image"], item["created"]), "CONTAINER_IDENTITY_CHANGED")
            item["phase"] = "RESTORE_INTENT"; image.atomic_json(path, record, replace=True)
            client.call("POST", "/containers/" + item["id"] + "/update", {"RestartPolicy": item["restartPolicy"]})
            if item["wasRunning"]:
                client.call("POST", "/containers/" + item["id"] + "/start")
            item["phase"] = "RESTORED"; image.atomic_json(path, record, replace=True)
        record["phase"] = "RESTORED"; image.atomic_json(path, record, replace=True)
        return record
    except BaseException:
        record["phase"] = "NEEDS_ATTENTION"
        image.atomic_json(path, record, replace=True)
        raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("stop", "restore"))
    parser.add_argument("--state", type=Path, default=Path("/os-state"))
    parser.add_argument("--transaction", required=True)
    parser.add_argument("--docker-socket", default="/run/docker.sock")
    parser.add_argument("--control-db", type=Path)
    parser.add_argument("--hostd-journal", type=Path)
    parser.add_argument("--fleet-db", type=Path)
    parser.add_argument("--agent-db", type=Path)
    args = parser.parse_args()
    if args.command == "stop":
        image.require(args.control_db is not None and args.hostd_journal is not None, "CONTROL_AND_HOSTD_LEDGERS_REQUIRED")
        result = stop_workloads(args.state, args.transaction, args.control_db, args.hostd_journal, args.docker_socket, args.fleet_db, args.agent_db)
    else:
        result = restore_workloads(args.state, args.transaction, args.docker_socket)
    print(json.dumps({"phase": result.get("phase", "RECEIPT_CREATED"), "transactionId": args.transaction}))


if __name__ == "__main__":
    main()
