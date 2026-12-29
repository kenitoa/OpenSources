#!/usr/bin/env python3
"""Candidate read-only live A/B binding collector; never a write context.

Import performs no host observation. collect_binding() explicitly reads the
fixed host authority and block devices; fixture validation grants no authority.
Only direct GPT6 disks and the existing same-partition dm-verity layout qualify.
"""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import stat
import struct
import subprocess
import time
import uuid

import live_update as live

image, oskit = live.image, live.image.oskit
require = image.require
INSTALLATION = Path("/os-state/installation.json")
LIMIT = 1 << 20
FORMAT = "dotger-readonly-update-binding-v1"
SCOPE = "READ_ONLY_SNAPSHOT_NO_WRITE_AUTHORITY"
DATA_BYTES = image.OS_BYTES - image.HASH_BUDGET
SOURCE_FIELDS = {"slot", "release", "releaseSequence", "dataEpoch", "minimumGate", "rootHash", "ukiSha256",
                 "bootId", "requireSecureBoot", "currentSha256", "policySha256", "osIntentSha256", "dataIntentSha256"}
PART_FIELDS = {"number", "name", "startBytes", "lengthBytes", "startLba", "lastLba", "typeGuid", "partuuid"}
NODE_FIELDS = {"kname", "parentKname", "major", "minor", "partition", "startBytes", "sizeBytes", "readOnly", "holders", "slaves"}
_AUTHORITY = object()


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("ascii")


def integer(value, minimum=0):
    require(type(value) is int and minimum <= value <= (1 << 64) - 1, "BINDING_INTEGER_REQUIRED")
    return value


def guid(value):
    require(type(value) is str, "BINDING_UUID_REQUIRED")
    try: parsed = uuid.UUID(value)
    except ValueError: raise image.Rejected("BINDING_UUID_REQUIRED") from None
    require(parsed.int != 0 and str(parsed) == value, "BINDING_UUID_REQUIRED")
    return value


def devnum(value):
    require(type(value) is str and re.fullmatch(r"(?:0|[1-9][0-9]*):(?:0|[1-9][0-9]*)", value), "BINDING_DEVICE_NUMBER_REQUIRED")
    return tuple(integer(int(v)) for v in value.split(":"))


def boot_parameters(raw):
    require(type(raw) is str and len(raw) <= 65536, "BINDING_CMDLINE_LIMIT")
    wanted, result = {"root", "dotger.slot", "dotger.roothash", "dotger.hashoffset"}, {}
    for token in raw.split():
        key, _, value = token.partition("=")
        if key in wanted:
            require(key not in result, "BINDING_AMBIGUOUS_CMDLINE")
            result[key] = value
    require(set(result) == wanted and result["root"] == "dotger" and result["dotger.slot"] in ("A", "B")
            and result["dotger.hashoffset"] == str(DATA_BYTES), "BINDING_PRODUCT_BOOT_REQUIRED")
    oskit.digest(result["dotger.roothash"])
    return result


def validate_installation(value, geometry):
    require(type(value) is dict and set(value) == {"schemaVersion", "installId", "dataUuid", "diskGuid", "partitions"}
            and type(value["schemaVersion"]) is int and value["schemaVersion"] == 1, "BINDING_INSTALLATION_SCHEMA")
    identifiers = [guid(value[k]) for k in ("installId", "dataUuid", "diskGuid")]
    require(len(set(identifiers)) == 3 and type(value["partitions"]) is list and len(value["partitions"]) == 6,
            "BINDING_INSTALLATION_IDENTITIES")
    require(type(geometry) is dict and geometry.get("diskGuid") == value["diskGuid"], "BINDING_DISK_GUID_CHANGED")
    require(type(geometry.get("logicalSectorBytes")) is int and geometry["logicalSectorBytes"] in (512, 4096),
            "BINDING_LOGICAL_SECTOR_UNSUPPORTED")
    integer(geometry.get("deviceBytes"), 64 * image.GIB)
    expected = oskit.layout(geometry["deviceBytes"], geometry["logicalSectorBytes"])
    require(set(geometry) == set(expected) | {"diskGuid"}
            and all(geometry[key] == expected[key] and type(geometry[key]) is type(expected[key])
                    for key in expected if key != "partitions"), "BINDING_GPT_GEOMETRY_SCHEMA")
    actual = geometry["partitions"]
    require(type(actual) is list, "BINDING_GPT_GEOMETRY_SCHEMA")
    require(len(actual) == 6, "BINDING_GPT_SIX_PARTITIONS_REQUIRED")
    for supplied, observed, layout_part in zip(value["partitions"], actual, expected["partitions"]):
        require(type(supplied) is dict and set(supplied) == PART_FIELDS, "BINDING_PARTITION_SCHEMA")
        require(type(observed) is dict and set(observed) == PART_FIELDS
                and all(type(observed[key]) is type(layout_part[key]) and observed[key] == layout_part[key]
                        for key in layout_part), "BINDING_GPT_LAYOUT_UNSUPPORTED")
        for key in ("number", "startBytes", "lengthBytes", "startLba", "lastLba"): integer(supplied[key])
        identifiers.append(guid(supplied["partuuid"]))
        require(supplied == observed, "BINDING_GPT_INSTALLATION_MISMATCH")
    require(len(set(identifiers)) == 9, "BINDING_INSTALLATION_UUID_COLLISION")
    return value


def mountinfo(raw):
    require(type(raw) is str and len(raw) <= LIMIT, "BINDING_MOUNTINFO_LIMIT")
    result, seen = [], set()
    def unescape(value):
        require(not re.search(r"\\(?!040|011|012|134)", value), "BINDING_MOUNT_ESCAPE")
        return re.sub(r"\\(040|011|012|134)", lambda m: chr(int(m[1], 8)), value)
    for line in raw.splitlines():
        require(line.count(" - ") == 1, "BINDING_MOUNTINFO_SCHEMA")
        left, right = (v.split() for v in line.split(" - "))
        require(len(left) >= 6 and len(right) == 3 and left[0].isdigit() and left[1].isdigit()
                and left[0] not in seen, "BINDING_MOUNTINFO_SCHEMA")
        seen.add(left[0]); major, minor = devnum(left[2])
        result.append({"major": major, "minor": minor, "point": unescape(left[4]), "fstype": right[0],
                       "options": left[5].split(","), "superOptions": right[2].split(",")})
    require(result, "BINDING_MOUNTINFO_EMPTY")
    return result


def verity(table, status_value, boot):
    require(type(table) is str and type(status_value) is str and table.count("\n") <= 1 and status_value.count("\n") <= 1,
            "BINDING_SINGLE_VERITY_TARGET_REQUIRED")
    fields, status_fields = table.split(), status_value.split()
    require(len(fields) in (13, 14) and fields[:4] == ["0", str(DATA_BYTES // 512), "verity", "1"]
            and (len(fields) == 13 or fields[13] == "0") and fields[4] == fields[5]
            and fields[6:11] == ["4096", "4096", str(DATA_BYTES // 4096), str(DATA_BYTES // 4096 + 1), "sha256"]
            and fields[11] == boot["dotger.roothash"] and re.fullmatch(r"[a-f0-9]{64}", fields[12]),
            "BINDING_VERITY_TABLE_MISMATCH")
    require(status_fields in (["0", str(DATA_BYTES // 512), "verity", "V"],
                              ["0", str(DATA_BYTES // 512), "verity", "V", "-"]), "BINDING_VERITY_STATUS_INVALID")
    return devnum(fields[4])


def _node(value):
    require(type(value) is dict and set(value) == NODE_FIELDS and type(value["kname"]) is str
            and re.fullmatch(r"[a-zA-Z0-9_-]+", value["kname"]), "BINDING_NODE_SCHEMA")
    for key in ("major", "minor", "partition", "startBytes", "sizeBytes"): integer(value[key])
    require(value["parentKname"] is None if value["partition"] == 0 else
            type(value["parentKname"]) is str and bool(re.fullmatch(r"[a-zA-Z0-9_-]+", value["parentKname"])), "BINDING_NODE_PARENT_SCHEMA")
    require(type(value["readOnly"]) is bool and type(value["holders"]) is list and type(value["slaves"]) is list
            and all(type(v) is str and re.fullmatch(r"[a-zA-Z0-9_-]+", v) for v in value["holders"] + value["slaves"]),
            "BINDING_NODE_SCHEMA")
    return value


def validate_source(source):
    require(type(source) is dict and set(source) == SOURCE_FIELDS and source["slot"] in ("A", "B")
            and type(source["requireSecureBoot"]) is bool, "BINDING_ACCEPTED_SOURCE_SCHEMA")
    for key in ("releaseSequence", "dataEpoch"): integer(source[key], 1)
    integer(source["minimumGate"], 2); image.name(source["release"])
    for key in ("rootHash", "ukiSha256", "currentSha256", "policySha256", "osIntentSha256", "dataIntentSha256"):
        oskit.digest(source[key])
    guid(source["bootId"])
    return source


def validate_facts(facts):
    """Strict domain validation only. Calling this never confers live authority."""
    fields = {"installation", "installationSha256", "source", "cmdline", "bootId", "geometry", "disk", "active", "target",
              "rootMapper", "nodes", "table", "status", "mounts", "allMountedDevices", "swapDevices", "hostNamespace", "parentDiskseq"}
    require(type(facts) is dict and set(facts) == fields, "BINDING_FACT_SCHEMA")
    source, geometry = validate_source(facts["source"]), facts["geometry"]
    integer(facts["parentDiskseq"], 1)
    oskit.digest(facts["installationSha256"])
    require(guid(source["bootId"]) == guid(facts["bootId"]), "BINDING_BOOT_CHANGED")
    boot = boot_parameters(facts["cmdline"])
    require(boot["dotger.slot"] == source["slot"] and boot["dotger.roothash"] == source["rootHash"], "BINDING_SOURCE_BOOT_MISMATCH")
    require(type(geometry) is dict and geometry.get("logicalSectorBytes") in (512, 4096)
            and type(geometry["logicalSectorBytes"]) is int, "BINDING_LOGICAL_SECTOR_UNSUPPORTED")
    integer(geometry["deviceBytes"], 64 * image.GIB)
    validate_installation(facts["installation"], geometry)
    disk, active, target, mapper = (_node(facts[k]) for k in ("disk", "active", "target", "rootMapper"))
    require(disk["partition"] == 0 and disk["startBytes"] == 0 and disk["sizeBytes"] == geometry["deviceBytes"]
            and not disk["readOnly"] and not disk["holders"] and not disk["slaves"], "BINDING_DIRECT_PARENT_REQUIRED")
    require(type(facts["nodes"]) is list and len(facts["nodes"]) == 6, "BINDING_SYSFS_SIX_PARTITIONS_REQUIRED")
    parts, nodes = {v["name"]: v for v in geometry["partitions"]}, {}
    seen = {(disk["major"], disk["minor"]), (mapper["major"], mapper["minor"])}
    require(len(seen) == 2, "BINDING_MAPPER_PARENT_COLLISION")
    for raw in facts["nodes"]:
        node = _node(raw); number = node["partition"]
        require(1 <= number <= 6 and number not in nodes and (node["major"], node["minor"]) not in seen,
                "BINDING_PARTITION_DEVICE_COLLISION")
        expected = geometry["partitions"][number - 1]
        require((node["startBytes"], node["sizeBytes"]) == (expected["startBytes"], expected["lengthBytes"])
                and node["parentKname"] == disk["kname"] and not node["slaves"], "BINDING_SYSFS_GPT_REGION_CHANGED")
        nodes[number] = node; seen.add((node["major"], node["minor"]))
    active_part, target_part = parts["OS_" + source["slot"]], parts["OS_" + ("B" if source["slot"] == "A" else "A")]
    require(active == nodes[active_part["number"]] and target == nodes[target_part["number"]]
            and active != target, "BINDING_INACTIVE_TARGET_REQUIRED")
    require(not target["readOnly"] and not target["holders"] and not target["slaves"], "BINDING_TARGET_IN_USE")
    require(mapper["partition"] == 0 and mapper["readOnly"] and mapper["sizeBytes"] == DATA_BYTES
            and mapper["slaves"] == [active["kname"]] and not mapper["holders"]
            and active["holders"] == [mapper["kname"]], "BINDING_ROOT_TOPOLOGY_MISMATCH")
    require(verity(facts["table"], facts["status"], boot) == (active["major"], active["minor"]), "BINDING_VERITY_BACKING_CHANGED")
    require(type(facts["hostNamespace"]) is dict and set(facts["hostNamespace"]) == {"device", "inode"}, "BINDING_HOST_NAMESPACE_REQUIRED")
    for value in facts["hostNamespace"].values(): integer(value, 1)
    require(type(facts["mounts"]) is list, "BINDING_MOUNT_SCHEMA")
    for mounted in facts["mounts"]:
        require(type(mounted) is dict and set(mounted) == {"major", "minor", "point", "fstype", "options", "superOptions"}
                and type(mounted["point"]) is str and type(mounted["fstype"]) is str
                and all(type(mounted[k]) is list and all(type(v) is str for v in mounted[k]) for k in ("options", "superOptions")),
                "BINDING_MOUNT_SCHEMA")
        integer(mounted["major"]); integer(mounted["minor"])
    for point, device, readonly in (("/", mapper, True), ("/os-state", nodes[5], False), ("/data", nodes[6], False)):
        mounted = [v for v in facts["mounts"] if v.get("point") == point]
        require(len(mounted) == 1 and (mounted[0]["major"], mounted[0]["minor"]) == (device["major"], device["minor"])
                and mounted[0]["fstype"] == "ext4"
                and ("ro" if readonly else "rw") in mounted[0]["options"]
                and ("rw" if readonly else "ro") not in mounted[0]["options"], "BINDING_MOUNT_DEVICE_MISMATCH")
    blocked = {(target["major"], target["minor"]), (disk["major"], disk["minor"])}
    require(not blocked & {(v["major"], v["minor"]) for v in facts["mounts"]}, "BINDING_TARGET_OR_PARENT_IN_USE")
    for key in ("allMountedDevices", "swapDevices"):
        require(type(facts[key]) is list, "BINDING_USAGE_SCHEMA")
        used = set()
        for value in facts[key]: used.add(devnum(value))
        require(not blocked & used, "BINDING_TARGET_OR_PARENT_IN_USE")
    return {"schemaVersion": 1, "format": FORMAT, "scope": SCOPE, "installation": facts["installation"],
            "installationSha256": facts["installationSha256"], "source": source, "geometry": geometry,
            "disk": disk, "active": active, "target": target, "rootMapper": mapper,
            "hostNamespace": facts["hostNamespace"], "parentDiskseq": facts["parentDiskseq"],
            "executionEnabled": False, "raucContextIssued": False}


def validate_snapshot(value):
    fields = {"schemaVersion", "format", "scope", "installation", "installationSha256", "source", "geometry", "disk", "active",
              "target", "rootMapper", "hostNamespace", "parentDiskseq", "executionEnabled", "raucContextIssued"}
    require(type(value) is dict and set(value) == fields and type(value["schemaVersion"]) is int and value["schemaVersion"] == 1
            and value["format"] == FORMAT and value["scope"] == SCOPE
            and value["executionEnabled"] is False and value["raucContextIssued"] is False, "BINDING_SNAPSHOT_SCHEMA")
    validate_source(value["source"]); validate_installation(value["installation"], value["geometry"])
    oskit.digest(value["installationSha256"]); integer(value["parentDiskseq"], 1)
    for key in ("disk", "active", "target", "rootMapper"): _node(value[key])
    require(type(value["hostNamespace"]) is dict and set(value["hostNamespace"]) == {"device", "inode"}, "BINDING_HOST_NAMESPACE_REQUIRED")
    for number in value["hostNamespace"].values(): integer(number, 1)
    return value


def _metadata(info):
    return tuple(getattr(info, k) for k in ("st_dev", "st_ino", "st_rdev", "st_mode", "st_uid", "st_gid"))


class HeldBlock:
    """Read-only descriptor; its existence is never an exclusive writer lease."""
    def __init__(self, kname):
        require(type(kname) is str and re.fullmatch(r"(?:sd[a-z]+[0-9]*|vd[a-z]+[0-9]*|nvme[0-9]+n[0-9]+(?:p[0-9]+)?|dm-[0-9]+)", kname),
                "BINDING_DIRECT_DEVICE_NAME_REQUIRED")
        self.path, self.fd = Path("/dev") / kname, None
        before = self.path.lstat()
        require(stat.S_ISBLK(before.st_mode) and before.st_uid == 0, "BINDING_ROOT_BLOCK_NODE_REQUIRED")
        self.fd = os.open(self.path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
        try:
            self.initial = _metadata(before)
            self.recheck()
            self.geometry = self.query()
        except BaseException:
            self.close(); raise

    def recheck(self):
        require(self.fd is not None and _metadata(os.fstat(self.fd)) == self.initial
                and _metadata(self.path.lstat()) == self.initial, "BINDING_HELD_NODE_CHANGED")

    def query(self):
        import fcntl
        # Linux x86_64 UAPI fs.h: BLKGETSIZE64, BLKSSZGET, BLKGETDISKSEQ.
        return {"sizeBytes": struct.unpack("=Q", fcntl.ioctl(self.fd, 0x80081272, bytes(8)))[0],
                "logicalSectorBytes": struct.unpack("=I", fcntl.ioctl(self.fd, 0x1268, bytes(4)))[0],
                "diskseq": struct.unpack("=Q", fcntl.ioctl(self.fd, 0x80081280, bytes(8)))[0]}

    def verify(self, node, diskseq, sector):
        self.recheck(); current = self.query()
        info = os.fstat(self.fd)
        require(current == self.geometry and current == {"sizeBytes": node["sizeBytes"], "logicalSectorBytes": sector, "diskseq": diskseq}
                and (os.major(info.st_rdev), os.minor(info.st_rdev)) == (node["major"], node["minor"]), "BINDING_HELD_CONNECTION_CHANGED")

    def close(self):
        if self.fd is not None: os.close(self.fd); self.fd = None


def kernel_text(path, limit=LIMIT):
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    try:
        require(stat.S_ISREG(os.fstat(descriptor).st_mode), "BINDING_KERNEL_REGULAR_REQUIRED")
        with os.fdopen(descriptor, "rb", closefd=False) as stream: raw = stream.read(limit + 1)
        require(len(raw) <= limit, "BINDING_KERNEL_INPUT_LIMIT")
        return raw.decode("ascii")
    finally: os.close(descriptor)


def _decimal(path):
    raw = kernel_text(path, 64).strip()
    require(re.fullmatch(r"(?:0|[1-9][0-9]*)", raw), "BINDING_SYSFS_INTEGER")
    return integer(int(raw))


def system_node(path):
    path = Path(path).resolve(strict=True)
    require(path.is_relative_to(Path("/sys/devices")), "BINDING_SYSFS_DEVICE_REQUIRED")
    major, minor = devnum(kernel_text(path / "dev", 64).strip())
    number = _decimal(path / "partition") if (path / "partition").exists() else 0
    readonly = _decimal(path / "ro"); require(readonly in (0, 1), "BINDING_SYSFS_READONLY_INVALID")
    # Kernel partitions expose holders, but have no slaves directory. Only
    # whole gendisks (including dm devices) expose that directory in Linux6.12.
    slave_path = path / "slaves"
    slaves = sorted(v.name for v in slave_path.iterdir()) if not number or slave_path.exists() else []
    return {"kname": path.name, "parentKname": path.parent.name if number else None,
            "major": major, "minor": minor, "partition": number,
            "startBytes": _decimal(path / "start") * 512 if number else 0, "sizeBytes": _decimal(path / "size") * 512,
            "readOnly": readonly == 1,
            "holders": sorted(v.name for v in (path / "holders").iterdir()),
            "slaves": slaves}


def host_namespace():
    own, init = os.stat("/proc/self/ns/mnt"), os.stat("/proc/1/ns/mnt")
    require((own.st_dev, own.st_ino) == (init.st_dev, init.st_ino), "BINDING_HOST_MOUNT_NAMESPACE_REQUIRED")
    return {"device": own.st_dev, "inode": own.st_ino}


def mounted_devices():
    result, seen, total, started = set(), set(), 0, time.monotonic()
    processes = [p for p in Path("/proc").iterdir() if p.name.isdigit()]
    require(len(processes) <= 65536, "BINDING_PROCESS_LIMIT")
    for process in processes:
        try:
            namespace = (process / "ns/mnt").stat()
            key = (namespace.st_dev, namespace.st_ino)
            if key in seen: continue
            raw = kernel_text(process / "mountinfo"); total += len(raw)
            after = (process / "ns/mnt").stat()
            require((after.st_dev, after.st_ino) == key and len(seen) < 1024 and total <= 16 * LIMIT
                    and time.monotonic() - started <= 10, "BINDING_MOUNT_SCAN_CHANGED_OR_LIMIT")
            values = mountinfo(raw)
            result.update(str(v["major"]) + ":" + str(v["minor"]) for v in values)
            # A PID can disappear during read/after-stat. Commit deduplication
            # only after its complete namespace observation parsed successfully.
            seen.add(key)
        except FileNotFoundError:
            require(not process.exists(), "BINDING_INCOMPLETE_MOUNT_OBSERVATION")
    return sorted(result)


def swaps():
    rows = kernel_text(Path("/proc/swaps")).splitlines()
    require(rows and rows[0].split() == ["Filename", "Type", "Size", "Used", "Priority"], "BINDING_SWAP_SCHEMA")
    result = []
    for row in rows[1:]:
        fields = row.split(); require(len(fields) == 5, "BINDING_SWAP_SCHEMA")
        path = Path(re.sub(r"\\([0-7]{3})", lambda m: chr(int(m[1], 8)), fields[0]))
        info = path.stat()
        if stat.S_ISBLK(info.st_mode): result.append(str(os.major(info.st_rdev)) + ":" + str(os.minor(info.st_rdev)))
        else:
            require(stat.S_ISREG(info.st_mode), "BINDING_SWAP_TYPE_UNAVAILABLE")
            result.append(str(os.major(info.st_dev)) + ":" + str(os.minor(info.st_dev)))
    return sorted(set(result))


def dm_read(operation):
    require(operation in ("table", "status"), "BINDING_DM_READ_ONLY")
    result = subprocess.run(["/usr/sbin/dmsetup", operation, "--target", "verity", "dotger-root"],
                            stdin=subprocess.DEVNULL, capture_output=True, timeout=10,
                            env={"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LC_ALL": "C"})
    require(result.returncode == 0 and len(result.stdout) <= 65536 and len(result.stderr) <= 65536, "BINDING_DM_OBSERVATION_FAILED")
    return result.stdout.decode("ascii")


class LinuxCollector:
    def __init__(self): self.held = {}

    def close(self):
        for value in self.held.values(): value.close()
        self.held.clear()

    def observe(self):
        namespace = host_namespace()
        source = live._observe_source()
        installation, installation_hash = live._read(INSTALLATION, private=True)
        boot_id = kernel_text(Path("/proc/sys/kernel/random/boot_id"), 64).strip()
        cmdline = kernel_text(Path("/proc/cmdline"), 65536)
        mounts = mountinfo(kernel_text(Path("/proc/self/mountinfo")))
        root_device = os.stat("/").st_dev
        root_path = (Path("/sys/dev/block") / (str(os.major(root_device)) + ":" + str(os.minor(root_device)))).resolve(strict=True)
        require(root_path.name.startswith("dm-") and kernel_text(root_path / "dm/name", 64).strip() == "dotger-root", "BINDING_ROOT_MAPPER_REQUIRED")
        table, status_value = dm_read("table"), dm_read("status")
        backing = verity(table, status_value, boot_parameters(cmdline))
        active_path = (Path("/sys/dev/block") / (str(backing[0]) + ":" + str(backing[1]))).resolve(strict=True)
        require((active_path / "partition").exists(), "BINDING_ACTIVE_PARTITION_REQUIRED")
        disk_path = active_path.parent
        require(re.fullmatch(r"(?:sd[a-z]+|vd[a-z]+|nvme[0-9]+n[0-9]+)", disk_path.name)
                and not (disk_path / "partition").exists(), "BINDING_DIRECT_PARENT_REQUIRED")
        disk, active, mapper = system_node(disk_path), system_node(active_path), system_node(root_path)
        nodes = sorted((system_node(v) for v in disk_path.iterdir() if (v / "partition").is_file()), key=lambda v: v["partition"])
        wanted_number = 3 if source["slot"] == "A" else 2
        candidates = [v for v in nodes if v["partition"] == wanted_number]
        require(len(candidates) == 1, "BINDING_INACTIVE_TARGET_UNAVAILABLE")
        target = candidates[0]
        selected = {value["kname"]: value for value in (disk, active, target, mapper)}
        require(len(selected) == 4, "BINDING_SELECTED_DEVICE_COLLISION")
        if self.held:
            require(set(selected) == set(self.held), "BINDING_DEVICE_SET_CHANGED")
        else:
            for key in selected: self.held[key] = HeldBlock(key)
        diskseq, sector = _decimal(disk_path / "diskseq"), _decimal(disk_path / "queue/logical_block_size")
        integer(diskseq, 1)
        require(sector in (512, 4096), "BINDING_LOGICAL_SECTOR_UNSUPPORTED")
        for key, value in selected.items():
            self.held[key].verify(value, diskseq if key != mapper["kname"] else self.held[key].geometry["diskseq"], sector)
        with os.fdopen(self.held[disk["kname"]].fd, "rb", closefd=False) as stream:
            geometry = oskit.inspect_image(stream, sector)
        facts = {"installation": installation, "installationSha256": installation_hash, "source": source,
                 "cmdline": cmdline, "bootId": boot_id, "geometry": geometry, "disk": disk, "active": active,
                 "target": target, "rootMapper": mapper, "nodes": nodes, "table": table, "status": status_value,
                 "mounts": mounts, "allMountedDevices": mounted_devices(), "swapDevices": swaps(), "hostNamespace": namespace,
                 "parentDiskseq": diskseq}
        result = validate_facts(facts)
        require(host_namespace() == namespace and kernel_text(Path("/proc/sys/kernel/random/boot_id"), 64).strip() == boot_id
                and live._read(INSTALLATION, private=True)[1] == installation_hash, "BINDING_OBSERVATION_CHANGED")
        return result


class BindingObservation:
    def __init__(self, collector, value, authority):
        require(authority is _AUTHORITY, "BINDING_ACTUAL_COLLECTOR_REQUIRED")
        validate_snapshot(value)
        self._collector, self._raw = collector, canonical(value)
        self.observed_at = time.monotonic()

    def as_dict(self):
        return json.loads(self._raw)

    def revalidate(self):
        require(self._collector.held, "BINDING_OBSERVATION_CLOSED")
        require(canonical(self._collector.observe()) == self._raw, "BINDING_LIVE_SNAPSHOT_CHANGED")
        return self.as_dict()


@contextmanager
def collect_binding():
    """Explicit host action. FD lifetime ends on context exit; no CLI/write API."""
    require(os.name == "posix" and platform.system() == "Linux" and platform.machine() == "x86_64"
            and struct.calcsize("P") == 8 and os.geteuid() == 0, "BINDING_ROOT_LINUX_X86_64_REQUIRED")
    collector = LinuxCollector()
    try:
        first = collector.observe()
        require(canonical(collector.observe()) == canonical(first), "BINDING_LIVE_SNAPSHOT_CHANGED")
        yield BindingObservation(collector, first, _AUTHORITY)
    finally: collector.close()
