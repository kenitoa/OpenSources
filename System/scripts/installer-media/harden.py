#!/usr/bin/env python3
"""NEW derivative only: make pinned Debian live-media discovery ISO9660-only."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import time

import derive
import media

HELPER = "usr/lib/live/boot/9990-misc-helpers.sh"
UPSTREAM_SHA256 = "60b577378107471105065da18fb254c077c60161e9af9115014e4c078b12bdae"


def hardened_helper(raw):
    media.image.require(hashlib.sha256(raw).hexdigest() == UPSTREAM_SHA256,
                        "EXACT_PINNED_LIVE_BOOT_HELPER_REQUIRED")
    source = raw.decode("utf-8")
    before = "check_dev ()\n{\n"
    after = before + ('\t# DOTGER_ISO9660_ONLY_V1: no nested/device-offset media.\n'
                      '\t[ -z "${FROMISO}${FINDISO}${LIVE_MEDIA_OFFSET}" ] || return 1\n')
    media.image.require(source.count(before) == 1, "PINNED_LIVE_CHECK_DEV_ANCHOR_REQUIRED")
    source = source.replace(before, after, 1)
    before = '\tfstype=$(get_fstype "${devname}")\n\n\tif is_supported_fs ${fstype}'
    after = ('\tfstype=$(get_fstype "${devname}")\n'
             '\t# Reject journaled/other filesystems BEFORE any candidate mount.\n'
             '\t[ "${fstype}" = "iso9660" ] || return 1\n\n\tif is_supported_fs ${fstype}')
    media.image.require(source.count(before) == 1, "PINNED_LIVE_FILESYSTEM_ANCHOR_REQUIRED")
    source = source.replace(before, after, 1)
    before = ('\t\telif [ "${fstype}" = "squashfs" -o \\\n'
              '\t\t\t"${fstype}" = "btrfs" -o \\\n'
              '\t\t\t"${fstype}" = "ext2" -o \\\n'
              '\t\t\t"${fstype}" = "ext3" -o \\\n'
              '\t\t\t"${fstype}" = "ext4" -o \\\n'
              '\t\t\t"${fstype}" = "jffs2" ]')
    media.image.require(source.count(before) == 1, "PINNED_RAW_FILESYSTEM_FALLBACK_REQUIRED")
    source = source.replace(before, "\t\telif false # DOTGER: raw filesystem fallback is forbidden", 1)
    return source.encode("utf-8")


def build(source, target):
    media.image.ensure_linux(); media.image.require(os.geteuid() == 0, "ROOT_LIVE_BUILDER_REQUIRED")
    source = derive.approved(source, "target"); target = derive.approved(target, "target", exists=False)
    source_inputs = derive.BASE / source.name.replace("live-root", "live-inputs")
    prior = media.image.json_read(source_inputs / "prepared.json")
    media.image.require(prior.get("state") == "DEV_LIVE_INPUTS_PREPARED" and prior.get("liveRoot") == str(source),
                        "PREPARED_SOURCE_LIVE_ROOT_REQUIRED")
    version = prior["kernelVersion"]
    media.root_audit(source, version); derive.account_check(source)
    media.image.require(media.tree_digest(source) == prior["liveRootSha256"], "SOURCE_LIVE_ROOT_CHANGED")
    patched = hardened_helper(media.regular(source / HELPER).read_bytes())
    inputs = derive.BASE / target.name.replace("live-root", "live-inputs")
    media.image.require(not inputs.exists() and not inputs.is_symlink(), "NEW_LIVE_INPUTS_DIRECTORY_REQUIRED")
    derive.execute(["cp", "-a", "--reflink=auto", "--", source, target])
    os.chown(target, 0, 0); target.chmod(0o755)
    (target / HELPER).write_bytes(patched); (target / HELPER).chmod(0o644)
    derive.execute(["sh", "-n", target / HELPER])
    with derive.isolated_dev(target):
        derive.execute(["mkinitramfs", "-o", "/tmp/dotger-live-initrd.img", version], root=target, timeout=900)
    inputs.mkdir(mode=0o700)
    media.copy_file(source_inputs / "vmlinuz", inputs / "vmlinuz")
    media.copy_file(target / "tmp/dotger-live-initrd.img", inputs / "live-initrd.img")
    extractor = shutil.which("unmkinitramfs", path=media.PATH)
    media.image.require(extractor is not None, "ACTUAL_INITRD_EXTRACTOR_REQUIRED")
    extract = inputs / "initrd-extract"
    derive.execute([extractor, inputs / "live-initrd.img", extract], timeout=300)
    copies = list(extract.rglob(Path(HELPER).name))
    patch_digest = hashlib.sha256(patched).hexdigest()
    media.image.require(copies and all(media.image.sha(path) == patch_digest for path in copies),
                        "PATCHED_HELPER_NOT_BOUND_IN_ACTUAL_INITRD")
    for child in (target / "tmp").iterdir(): derive.safe_remove(target, child.relative_to(target))
    derive.account_check(target); media.root_audit(target, version)
    media.image.require(media.tree_digest(source) == prior["liveRootSha256"], "ORIGINAL_LIVE_ROOT_CHANGED")
    result = {"schemaVersion": 1, "state": "DEV_ISO9660_ONLY_LIVE_INPUTS_PREPARED", "profile": "development-inventory",
              "sourceLiveRoot": str(source), "sourceLiveRootSha256": prior["liveRootSha256"], "sourceModified": False,
              "liveRoot": str(target), "liveRootSha256": media.tree_digest(target), "kernelVersion": version,
              "kernel": {"path": str(inputs / "vmlinuz"), "sha256": media.image.sha(inputs / "vmlinuz")},
              "initrd": {"path": str(inputs / "live-initrd.img"), "sha256": media.image.sha(inputs / "live-initrd.img")},
              "upstreamHelperSha256": UPSTREAM_SHA256, "patchedHelperSha256": patch_digest,
              "actualInitrdHelperCopiesVerified": len(copies), "extractorSha256": media.image.sha(Path(extractor).resolve()),
              "implementationSha256": media.implementation_digest(), "tools": media.tool_inputs(),
              "bootTested": False, "physicalHardwareAccepted": False, "productionAdmission": False}
    media.image.atomic_json(inputs / "prepared.json", result)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--target", type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(build(args.source, args.target), indent=2, sort_keys=True))


if __name__ == "__main__": main()
