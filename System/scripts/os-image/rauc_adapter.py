#!/usr/bin/env python3
"""Restricted RAUC 1.13 custom backend and slot-install hook.

Only a root-owned context created by the updater can authorize an inactive FD
write. RAUC environment strings never confer permission by themselves.
RAUC activation remains disabled; publication is a separate approved arm step.
"""
from __future__ import annotations
import argparse
import configparser
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import struct
import sys
import time

import dotger_image as image

CONTEXT = Path("/os-state/update/rauc-context.json")
STATE = Path("/os-state")
ESP = Path("/efi")
LAUNCHER = b'#!/bin/sh\nset -eu\nexec /usr/local/libexec/dotger-rauc slot-install "$1" "$0"\n'


def context_read(path=CONTEXT):
    import update_store
    result = update_store.read(path)
    st = path.lstat()
    image.require(st.st_uid == 0 and st.st_mode & 0o077 == 0 and st.st_nlink == 1, "PRIVATE_ROOT_CONTEXT_REQUIRED")
    fields = {'schemaVersion', 'state', 'transactionId', 'operationId', 'createdAt', 'executeBefore',
              'activeSlot', 'targetSlot', 'targetDevice', 'major', 'minor', 'parentKname', 'startBytes',
              'partuuid', 'diskseq', 'certificate', 'certificateSha256', 'manifestSha256', 'launcherSha256',
              'bundleSha256', 'sourceRootHash', 'sourceBootId', 'targetRootSha256', 'logicalSectorBytes'}
    image.require(type(result) is dict and set(result) == fields and type(result['schemaVersion']) is int,
                  'INVALID_RAUC_CONTEXT_SCHEMA')
    image.require(result["schemaVersion"] == 1 and result["state"] == "WRITE_INTENT"
                  and type(result['createdAt']) is int and type(result['executeBefore']) is int
                  and 0 < result['executeBefore'] - result['createdAt'] <= 7200
                  and result["createdAt"] <= int(time.time()) < result["executeBefore"], "INVALID_RAUC_CONTEXT")
    image.require(result["activeSlot"] in ("A", "B") and result["targetSlot"] in ("A", "B")
                  and result["activeSlot"] != result["targetSlot"], "INACTIVE_CONTEXT_REQUIRED")
    update_store.identifier(result['transactionId'], 'update')
    image.require(str(uuid_value(result['operationId'])) == result['operationId']
                  and str(uuid_value(result['sourceBootId'])) == result['sourceBootId']
                  and str(uuid_value(result['partuuid'])) == result['partuuid'], 'RAUC_CONTEXT_UUID_INVALID')
    image.require(all(type(result[k]) is int and result[k] >= 0 for k in ('major', 'minor', 'startBytes'))
                  and type(result['diskseq']) is int and result['diskseq'] > 0
                  and type(result['logicalSectorBytes']) is int and result['logicalSectorBytes'] in (512, 4096)
                  and result['certificate'] == '/etc/dotger/update-release.crt', 'RAUC_CONTEXT_BINDING_INVALID')
    image.require(type(result['targetDevice']) is str and re.fullmatch(r'/dev/(?:sd[a-z]+[0-9]+|vd[a-z]+[0-9]+|nvme[0-9]+n[0-9]+p[0-9]+)', result['targetDevice'])
                  and type(result['parentKname']) is str and re.fullmatch(r'(?:sd[a-z]+|vd[a-z]+|nvme[0-9]+n[0-9]+)', result['parentKname']),
                  'RAUC_CONTEXT_DIRECT_DEVICE_REQUIRED')
    for key in ('certificateSha256', 'manifestSha256', 'launcherSha256', 'bundleSha256', 'sourceRootHash', 'targetRootSha256'):
        update_store.digest(result[key])
    image.require(Path('/proc/sys/kernel/random/boot_id').read_text().strip() == result['sourceBootId'], 'RAUC_CONTEXT_PREVIOUS_BOOT')
    return result


def boot_slot():
    values = re.findall(r"(?:^|\s)dotger.slot=([ABR])(?:\s|$)", Path("/proc/cmdline").read_text())
    image.require(len(values) == 1 and values[0] in ("A", "B"), "CURRENT_OS_SLOT_UNAVAILABLE")
    return values[0]


def backend(arguments, state=STATE, esp=ESP):
    image.require(arguments, "BACKEND_OPERATION_REQUIRED")
    operation = arguments[0]
    current = image.json_read(Path(state) / "current-release.json")
    if operation == "get-current" and len(arguments) == 1:
        return boot_slot()
    if operation == "get-primary" and len(arguments) == 1:
        pending = Path(state) / "pending-update.json"
        if pending.exists():
            record = image.json_read(pending)
            if record["phase"] in ("ARMED", "ARM_INTENT"):
                entries = list((Path(esp) / "EFI/Linux").glob("dotger-os-%012d-%s*.efi" % (record["releaseSequence"], record["targetSlot"].lower())))
                if len(entries) == 1 and image.sha(entries[0]) == record["ukiSha256"]:
                    return record["targetSlot"]
        return current["slot"]
    image.require(len(arguments) >= 2 and arguments[1] in ("A", "B"), "INVALID_BOOTNAME")
    slot = arguments[1]
    if operation == "get-state" and len(arguments) == 2:
        found = list((Path(esp) / "EFI/Linux").glob("dotger-os-*-" + slot.lower() + "*.efi"))
        return "good" if any("+0-" not in item.name for item in found) else "bad"
    if operation == "set-primary":
        raise image.Rejected("RAUC_AUTO_ACTIVATION_FORBIDDEN_USE_APPROVED_ARM")
    if operation == "set-state" and len(arguments) == 3 and arguments[2] in ("good", "bad"):
        context = context_read()
        image.require(context["targetSlot"] == slot and boot_slot() != slot, "RAUC_MAY_ONLY_MARK_INACTIVE")
        # RAUC marks the target bad before writing. Quarantine is allowed only
        # for the exact inactive slot, and never promotes/blesses a candidate.
        image.require(arguments[2] == "bad", "GOOD_REQUIRES_HOST_HEALTH_BLESS")
        quarantine = Path(esp) / "EFI/dotger/quarantine" / context["transactionId"]
        quarantine.mkdir(parents=True, mode=0o700, exist_ok=True)
        for entry in (Path(esp) / "EFI/Linux").glob("dotger-os-*-" + slot.lower() + "*.efi"):
            image.require(re.fullmatch(r"dotger-os-\d{12}-" + slot.lower() + r"(?:\+\d+-\d+)?\.efi", entry.name), "UNEXPECTED_ENTRY")
            os.rename(entry, quarantine / entry.name)
        image.sync_dir(quarantine); image.sync_dir(Path(esp) / "EFI/Linux")
        return None
    raise image.Rejected("UNSUPPORTED_BACKEND_OPERATION")


def validate_bundle_manifest(path, root_sha256, root_size):
    config = configparser.ConfigParser(interpolation=None, strict=True)
    config.read_string(Path(path).read_text("utf-8"))
    image.require(set(config.sections()) == {"update", "bundle", "hooks", "image.rootfs"}, "UNEXPECTED_RAUC_SECTION")
    image.require(dict(config["update"]) == {"compatible": image.PROFILE}, "RAUC_COMPATIBLE_MISMATCH")
    image.require(dict(config["bundle"]) == {"format": "verity"}, "RAUC_VERITY_REQUIRED")
    image.require(dict(config["hooks"]) == {"filename": "slot-hook"}, "UNAPPROVED_RAUC_HOOK")
    fields = dict(config["image.rootfs"])
    image.require(set(fields) <= {"filename", "hooks", "sha256", "size"}
                  and fields["filename"] == "rootfs.img" and fields["hooks"] == "install", "UNAPPROVED_SLOT_HOOK")
    if "sha256" in fields:
        image.require(fields["sha256"] == root_sha256 and int(fields["size"]) == root_size, "RAUC_ROOT_PAIR_MISMATCH")


def writer_geometry(fd):
    """Query the opened connection itself, not a pre-open pathname observation."""
    import fcntl
    return {'sizeBytes': struct.unpack('=Q', fcntl.ioctl(fd, 0x80081272, bytes(8)))[0],
            'logicalSectorBytes': struct.unpack('=I', fcntl.ioctl(fd, 0x1268, bytes(4)))[0],
            'diskseq': struct.unpack('=Q', fcntl.ioctl(fd, 0x80081280, bytes(8)))[0]}


def validate_writer_geometry(observed, context):
    image.require(observed == {'sizeBytes': image.OS_BYTES, 'logicalSectorBytes': context['logicalSectorBytes'],
                               'diskseq': context['diskseq']}, 'RAUC_OPENED_CONNECTION_CHANGED')


def verify_opened_writer(fd, context, before):
    import update_binding
    device = Path(context['targetDevice'])
    opened, published = os.fstat(fd), device.lstat()
    fields = ('st_dev', 'st_ino', 'st_rdev', 'st_mode', 'st_uid')
    image.require(stat.S_ISBLK(opened.st_mode) and opened.st_uid == 0
                  and all(getattr(opened, key) == getattr(before, key) == getattr(published, key) for key in fields)
                  and (os.major(opened.st_rdev), os.minor(opened.st_rdev)) == (context['major'], context['minor']),
                  'RAUC_OPENED_TARGET_NODE_CHANGED')
    validate_writer_geometry(writer_geometry(fd), context)
    partition = (Path('/sys/dev/block') / ('%d:%d' % (context['major'], context['minor']))).resolve(strict=True)
    image.require(partition.is_relative_to(Path('/sys/devices')) and partition.parent.name == context['parentKname'],
                  'RAUC_OPENED_PARENT_CHANGED')
    node = update_binding.system_node(partition)
    image.require((node['major'], node['minor'], node['startBytes'], node['sizeBytes'], node['readOnly']) ==
                  (context['major'], context['minor'], context['startBytes'], image.OS_BYTES, False)
                  and not node['holders'] and not node['slaves'], 'RAUC_OPENED_PARTITION_CHANGED')
    image.require(update_binding._decimal(partition.parent / 'diskseq') == context['diskseq'], 'RAUC_OPENED_PARENT_RECONNECTED')
    blocked = {'%d:%d' % (context['major'], context['minor']), update_binding.kernel_text(partition.parent / 'dev', 64).strip()}
    image.require(not blocked.intersection(update_binding.mounted_devices()) and not blocked.intersection(update_binding.swaps()),
                  'RAUC_OPENED_TARGET_OR_PARENT_IN_USE')
    image.require(image.run(['blkid', '-s', 'PARTUUID', '-o', 'value', '/proc/self/fd/' + str(fd)], pass_fds=(fd,)).strip()
                  == context['partuuid'], 'RAUC_OPENED_PARTUUID_CHANGED')
    validate_writer_geometry(writer_geometry(fd), context)


def slot_install(operation, launcher):
    image.ensure_linux()
    image.require(operation == "slot-install", "SLOT_INSTALL_ONLY")
    context = context_read()
    directory = Path(launcher).resolve(strict=True).parent
    image.require(Path(launcher).read_bytes() == LAUNCHER, "UNAPPROVED_LAUNCHER_BYTES")
    image.require(image.sha(Path(launcher)) == context["launcherSha256"], "LAUNCHER_POLICY_MISMATCH")
    manifest = image.verify_release(directory, context["certificate"], context["certificateSha256"])
    metadata = manifest["roots"]["os"]
    image.require(metadata['sha256'] == context['targetRootSha256'], 'RAUC_CONTEXT_ROOT_HASH_MISMATCH')
    validate_bundle_manifest(directory / "manifest.raucm", metadata["sha256"], metadata["slotBytes"])
    image.require(image.sha(directory / "release-manifest.json") == context["manifestSha256"], "BUNDLE_ADMISSION_MISMATCH")
    image.require(boot_slot() == context["activeSlot"] and os.environ.get("RAUC_SLOT_STATE") == "inactive"
                  and os.environ.get("RAUC_SLOT_TYPE") == "raw" and os.environ.get("RAUC_SLOT_CLASS") == "rootfs"
                  and os.environ.get("RAUC_SLOT_BOOTNAME") == context["targetSlot"], "RAUC_TARGET_MISMATCH")
    device = Path(os.environ.get("RAUC_SLOT_DEVICE", ""))
    image.require(device.resolve(strict=True) == Path(context["targetDevice"]).resolve(strict=True), "UNAPPROVED_TARGET")
    parent = Path("/sys/dev/block") / (str(context["major"]) + ":" + str(context["minor"]))
    image.require(parent.resolve(strict=True).parent.name == context["parentKname"], "PARENT_DISK_CHANGED")
    image.require(not any((parent / "holders").iterdir()), "TARGET_HAS_HOLDER")
    image.require(int((parent / "start").read_text()) * 512 == context["startBytes"]
                  and int((parent / "size").read_text()) * 512 == image.OS_BYTES, "PARTITION_REGION_CHANGED")
    image.require(image.run(["blkid", "-s", "PARTUUID", "-o", "value", device]).strip() == context["partuuid"], "PARTUUID_CHANGED")
    image.require(int((Path("/sys/class/block") / context["parentKname"] / "diskseq").read_text()) == context["diskseq"], "PARENT_RECONNECTED")
    actual = Path(context['targetDevice'])
    before = actual.lstat()
    image.require(stat.S_ISBLK(before.st_mode) and before.st_uid == 0, 'RAUC_DIRECT_ROOT_DEVICE_REQUIRED')
    fd = os.open(actual, os.O_RDWR | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK)
    try:
        verify_opened_writer(fd, context, before)
        with os.fdopen(fd, "r+b", closefd=False) as target, image.oskit.regular_fd(directory / metadata["path"]) as source:
            image.copy_region(source, target, 0, image.OS_BYTES, metadata["sha256"])
        # Verification reads the held FD. No pathname reopen can substitute it.
        image.run(["veritysetup", "verify", *image.verity_args(metadata), "/proc/self/fd/" + str(fd),
                   "/proc/self/fd/" + str(fd), metadata["rootHash"]], pass_fds=(fd,))
        verify_opened_writer(fd, context, before)
        context["state"] = "ROOT_VERIFIED"
        image.atomic_json(CONTEXT, context, replace=True)
    finally:
        os.close(fd)


def write_system_config(installation, output, keyring):
    binding = image.json_read(installation)
    parts = {p["name"]: p for p in binding["partitions"]}
    text = "[system]\ncompatible=" + image.PROFILE + "\nbootloader=custom\nactivate-installed=false\nbundle-formats=verity\ndata-directory=/os-state/rauc\n\n"
    text += "[keyring]\npath=" + str(Path(keyring).resolve(strict=True)) + "\n\n"
    text += "[handlers]\nbootloader-custom-backend=/usr/local/libexec/dotger-rauc-backend\n\n"
    for index, slot in enumerate(("A", "B")):
        ident = str(uuid_value(parts["OS_" + slot]["partuuid"]))
        text += "[slot.rootfs.%d]\ndevice=/dev/disk/by-partuuid/%s\ntype=raw\nbootname=%s\n\n" % (index, ident, slot)
    fd = os.open(output, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as stream:
        stream.write(text); stream.flush(); os.fsync(stream.fileno())


def uuid_value(value):
    import uuid
    return uuid.UUID(value)


def build_bundle(directory, certificate, key, output):
    image.ensure_linux()
    directory = Path(directory).resolve(strict=True)
    image.require(not Path(output).exists(), "BUNDLE_OUTPUT_EXISTS")
    metadata = image.json_read(directory / "rootfs.img.json")
    manifest = "[update]\ncompatible=" + image.PROFILE + "\n\n[bundle]\nformat=verity\n\n[hooks]\nfilename=slot-hook\n\n[image.rootfs]\nfilename=rootfs.img\nhooks=install\n"
    (directory / "manifest.raucm").write_text(manifest, encoding="ascii")
    launcher = directory / "slot-hook"
    image.require(not launcher.exists(), "HOOK_ALREADY_EXISTS")
    launcher.write_bytes(LAUNCHER); launcher.chmod(0o755)
    validate_bundle_manifest(directory / "manifest.raucm", metadata["sha256"], metadata["slotBytes"])
    image.run(["rauc", "bundle", "--cert", certificate, "--key", key, directory, output], timeout=3600)
    return {"bundle": str(output), "sha256": image.sha(output), "launcherSha256": hashlib.sha256(LAUNCHER).hexdigest(),
            "installed": False, "productionAdmission": False}


def main():
    if len(sys.argv) > 1 and sys.argv[1] == "backend":
        value = backend(sys.argv[2:])
        if value is not None:
            print(value)
        return 0
    if len(sys.argv) == 4 and sys.argv[1] == "slot-install":
        slot_install(sys.argv[2], sys.argv[3]); return 0
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    child = commands.add_parser("bundle-dev")
    for key in ("directory", "certificate", "key", "output"):
        child.add_argument("--" + key, type=Path, required=True)
    child = commands.add_parser("system-config")
    for key in ("installation", "output", "keyring"):
        child.add_argument("--" + key, type=Path, required=True)
    args = parser.parse_args()
    if args.command == "bundle-dev":
        print(json.dumps(build_bundle(args.directory, args.certificate, args.key, args.output), indent=2))
    else:
        write_system_config(args.installation, args.output, args.keyring)
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (OSError, ValueError, KeyError) as exc:
        print(json.dumps({"result": "REJECTED", "error": str(exc)}), file=sys.stderr)
        raise SystemExit(1)
