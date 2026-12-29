#!/usr/bin/env python3
"""Local Unix-only installer broker. Never installed in the running OS hostd.

Requests select server-inventoried IDs; no disk path, executable, sector or
release URL is accepted from the unprivileged TUI. Only the installer image
starts this daemon. Actual physical writes require the returned ERASE phrase.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import socket
import stat
import struct
import sys
import threading
import time
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts/os-image"))
import dotger_image as image
import device_installer
import network


def send_response(connection, response):
    try:
        connection.sendall(json.dumps(response).encode() + b"\n")
        return True
    except (BrokenPipeError, ConnectionResetError, socket.timeout):
        print(json.dumps({"stage": "INSTALLER_CLIENT_DISCONNECTED", "action": "REVIEW_SAVED_STATUS",
                          "mutationRetried": False}), file=sys.stderr, flush=True)
        return False


def device_summary(target):
    # Expose only measurements and known filesystem classes. Partition labels,
    # mount points and process identities never enter the console protocol.
    partitions = 0
    signatures = set()
    for node in device_installer.flatten(target.get("tree", {}).get("blockdevices", [])):
        if node["type"] == "part":
            partitions += 1
        filesystem = node.get("fstype")
        if filesystem:
            signatures.add(filesystem if filesystem in ("ntfs", "BitLocker", "crypto_LUKS", "ext4", "vfat", "xfs", "btrfs") else "other")
    layout = image.oskit.layout(target["size"], target["sector"])
    return {"model": target["model"], "bytes": target["size"], "stableId": target["stableId"],
            "serialSuffix": target["stableId"][-6:], "transport": target["transport"],
            "sectorBytes": target["sector"], "partitionCount": partitions, "signatures": sorted(signatures),
            "dataPartitionBytes": layout["partitions"][-1]["lengthBytes"]}


class InstallProgress:
    """One in-memory observation. Only the atomically saved status can prove success."""
    def __init__(self, plan_id):
        self.plan_id = plan_id
        self.lock = threading.Lock()
        self.report("checking_source", 0, 0)

    def report(self, phase, completed, total):
        with self.lock:
            self.phase = phase
            self.completed = completed
            self.total = total
            self.updated_at = time.monotonic()

    def snapshot(self):
        with self.lock:
            return {"phase": self.phase, "completedBytes": self.completed, "totalBytes": self.total,
                    "unchangedSeconds": int(time.monotonic() - self.updated_at)}


class Broker:
    def __init__(self, configuration):
        image.require(os.geteuid() == 0, "INSTALLER_ROOT_REQUIRED")
        image.require(set(configuration) == {"schemaVersion", "workspace", "releaseDirectory", "certificate",
                      "certificateSha256", "allowedUid", "allowVirtioLab"} and configuration["schemaVersion"] == 1,
                      "INVALID_INSTALLER_CONFIGURATION")
        image.require(type(configuration["allowedUid"]) is int and configuration["allowedUid"] > 0, "DEDICATED_UI_UID_REQUIRED")
        self.configuration = configuration
        self.workspace = image.private_directory(configuration["workspace"], root_required=True)
        self.operation = threading.Lock()
        self.running = None

    def _prepare_plan(self, target, network_configuration, public_plan_id):
        """Default raw path; the caller never chooses the source mode."""
        output = self.workspace / (public_plan_id + ".raw")
        image.install_image(self.configuration["releaseDirectory"], self.configuration["certificate"],
            self.configuration["certificateSha256"], output, self.workspace,
            size_bytes=target["size"], sector=target["sector"], network_configuration=network_configuration)
        return device_installer.plan_device(target["path"], output, self.workspace,
            self.workspace / (public_plan_id + ".json"), allow_virtio=self.configuration["allowVirtioLab"])

    def _apply_plan(self, plan_path, confirmation):
        return device_installer.apply_device(plan_path, self.workspace, confirmation,
                                             progress=self.running.report if self.running else None)

    def candidates(self):
        values = image.oskit.strict_json(image.run(["lsblk", "--json", "--nodeps", "--paths", "--output", "PATH,TYPE"]).encode())
        candidates = {}
        self.excluded_devices = []
        for entry in values["blockdevices"]:
            if entry["type"] != "disk":
                continue
            try:
                item = device_installer.inventory(entry["path"], allow_virtio=self.configuration["allowVirtioLab"])
                # Re-observe the selected geometry and partition signature before
                # preparing the image, including changes on a still-connected disk.
                fields = ("stableId", "diskseq", "path", "size", "sector", "model", "transport", "partitionSignatureSha256")
                identity = hashlib.sha256(json.dumps([item[key] for key in fields]).encode()).hexdigest()
                candidates[identity] = item
            except (OSError, ValueError) as error:
                # Ineligible devices are excluded, never treated as empty disks.
                code = str(error).split(":", 1)[0] if isinstance(error, ValueError) else "DEVICE_OBSERVATION_FAILED"
                if not re.fullmatch(r"[A-Z][A-Z0-9_]{0,95}", code):
                    code = "DEVICE_OBSERVATION_FAILED"
                self.excluded_devices.append({"path": entry["path"], "reason": code})
                continue
        return candidates

    def request(self, request):
        operation = request.get("operation")
        if operation == "inventory" and set(request) == {"operation"}:
            devices = [{"id": key, **device_summary(value)} for key, value in self.candidates().items()]
            return {"nics": network.available(), "devices": devices,
                    "excludedDevices": getattr(self, "excluded_devices", [])}
        if operation == "plan" and set(request) == {"operation", "deviceId", "network"}:
            image.require(self.operation.acquire(blocking=False), "INSTALLER_BUSY")
            try:
                devices = self.candidates()
                image.require(request["deviceId"] in devices, "CANDIDATE_EXPIRED")
                target = devices[request["deviceId"]]
                network_configuration = network.validate(request["network"])
                image.require(network_configuration["mac"] in {item["mac"] for item in network.available()}, "MANAGEMENT_NIC_CHANGED")
                transaction = "plan_" + uuid.uuid4().hex
                plan = self._prepare_plan(target, network_configuration, transaction)
                image.require(plan.get("target") == target, "TARGET_CHANGED_DURING_PREPARATION")
                return {"planId": transaction, "confirmation": plan["confirmation"],
                        "executeBefore": plan["executeBefore"], **device_summary(target),
                        "destructiveScope": "ENTIRE_SELECTED_DISK", "backupVerified": False}
            finally:
                self.operation.release()
        if operation == "apply" and set(request) == {"operation", "planId", "confirmation"}:
            plan_id = image.name(request["planId"])
            image.require(re.fullmatch(r"plan_[a-f0-9]{32}", plan_id), "INVALID_PLAN_ID")
            image.require(self.operation.acquire(blocking=False), "INSTALLER_BUSY")
            try:
                plan_path = self.workspace / (plan_id + ".json")
                plan = image.json_read(plan_path)
                image.require(plan["confirmation"] == request["confirmation"], "EXACT_ERASE_CONFIRMATION_REQUIRED")
                status = self.workspace / (plan_id + ".status.json")
                image.require(not status.exists(), "PLAN_ALREADY_SUBMITTED_QUERY_STATUS")
                image.atomic_json(status, {"state": "submitted", "planId": plan_id})
                self.running = InstallProgress(plan_id)
                def execute():
                    try:
                        result = self._apply_plan(plan_path, request["confirmation"])
                        image.atomic_json(status, {"state": "written_readback_verified", "planId": plan_id,
                                                  "result": result}, replace=True)
                    except BaseException:
                        image.atomic_json(status, {"state": "needs_attention", "planId": plan_id,
                                                  "error": "INSTALLATION_CHECK_FAILED",
                                                  "progress": self.running.snapshot()}, replace=True)
                    finally:
                        self.running = None
                        self.operation.release()
                threading.Thread(target=execute, daemon=False).start()
                return {"state": "submitted", "planId": plan_id}
            except BaseException:
                self.running = None
                self.operation.release()
                raise
        if operation == "status" and set(request) == {"operation", "planId"}:
            plan_id = image.name(request["planId"])
            image.require(re.fullmatch(r"plan_[a-f0-9]{32}", plan_id), "INVALID_PLAN_ID")
            status = image.json_read(self.workspace / (plan_id + ".status.json"))
            running = self.running
            if status.get("state") == "submitted" and running is not None and running.plan_id == plan_id:
                status["progress"] = running.snapshot()
            return status
        raise image.Rejected("INVALID_INSTALLER_REQUEST")


def serve(configuration, socket_path):
    broker = Broker(configuration)
    socket_path = Path(socket_path)
    image.private_directory(socket_path.parent, root_required=True)
    image.require(not socket_path.exists() and not socket_path.is_symlink(), "SOCKET_ALREADY_EXISTS")
    server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    server.bind(str(socket_path)); os.chmod(socket_path, 0o660)
    import pwd
    os.chown(socket_path, 0, pwd.getpwuid(configuration["allowedUid"]).pw_gid)
    server.listen(4)
    while True:
        connection, _ = server.accept()
        with connection:
            connection.settimeout(15)
            _, uid, _ = struct.unpack("3i", connection.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
            if uid != configuration["allowedUid"]:
                continue
            try:
                raw = bytearray()
                while b"\n" not in raw and len(raw) <= 32768:
                    chunk = connection.recv(4096)
                    if not chunk:
                        break
                    raw.extend(chunk)
                image.require(len(raw) <= 32768 and raw.endswith(b"\n") and raw.count(b"\n") == 1, "INVALID_REQUEST_FRAME")
                response = {"data": broker.request(image.oskit.strict_json(bytes(raw))), "error": None}
            except (OSError, ValueError, KeyError, TypeError) as exc:
                response = {"data": None, "error": {"code": "INSTALLER_REQUEST_REJECTED", "message": str(exc)}}
            send_response(connection, response)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--configuration", type=Path, required=True)
    parser.add_argument("--socket", type=Path, default=Path("/run/dotger-installer/installer.sock"))
    arguments = parser.parse_args()
    image.require(arguments.configuration.stat().st_uid == 0 and arguments.configuration.stat().st_mode & 0o022 == 0,
                  "ROOT_CONFIG_REQUIRED")
    serve(image.json_read(arguments.configuration), arguments.socket)
