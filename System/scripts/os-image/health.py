#!/usr/bin/env python3
"""Collect local read-only host health after DATA mount, never owner enrollment.

A JSON assertion by an operator is not a health observation. Live blessing also
re-probes this host and compares its boot ID, verified root hash and release.
"""
import argparse
import http.client
import json
import os
from pathlib import Path
import re
import ssl
import time
from urllib.parse import urlsplit

import dotger_image as image
from workloads import Docker


def commandline():
    raw = Path("/proc/cmdline").read_text("ascii")
    values = {}
    for item in raw.split():
        key, _, value = item.partition("=")
        if key in ("dotger.slot", "dotger.roothash", "dotger.hashoffset", "root"):
            image.require(key not in values, "AMBIGUOUS_BOOT_PARAMETER")
            values[key] = value
    image.require(values.get("root") == "dotger" and values.get("dotger.slot") in ("A", "B"), "RUNNING_PRODUCT_OS_REQUIRED")
    image.oskit.digest(values["dotger.roothash"])
    image.require(values["dotger.hashoffset"] == str(image.OS_BYTES - image.HASH_BUDGET), "RUNNING_ROOT_GEOMETRY_MISMATCH")
    return values


def require_engine_apparmor(info, kernel_enabled):
    options = info.get("SecurityOptions") if type(info) is dict else None
    valid_options = (type(options) is list and 0 < len(options) <= 32
                     and all(type(value) is str and len(value) <= 1024 for value in options))
    apparmor = [value for value in options if value.split(",", 1)[0] == "name=apparmor"] if valid_options else []
    # Newer Engine responses include the configured default profile. Keep the
    # kernel check and reject ambiguous, disabled or unknown profile reports.
    image.require(type(kernel_enabled) is str and kernel_enabled.strip() == "Y"
                  and len(apparmor) == 1 and apparmor[0] in (
                      "name=apparmor", "name=apparmor,profile=default", "name=apparmor,profile=docker-default"),
                  "KERNEL_AND_DOCKER_APPARMOR_REQUIRED")


def probe(policy_path, *, docker_socket="/run/docker.sock", certificate="/data/system/identity/tls.crt", control_origin=None):
    image.ensure_linux()
    image.require(os.geteuid() == 0, "ROOT_HEALTH_OBSERVATION_REQUIRED")
    policy = image.json_read(policy_path)
    boot = commandline()
    mounts = image.oskit.strict_json(image.run(["findmnt", "--json", "--target", "/", "--output", "SOURCE,FSTYPE,OPTIONS"]).encode())["filesystems"]
    image.require(len(mounts) == 1 and mounts[0]["fstype"] == "ext4" and "ro" in mounts[0]["options"].split(",")
                  and Path(mounts[0]["source"]).resolve() == Path("/dev/mapper/dotger-root").resolve(), "READONLY_VERITY_ROOT_REQUIRED")
    table = image.run(["dmsetup", "table", "--target", "verity", "dotger-root"]).split()
    status = image.run(["dmsetup", "status", "--target", "verity", "dotger-root"]).split()
    image.require(len(table) >= 13 and table[2] == "verity" and table[6:8] == ["4096", "4096"]
                  and table[8] == str((image.OS_BYTES - image.HASH_BUDGET) // 4096)
                  and table[10] == "sha256" and table[11] == boot["dotger.roothash"]
                  and len(status) >= 4 and status[2:4] == ["verity", "V"], "RUNNING_VERITY_TABLE_OR_STATUS_MISMATCH")
    image.run(["/usr/local/bin/dotger-bootcheck", "--policy", policy_path], timeout=10)
    image.run(["/usr/local/libexec/dotger-data-guard", "--read-only"], timeout=10)
    info = Docker(docker_socket).call("GET", "/info")
    image.require(info.get("DockerRootDir") == "/data/runtime/docker" and isinstance(info.get("ServerVersion"), str), "DATA_ENGINE_REQUIRED")
    image.require(Path("/sbin/apparmor_parser").is_file(), "APPARMOR_PARSER_REQUIRED")
    require_engine_apparmor(info, Path("/sys/module/apparmor/parameters/enabled").read_text("ascii"))
    if control_origin is None:
        lines = Path("/run/dotger/control.env").read_text("ascii").splitlines()
        image.require(len(lines) == 1 and lines[0].startswith("DOTGER_PUBLIC_URL="), "EXPLICIT_CONTROL_ORIGIN_REQUIRED")
        control_origin = lines[0].split("=", 1)[1]
    origin = urlsplit(control_origin)
    image.require(origin.scheme == "https" and origin.hostname and origin.path in ("", "/") and not origin.username,
                  "INVALID_CONTROL_ORIGIN")
    connection = http.client.HTTPSConnection("127.0.0.1", origin.port or 443, timeout=5,
                                             context=ssl.create_default_context(cafile=certificate))
    try:
        connection.request("GET", "/healthz", headers={"Host": origin.netloc})
        response = connection.getresponse()
        content = response.read(4097)
        image.require(response.status == 200 and len(content) <= 4096 and json.loads(content)["data"]["status"] == "ok", "CONTROL_NOT_READY")
    finally:
        connection.close()
    return {"slot": boot["dotger.slot"], "release": policy["release"], "dataEpoch": policy["epoch"],
            "rootHash": boot["dotger.roothash"], "bootId": Path("/proc/sys/kernel/random/boot_id").read_text().strip(),
            "dataGate": "NORMAL_RUNTIME", "verityVerified": True, "dockerReady": True, "controlReady": True,
            "dockerRootDir": info["DockerRootDir"], "dockerVersion": info["ServerVersion"],
            "apparmorEnabled": True, "dockerSecurityOptions": info["SecurityOptions"],
            "controlOrigin": control_origin, "verityStatus": status[3],
            "observedAt": int(time.time())}


def collect(policy, transaction, output, *, timeout=180, stable_seconds=30):
    image.require(30 <= stable_seconds <= timeout <= 600, "BOUNDED_HEALTH_WINDOW_REQUIRED")
    deadline, stable_since, latest = time.monotonic() + timeout, None, None
    last_error = "NO_SUCCESSFUL_OBSERVATION"
    while time.monotonic() < deadline:
        try:
            observed = probe(policy)
            if latest is not None:
                image.require((observed["slot"], observed["rootHash"], observed["bootId"]) ==
                              (latest["slot"], latest["rootHash"], latest["bootId"]), "BOOT_CHANGED_DURING_HEALTH")
            latest = observed
            stable_since = stable_since or time.monotonic()
            if time.monotonic() - stable_since >= stable_seconds:
                observed.update({"schemaVersion": 1, "transactionId": transaction, "stableSeconds": stable_seconds})
                image.atomic_json(output, observed)
                return observed
        except (OSError, ValueError, KeyError, http.client.HTTPException) as exc:
            stable_since, latest = None, None
            last_error = type(exc).__name__ + ":" + str(exc)[:512]
        time.sleep(2)
    raise image.Rejected("HOST_HEALTH_DEADLINE_EXCEEDED_NO_BLESS:" + last_error)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--policy", type=Path, default=Path("/etc/dotger/boot-policy.json"))
    parser.add_argument("--transaction", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(collect(args.policy, args.transaction, args.output)))
