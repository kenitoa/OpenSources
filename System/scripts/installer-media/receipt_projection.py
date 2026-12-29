"""Closed public proof for the DEV stream writer, never a complete raw receipt."""
import hashlib
import json
import re
import uuid

import dotger_image as image

PREFIX = "DOTGER_STREAM_INSTALL_RECEIPT_V1 "
PHYSICAL_PREFIX = "DOTGER_PHYSICAL_PREVIEW_INSTALL_RECEIPT_V1 "
PHYSICAL_PROFILE = "development-physical-ssd-stream-v1"
MAX_FRAME_BYTES = 8192


def _uuid(value):
    image.require(type(value) is str, "STREAM_PUBLIC_RECEIPT_INVALID")
    try:
        parsed = uuid.UUID(value)
    except ValueError:
        raise image.Rejected("STREAM_PUBLIC_RECEIPT_INVALID") from None
    image.require(str(parsed) == value and parsed.int != 0, "STREAM_PUBLIC_RECEIPT_INVALID")
    return value


def public_receipt(value):
    physical=type(value) is dict and value.get("format")=="dotger-physical-preview-install-receipt-v1"
    if type(value) is dict and not physical and 'mediaBinding' in value:
        image.require(type(value['mediaBinding']) is dict and value['mediaBinding'].get('profile')=='development-virtio-write-stream-v1',
                      "STREAM_PUBLIC_RECEIPT_INVALID")
    image.require(type(value) is dict and type(value.get("schemaVersion")) is int
                  and value["schemaVersion"] == 1
                  and value.get("format") in ("dotger-stream-install-receipt-v1","dotger-physical-preview-install-receipt-v1")
                  and value.get("phase") == "WRITTEN_READBACK_VERIFIED"
                  and value.get("firstBootAccepted") is False
                  and value.get("minimumMemoryAccepted") is False, "STREAM_PUBLIC_RECEIPT_INVALID")
    fields = ("schemaVersion", "format", "phase", "firstBootAccepted", "minimumMemoryAccepted",
              "expectedWholeSha256", "writtenSha256", "readbackSha256", "release",
              "releaseManifestSha256", "certificateSha256", "rootHashes", "targetBytes", "sectorBytes",
              "diskGuid", "installId", "dataUuid")
    image.require(all(name in value for name in fields), "STREAM_PUBLIC_RECEIPT_INVALID")
    proof = {name: value[name] for name in fields}
    for field in ("expectedWholeSha256", "writtenSha256", "readbackSha256", "releaseManifestSha256", "certificateSha256"):
        image.oskit.digest(proof[field])
    image.require(proof["expectedWholeSha256"] == proof["writtenSha256"] == proof["readbackSha256"],
                  "STREAM_PUBLIC_RECEIPT_HASH_MISMATCH")
    image.require(type(proof["release"]) is str and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,95}", proof["release"]),
                  "STREAM_PUBLIC_RECEIPT_INVALID")
    image.require(type(proof["rootHashes"]) is dict and set(proof["rootHashes"]) == {"os", "recovery"},
                  "STREAM_PUBLIC_RECEIPT_INVALID")
    for digest in proof["rootHashes"].values():
        image.oskit.digest(digest)
    if physical:
        image.require(type(value.get("mediaBinding")) is dict and value["mediaBinding"].get("profile")==PHYSICAL_PROFILE
                      and value.get("firmwareKeysChanged") is False,"STREAM_PUBLIC_RECEIPT_INVALID")
        proof.update(installerProfile=PHYSICAL_PROFILE,productionAdmission=False,physicalHardwareAccepted=False)
    image.require(type(proof["targetBytes"]) is int
                  and ((physical and 64*image.GIB<=proof["targetBytes"]<=1024*image.GIB)
                       or (not physical and proof["targetBytes"]==64*image.GIB))
                  and type(proof["sectorBytes"]) is int and proof["sectorBytes"] in (512, 4096),
                  "STREAM_PUBLIC_RECEIPT_INVALID")
    image.require(proof["targetBytes"]%proof["sectorBytes"]==0,"STREAM_PUBLIC_RECEIPT_INVALID")
    geometry = image.oskit.layout(proof["targetBytes"], proof["sectorBytes"])
    for field in ("diskGuid", "installId", "dataUuid"):
        _uuid(proof[field])
    image.require(type(value.get("partitions")) is list and len(value["partitions"]) == 6,
                  "STREAM_PUBLIC_RECEIPT_INVALID")
    parts, unique = [], set()
    for part, expected in zip(value["partitions"], geometry["partitions"]):
        image.require(type(part) is dict and all(part.get(name) == expected[name] for name in expected),
                      "STREAM_PUBLIC_RECEIPT_INVALID")
        for field in ("number", "startBytes", "lengthBytes", "startLba", "lastLba"):
            image.require(type(part[field]) is int, "STREAM_PUBLIC_RECEIPT_INVALID")
        identifier = _uuid(part.get("partuuid"))
        image.require(identifier not in unique, "STREAM_PUBLIC_RECEIPT_INVALID")
        unique.add(identifier)
        parts.append({**expected, "partuuid": identifier})
    proof["partitions"] = parts
    return proof


def frame(value):
    proof = public_receipt(value)
    canonical = json.dumps(proof, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("ascii")
    envelope = {"schemaVersion": 1, "proof": proof, "proofSha256": hashlib.sha256(canonical).hexdigest()}
    prefix=PHYSICAL_PREFIX if proof.get("format")=="dotger-physical-preview-install-receipt-v1" else PREFIX
    line = prefix + json.dumps(envelope, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    image.require(len(line.encode("ascii")) + 1 <= MAX_FRAME_BYTES, "STREAM_PUBLIC_RECEIPT_TOO_LARGE")
    return line, envelope


def emit(value):
    line, envelope = frame(value)
    print(line, flush=True)
    return envelope
