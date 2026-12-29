#!/usr/bin/env python3
"""Linux-local whole-disk installation. Image tests never call apply-device.

The plan freezes identity, diskseq, size, signatures and current in-use state.
Apply rechecks them, opens one O_EXCL descriptor, writes and reads back that FD.
This is for an isolated installer environment, not a running host updater.
"""
from __future__ import annotations
from contextlib import nullcontext
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import sys
import time
import uuid

import dotger_image as image


def flatten(nodes):
    for node in nodes:
        yield node
        yield from flatten(node.get("children", []))


def inventory(device, *, allow_virtio=False):
    image.ensure_linux()
    path = Path(device)
    image.require(not path.is_symlink() and re.fullmatch(r"/dev/(?:sd[a-z]+|nvme[0-9]+n[0-9]+|vd[a-z]+)", str(path)), "WHOLE_DISK_PATH_REQUIRED")
    st = path.stat()
    image.require(stat.S_ISBLK(st.st_mode), "BLOCK_DISK_REQUIRED")
    document = image.oskit.strict_json(image.run(["lsblk", "--json", "--bytes", "--paths", "--output",
        "PATH,KNAME,TYPE,SIZE,LOG-SEC,PHY-SEC,RO,RM,ROTA,TRAN,MODEL,SERIAL,WWN,PKNAME,MOUNTPOINTS,FSTYPE,PARTLABEL,PARTUUID,START", path]).encode())
    image.require(len(document["blockdevices"]) == 1, "AMBIGUOUS_DISK")
    disk = document["blockdevices"][0]
    nodes = list(flatten([disk]))
    image.require(disk["type"] == "disk" and not disk["ro"] and not disk["rm"], "UNSUPPORTED_DISK_STATE")
    image.require(disk.get("tran") in ("sata", "nvme") or (allow_virtio and path.name.startswith("vd")), "UNSUPPORTED_TRANSPORT")
    image.require(int(disk["size"]) >= 64 * image.GIB and int(disk["log-sec"]) in (512, 4096)
                  and int(disk["size"]) % int(disk["log-sec"]) == 0, "UNSUPPORTED_GEOMETRY")
    stable = (disk.get("wwn") or disk.get("serial") or "").strip()
    image.require(8 <= len(stable) <= 256 and stable.isascii() and stable.isprintable(), "STABLE_ID_REQUIRED")
    used = []
    for node in nodes:
        if any(node.get("mountpoints") or []):
            used.append("mounted:" + node["path"])
        if node.get("fstype") in ("LVM2_member", "linux_raid_member", "mpath_member"):
            used.append("member:" + node["path"])
        sysdir = Path("/sys/class/block") / Path(node["path"]).name
        image.require(sysdir.is_dir(), "SYSFS_OBSERVATION_FAILED")
        if any((sysdir / "holders").iterdir()):
            used.append("holder:" + node["path"])
    swaps = Path("/proc/swaps").read_text().splitlines()[1:]
    devices = {node["path"] for node in nodes}
    if any(line.split()[0] in devices for line in swaps):
        used.append("swap")
    # A complete /proc FD observation is mandatory. Permission errors fail closed.
    # Our installer may hold no target device open while making this observation.
    target_devs = {os.stat(node["path"]).st_rdev for node in nodes}
    for process in Path("/proc").iterdir():
        if not process.name.isdigit() or int(process.name) == os.getpid():
            continue
        try:
            for fd in (process / "fd").iterdir():
                try:
                    current = fd.stat()
                    if stat.S_ISBLK(current.st_mode) and current.st_rdev in target_devs:
                        used.append("open:" + process.name)
                except FileNotFoundError:
                    pass
        except FileNotFoundError:
            pass
        except PermissionError as exc:
            raise image.Rejected("INCOMPLETE_OPEN_FD_OBSERVATION") from exc
    image.require(not used, "DISK_IN_USE:" + ",".join(used))
    diskseq = int((Path("/sys/class/block") / path.name / "diskseq").read_text())
    with path.open("rb", buffering=0) as stream:
        size = int(disk["size"])
        fingerprint = hashlib.sha256(stream.read(image.MIB))
        stream.seek(size - image.MIB)
        fingerprint.update(stream.read(image.MIB))
    return {"schemaVersion": 1, "path": str(path), "stableId": stable, "diskseq": diskseq,
            "major": os.major(st.st_rdev), "minor": os.minor(st.st_rdev), "size": int(disk["size"]),
            "sector": int(disk["log-sec"]), "physicalSector": int(disk["phy-sec"]),
            "model": disk.get("model"), "transport": disk.get("tran"),
            "rotational": bool(disk["rota"]) if type(disk.get("rota")) in (bool,int) and disk["rota"] in (0,1) else None,
            "partitionSignatureSha256": fingerprint.hexdigest(), "tree": document}


def plan_device(device, disk_image, workspace, output, *, allow_virtio=False):
    image.private_directory(workspace, root_required=True)
    target = inventory(device, allow_virtio=allow_virtio)
    source = image.oskit.checked_path(Path(disk_image), Path(workspace), exists=True)
    receipt_path = source.with_suffix(source.suffix + ".installation.json")
    receipt = validate_image_receipt(source, receipt_path, allow_virtio=allow_virtio)
    with image.oskit.regular_fd(source) as stream:
        geometry = image.oskit.inspect_image(stream, target["sector"])
    image.require(source.stat().st_size == target["size"], "EXACT_TARGET_SIZE_IMAGE_REQUIRED")
    nonce = uuid.uuid4().hex
    confirmation_code = hashlib.sha256((target["stableId"] + nonce).encode()).hexdigest()[-6:].upper()
    plan = {"schemaVersion": 1, "mode": "erase-whole-disk", "transactionId": "install_" + nonce,
            "createdAt": int(time.time()), "executeBefore": int(time.time()) + 600,
            "target": target, "sourcePath": str(source), "sourceSha256": receipt["imageSha256"],
            "imageReceiptSha256": image.sha(receipt_path),
            "diskGuid": geometry["diskGuid"], "confirmation": "ERASE " + confirmation_code,
            "allowVirtioLab": allow_virtio, "backupVerified": False}
    image.atomic_json(image.output_path(output, workspace), plan)
    return plan


def validate_image_receipt(source, receipt_path, *, allow_virtio=False):
    """Reject a bare GPT, boot canary, stale receipt, or unsigned source contract."""
    image.require(receipt_path.is_file() and not receipt_path.is_symlink(), "COMPLETE_INSTALL_IMAGE_RECEIPT_REQUIRED_CANARY_FORBIDDEN")
    st = receipt_path.stat()
    image.require(st.st_uid == 0 and st.st_nlink == 1 and st.st_mode & 0o077 == 0, "PRIVATE_ROOT_IMAGE_RECEIPT_REQUIRED")
    receipt = image.json_read(receipt_path)
    image.require(receipt.get("schemaVersion") == 1 and receipt.get("format") == "dotger-complete-image-receipt-v1"
                  and receipt.get("result") == "INSTALL_IMAGE_CREATED" and receipt.get("completeImage") is True
                  and receipt.get("filesystemsInitialized") == list(image.oskit.NAMES), "COMPLETE_IMAGE_ONLY_CANARY_FORBIDDEN")
    image.require(receipt["imageBytes"] == source.stat().st_size and receipt["imageSha256"] == image.sha(source), "COMPLETE_IMAGE_CHANGED")
    directory = Path(receipt["releaseDirectory"])
    image.require(image.sha(directory / "release-manifest.json") == receipt["releaseManifestSha256"], "SOURCE_MANIFEST_CHANGED")
    # The full raw SHA binds every root/EFI/filesystem byte already validated by
    # install-image. Here reauthenticate its original CMS+pin and pairing policy;
    # do not mistake this metadata check for a new external-root verity run.
    manifest = image.verify_release(directory, receipt["certificate"], receipt["certificateSha256"],
                                    verity=False, verify_contents=False)
    for field in ("roots", "ukis", "bootManager"):
        image.require(receipt[field] == manifest[field], "IMAGE_SOURCE_PAIRING_CHANGED")
    image.require(receipt["secureBootRequired"] == manifest["requireSecureBoot"], "IMAGE_BOOT_POLICY_CHANGED")
    image.require(allow_virtio or receipt["secureBootRequired"], "SB_OFF_IMAGE_IS_VIRTIO_LAB_ONLY")
    with image.oskit.regular_fd(source) as stream:
        sector = receipt["partitions"][0]["startBytes"] // receipt["partitions"][0]["startLba"]
        geometry = image.oskit.inspect_image(stream, sector)
    image.require(receipt["partitions"] == geometry["partitions"] and receipt["diskGuid"] == geometry["diskGuid"], "IMAGE_GPT_RECEIPT_MISMATCH")
    return receipt


def _write_held_target(plan, payload_context, workspace, *, strict_eof=False, expected_geometry=None,
                       receipt=None, progress=None):
    """Internal sink; raw opens its source after intent, stream supplies a held source."""
    if progress is not None:
        progress("checking_target", 0, plan["target"]["size"])
    current = inventory(plan["target"]["path"], allow_virtio=plan["allowVirtioLab"])
    image.require(current == plan["target"], "TARGET_INVENTORY_CHANGED")
    journal = Path(workspace) / (plan["transactionId"] + ".journal.json")
    image.require(not journal.exists(), "INSTALL_ALREADY_ATTEMPTED")
    flags = os.O_RDWR | os.O_EXCL | os.O_NOFOLLOW
    fd = os.open(current["path"], flags)
    record = None
    journal_created_by_this_attempt = False
    try:
        st = os.fstat(fd)
        image.require(stat.S_ISBLK(st.st_mode) and (os.major(st.st_rdev), os.minor(st.st_rdev)) ==
                      (current["major"], current["minor"]), "OPENED_DEVICE_CHANGED")
        # Bind geometry and reconnection sequence to the writer FD itself.
        import fcntl, struct
        def check_fd():
            size=struct.unpack("=Q",fcntl.ioctl(fd,0x80081272,bytes(8)))[0]
            sector=struct.unpack("=I",fcntl.ioctl(fd,0x1268,bytes(4)))[0]
            diskseq=struct.unpack("=Q",fcntl.ioctl(fd,0x80081280,bytes(8)))[0]
            held=os.fstat(fd)
            image.require(stat.S_ISBLK(held.st_mode) and held.st_rdev==st.st_rdev,"OPENED_DEVICE_CHANGED")
            image.require((size,sector)==(current["size"],current["sector"]),"OPENED_GEOMETRY_CHANGED")
            image.require(diskseq==current["diskseq"],"OPENED_DISKSEQ_CHANGED")
            return size,sector
        size,sector=check_fd()
        # The O_EXCL descriptor is held while topology, mounts, swap, all other
        # processes' device FDs and the named disk identity are re-observed.
        image.require(inventory(current["path"],allow_virtio=plan["allowVirtioLab"])==current,"POST_OPEN_INVENTORY_CHANGED")
        record = {"schemaVersion": 1, "phase": "WRITE_INTENT", "transactionId": plan["transactionId"],
                  "target": current["stableId"], "sourceSha256": plan["sourceSha256"]}
        image.atomic_json(journal, record)
        journal_created_by_this_attempt = True
        if receipt is not None:
            record.update(receipt)
            image.atomic_json(journal, record, replace=True)
        with os.fdopen(fd, "r+b", buffering=0, closefd=False) as target, payload_context as payload:
            # No zero skipping or discard: every target byte, including former
            # DATA contents, is overwritten and the entire device read back.
            digest = image.copy_region(payload, target, 0, size, plan["sourceSha256"], progress=progress)
            if progress is not None:
                progress("checking_layout", size, size)
            if strict_eof:
                image.require(payload.read(1) == b"" and payload.tell() == size, "STREAM_SUCCESSFUL_EOF_REQUIRED")
            verified = image.oskit.inspect_image(target, sector)
            image.require(verified["diskGuid"] == plan["diskGuid"], "INSTALLED_GPT_CHANGED")
            if expected_geometry is not None:
                image.require(json.dumps(verified, sort_keys=True) == json.dumps(expected_geometry, sort_keys=True), "INSTALLED_FULL_GEOMETRY_CHANGED")
            check_fd()
        fcntl.ioctl(fd, 0x125F)  # BLKRRPART. Failure leaves a recorded partial install.
        record.update({"phase": "WRITTEN_READBACK_VERIFIED", "firstBootAccepted": False})
        if strict_eof:
            record.update({"writtenSha256": digest, "readbackSha256": digest, "geometry": verified})
        image.atomic_json(journal, record, replace=True)
        return record
    except BaseException:
        if strict_eof and journal_created_by_this_attempt and record is not None and journal.exists():
            record.update({"phase": "NEEDS_ATTENTION", "errorCode": "STREAM_INSTALL_INTERRUPTED_OR_INVALID", "firstBootAccepted": False})
            image.atomic_json(journal, record, replace=True)
        raise
    finally:
        os.close(fd)



def apply_device(plan_path, workspace, confirmation, *, progress=None):
    image.private_directory(workspace, root_required=True)
    plan_path = image.oskit.checked_path(Path(plan_path), Path(workspace), exists=True)
    plan = image.json_read(plan_path)
    image.require(plan["mode"] == "erase-whole-disk" and plan["confirmation"] == confirmation,
                  "EXACT_ERASE_CONFIRMATION_REQUIRED")
    image.require(plan["createdAt"] <= int(time.time()) < plan["executeBefore"]
                  and plan["executeBefore"] - plan["createdAt"] <= 600, "INSTALL_PLAN_EXPIRED")
    source = image.oskit.checked_path(Path(plan["sourcePath"]), Path(workspace), exists=True)
    receipt_path = source.with_suffix(source.suffix + ".installation.json")
    image.require(image.sha(receipt_path) == plan["imageReceiptSha256"], "IMAGE_RECEIPT_CHANGED")
    receipt = image.json_read(receipt_path)
    if receipt.get("networkConfiguration") is not None:
        import network
        settings = network.validate(receipt["networkConfiguration"])
        image.require(settings["mac"] in {item["mac"] for item in network.available()}, "MANAGEMENT_NIC_CHANGED_REPLAN_REQUIRED")
    image.require(image.sha(source) == plan["sourceSha256"], "SOURCE_IMAGE_CHANGED")
    # regular_fd is lazy: preserve raw source entry after target checks/WRITE_INTENT.
    return _write_held_target(plan, image.oskit.regular_fd(source), workspace, progress=progress)


STREAM_PLAN_MODE = "erase-whole-disk-stream-v1"
PHYSICAL_STREAM_PLAN_MODE = "erase-whole-disk-physical-preview-stream-v1"
STREAM_PLAN_FIELDS = {"schemaVersion", "mode", "transactionId", "createdAt", "executeBefore", "target",
                      "recipePath", "recipeSha256", "sourceSha256", "diskGuid", "confirmation", "allowVirtioLab",
                      "commonRootIdentity", "mediaBinding", "backupVerified"}


def _management_nic(settings):
    if settings is not None:
        import network
        network.validate(settings)
        image.require(settings["mac"] in {item["mac"] for item in network.available()}, "MANAGEMENT_NIC_CHANGED_REPLAN_REQUIRED")


def stream_target_scope(device,allow_virtio,profile):
    import stream_install as stream
    if profile==stream.PROFILE:
        image.require(allow_virtio is True and re.fullmatch(r"/dev/vd[a-z]+",str(device)),"STREAM_DEVELOPMENT_VIRTIO_ONLY")
        return STREAM_PLAN_MODE
    image.require(profile==stream.PHYSICAL_PROFILE and allow_virtio is False
                  and re.fullmatch(r"/dev/(?:sd[a-z]+|nvme[0-9]+n[0-9]+)",str(device)),
                  "STREAM_PHYSICAL_SSD_SCOPE_REQUIRED")
    return PHYSICAL_STREAM_PLAN_MODE


def plan_stream_device(device, recipe_path, common_root, workspace, output, *, allow_virtio=False, authenticated_media):
    """A separate DEV-only plan; a stream is never disguised as a raw receipt."""
    import stream_install as stream
    image.private_directory(workspace, root_required=True)
    mode=stream_target_scope(device,allow_virtio,authenticated_media.get("profile"))
    recipe_path = image.oskit.checked_path(Path(recipe_path), Path(workspace), exists=True)
    stream.file_identity(recipe_path)
    recipe = image.json_read(recipe_path)
    stream.validate_recipe(recipe, common_root, authenticated_media)
    image.require(recipe_path == Path(common_root) / recipe["recipeDirectory"] / "recipe.json", "STREAM_FIXED_RECIPE_PATH_REQUIRED")
    _management_nic(recipe["networkConfiguration"])
    target = inventory(device, allow_virtio=allow_virtio)
    if mode==PHYSICAL_STREAM_PLAN_MODE:
        image.require(target["transport"] in ("sata","nvme") and target.get("rotational") is False,"STREAM_PHYSICAL_SSD_SCOPE_REQUIRED")
    image.require((target["size"], target["sector"]) == (recipe["logicalBytes"], recipe["sectorBytes"]), "STREAM_EXACT_TARGET_GEOMETRY_REQUIRED")
    nonce = uuid.uuid4().hex
    code = hashlib.sha256((target["stableId"] + nonce).encode()).hexdigest()[-6:].upper()
    now = int(time.time())
    plan = {"schemaVersion": 1, "mode": mode, "transactionId": recipe["transactionId"],
            "createdAt": now, "executeBefore": now + 600, "target": target, "recipePath": str(recipe_path),
            "recipeSha256": image.sha(recipe_path), "sourceSha256": recipe["expectedWholeSha256"],
            "diskGuid": recipe["geometry"]["diskGuid"], "confirmation": "ERASE " + code,
            "allowVirtioLab": allow_virtio, "commonRootIdentity": recipe["commonRootIdentity"],
            "mediaBinding": recipe["mediaBinding"], "backupVerified": False}
    image.atomic_json(image.output_path(output, workspace), plan)
    return plan


def apply_stream_device(plan_path, common_root, workspace, confirmation, *, admission_verifier, progress=None):
    """Claim within ten minutes, reauthenticate fully, then inspect a fresh target.

    The expensive source authentication is after claim and before O_EXCL/open.
    No device is opened while media, source, network, or recipe checks can fail.
    """
    import stream_install as stream
    image.private_directory(workspace, root_required=True)
    plan_path = image.oskit.checked_path(Path(plan_path), Path(workspace), exists=True)
    stream.file_identity(plan_path)
    plan = image.json_read(plan_path)
    stream.strict_fields(plan, STREAM_PLAN_FIELDS, "STREAM_PLAN_FIELDS_INVALID")
    image.require(type(plan["schemaVersion"]) is int and plan["schemaVersion"] == 1
                  and ((plan["mode"]==STREAM_PLAN_MODE and plan["allowVirtioLab"] is True)
                       or (plan["mode"]==PHYSICAL_STREAM_PLAN_MODE and plan["allowVirtioLab"] is False))
                  and plan["backupVerified"] is False, "STREAM_PLAN_SCHEMA_INVALID")
    image.require(type(plan["confirmation"]) is str and re.fullmatch(r"ERASE [A-F0-9]{6}", plan["confirmation"])
                  and plan["confirmation"] == confirmation, "EXACT_ERASE_CONFIRMATION_REQUIRED")
    claimed_at = int(time.time())
    image.require(stream.integer(plan["createdAt"]) and stream.integer(plan["executeBefore"])
                  and plan["createdAt"] <= claimed_at < plan["executeBefore"]
                  and 0 < plan["executeBefore"] - plan["createdAt"] <= 600, "INSTALL_PLAN_EXPIRED")
    image.require(callable(admission_verifier), "STREAM_FRESH_MEDIA_VERIFIER_REQUIRED")
    image.require(stream.canonical_sha(plan["commonRootIdentity"]) == stream.canonical_sha(stream.root_identity(common_root)),
                  "STREAM_COMMON_ROOT_CHANGED")
    # The callback is fixed server code; there is no callback/path field in a UI request or plan.
    authenticated = admission_verifier()
    stream.strict_fields(authenticated, stream.MEDIA_FIELDS, "STREAM_EXACT_MEDIA_ADMISSION_REQUIRED")
    binding = {key: authenticated[key] for key in sorted(stream.BINDING_FIELDS)}
    image.require(stream.canonical_sha(binding) == stream.canonical_sha(plan["mediaBinding"]), "STREAM_MEDIA_BINDING_CHANGED")
    recipe_path = image.oskit.checked_path(Path(plan["recipePath"]), Path(workspace), exists=True)
    stream.file_identity(recipe_path)
    image.require(image.sha(recipe_path) == plan["recipeSha256"], "STREAM_RECIPE_CHANGED")
    recipe = image.json_read(recipe_path)
    image.require(recipe_path == Path(common_root) / recipe["recipeDirectory"] / "recipe.json", "STREAM_FIXED_RECIPE_PATH_REQUIRED")
    image.require(plan["sourceSha256"] == recipe["expectedWholeSha256"]
                  and plan["diskGuid"] == recipe["geometry"]["diskGuid"]
                  and plan["transactionId"] == recipe["transactionId"], "STREAM_PLAN_RECIPE_PAIRING_CHANGED")
    image.require(stream_target_scope(plan["target"]["path"],plan["allowVirtioLab"],authenticated["profile"])==plan["mode"],
                  "STREAM_PLAN_PROFILE_CHANGED")
    if plan["mode"]==PHYSICAL_STREAM_PLAN_MODE:
        image.require(plan["target"]["transport"] in ("sata","nvme") and plan["target"].get("rotational") is False,"STREAM_PHYSICAL_SSD_SCOPE_REQUIRED")
    image.require((plan["target"]["size"], plan["target"]["sector"]) == (recipe["logicalBytes"], recipe["sectorBytes"]),
                  "STREAM_EXACT_TARGET_GEOMETRY_REQUIRED")
    _management_nic(recipe["networkConfiguration"])
    receipt = {"format": "dotger-physical-preview-install-receipt-v1" if plan["mode"]==PHYSICAL_STREAM_PLAN_MODE else "dotger-stream-install-receipt-v1", "recipeSha256": plan["recipeSha256"],
               "mediaBinding": binding, "installId": recipe["installId"], "dataUuid": recipe["dataUuid"],
               "claimedAt": claimed_at, "minimumMemoryAccepted": False, "firmwareKeysChanged": False,
               "release": authenticated["manifest"]["release"],
               "releaseManifestSha256": binding["releaseManifestSha256"],
               "certificateSha256": binding["certificateSha256"],
               "rootHashes": {key: authenticated["manifest"]["roots"][key]["rootHash"] for key in ("os", "recovery")},
               "targetBytes": recipe["logicalBytes"], "sectorBytes": recipe["sectorBytes"],
               "diskGuid": recipe["geometry"]["diskGuid"], "partitions": recipe["geometry"]["partitions"],
               "expectedWholeSha256": plan["sourceSha256"]}
    # Constructor authenticates all held source ranges before the sink opens any device.
    with stream.open_source(recipe, common_root, authenticated) as source:
        return _write_held_target(plan, nullcontext(source), workspace, strict_eof=True,
                                  expected_geometry=recipe["geometry"], receipt=receipt, progress=progress)

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    child = commands.add_parser("plan-device")
    child.add_argument("--device", required=True)
    child.add_argument("--image", type=Path, required=True)
    child.add_argument("--workspace", type=Path, required=True)
    child.add_argument("--output", type=Path, required=True)
    child.add_argument("--allow-virtio-lab", action="store_true")
    child = commands.add_parser("apply-device")
    child.add_argument("--plan", type=Path, required=True)
    child.add_argument("--workspace", type=Path, required=True)
    child.add_argument("--confirmation", required=True)
    args = parser.parse_args()
    try:
        result = plan_device(args.device, args.image, args.workspace, args.output, allow_virtio=args.allow_virtio_lab) if args.command == "plan-device" else apply_device(args.plan, args.workspace, args.confirmation)
        print(json.dumps(result, indent=2))
        return 0
    except (OSError, ValueError, KeyError) as exc:
        print(json.dumps({"result": "REJECTED", "error": str(exc)}), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
