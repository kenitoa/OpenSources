#!/usr/bin/env python3
"""Read-only, hash-only inventory of six fixed UEFI public trust variables."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import stat
import struct
import sys
import uuid

GLOBAL = "8be4df61-93ca-11d2-aa0d-00e098032b8c"
DATABASE = "d719b2cb-3d3a-4596-a3bc-dad00e67656f"
VARIABLES = {"PK": GLOBAL, "KEK": GLOBAL, "db": DATABASE, "dbx": DATABASE,
             "SecureBoot": GLOBAL, "SetupMode": GLOBAL}
EFIVARS = "/sys/firmware/efi/efivars"
MAX_VARIABLE_BYTES = 4 * 1024 * 1024
MAX_LISTS = 4096
MAX_ENTRIES = 32768
X509 = "a5c059a1-94e4-4aa7-87b5-ab155c2bf072"
# Names and byte sizes from edk2-stable202502 ImageAuthentication.h.
TYPES = {
    "826ca512-cf10-4ac9-b187-be01496631bd": ("SHA1", 20),
    "c1c41626-504c-4092-aca9-41f936934328": ("SHA256", 32),
    "0b6e5233-a65c-44c9-9407-d9ab83bfc8bd": ("SHA224", 28),
    "ff3e5307-9fd0-48c9-85f1-8ad56c701e01": ("SHA384", 48),
    "093e0fae-a6c4-4f50-9f1b-d41e2b89c19a": ("SHA512", 64),
    "3c5766e8-269c-4e34-aa14-ed776e85b3b6": ("RSA2048", 256),
    "e2b36190-879b-4a3d-ad8d-f2e7bba32784": ("RSA2048_SHA256", 256),
    "67f8444f-8743-48f1-a328-1eaab8736080": ("RSA2048_SHA1", 256),
    "3bd2a492-96c0-4079-b420-fcf98ef103ed": ("X509_SHA256_TIME", 48),
    "7076876e-80c2-4ee6-aad2-28b349a6865b": ("X509_SHA384_TIME", 64),
    "446dbf63-2502-4cda-bcfa-2465d2b0fe9d": ("X509_SHA512_TIME", 80),
}


class InventoryError(RuntimeError):
    """Only fixed error codes may cross the CLI boundary."""


def require(value, code):
    if not value:
        raise InventoryError(code)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def signature_lists(data):
    """Strict framing; retain normal duplicates and opaque vendor formats."""
    require(type(data) is bytes and len(data) <= MAX_VARIABLE_BYTES, "VARIABLE_SIZE_INVALID")
    lists, position, count, seen = [], 0, 0, {}
    while position < len(data):
        require(len(lists) < MAX_LISTS and len(data) - position >= 28, "SIGNATURE_LIST_HEADER_INVALID")
        type_guid = str(uuid.UUID(bytes_le=data[position:position + 16]))
        size, header_size, entry_size = struct.unpack_from("<III", data, position + 16)
        require(28 <= size <= len(data) - position, "SIGNATURE_LIST_SIZE_INVALID")
        require(header_size <= size - 28 and entry_size >= 16, "SIGNATURE_ARRAY_LAYOUT_INVALID")
        array_size = size - 28 - header_size
        require(array_size % entry_size == 0, "SIGNATURE_ARRAY_LAYOUT_INVALID")
        entries_count = array_size // entry_size
        require(count + entries_count <= MAX_ENTRIES, "SIGNATURE_ENTRY_LIMIT")
        known = TYPES.get(type_guid)
        if known or type_guid == X509:
            require(header_size == 0, "KNOWN_SIGNATURE_HEADER_INVALID")
        if known:
            require(entry_size == 16 + known[1], "KNOWN_SIGNATURE_SIZE_INVALID")
        if type_guid == X509:
            require(entry_size > 16, "KNOWN_SIGNATURE_SIZE_INVALID")
        header = data[position + 28:position + 28 + header_size]
        item = {"index": len(lists), "typeGuid": type_guid,
                "type": known[0] if known else ("X509" if type_guid == X509 else "UNSUPPORTED"),
                "bytes": size, "signatureBytes": entry_size,
                "headerBytes": header_size, "headerSha256": sha(header),
                "sha256": sha(data[position:position + size]), "entries": [], "reviewReasons": []}
        if not known and type_guid != X509:
            item["reviewReasons"].append("UNSUPPORTED_SIGNATURE_TYPE")
        if type_guid == X509:
            item["reviewReasons"].append("X509_NOT_PARSED_HASH_ONLY")
        if known and known[0].startswith("X509_"):
            item["reviewReasons"].append("REVOCATION_TIME_NOT_INTERPRETED")
        if entries_count == 0:
            item["reviewReasons"].append("EMPTY_SIGNATURE_LIST")
        for index in range(entries_count):
            start = position + 28 + header_size + index * entry_size
            owner = str(uuid.UUID(bytes_le=data[start:start + 16]))
            payload = data[start + 16:start + entry_size]
            identity = (type_guid, owner, sha(payload))
            entry = {"index": index, "ownerGuid": owner, "payloadBytes": len(payload),
                     "payloadSha256": identity[2]}
            if identity in seen:
                entry["duplicateOf"] = seen[identity]
            else:
                seen[identity] = {"list": len(lists), "entry": index}
            if known and known[0] in ("SHA1", "SHA224", "SHA256", "SHA384", "SHA512"):
                entry["digestHex"] = payload.hex()
            item["entries"].append(entry)
        count += entries_count
        position += size
        lists.append(item)
    return {"lists": lists, "entryCount": count,
            "duplicateEntryCount": sum("duplicateOf" in e for item in lists for e in item["entries"]),
            "reviewRequired": not lists or any(item["reviewReasons"] for item in lists)}


def parse_variable(name, raw):
    require(type(name) is str and name in VARIABLES, "VARIABLE_NAME_INVALID")
    require(type(raw) is bytes and 4 <= len(raw) <= MAX_VARIABLE_BYTES + 4, "VARIABLE_SIZE_INVALID")
    attributes = int.from_bytes(raw[:4], "little")
    payload = raw[4:]
    result = {"name": name, "guid": VARIABLES[name], "attributes": attributes,
              "bytes": len(raw), "rawSha256": sha(raw), "dataSha256": sha(payload),
              "reviewReasons": []}
    # Preserve unfamiliar attributes instead of claiming their semantics.
    if attributes & ~0x7f:
        result["reviewReasons"].append("UNSUPPORTED_VARIABLE_ATTRIBUTES")
        result["payloadInterpretation"] = "UNSUPPORTED_ATTRIBUTES_HASH_ONLY"
        result["reviewRequired"] = True
        return result
    if name in ("SecureBoot", "SetupMode"):
        require(len(payload) == 1 and payload[0] in (0, 1), "MODE_VALUE_INVALID")
        result["value"] = payload[0]
    else:
        result.update(signature_lists(payload))
        if not result["lists"]:
            result["reviewReasons"].append("EMPTY_DATABASE")
    result["reviewRequired"] = bool(result["reviewReasons"]) or result.get("reviewRequired", False)
    return result


def _identity(info):
    return (info.st_dev, info.st_ino, info.st_mode, info.st_nlink, info.st_uid,
            info.st_gid, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def _directory(info):
    require(stat.S_ISDIR(info.st_mode) and info.st_uid == 0
            and not stat.S_IMODE(info.st_mode) & 0o022, "EFIVAR_DIRECTORY_UNTRUSTED")


def _read_stream(descriptor, maximum):
    chunks, consumed = [], 0
    while True:
        chunk = os.read(descriptor, min(65536, maximum + 1 - consumed))
        if not chunk:
            break
        chunks.append(chunk)
        consumed += len(chunk)
        require(consumed <= maximum, "VARIABLE_SIZE_INVALID")
    return b"".join(chunks)


def read_variable(directory, name):
    require(name in VARIABLES, "VARIABLE_NAME_INVALID")
    filename = name + "-" + VARIABLES[name]
    try:
        descriptor = os.open(filename, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK,
                             dir_fd=directory)
    except FileNotFoundError:
        return None
    try:
        info = os.fstat(descriptor)
        require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_uid == 0
                and not stat.S_IMODE(info.st_mode) & 0o022, "EFIVAR_FILE_UNTRUSTED")
        require(0 <= info.st_size <= MAX_VARIABLE_BYTES + 4, "VARIABLE_SIZE_INVALID")
        raw = _read_stream(descriptor, MAX_VARIABLE_BYTES + 4)
        require(_identity(info) == _identity(os.fstat(descriptor)), "VARIABLE_CHANGED")
        return raw, (info.st_dev, info.st_ino)
    finally:
        os.close(descriptor)


def _mount_gate(directory):
    descriptor = os.open("/proc/self/mountinfo", os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW)
    try:
        mountinfo = _read_stream(descriptor, 1024 * 1024).decode("ascii")
    finally:
        os.close(descriptor)
    matches = []
    for line in mountinfo.splitlines():
        fields = line.split()
        if len(fields) >= 10 and fields[4] == EFIVARS:
            separator = fields.index("-") if "-" in fields else -1
            require(separator >= 6 and separator + 3 < len(fields), "MOUNTINFO_INVALID")
            matches.append((fields[2], fields[separator + 1]))
    info = os.fstat(directory)
    require(matches == [(str(os.major(info.st_dev)) + ":" + str(os.minor(info.st_dev)), "efivarfs")],
            "ACTUAL_EFIVARFS_REQUIRED")


def _open_live_directory():
    require(sys.platform == "linux" and hasattr(os, "O_NOFOLLOW")
            and os.open in os.supports_dir_fd, "LINUX_EFIVARFS_UNAVAILABLE")
    descriptor = os.open("/", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        _directory(os.fstat(descriptor))
        for part in EFIVARS.strip("/").split("/"):
            child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC,
                            dir_fd=descriptor)
            os.close(descriptor)
            descriptor = child
            _directory(os.fstat(descriptor))
        _mount_gate(descriptor)
        return descriptor
    except BaseException:
        os.close(descriptor)
        raise


def _snapshot(directory):
    result, seen = {}, {}
    for name in VARIABLES:
        value = read_variable(directory, name)
        if value is None:
            result[name] = None
            continue
        raw, identity = value
        require(identity not in seen, "VARIABLE_PATH_ALIAS")
        seen[identity] = name
        result[name] = (raw, identity)
    return result


def live_inventory():
    descriptor = _open_live_directory()
    try:
        first = _snapshot(descriptor)
        second = _snapshot(descriptor)
        require(first == second, "INVENTORY_CHANGED")
        _mount_gate(descriptor)
    finally:
        os.close(descriptor)
    variables = {name: (parse_variable(name, value[0]) if value is not None else
                       {"name": name, "guid": VARIABLES[name], "status": "ABSENT", "reviewRequired": True})
                 for name, value in first.items()}
    review = any(value["reviewRequired"] for value in variables.values())
    modes_available = all("value" in variables[name] for name in ("SecureBoot", "SetupMode"))
    status = "UNAVAILABLE" if not modes_available else ("REVIEW_REQUIRED" if review else "OBSERVED")
    return {"schemaVersion": 1, "status": status,
            "modeVariablesAvailable": modes_available,
            "scope": "Read-only live UEFI public trust inventory; no trust or boot admission",
            "variables": variables, "twoPassConsistent": True, "atomicSnapshot": False,
            "x509Parsing": "UNAVAILABLE_HASH_ONLY", "spkiExtracted": False,
            "firmwareWrites": False, "keyEnrollment": False, "rotationVerified": False,
            "oemTrustPreservationVerified": False, "sb05Complete": False}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("live",))
    parser.parse_args()
    try:
        result = live_inventory()
        code = 2 if result["status"] == "UNAVAILABLE" else 0
    except InventoryError as error:
        result = {"schemaVersion": 1, "status": "UNAVAILABLE", "errorCode": error.args[0],
                  "firmwareWrites": False, "sb05Complete": False}
        code = 2
    except (OSError, UnicodeError, ValueError):
        result = {"schemaVersion": 1, "status": "UNAVAILABLE", "errorCode": "EFIVAR_READ_UNAVAILABLE",
                  "firmwareWrites": False, "sb05Complete": False}
        code = 2
    print(json.dumps(result, sort_keys=True))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
