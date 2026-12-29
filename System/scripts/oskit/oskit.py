"""Dotger offline image tools. Never opens block devices or modifies firmware.

Generated GPT containers are not bootable OS images. Only new regular files
inside an explicit workspace can be created; stage-slot never arms a boot.
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import struct
import sys
import uuid
import zlib

MIB = 1024 * 1024
GIB = 1024 * MIB
NAMES = ("ESP", "OS_A", "OS_B", "RECOVERY", "OS_STATE", "DATA")
ESP_GUID = "c12a7328-f81f-11d2-ba4b-00a0c93ec93b"
LINUX_GUID = "0fc63daf-8483-4772-8e79-3d69d8477de4"
# Linux generic types are deliberately used in this offline container profile.
# It cannot be promoted to the production product-GUID/root-resolver profile.
PROFILE = "dotger-offline-container-v1"
EFI_GUID = "8be4df61-93ca-11d2-aa0d-00e098032b8c"
CHUNK = MIB


class Rejected(ValueError):
    pass


def strict_json(raw: bytes) -> dict:
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise Rejected("DUPLICATE_JSON_KEY")
            result[key] = value
        return result
    if len(raw) > MIB:
        raise Rejected("METADATA_TOO_LARGE")
    value = json.loads(raw, object_pairs_hook=unique,
                       parse_constant=lambda _: (_ for _ in ()).throw(Rejected("NONFINITE_JSON")))
    if not isinstance(value, dict):
        raise Rejected("OBJECT_REQUIRED")
    return value


def digest(value: str) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[a-f0-9]{64}", value):
        raise Rejected("SHA256_REQUIRED")
    return value


def layout(device_bytes: int, sector: int = 512) -> dict:
    if type(device_bytes) is not int or device_bytes < 64 * GIB:
        raise Rejected("BELOW_MINIMUM")
    if sector not in (512, 4096):
        raise Rejected("UNSUPPORTED_SECTOR")
    if device_bytes % sector:
        raise Rejected("UNALIGNED_DEVICE")
    end = (device_bytes - MIB) // MIB * MIB
    lengths = (GIB, 8 * GIB, 8 * GIB, 4 * GIB, 64 * MIB)
    pos = MIB
    parts = []
    for number, name in enumerate(NAMES, 1):
        size = lengths[number - 1] if number <= 5 else end - pos
        parts.append({"number": number, "name": name, "startBytes": pos,
                      "lengthBytes": size, "startLba": pos // sector,
                      "lastLba": (pos + size) // sector - 1,
                      "typeGuid": ESP_GUID if number == 1 else LINUX_GUID})
        pos += size
    return {"schemaVersion": 1, "profile": PROFILE, "deviceBytes": device_bytes,
            "logicalSectorBytes": sector, "partitions": parts,
            "bootable": False, "productionReady": False}


def gpt_bytes(info: dict, disk_guid: uuid.UUID | None = None) -> tuple[bytes, bytes, bytes, bytes]:
    sector = info["logicalSectorBytes"]
    count = info["deviceBytes"] // sector
    table = bytearray(128 * 128)
    for part in info["partitions"]:
        offset = (part["number"] - 1) * 128
        struct.pack_into("<16s16sQQQ72s", table, offset,
                         uuid.UUID(part["typeGuid"]).bytes_le, uuid.uuid4().bytes_le,
                         part["startLba"], part["lastLba"], 0,
                         part["name"].encode("utf-16-le").ljust(72, b"\0"))
    table_crc = zlib.crc32(table)
    table_sectors = len(table) // sector
    disk_guid = disk_guid or uuid.uuid4()

    def header(current, backup, table_lba):
        raw = bytearray(sector)
        struct.pack_into("<8sIIIIQQQQ16sQIII", raw, 0, b"EFI PART", 0x10000, 92, 0, 0,
                         current, backup, 2 + table_sectors, count - table_sectors - 2,
                         disk_guid.bytes_le, table_lba, 128, 128, table_crc)
        struct.pack_into("<I", raw, 16, zlib.crc32(raw[:92]))
        return bytes(raw)

    mbr = bytearray(sector)
    mbr[446:462] = struct.pack("<B3sB3sII", 0, b"\0\x02\0", 0xEE,
                               b"\xff\xff\xff", 1, min(count - 1, 0xFFFFFFFF))
    mbr[510:512] = b"\x55\xaa"
    return bytes(mbr), header(1, count - 1, 2), bytes(table), header(count - 1, 1, count - table_sectors - 1)


def checked_path(path: Path, workspace: Path, *, exists: bool) -> Path:
    # Check before resolve: resolving first would silently follow symlinks.
    raw_root = Path(os.path.abspath(workspace))
    raw_path = Path(os.path.abspath(path))
    for candidate in (raw_root, raw_path):
        for parent in (candidate, *candidate.parents):
            if parent.is_symlink() or (hasattr(parent, "is_junction") and parent.is_junction()):
                raise Rejected("LINK_PATH_FORBIDDEN")
    root = raw_root.resolve(strict=True)
    target = raw_path.resolve(strict=exists)
    if not root.is_dir() or target == root or not target.is_relative_to(root):
        raise Rejected("OUTSIDE_WORKSPACE")
    if ".runtime" in target.relative_to(root).parts:
        raise Rejected("RUNTIME_PATH_FORBIDDEN")
    if not target.parent.is_dir():
        raise Rejected("PARENT_MISSING")
    if exists:
        st = target.lstat()
        if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
            raise Rejected("SINGLE_LINK_REGULAR_FILE_REQUIRED")
    return target


@contextmanager
def regular_fd(path: Path, writable=False):
    # O_NOFOLLOW plus post-open inode comparison closes final-component races.
    before = path.lstat()
    if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1:
        raise Rejected("SINGLE_LINK_REGULAR_FILE_REQUIRED")
    flags = (os.O_RDWR if writable else os.O_RDONLY) | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    fd = os.open(path, flags)
    try:
        after = os.fstat(fd)
        if (before.st_dev, before.st_ino) != (after.st_dev, after.st_ino) or after.st_nlink != 1:
            raise Rejected("FILE_CHANGED")
        # Advisory exclusion across our own writers. No claim against malicious
        # processes with host filesystem write authority.
        if writable:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with os.fdopen(fd, "r+b" if writable else "rb", closefd=False) as stream:
            yield stream
    finally:
        os.close(fd)


def read_exact(stream, size: int) -> bytes:
    value = stream.read(size)
    if len(value) != size:
        raise Rejected("TRUNCATED_IMAGE")
    return value


def inspect_image(stream, sector: int) -> dict:
    if sector not in (512, 4096):
        raise Rejected("UNSUPPORTED_SECTOR")
    stream.seek(0, os.SEEK_END)
    size = stream.tell()
    expected = layout(size, sector)
    count = size // sector
    stream.seek(0)
    mbr = read_exact(stream, sector)
    if mbr[510:512] != b"\x55\xaa" or mbr[450] != 0xEE:
        raise Rejected("PROTECTIVE_MBR_REQUIRED")
    headers = []
    tables = []
    for lba, backup in ((1, count - 1), (count - 1, 1)):
        stream.seek(lba * sector)
        raw = read_exact(stream, sector)
        values = struct.unpack_from("<8sIIIIQQQQ16sQIII", raw)
        if values[0] != b"EFI PART" or values[1] != 0x10000 or values[2] != 92 or values[4] != 0:
            raise Rejected("GPT_HEADER_INVALID")
        canonical = bytearray(raw[:92])
        struct.pack_into("<I", canonical, 16, 0)
        if zlib.crc32(canonical) != values[3] or values[5:7] != (lba, backup):
            raise Rejected("GPT_HEADER_CRC_OR_LOCATION")
        table_sectors = 16384 // sector
        if values[7:9] != (2 + table_sectors, count - table_sectors - 2):
            raise Rejected("GPT_USABLE_RANGE")
        if values[11:13] != (128, 128) or values[10] != (2 if lba == 1 else count - table_sectors - 1):
            raise Rejected("GPT_TABLE_LAYOUT")
        stream.seek(values[10] * sector)
        table = read_exact(stream, 16384)
        if zlib.crc32(table) != values[13]:
            raise Rejected("GPT_TABLE_CRC")
        headers.append(values)
        tables.append(table)
    if headers[0][9] != headers[1][9] or tables[0] != tables[1]:
        raise Rejected("GPT_COPIES_DISAGREE")
    seen = set()
    parts = []
    for i, target in enumerate(expected["partitions"]):
        typ, ident, start, last, attrs, name = struct.unpack_from("<16s16sQQQ72s", tables[0], i * 128)
        if (str(uuid.UUID(bytes_le=typ)), start, last, attrs, name.decode("utf-16-le").rstrip("\0")) != (
                target["typeGuid"], target["startLba"], target["lastLba"], 0, target["name"]):
            raise Rejected("PRODUCT_LAYOUT_MISMATCH")
        if ident == bytes(16) or ident in seen:
            raise Rejected("PARTUUID_INVALID")
        seen.add(ident)
        parts.append({**target, "partuuid": str(uuid.UUID(bytes_le=ident))})
    if any(tables[0][6 * 128:]):
        raise Rejected("UNEXPECTED_PARTITION")
    return {**expected, "diskGuid": str(uuid.UUID(bytes_le=headers[0][9])), "partitions": parts}


def create_image(path: Path, workspace: Path, size: int, sector: int) -> dict:
    info = layout(size, sector)
    target = checked_path(path, workspace, exists=False)
    parts = gpt_bytes(info)
    # Existing files, device nodes, symlinks, and physical paths cannot be opened.
    fd = os.open(target, os.O_CREAT | os.O_EXCL | os.O_RDWR | getattr(os, "O_BINARY", 0), 0o600)
    try:
        with os.fdopen(fd, "w+b") as stream:
            stream.truncate(size)
            mbr, primary, table, secondary = parts
            stream.seek(0); stream.write(mbr)
            stream.seek(sector); stream.write(primary)
            stream.seek(2 * sector); stream.write(table)
            stream.seek(size - sector - len(table)); stream.write(table)
            stream.seek(size - sector); stream.write(secondary)
            stream.flush(); os.fsync(stream.fileno())
            result = inspect_image(stream, sector)
        return {**result, "path": str(target), "result": "GPT_CONTAINER_CREATED",
                "warning": "No ESP filesystem, OS, DATA filesystem, encryption, UKI or boot enrollment installed"}
    except BaseException:
        # Retain partial file for diagnosis; never silently retry or overwrite it.
        raise


def hash_region(stream, offset: int, length: int, *, on_bytes=None) -> str:
    stream.seek(offset)
    remaining = length
    h = hashlib.sha256()
    while remaining:
        chunk = stream.read(min(CHUNK, remaining))
        if not chunk:
            raise Rejected("TRUNCATED_IMAGE")
        h.update(chunk)
        remaining -= len(chunk)
        if on_bytes is not None:
            on_bytes(length - remaining)
    return h.hexdigest()


def stage_slot(image: Path, source: Path, workspace: Path, sector: int,
               active_slot: str, target_slot: str, expected_sha256: str) -> dict:
    """Write exact 8GiB payload to inactive partition of an offline raw file.

    The SHA must come from an independently authenticated release. This function
    proves byte equality only; no CMS/TUF/PE/verity authentication or activation.
    """
    digest(expected_sha256)
    if active_slot not in ("A", "B") or target_slot not in ("A", "B") or active_slot == target_slot:
        raise Rejected("INACTIVE_SLOT_REQUIRED")
    target = checked_path(image, workspace, exists=True)
    src = checked_path(source, workspace, exists=True)
    if os.path.samefile(src, target):
        raise Rejected("SOURCE_EQUALS_TARGET")
    with regular_fd(target, writable=True) as disk, regular_fd(src) as payload:
        info = inspect_image(disk, sector)
        part = next(p for p in info["partitions"] if p["name"] == "OS_" + target_slot)
        size = os.fstat(payload.fileno()).st_size
        if size != part["lengthBytes"]:
            raise Rejected("EXACT_SLOT_SIZE_REQUIRED")
        if hash_region(payload, 0, size) != expected_sha256:
            raise Rejected("SOURCE_HASH_MISMATCH")
        payload.seek(0)
        disk.seek(part["startBytes"])
        written_hash = hashlib.sha256()
        remaining = size
        while remaining:
            chunk = payload.read(min(CHUNK, remaining))
            if not chunk:
                raise Rejected("SOURCE_CHANGED_INACTIVE_UNTRUSTED")
            disk.write(chunk)
            written_hash.update(chunk)
            remaining -= len(chunk)
        disk.flush(); os.fsync(disk.fileno())
        if written_hash.hexdigest() != expected_sha256 or hash_region(disk, part["startBytes"], size) != expected_sha256:
            raise Rejected("READBACK_MISMATCH_INACTIVE_UNTRUSTED")
        inspect_image(disk, sector)
    return {"result": "INACTIVE_BYTES_STAGED", "targetSlot": target_slot,
            "payloadSha256": expected_sha256, "bytes": size, "bootArmed": False,
            "firmwareOrSignatureVerified": False, "productionReady": False}


def data_gate(os_intent: dict, data_intent: dict, release: str, epoch: int) -> str:
    """Evaluate before SQLite opening/migrations or Docker startup, fail closed."""
    fields = {"schemaVersion", "transactionId", "state", "sourceEpoch", "targetEpoch", "targetRelease"}
    for intent in (os_intent, data_intent):
        if set(intent) != fields or intent["schemaVersion"] != 1:
            return "BLOCKED_INVALID_INTENT"
        if (not isinstance(intent["transactionId"], str) or not re.fullmatch(r"[A-Za-z0-9_-]{8,128}", intent["transactionId"])
                or type(intent["sourceEpoch"]) is not int or type(intent["targetEpoch"]) is not int
                or intent["sourceEpoch"] < 1 or intent["targetEpoch"] < intent["sourceEpoch"]
                or not isinstance(intent["targetRelease"], str) or not re.fullmatch(r"[A-Za-z0-9_.-]{1,128}", intent["targetRelease"])
                or intent["state"] not in ("prepared", "committed")):
            return "BLOCKED_INVALID_INTENT"
    if os_intent != data_intent:
        return "BLOCKED_INTENT_MISMATCH"
    if os_intent["targetRelease"] != release or os_intent["targetEpoch"] != epoch:
        return "BLOCKED_INCOMPATIBLE_RELEASE"
    return "MIGRATION_ONLY" if os_intent["state"] == "prepared" else "NORMAL_RUNTIME"


def secureboot_status(efivars: Path = Path("/sys/firmware/efi/efivars"),
                      lockdown: Path = Path("/sys/kernel/security/lockdown")) -> dict:
    values = {}
    errors = []
    for name in ("SecureBoot", "SetupMode", "AuditMode", "DeployedMode"):
        try:
            path = efivars / (name + "-" + EFI_GUID)
            if path.is_symlink():
                raise Rejected("SYMLINK_VARIABLE")
            with path.open("rb") as stream:
                raw = stream.read(6)
            if len(raw) != 5 or raw[4] not in (0, 1):
                raise Rejected("INVALID_VARIABLE")
            values[name] = raw[4]
        except FileNotFoundError:
            values[name] = None
        except (OSError, Rejected):
            values[name] = None
            errors.append(name + "_READ_FAILED")
    try:
        lock = lockdown.read_text(encoding="ascii")[:256].strip()
    except (OSError, UnicodeError):
        lock = None
    observed = values["SecureBoot"] == 1 and values["SetupMode"] == 0 and values["AuditMode"] != 1
    return {"firmwareVariables": values, "enforcementObserved": observed,
            "profileVerificationRequired": values["AuditMode"] is None or values["DeployedMode"] is None,
            "lockdown": lock, "errors": errors, "trustInventoryVerified": False,
            "artifactChainVerified": False, "remoteAttested": False,
            "productionReady": False, "firmwareWrites": False}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    plan = commands.add_parser("layout")
    plan.add_argument("--size-gib", type=int, required=True)
    plan.add_argument("--sector", type=int, choices=(512, 4096), default=512)
    create = commands.add_parser("create-container")
    create.add_argument("--workspace", type=Path, required=True)
    create.add_argument("--output", type=Path, required=True)
    create.add_argument("--size-gib", type=int, required=True)
    create.add_argument("--sector", type=int, choices=(512, 4096), default=512)
    inspect = commands.add_parser("inspect-container")
    inspect.add_argument("--workspace", type=Path, required=True)
    inspect.add_argument("--image", type=Path, required=True)
    inspect.add_argument("--sector", type=int, choices=(512, 4096), default=512)
    stage = commands.add_parser("stage-slot")
    for name in ("workspace", "image", "source"):
        stage.add_argument("--" + name, type=Path, required=True)
    stage.add_argument("--active-slot", choices=("A", "B"), required=True)
    stage.add_argument("--target-slot", choices=("A", "B"), required=True)
    stage.add_argument("--expected-sha256", required=True)
    stage.add_argument("--sector", type=int, choices=(512, 4096), default=512)
    gate = commands.add_parser("data-gate")
    gate.add_argument("--os-intent", type=Path, required=True)
    gate.add_argument("--data-intent", type=Path, required=True)
    gate.add_argument("--release", required=True)
    gate.add_argument("--epoch", type=int, required=True)
    commands.add_parser("secureboot-status")
    args = parser.parse_args()
    try:
        if args.command == "layout":
            result = layout(args.size_gib * GIB, args.sector)
        elif args.command == "create-container":
            result = create_image(args.output, args.workspace, args.size_gib * GIB, args.sector)
        elif args.command == "inspect-container":
            path = checked_path(args.image, args.workspace, exists=True)
            with regular_fd(path) as stream:
                result = inspect_image(stream, args.sector)
        elif args.command == "stage-slot":
            result = stage_slot(args.image, args.source, args.workspace, args.sector,
                                args.active_slot, args.target_slot, args.expected_sha256)
        elif args.command == "data-gate":
            def read_intent(path):
                with path.open("rb") as stream:
                    return strict_json(stream.read(MIB + 1))
            state = data_gate(read_intent(args.os_intent), read_intent(args.data_intent), args.release, args.epoch)
            print(json.dumps({"state": state, "runtimeStartAllowed": state == "NORMAL_RUNTIME"}))
            return 0 if state == "NORMAL_RUNTIME" else (10 if state == "MIGRATION_ONLY" else 20)
        else:
            result = secureboot_status()
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except (OSError, ValueError, KeyError, StopIteration) as exc:
        print(json.dumps({"result": "REJECTED", "error": str(exc)}), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
