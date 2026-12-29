#!/usr/bin/env python3
"""Read-only, bounded structural audit of Dotger amd64 UEFI hybrid ISO files.

This verifies file structures, never firmware execution, Secure Boot signatures,
release authenticity, USB hardware, or production acceptance. FAT16 is the
explicit supported EFI-image format used by the current Dotger media recipe.
Sources: UEFI 2.10 chapters 5 and 13.3.2.1 (including sector-count 0/1).
"""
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
import zlib

SECTOR = 512
ISO_BLOCK = 2048
MAX_ISO_BYTES = 64 * 1024**3
MAX_READ = 4 * 1024**2
ESP_TYPE = uuid.UUID("c12a7328-f81f-11d2-ba4b-00a0c93ec93b").bytes_le


class AuditError(ValueError):
    pass


def require(value, code):
    if not value:
        raise AuditError(code)


def is_link(info):
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, "st_file_attributes", 0)
                                            & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400))


def u16(raw, offset):
    return struct.unpack_from("<H", raw, offset)[0]


def u32(raw, offset):
    return struct.unpack_from("<I", raw, offset)[0]


def crc(raw):
    return zlib.crc32(raw) & 0xffffffff


class Reader:
    def __init__(self, stream, size):
        self.stream, self.size = stream, size

    def read(self, offset, length):
        require(type(offset) is int and type(length) is int and 0 <= length <= MAX_READ
                and 0 <= offset <= self.size and length <= self.size - offset, "IMAGE_RANGE_INVALID")
        self.stream.seek(offset)
        raw = self.stream.read(length)
        require(len(raw) == length, "IMAGE_TRUNCATED")
        return raw


def gpt_header(reader, lba):
    raw = reader.read(lba * SECTOR, SECTOR)
    signature, revision, size, checksum, reserved, here, alternate, first, last, disk_guid, entries, count, stride, array_crc = struct.unpack_from("<8sIIIIQQQQ16sQIII", raw)
    require(signature == b"EFI PART" and revision == 0x10000 and 92 <= size <= SECTOR
            and reserved == 0 and not any(raw[size:]), "GPT_HEADER_INVALID")
    check = bytearray(raw[:size]); check[16:20] = bytes(4)
    require(crc(check) == checksum, "GPT_HEADER_CRC_MISMATCH")
    require(here == lba and first >= 34 and first <= last and disk_guid != bytes(16)
            and 128 <= count <= 4096 and stride in (128, 256) and count * stride >= 16384,
            "GPT_LAYOUT_INVALID")
    array = reader.read(entries * SECTOR, count * stride)
    require(crc(array) == array_crc, "GPT_ARRAY_CRC_MISMATCH")
    return {"here": here, "alternate": alternate, "first": first, "last": last,
            "diskGuid": disk_guid, "entries": entries, "count": count, "stride": stride, "array": array}


def audit_gpt(reader):
    sectors = reader.size // SECTOR
    mbr = reader.read(0, SECTOR)
    require(mbr[510:512] == b"\x55\xaa", "PROTECTIVE_MBR_SIGNATURE_INVALID")
    records = [mbr[446 + i * 16:462 + i * 16] for i in range(4)]
    protective = [row for row in records if row[4] == 0xee]
    require(len(protective) == 1 and all(not any(row) or row[4] == 0xee for row in records),
            "EXACT_PROTECTIVE_MBR_REQUIRED")
    row = protective[0]
    require(row[0] == 0 and u32(row, 8) == 1 and u32(row, 12) == min(sectors - 1, 0xffffffff),
            "PROTECTIVE_MBR_RANGE_INVALID")
    primary, backup = gpt_header(reader, 1), gpt_header(reader, sectors - 1)
    require(primary["alternate"] == sectors - 1 and backup["alternate"] == 1
            and all(primary[key] == backup[key] for key in ("first", "last", "diskGuid", "count", "stride", "array")),
            "GPT_COPIES_DISAGREE")
    array_sectors = (primary["count"] * primary["stride"] + SECTOR - 1) // SECTOR
    require(primary["entries"] >= 2 and primary["entries"] + array_sectors <= primary["first"]
            and primary["last"] < backup["entries"] and backup["entries"] + array_sectors <= sectors - 1,
            "GPT_METADATA_OVERLAP")
    partitions, identities = [], set()
    for offset in range(0, len(primary["array"]), primary["stride"]):
        entry = primary["array"][offset:offset + primary["stride"]]
        if entry[:16] == bytes(16):
            require(not any(entry), "GPT_UNUSED_ENTRY_NOT_EMPTY")
            continue
        identity = entry[16:32]
        start, end, attributes = struct.unpack_from("<QQQ", entry, 32)
        require(identity != bytes(16) and identity not in identities
                and primary["first"] <= start <= end <= primary["last"], "GPT_PARTITION_RANGE_INVALID")
        identities.add(identity)
        partitions.append({"type": entry[:16], "start": start, "end": end, "attributes": attributes})
    ordered = sorted(partitions, key=lambda p: p["start"])
    require(ordered and all(a["end"] < b["start"] for a, b in zip(ordered, ordered[1:])), "GPT_PARTITIONS_OVERLAP")
    esp = [part for part in partitions if part["type"] == ESP_TYPE]
    require(len(esp) == 1 and not esp[0]["attributes"] & 2, "EXACT_DISCOVERABLE_ESP_REQUIRED")
    return esp[0], len(partitions)


def both_endian(raw, offset, width):
    little = int.from_bytes(raw[offset:offset + width], "little")
    big = int.from_bytes(raw[offset + width:offset + width * 2], "big")
    require(little == big, "ISO_ENDIAN_FIELDS_DISAGREE")
    return little


def audit_iso_descriptors(reader):
    primary, catalogs, terminated = None, [], False
    for lba in range(16, 144):
        raw = reader.read(lba * ISO_BLOCK, ISO_BLOCK)
        require(raw[1:6] == b"CD001" and raw[6] == 1, "ISO_DESCRIPTOR_INVALID")
        if raw[0] == 1:
            require(primary is None, "ISO_PRIMARY_DESCRIPTOR_AMBIGUOUS")
            primary = raw
        elif raw[0] == 0:
            require(raw[7:39].rstrip(b"\x00 ") == b"EL TORITO SPECIFICATION", "ISO_BOOT_SYSTEM_UNSUPPORTED")
            catalogs.append(u32(raw, 71))
        elif raw[0] == 255:
            terminated = True
            break
        else:
            require(raw[0] in (2, 3), "ISO_DESCRIPTOR_TYPE_UNSUPPORTED")
    require(primary is not None and terminated and len(catalogs) == 1, "ISO_BOOT_DESCRIPTORS_REQUIRED")
    require(both_endian(primary, 128, 2) == ISO_BLOCK
            and both_endian(primary, 80, 4) * ISO_BLOCK == reader.size, "ISO_VOLUME_SIZE_INVALID")
    require(catalogs[0] > lba and catalogs[0] < reader.size // ISO_BLOCK, "EL_TORITO_CATALOG_RANGE_INVALID")
    return catalogs[0]


def audit_catalog(reader, catalog_lba, esp):
    catalog = reader.read(catalog_lba * ISO_BLOCK, ISO_BLOCK)
    validation = catalog[:32]
    require(validation[0] == 1 and validation[1] in (0, 1, 2, 0xef)
            and validation[2:4] == bytes(2) and validation[30:32] == b"\x55\xaa"
            and sum(struct.unpack("<16H", validation)) & 0xffff == 0, "EL_TORITO_VALIDATION_INVALID")
    candidates = []

    def entry(raw, platform):
        require(raw[0] in (0, 0x88), "EL_TORITO_BOOT_INDICATOR_INVALID")
        if platform == 0xef and raw[0] == 0x88:
            require(raw[1] == 0, "EFI_NO_EMULATION_REQUIRED")
            candidates.append((u32(raw, 8) * ISO_BLOCK, u16(raw, 6)))

    entry(catalog[32:64], validation[1])
    position, final, sections_seen = 64, False, False
    while position < len(catalog) and any(catalog[position:]):
        require(not final and catalog[position] in (0x90, 0x91), "EL_TORITO_SECTION_INVALID")
        sections_seen = True
        final, platform, count = catalog[position] == 0x91, catalog[position + 1], u16(catalog, position + 2)
        require(platform in (0, 1, 2, 0xef) and count > 0 and position + 32 * (count + 1) <= len(catalog),
                "EL_TORITO_SECTION_RANGE_INVALID")
        position += 32
        for _ in range(count):
            entry(catalog[position:position + 32], platform)
            position += 32
    require(not sections_seen or final, "EL_TORITO_FINAL_SECTION_REQUIRED")
    require(len(candidates) == 1, "EXACT_EFI_BOOT_ENTRY_REQUIRED")
    start, count = candidates[0]
    size = (esp["end"] - esp["start"] + 1) * SECTOR
    require(start == esp["start"] * SECTOR and start + size <= reader.size
            and (count in (0, 1) or count * SECTOR == size), "EFI_BOOT_IMAGE_ESP_BINDING_INVALID")
    # UEFI 13.3.2.1 defines count=0/1 as extending to the optical medium end.
    # The independently checked GPT ESP and FAT geometry bound actual reads.
    return start, size


def audit_fat16(reader, start, size):
    require(1024 * 1024 <= size <= 128 * 1024**2, "EFI_FAT_IMAGE_SIZE_UNSUPPORTED")
    boot = reader.read(start, SECTOR)
    bps, spc, reserved, fats, root_entries, total16, media, fat_sectors = struct.unpack_from("<HBHBHHBH", boot, 11)
    total32 = u32(boot, 32)
    require(boot[0] in (0xeb, 0xe9) and boot[510:512] == b"\x55\xaa" and bps == SECTOR
            and spc in (1, 2, 4, 8, 16, 32, 64, 128) and reserved >= 1 and fats == 2
            and root_entries > 0 and fat_sectors > 0 and media in (0xf0, *range(0xf8, 0x100))
            and not (total16 and total32), "EFI_FAT_BPB_INVALID")
    sectors = total16 or total32
    root_sectors = (root_entries * 32 + SECTOR - 1) // SECTOR
    data_sector = reserved + fats * fat_sectors + root_sectors
    clusters = (sectors - data_sector) // spc
    require(sectors * SECTOR == size and data_sector < sectors and 4085 <= clusters < 65525
            and (clusters + 2) * 2 <= fat_sectors * SECTOR, "EFI_FAT16_GEOMETRY_INVALID")
    fat = reader.read(start + reserved * SECTOR, fat_sectors * SECTOR)
    require(fat == reader.read(start + (reserved + fat_sectors) * SECTOR, len(fat))
            and u16(fat, 0) == 0xff00 | media and u16(fat, 2) >= 0xfff8, "EFI_FAT_COPIES_INVALID")
    cluster_bytes = spc * SECTOR

    def chain(first, limit):
        result, visited, current = bytearray(), set(), first
        while True:
            require(2 <= current < min(clusters + 2, 0xfff0) and current not in visited
                    and len(result) + cluster_bytes <= limit, "EFI_FAT_CHAIN_INVALID")
            visited.add(current)
            result += reader.read(start + (data_sector + (current - 2) * spc) * SECTOR, cluster_bytes)
            current = u16(fat, current * 2)
            if current >= 0xfff8:
                return bytes(result)

    def select(directory, name, is_directory):
        found = []
        for offset in range(0, len(directory), 32):
            row = directory[offset:offset + 32]
            if row[0] == 0:
                break
            if row[0] == 0xe5 or row[11] == 0x0f or row[11] & 8:
                continue
            if row[:11] == name:
                found.append(row)
        require(len(found) == 1 and bool(found[0][11] & 16) == is_directory
                and u16(found[0], 20) == 0, "EFI_REMOVABLE_PATH_INVALID")
        return u16(found[0], 26), u32(found[0], 28)

    root = reader.read(start + (reserved + fats * fat_sectors) * SECTOR, root_sectors * SECTOR)
    efi, _ = select(root, b"EFI        ", True)
    directory, _ = select(chain(efi, 1024**2), b"BOOT       ", True)
    loader, length = select(chain(directory, 1024**2), b"BOOTX64 EFI", False)
    require(512 <= length <= 16 * 1024**2, "EFI_LOADER_SIZE_INVALID")
    raw = chain(loader, ((length + cluster_bytes - 1) // cluster_bytes) * cluster_bytes)
    require(len(raw) - cluster_bytes < length <= len(raw), "EFI_LOADER_CHAIN_LENGTH_INVALID")
    raw = raw[:length]
    require(raw[:2] == b"MZ", "EFI_LOADER_DOS_HEADER_INVALID")
    pe = u32(raw, 60)
    require(64 <= pe <= len(raw) - 24 and raw[pe:pe + 4] == b"PE\x00\x00"
            and u16(raw, pe + 4) == 0x8664 and u16(raw, pe + 20) >= 70
            and pe + 24 + u16(raw, pe + 20) <= len(raw)
            and u16(raw, pe + 24) == 0x20b and u16(raw, pe + 24 + 68) == 10,
            "EFI_AMD64_APPLICATION_HEADER_INVALID")
    return {"format": "FAT16", "bytes": size, "loaderPath": "EFI/BOOT/BOOTX64.EFI", "loaderBytes": length}


def open_image(path):
    """Hold Windows images without sharing write or delete access."""
    if os.name != "nt":
        return os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    import ctypes
    import msvcrt
    from ctypes import wintypes
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    create = kernel.CreateFileW
    create.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                       wintypes.LPVOID, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE)
    create.restype = wintypes.HANDLE
    handle = create(str(path), 0x80000000, 1, None, 3, 0x00200000, None)
    if handle == ctypes.c_void_p(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        return msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY)
    except BaseException:
        close = kernel.CloseHandle
        close.argtypes = (wintypes.HANDLE,)
        close.restype = wintypes.BOOL
        close(handle)
        raise


def audit_iso(path):
    """Return structural evidence for one held regular ISO file; never write."""
    path = Path(path).absolute()
    require(not str(path).startswith(("\\\\.\\", "\\\\?\\")), "REGULAR_IMAGE_FILE_REQUIRED")
    require(all(not is_link(component.lstat()) for component in (path, *path.parents)), "IMAGE_LINK_FORBIDDEN")
    before = path.lstat()
    require(stat.S_ISREG(before.st_mode) and before.st_nlink == 1
            and 64 * ISO_BLOCK <= before.st_size <= MAX_ISO_BYTES and before.st_size % ISO_BLOCK == 0,
            "REGULAR_ALIGNED_IMAGE_REQUIRED")
    descriptor = open_image(path)
    with os.fdopen(descriptor, "rb") as stream:
        opened = os.fstat(stream.fileno())
        # Windows Python may expose creation time through path.stat().st_ctime
        # but change time through fstat().st_ctime. Compare that field only
        # between held-FD observations; file identity/mtime bind the pathname.
        identity = ("st_dev", "st_ino", "st_size", "st_mtime_ns")
        require(all(getattr(before, key) == getattr(opened, key) for key in identity), "IMAGE_CHANGED")
        reader = Reader(stream, opened.st_size)
        esp, partitions = audit_gpt(reader)
        catalog = audit_iso_descriptors(reader)
        start, size = audit_catalog(reader, catalog, esp)
        fat = audit_fat16(reader, start, size)
        stream.seek(0); digest, count = hashlib.sha256(), 0
        while chunk := stream.read(1024**2):
            count += len(chunk)
            require(count <= opened.st_size, "IMAGE_CHANGED")
            digest.update(chunk)
        after, published = os.fstat(stream.fileno()), path.lstat()
        require(count == opened.st_size
                and all(getattr(opened, key) == getattr(after, key) == getattr(published, key) for key in identity)
                and opened.st_ctime_ns == after.st_ctime_ns and not is_link(published), "IMAGE_CHANGED")
    return {"schemaVersion": 1, "scope": "file-structure-only", "sha256": digest.hexdigest(), "bytes": opened.st_size,
            "uefiOpticalBootStructureVerified": True, "uefiUsbBootStructureVerified": True,
            "protectiveMBRVerified": True, "primaryGPTVerified": True, "backupGPTVerified": True,
            "partitionCount": partitions, "elToritoPlatform": "EFI", "efiImage": fat,
            "bootTested": False, "physicalHardwareAccepted": False,
            "firmwareSecureBootVerified": False, "releaseAuthenticityVerified": False, "productionAdmission": False}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("inspect",))
    parser.add_argument("image", type=Path)
    args = parser.parse_args()
    try:
        print(json.dumps(audit_iso(args.image), sort_keys=True))
        return 0
    except (AuditError, OSError, ValueError, struct.error) as error:
        print(json.dumps({"accepted": False, "errorCode": str(error) if isinstance(error, AuditError) else "IMAGE_AUDIT_UNAVAILABLE"}))
        return 2


if __name__ == "__main__":
    sys.exit(main())
