"""Bounded local host observations. No credentials, network probes or writes."""
import ipaddress
import json
import os
import re
import selectors
import stat
import subprocess
import time


COMMANDS = {
    # Keep links without IPv4 addresses visible, including unplugged NICs.
    "addresses": ("/usr/sbin/ip", "-j", "address", "show"),
    "routes": ("/usr/sbin/ip", "-j", "-4", "route", "show", "default"),
    "system": ("/usr/bin/systemctl", "is-system-running"),
    "services": ("/usr/bin/systemctl", "is-active", "systemd-networkd.service",
                 "systemd-resolved.service", "dotger-control.service"),
    "core": ("/usr/bin/systemctl", "is-active", "data.mount", "dotger-mount-state.service",
             "containerd.service", "docker.service", "dotger-hostd.service", "dotger-worker.service"),
}
MAX_OUTPUT = 65536
QUERY_TIMEOUT = 3
VOLUMES = {"root": ("/", "/dev/mapper/dotger-root"), "OS_STATE": ("/os-state", "/run/dotger/OS_STATE-device"),
           "DATA": ("/data", "/run/dotger/DATA-device")}
OBSERVATION_ERRORS = (OSError, ValueError, KeyError, TypeError, RecursionError, subprocess.SubprocessError)


def read_output(process):
    # A pipe bounds even a malfunctioning tool. Never spool status data to disk.
    deadline = time.monotonic() + QUERY_TIMEOUT
    raw = bytearray()
    with selectors.DefaultSelector() as selector:
        selector.register(process.stdout, selectors.EVENT_READ)
        while len(raw) <= MAX_OUTPUT:
            remaining = deadline - time.monotonic()
            if remaining <= 0 or not selector.select(remaining):
                raise subprocess.TimeoutExpired("local status", QUERY_TIMEOUT)
            chunk = os.read(process.stdout.fileno(), min(8192, MAX_OUTPUT + 1 - len(raw)))
            if not chunk:
                return raw.decode("ascii"), process.wait(timeout=max(0, deadline - time.monotonic()))
            raw.extend(chunk)
    raise ValueError("OBSERVATION_TOO_LARGE")


def query(name):
    with subprocess.Popen(COMMANDS[name], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, cwd="/",
                          env={"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LANG": "C"}) as process:
        try:
            raw, status = read_output(process)
        finally:
            if process.poll() is None:
                process.kill()
    if name == "system":
        if status < 0 or (status == 0) != (raw.strip() == "running"):
            raise ValueError("INVALID_SYSTEM_STATE")
    elif status not in ((0, 3) if name in ("services", "core") else (0,)):
        raise ValueError("OBSERVATION_UNAVAILABLE")
    return raw


def interface_name(value):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,15}", value):
        raise ValueError("INVALID_INTERFACE_NAME")
    return value


def ipv4(value):
    if not isinstance(value, str) or str(ipaddress.IPv4Address(value)) != value:
        raise ValueError("INVALID_IPV4_ADDRESS")
    return value


def management_mac(raw):
    match = re.match(rb"\[Match\]\nMACAddress=([0-9a-f]{2}(?::[0-9a-f]{2}){5})\n\n\[Network\]\n", raw)
    if not match or match[1] == b"00:00:00:00:00:00" or int(match[1][:2], 16) & 1:
        raise ValueError("INVALID_MANAGEMENT_MATCH")
    return match[1].decode("ascii")


def addresses(raw, expected_mac=None):
    values = json.loads(raw)
    if not isinstance(values, list) or len(values) > 128:
        raise ValueError("BOUNDED_INTERFACE_LIST_REQUIRED")
    result = []
    for item in values:
        if not isinstance(item, dict):
            raise ValueError("INTERFACE_OBJECT_REQUIRED")
        name = interface_name(item["ifname"])
        if name == "lo":
            continue
        state = item.get("operstate", "UNKNOWN")
        if state not in ("UP", "DOWN", "UNKNOWN", "DORMANT", "LOWERLAYERDOWN", "NOTPRESENT", "TESTING"):
            raise ValueError("INVALID_LINK_STATE")
        entries = item.get("addr_info", [])
        if not isinstance(entries, list) or len(entries) > 64:
            raise ValueError("BOUNDED_ADDRESS_LIST_REQUIRED")
        assigned = []
        for entry in entries:
            if not isinstance(entry, dict):
                raise ValueError("ADDRESS_OBJECT_REQUIRED")
            if entry.get("family") != "inet":
                continue
            prefix = entry["prefixlen"]
            if type(prefix) is not int or not 0 <= prefix <= 32:
                raise ValueError("INVALID_IPV4_PREFIX")
            address = ipv4(entry["local"])
            if not ipaddress.IPv4Address(address).is_loopback:
                assigned.append(address + "/" + str(prefix))
        result.append({"interface": name, "state": state, "addresses": assigned,
                       "management": expected_mac is not None and item.get("address") == expected_mac})
    result.sort(key=lambda link: not link["management"])
    return result


def routes(raw):
    values = json.loads(raw)
    if not isinstance(values, list) or len(values) > 128:
        raise ValueError("BOUNDED_ROUTE_LIST_REQUIRED")
    result = []
    for item in values:
        if not isinstance(item, dict):
            raise ValueError("ROUTE_OBJECT_REQUIRED")
        if item.get("dst") != "default":
            raise ValueError("DEFAULT_ROUTE_REQUIRED")
        gateway = item.get("gateway")
        result.append({"interface": interface_name(item["dev"]),
                       "gateway": ipv4(gateway) if gateway is not None else None})
    return result


def service_states(raw, names):
    states = raw.splitlines()
    if len(states) != len(names) or any(s not in ("active", "inactive", "failed", "activating", "deactivating",
                                                "reloading", "maintenance", "refreshing", "unknown") for s in states):
        raise ValueError("INVALID_SERVICE_STATES")
    return dict(zip(names, states))


def observe(reader=query, *, expected_mac=None):
    report = {"schemaVersion": 1, "configurationChanged": False,
              "interfaces": [], "defaultRoutes": [], "services": {}, "unavailable": []}
    parsers = {"addresses": lambda raw: addresses(raw, expected_mac), "routes": routes}
    report["managementConfigured"] = expected_mac is not None
    fields = {"addresses": "interfaces", "routes": "defaultRoutes"}
    for name, parser in parsers.items():
        try:
            report[fields[name]] = parser(reader(name))
        except OBSERVATION_ERRORS:
            report["unavailable"].append(name)
    try:
        report["services"] = service_states(reader("services"), ("network", "resolver", "management"))
    except OBSERVATION_ERRORS:
        report["unavailable"].append("services")
    return report


def capacity(name):
    """Only report space for an open directory on the expected block device."""
    path, source = VOLUMES[name]
    device = os.stat(source)
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        if not stat.S_ISBLK(device.st_mode) or os.fstat(fd).st_dev != device.st_rdev:
            raise ValueError("MOUNT_MISMATCH")
        volume = os.fstatvfs(fd)
        if not (volume.f_frsize > 0 and volume.f_blocks > 0
                and 0 <= volume.f_bavail <= volume.f_blocks and 0 <= volume.f_favail <= volume.f_files):
            raise ValueError("CAPACITY_INVALID")
        after = os.stat(source)
        if not stat.S_ISBLK(after.st_mode) or after.st_rdev != device.st_rdev or os.stat(path).st_dev != device.st_rdev:
            raise ValueError("MOUNT_CHANGED")
        return {"availableBytes": volume.f_bavail * volume.f_frsize, "totalBytes": volume.f_blocks * volume.f_frsize,
                "availableInodes": volume.f_favail, "totalInodes": volume.f_files,
                "readOnly": bool(volume.f_flag & os.ST_RDONLY)}
    finally:
        os.close(fd)


def connection_guidance(report):
    result = []
    if "addresses" in report["unavailable"]:
        result.append("NIC state unavailable. Check the local network service.")
    elif not report["interfaces"]:
        result.append("No non-loopback NIC observed. Check the cable, NIC and driver.")
    elif not report["managementConfigured"]:
        result.append("Management NIC unverified. A Docker bridge IP is not the management URL.")
    else:
        matches = [item for item in report["interfaces"] if item["management"]]
        if len(matches) != 1:
            result.append("Management NIC missing or ambiguous. Check the original wired adapter.")
        elif matches[0]["state"] in ("DOWN", "LOWERLAYERDOWN", "DORMANT", "NOTPRESENT"):
            result.append("Management link unavailable. Check cable and switch port.")
        elif not matches[0]["addresses"]:
            result.append("Management IPv4 missing. Check DHCP or the configured static address.")
        elif "routes" not in report["unavailable"] and report["defaultRoutes"] and not any(
                route["interface"] == matches[0]["interface"] for route in report["defaultRoutes"]):
            result.append("Default route uses another NIC. Check the management LAN subnet.")
    if report["services"].get("management") in ("inactive", "failed"):
        result.append("Management service unavailable. Check DATA and service health before pairing.")
    if report["services"].get("resolver") in ("inactive", "failed"):
        result.append("Resolver unavailable. Check LAN name resolution for the configured hostname.")
    return result


def lines(report, *, include_guidance=True):
    result = ["Read-only network diagnostics (local observations, not WAN/DNS/TLS acceptance)."]
    for item in report["interfaces"][:16]:
        result.append("%s %s: %s | IPv4 %s" % ("Management NIC" if item["management"] else "NIC",
                      item["interface"], item["state"], ", ".join(item["addresses"][:8]) or "none"))
    for route in report["defaultRoutes"][:16]:
        result.append("Default route: %s via %s" % (route["interface"], route["gateway"] or "on-link"))
    if not report["defaultRoutes"] and "routes" not in report["unavailable"]:
        result.append("No default IPv4 route observed. A same-subnet LAN may still work.")
    for name, state in report["services"].items():
        result.append("Service %s: %s" % (name, state))
    if report["unavailable"]:
        result.append("Observation unavailable: " + ", ".join(report["unavailable"]))
    if len(report["interfaces"]) > 16 or len(report["defaultRoutes"]) > 16 or any(len(i["addresses"]) > 8 for i in report["interfaces"]):
        result.append("Display limited to 16 NICs/routes and 8 addresses per NIC.")
    if include_guidance:
        result.extend(connection_guidance(report))
    result += ["Use the configured management hostname and verify its TLS fingerprint.",
               "An assigned address does not prove client reachability or DNS resolution.",
               "No pairing token, password, SSID or private key is included."]
    return result


def memory_capacity():
    with open("/proc/meminfo", "rb") as source:
        raw = source.read(16385)
    if len(raw) > 16384:
        raise ValueError("MEMORY_OBSERVATION_TOO_LARGE")
    sizes = {}
    for line in raw.splitlines():
        if line.startswith((b"MemTotal:", b"MemAvailable:")):
            match = re.fullmatch(rb"(MemTotal|MemAvailable):[ \t]+([0-9]{1,16})[ \t]+kB", line)
            if not match or match[1] in sizes:
                raise ValueError("INVALID_MEMORY_OBSERVATION")
            sizes[match[1]] = int(match[2]) * 1024
    if sizes[b"MemTotal"] <= 0 or sizes[b"MemAvailable"] > sizes[b"MemTotal"]:
        raise ValueError("INVALID_MEMORY_CAPACITY")
    return {"availableBytes": sizes[b"MemAvailable"], "totalBytes": sizes[b"MemTotal"]}


def boot_slot(files):
    raw, _ = files.read("run/dotger/boot-slot", 2)
    if raw not in (b"A\n", b"B\n", b"R\n"):
        raise ValueError("INVALID_BOOT_SLOT")
    return raw[:1].decode("ascii")


def uptime():
    return time.clock_gettime_ns(time.CLOCK_BOOTTIME) // 1_000_000_000


def system_state(reader):
    value = reader("system").strip()
    if value not in ("initializing", "starting", "running", "degraded", "maintenance", "stopping", "offline"):
        raise ValueError("UNKNOWN_SYSTEM_STATE")
    return value


def local_status(files, reader=query, *, console_view=False):
    """Independent probes keep useful information available when DATA or Docker fails."""
    missing = []

    def sample(key, probe, *args):
        try:
            return probe(*args)
        except OBSERVATION_ERRORS:
            missing.append(key)
            return None

    def configured_mac():
        raw, _ = files.read("run/systemd/network/10-dotger-management.network", 4096)
        return management_mac(raw)

    boot = {"slot": sample("boot.slot", boot_slot, files), "uptimeSeconds": sample("boot.uptimeSeconds", uptime),
            "systemState": sample("boot.systemState", system_state, reader)}
    memory = sample("memory", memory_capacity)
    volumes = {name: sample("filesystems." + name, capacity, name) for name in VOLUMES}
    core = sample("coreServices", lambda: service_states(reader("core"), COMMANDS["core"][2:]))
    network = observe(reader, expected_mac=sample("network.management", configured_mac))
    missing.extend("network." + key for key in network["unavailable"])

    warnings = connection_guidance(network)
    if boot["systemState"] and boot["systemState"] != "running":
        warnings.append("System state is %s. Review boot progress and failed units." % boot["systemState"])
    if boot["slot"] == "R":
        warnings.append("Recovery slot. Normal application services are intentionally disabled.")
    elif any(value != "active" for value in (*network["services"].values(), *(core or {}).values())):
        warnings.append("Some services are not active. Check boot progress and DATA before restarting.")
    if memory and not memory["availableBytes"]:
        warnings.append("No available memory reported. Review active workloads.")
    for name, volume in volumes.items():
        if volume is None:
            warnings.append(name + " capacity unverified. Check the boot disk and recovery diagnostics.")
        elif name == "root":
            if not volume["readOnly"]:
                warnings.append("The OS root is unexpectedly writable.")
        else:
            if not volume["availableBytes"] or not volume["availableInodes"]:
                warnings.append(name + " space or inodes exhausted. Preserve backups before cleanup.")
            # The interactive unit deliberately presents read-only bind mounts.
            if volume["readOnly"] and not console_view:
                warnings.append(name + " is read-only in this mount namespace. Verify the host mount.")

    return {"schemaVersion": 1, "format": "dotger-local-status-v1", "configurationChanged": False,
            "result": "incomplete" if missing else "attention" if warnings else "observed",
            "boot": boot, "memory": memory, "filesystems": volumes, "coreServices": core,
            "network": network, "unavailable": missing, "warnings": warnings}


def status_lines(report, *, console_view=False):
    def size(value):
        return ("%.1f MiB" % (value / (1 << 20)) if value < 1 << 30 else "%.2f GiB" % (value / (1 << 30)))

    def space(value):
        return "%s available of %s" % (size(value["availableBytes"]), size(value["totalBytes"]))

    seconds = report["boot"]["uptimeSeconds"]
    elapsed = "unknown" if seconds is None else "%dd %02dh %02dm" % (seconds // 86400, seconds // 3600 % 24, seconds // 60 % 60)
    rows = ["Local status: %s | boot slot %s | %s | uptime %s" %
            (report["result"], report["boot"]["slot"] or "unknown", report["boot"]["systemState"] or "unknown", elapsed)]
    if report["memory"]:
        rows.append("RAM: " + space(report["memory"]))
    for name, volume in report["filesystems"].items():
        if volume:
            mode = "" if console_view else (" ro" if volume["readOnly"] else " rw")
            rows.append("%s%s: %s | free inodes: %d" % (name, mode, space(volume), volume["availableInodes"]))
    if report["unavailable"]:
        rows.append("Unavailable: " + ", ".join(report["unavailable"]))
    rows.extend(report["warnings"])
    for name, state in (report["coreServices"] or {}).items():
        rows.append("%s: %s" % (name, state))
    rows.extend(lines(report["network"], include_guidance=False))
    return rows
