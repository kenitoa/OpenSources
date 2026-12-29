#!/usr/bin/env python3
"""Private, authenticated installer recipes without a target-sized raw file.

This module never opens a target device. Its caller supplies the fixed live
media admission again at apply time; neither recipes nor UI requests select a
different payload, certificate, runtime implementation, or source directory.
"""
from __future__ import annotations

from contextlib import contextmanager
import base64
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import stat
import time
import uuid

import dotger_image as image

PROFILE = "development-virtio-write-stream-v1"
PHYSICAL_PROFILE = "development-physical-ssd-stream-v1"
PROFILES = (PROFILE, PHYSICAL_PROFILE)
MODE = "dotger-stream-recipe-v1"
TARGET_BYTES = 64 * image.GIB
MIN_STAGING_FREE_BYTES = 512 * image.MIB
MIN_MEM_AVAILABLE_BYTES = image.GIB
MEDIA_FIELDS = {"schemaVersion", "mediaId", "profile", "payloadSha256", "releaseManifestSha256",
                "certificateSha256", "completeAdmissionSha256", "completeAdmission", "manifest", "implementationSha256"}
BINDING_FIELDS = MEDIA_FIELDS - {"completeAdmission", "manifest"}
RECIPE_FIELDS = {"schemaVersion", "mode", "logicalBytes", "sectorBytes", "geometry", "installId", "dataUuid",
                 "transactionId", "networkConfiguration", "mediaBinding", "segments", "sourceIdentities",
                 "expectedWholeSha256", "preparedAt", "commonRootIdentity", "recipeDirectory"}
_reader = None


def reader_module():
    global _reader
    if _reader is None:
        import sys
        path = Path(__file__).resolve().parents[1] / "installer-stream/reader.py"
        spec = importlib.util.spec_from_file_location("dotger_installer_stream_reader", path)
        module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = module
        spec.loader.exec_module(module)
        _reader = module
    return _reader


def canonical_sha(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()


def strict_fields(value, keys, code):
    image.require(type(value) is dict and set(value) == keys, code)


def integer(value, minimum=0, maximum=(1 << 63) - 1):
    return type(value) is int and minimum <= value <= maximum


def validate_target_geometry(length,sector,profile):
    image.require(type(sector) is int and sector in (512,4096),"STREAM_RECIPE_GEOMETRY_INVALID")
    if profile==PROFILE:
        image.require(type(length) is int and length==TARGET_BYTES,"STREAM_DEV_EXACT_64_GIB_REQUIRED")
    else:
        image.require(profile==PHYSICAL_PROFILE and type(length) is int
                      and TARGET_BYTES<=length<=1024*image.GIB and length%sector==0,
                      "STREAM_PHYSICAL_GEOMETRY_INVALID")


def relative(value):
    image.require(type(value) is str and value and len(value) <= 4096 and "\\" not in value and ":" not in value,
                  "STREAM_RELATIVE_SOURCE_REQUIRED")
    parts = value.split("/")
    image.require(all(part not in ("", ".", "..") and len(part) <= 255 and all(32 <= ord(c) < 127 for c in part)
                      for part in parts), "STREAM_RELATIVE_SOURCE_REQUIRED")
    return parts


def file_identity(path):
    info = Path(path).lstat()
    image.require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_uid == 0
                  and info.st_mode & 0o022 == 0, "STREAM_ROOT_OWNED_SINGLE_LINK_SOURCE_REQUIRED")
    return {"device": info.st_dev, "inode": info.st_ino, "bytes": info.st_size, "uid": info.st_uid,
            "gid": info.st_gid, "mode": stat.S_IMODE(info.st_mode), "mtimeNs": info.st_mtime_ns, "ctimeNs": info.st_ctime_ns}


def checked_source(root, name):
    parts = relative(name)
    parent = Path(root)
    for part in parts[:-1]:
        parent /= part
        info = parent.lstat()
        image.require(stat.S_ISDIR(info.st_mode) and info.st_uid == 0 and info.st_mode & 0o022 == 0,
                      "STREAM_TRUSTED_SOURCE_ANCESTOR_REQUIRED")
    path = parent / parts[-1]
    file_identity(path)
    return path


def root_identity(root):
    root = image.private_directory(root, root_required=True)
    info = root.stat()
    return {"device": info.st_dev, "inode": info.st_ino, "uid": info.st_uid, "gid": info.st_gid,
            "mode": stat.S_IMODE(info.st_mode)}


def staging_capacity(directory):
    """Conservative floor only; this is not a measured minimum-RAM admission."""
    volume = os.statvfs(directory)
    free = volume.f_bavail * volume.f_frsize
    matches = re.findall(r"^MemAvailable:\s+([0-9]+) kB$", Path("/proc/meminfo").read_text("ascii"), re.MULTILINE)
    image.require(len(matches) == 1, "STREAM_MEMORY_OBSERVATION_REQUIRED")
    available = int(matches[0]) * 1024
    image.require(free >= MIN_STAGING_FREE_BYTES and available >= MIN_MEM_AVAILABLE_BYTES,
                  "STREAM_STAGING_OR_MEMORY_RESERVE_REQUIRED")
    return {"filesystemAvailableBytes": free, "memAvailableBytes": available,
            "filesystemReserveBytes": MIN_STAGING_FREE_BYTES, "memoryReserveBytes": MIN_MEM_AVAILABLE_BYTES,
            "minimumMemoryAccepted": False}


def validate_media(value, root):
    strict_fields(value, MEDIA_FIELDS, "STREAM_EXACT_MEDIA_ADMISSION_REQUIRED")
    image.require(value["schemaVersion"] == 1 and type(value["schemaVersion"]) is int
                  and value["profile"] in PROFILES, "STREAM_DEVELOPMENT_PROFILE_REQUIRED")
    image.name(value["mediaId"])
    for key in ("payloadSha256", "releaseManifestSha256", "certificateSha256", "completeAdmissionSha256", "implementationSha256"):
        image.oskit.digest(value[key])
    receipt = value["completeAdmission"]
    image.require(type(receipt) is dict and type(receipt.get("schemaVersion")) is int and receipt.get("schemaVersion") == 1
                  and receipt.get("format") == "dotger-complete-image-receipt-v1"
                  and receipt.get("result") == "INSTALL_IMAGE_CREATED" and receipt.get("completeImage") is True
                  and receipt.get("filesystemsInitialized") == list(image.oskit.NAMES), "STREAM_COMPLETE_MEDIA_ADMISSION_REQUIRED")
    receipt_path = checked_source(root, "payload/complete-image-admission.json")
    manifest_path = checked_source(root, "payload/release/release-manifest.json")
    certificate = checked_source(root, "payload/release-cert.pem")
    image.require(image.sha(receipt_path) == value["completeAdmissionSha256"]
                  and image.json_read(receipt_path) == receipt
                  and image.sha(manifest_path) == value["releaseManifestSha256"], "STREAM_MEDIA_BYTES_CHANGED")
    manifest = image.verify_release(Path(root) / "payload/release", certificate, value["certificateSha256"])
    image.require(manifest == value["manifest"] and receipt["certificateSha256"] == value["certificateSha256"]
                  and receipt["releaseManifestSha256"] == value["releaseManifestSha256"], "STREAM_MEDIA_RELEASE_CHANGED")
    for key in ("release", "roots", "ukis", "bootManager"):
        image.require(receipt[key] == manifest[key], "STREAM_COMPLETE_RELEASE_PAIRING_CHANGED")
    return {key: value[key] for key in sorted(BINDING_FIELDS)}, manifest


class GPTView:
    """Bounded GPT metadata only; arbitrary partition data reads are forbidden."""
    def __init__(self, length, regions):
        image.require(integer(length, 1), "STREAM_GPT_LENGTH_INVALID")
        self.length, self.regions, self.position = length, tuple(regions), 0
        for start, raw in self.regions:
            image.require(integer(start) and type(raw) is bytes and 0 < len(raw) <= 16384
                          and start + len(raw) <= length, "STREAM_GPT_REGION_INVALID")

    def seek(self, offset, whence=os.SEEK_SET):
        image.require(type(offset) is int and whence in (os.SEEK_SET, os.SEEK_END), "STREAM_GPT_SEEK_INVALID")
        position = offset if whence == os.SEEK_SET else self.length + offset
        image.require(0 <= position <= self.length, "STREAM_GPT_SEEK_INVALID")
        self.position = position
        return position

    def tell(self):
        return self.position

    def read(self, size):
        image.require(integer(size, 0, 16384), "STREAM_GPT_READ_INVALID")
        for start, raw in self.regions:
            if start <= self.position and self.position + size <= start + len(raw):
                result = raw[self.position - start:self.position - start + size]
                self.position += size
                return result
        raise image.Rejected("STREAM_GPT_NON_METADATA_READ")


def fixed_gpt(length, sector):
    info = image.oskit.layout(length, sector)
    mbr, primary, table, secondary = image.oskit.gpt_bytes(info)
    regions = [(0, mbr), (sector, primary), (2 * sector, table),
               (length - sector - len(table), table), (length - sector, secondary)]
    # inspect_image reuses the exact generated bytes; PARTUUIDs are never regenerated.
    return image.oskit.inspect_image(GPTView(length, regions), sector), regions


def complete_segments(length, regions):
    result, position = [], 0
    for item in sorted(regions, key=lambda x: x["offset"]):
        offset = item["offset"]
        image.require(offset >= position, "STREAM_SEGMENT_OVERLAP")
        if offset > position:
            result.append({"type": "zero", "offset": position, "length": offset - position})
        result.append(item)
        position = offset + item["length"]
    image.require(position <= length, "STREAM_SEGMENT_BEYOND_IMAGE")
    if position < length:
        result.append({"type": "zero", "offset": position, "length": length - position})
    return result


def parse_segments(length, values):
    module = reader_module()
    image.require(type(values) is list and 1 <= len(values) <= module.MAX_SEGMENTS, "STREAM_SEGMENT_LIMIT")
    position, parsed = 0, []
    for item in values:
        image.require(type(item) is dict and item.get("type") in ("zero", "inline", "file"), "STREAM_SEGMENT_KIND_INVALID")
        kind = item["type"]
        keys = {"type", "offset", "length"}
        keys |= {"data"} if kind == "inline" else {"path", "sourceOffset", "sha256"} if kind == "file" else set()
        strict_fields(item, keys, "STREAM_SEGMENT_FIELDS_INVALID")
        image.require(integer(item["offset"]) and integer(item["length"], 1) and item["offset"] == position,
                      "STREAM_EXPLICIT_FULL_COVERAGE_REQUIRED")
        position += item["length"]
        image.require(position <= length, "STREAM_SEGMENT_BEYOND_IMAGE")
        if kind == "inline":
            image.require(type(item["data"]) is str and len(item["data"]) <= 90000, "STREAM_INLINE_INVALID")
            try:
                raw = base64.b64decode(item["data"], validate=True)
            except (ValueError, TypeError) as exc:
                raise image.Rejected("STREAM_INLINE_INVALID") from exc
            image.require(len(raw) == item["length"], "STREAM_INLINE_LENGTH_INVALID")
            parsed.append(module.InlineSegment(item["offset"], raw))
        elif kind == "file":
            relative(item["path"]); image.oskit.digest(item["sha256"])
            image.require(integer(item["sourceOffset"]), "STREAM_SOURCE_OFFSET_INVALID")
            parsed.append(module.FileSegment(item["offset"], item["length"], item["path"], item["sourceOffset"], item["sha256"]))
    image.require(position == length, "STREAM_EXPLICIT_FULL_COVERAGE_REQUIRED")
    return module.validate_segments(length, parsed)


def gpt_geometry(recipe):
    inline = [(segment["offset"], base64.b64decode(segment["data"], validate=True))
              for segment in recipe["segments"] if segment["type"] == "inline"]
    size, sector = recipe["logicalBytes"], recipe["sectorBytes"]
    expected = {(0, sector), (sector, sector), (2 * sector, 16384), (size - sector - 16384, 16384), (size - sector, sector)}
    image.require(len(inline) == 5 and {(offset, len(raw)) for offset, raw in inline} == expected,
                  "STREAM_EXACT_GPT_INLINE_REGIONS_REQUIRED")
    return image.oskit.inspect_image(GPTView(recipe["logicalBytes"], inline), recipe["sectorBytes"])


def validate_recipe(recipe, root, authenticated_media):
    strict_fields(recipe, RECIPE_FIELDS, "STREAM_RECIPE_FIELDS_INVALID")
    image.require(type(recipe["schemaVersion"]) is int and recipe["schemaVersion"] == 1 and recipe["mode"] == MODE,
                  "STREAM_RECIPE_SCHEMA_INVALID")
    validate_target_geometry(recipe["logicalBytes"],recipe["sectorBytes"],authenticated_media.get("profile"))
    image.oskit.digest(recipe["expectedWholeSha256"])
    image.require(integer(recipe["preparedAt"]), "STREAM_RECIPE_TIME_INVALID")
    for key in ("installId", "dataUuid"):
        image.require(type(recipe[key]) is str and str(uuid.UUID(recipe[key])) == recipe[key], "STREAM_UUID_INVALID")
    image.require(type(recipe["transactionId"]) is str and re.fullmatch(r"install_[a-f0-9]{32}", recipe["transactionId"]),
                  "STREAM_TRANSACTION_INVALID")
    parts = relative(recipe["recipeDirectory"])
    image.require(len(parts) == 2 and parts[0] == "work" and re.fullmatch(r"plan_[a-f0-9]{32}", parts[1]),
                  "STREAM_FIXED_TRANSACTION_DIRECTORY_REQUIRED")
    image.require(canonical_sha(recipe["commonRootIdentity"]) == canonical_sha(root_identity(root)), "STREAM_COMMON_ROOT_CHANGED")
    binding, manifest = validate_media(authenticated_media, root)
    image.require(canonical_sha(recipe["mediaBinding"]) == canonical_sha(binding), "STREAM_MEDIA_BINDING_CHANGED")
    if recipe["networkConfiguration"] is not None:
        import network
        network.validate(recipe["networkConfiguration"])
    parsed = parse_segments(recipe["logicalBytes"], recipe["segments"])
    image.require(canonical_sha(gpt_geometry(recipe)) == canonical_sha(recipe["geometry"]), "STREAM_GPT_RECIPE_CHANGED")
    identities = recipe["sourceIdentities"]
    expected_paths = {s.path for s in parsed if type(s) is reader_module().FileSegment}
    image.require(type(identities) is dict and set(identities) == expected_paths, "STREAM_SOURCE_IDENTITY_SET_CHANGED")
    for path in expected_paths:
        image.require(canonical_sha(file_identity(checked_source(root, path))) == canonical_sha(identities[path]),
                      "STREAM_SOURCE_IDENTITY_CHANGED")
    # Every data-bearing partition must use the exact signed source or fixed personalized staging.
    by_offset = {s["offset"]: s for s in recipe["segments"] if s["type"] == "file"}
    for part in recipe["geometry"]["partitions"]:
        item = by_offset.get(part["startBytes"])
        image.require(item is not None and item["length"] == part["lengthBytes"] and item["sourceOffset"] == 0,
                      "STREAM_PARTITION_SOURCE_REQUIRED")
        if part["name"] in ("OS_A", "OS_B", "RECOVERY"):
            meta = manifest["roots"]["recovery" if part["name"] == "RECOVERY" else "os"]
            image.require(item["path"] == "payload/release/" + meta["path"] and item["sha256"] == meta["sha256"],
                          "STREAM_SIGNED_ROOT_PAIRING_CHANGED")
        else:
            filename = "esp.fat" if part["name"] == "ESP" else part["name"] + ".ext4"
            image.require(item["path"] == recipe["recipeDirectory"] + "/" + filename, "STREAM_STAGING_PATH_CHANGED")
    image.require(len(by_offset) == 6, "STREAM_EXACT_SIX_PARTITION_SOURCES_REQUIRED")
    return parsed


@contextmanager
def open_source(recipe, root, authenticated_media):
    parsed = validate_recipe(recipe, root, authenticated_media)
    descriptor = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        info = os.fstat(descriptor)
        image.require({"device": info.st_dev, "inode": info.st_ino, "uid": info.st_uid, "gid": info.st_gid,
                       "mode": stat.S_IMODE(info.st_mode)} == recipe["commonRootIdentity"], "STREAM_COMMON_ROOT_CHANGED")
        with reader_module().VirtualImage(descriptor, recipe["logicalBytes"], parsed) as source:
            yield source
    finally:
        os.close(descriptor)


def preflight_recipe(recipe, root, authenticated_media):
    digest, count = hashlib.sha256(), 0
    with open_source(recipe, root, authenticated_media) as source:
        while count < recipe["logicalBytes"]:
            chunk = source.read(min(image.MIB, recipe["logicalBytes"] - count))
            image.require(bool(chunk), "STREAM_PREPASS_TRUNCATED")
            digest.update(chunk); count += len(chunk)
        image.require(source.read(1) == b"" and source.tell() == recipe["logicalBytes"], "STREAM_SUCCESSFUL_EOF_REQUIRED")
    return digest.hexdigest()


def prepare_recipe(release, certificate, pin, common_root, private_transaction, target_bytes, sector,
                   network_configuration, authenticated_media):
    image.ensure_linux(); image.require(os.geteuid() == 0, "ROOT_STREAM_BUILDER_REQUIRED")
    validate_target_geometry(target_bytes,sector,authenticated_media.get("profile"))
    root = image.private_directory(common_root, root_required=True)
    image.require(Path(release) == root / "payload/release" and Path(certificate) == root / "payload/release-cert.pem",
                  "STREAM_FIXED_PAYLOAD_PATH_REQUIRED")
    binding, manifest = validate_media(authenticated_media, root)
    image.require(pin == binding["certificateSha256"], "STREAM_CERTIFICATE_PIN_CHANGED")
    directory = Path(private_transaction)
    image.require(directory.parent == root / "work" and re.fullmatch(r"plan_[a-f0-9]{32}", directory.name),
                  "STREAM_FIXED_TRANSACTION_DIRECTORY_REQUIRED")
    image.private_directory(directory.parent, root_required=True)
    image.require(not directory.exists() and not directory.is_symlink(), "STREAM_NEW_TRANSACTION_REQUIRED")
    if network_configuration is not None:
        import network
        network.validate(network_configuration)
    capacity_before = staging_capacity(directory.parent)
    geometry, gpt = fixed_gpt(target_bytes, sector)
    directory.mkdir(mode=0o700)
    install_id, data_uuid, transaction = str(uuid.uuid4()), str(uuid.uuid4()), "install_" + uuid.uuid4().hex
    stages = {name: image.stage_state_filesystem(name, manifest, geometry, directory, install_id, data_uuid,
                                               transaction, network_configuration) for name in ("OS_STATE", "DATA")}
    stages["ESP"] = image.stage_esp_filesystem(manifest, release, directory, sector)
    capacity_after = staging_capacity(directory)
    image.atomic_json(directory / "staging-capacity.json", {"before": capacity_before, "afterStaging": capacity_after})
    regions = [{"type": "inline", "offset": offset, "length": len(raw), "data": base64.b64encode(raw).decode("ascii")}
               for offset, raw in gpt]
    identities = {}
    for part in geometry["partitions"]:
        if part["name"] in stages:
            path, digest = stages[part["name"]], image.sha(stages[part["name"]])
        else:
            metadata = manifest["roots"]["recovery" if part["name"] == "RECOVERY" else "os"]
            path, digest = Path(release) / metadata["path"], metadata["sha256"]
        name = path.relative_to(root).as_posix()
        identities[name] = file_identity(checked_source(root, name))
        image.require(identities[name]["bytes"] == part["lengthBytes"], "STREAM_SOURCE_EXACT_LENGTH_REQUIRED")
        regions.append({"type": "file", "offset": part["startBytes"], "length": part["lengthBytes"],
                        "path": name, "sourceOffset": 0, "sha256": digest})
    recipe = {"schemaVersion": 1, "mode": MODE, "logicalBytes": target_bytes, "sectorBytes": sector,
              "geometry": geometry, "installId": install_id, "dataUuid": data_uuid, "transactionId": transaction,
              "networkConfiguration": network_configuration, "mediaBinding": binding,
              "segments": complete_segments(target_bytes, regions), "sourceIdentities": identities,
              "expectedWholeSha256": "0" * 64, "preparedAt": int(time.time()), "commonRootIdentity": root_identity(root),
              "recipeDirectory": directory.relative_to(root).as_posix()}
    recipe["expectedWholeSha256"] = preflight_recipe(recipe, root, authenticated_media)
    staging_capacity(directory)
    recipe["preparedAt"] = int(time.time())
    path = directory / "recipe.json"
    image.atomic_json(path, recipe)
    return path
