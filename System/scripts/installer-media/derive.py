#!/usr/bin/env python3
"""Derive a NEW DEV live root from a stable offline product root.

Only root-controlled new paths below /data/privileged/image-build are mutable.
No host /dev bind, block devices, firmware, source root or running DATA access.
APT uses one exact signed Debian snapshot; authentication/expiry bypasses are
not accepted. This prepares live inputs, never bypasses media build admission.
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import time

import media

BASE = Path("/data/privileged/image-build")
PACKAGES = ("live-boot", "live-boot-initramfs-tools", "initramfs-tools", "mtools", "sbsigntool")
REMOVE = ("docker-ce", "docker-ce-cli", "docker-buildx-plugin", "docker-compose-plugin", "containerd.io", "dracut-core")
APT = ("-o", "Acquire::Retries=5", "-o", "Acquire::ForceIPv4=true", "-o", "Acquire::https::Timeout=45",
       "-o", "Dpkg::Use-Pty=false", "-o", "Dpkg::Options::=--force-confold")


def approved(path, kind, *, exists=True):
    path = Path(path)
    media.image.require(path.is_absolute() and path.parent == BASE and not path.is_symlink(), "EXACT_BUILDER_ROOT_PATH_REQUIRED")
    pattern = r"full-root-tree-v[1-9][0-9]*" if kind == "source" else r"live-root-dev-v[1-9][0-9]*"
    media.image.require(re.fullmatch(pattern, path.name), "APPROVED_DERIVATION_NAME_REQUIRED")
    for parent in [path.parent, *path.parent.parents]:
        st = parent.lstat()
        media.image.require(stat.S_ISDIR(st.st_mode) and st.st_uid == 0 and not st.st_mode & 0o022, "ROOT_CONTROLLED_DERIVATION_PATH_REQUIRED")
    media.image.require(path.exists() == exists, "DERIVATION_PATH_EXISTENCE_MISMATCH")
    return path


def snapshot_url(value):
    media.image.require(isinstance(value, str) and re.fullmatch(r"https://snapshot\.debian\.org/archive/debian/[0-9]{8}T[0-9]{6}Z/", value),
                        "EXACT_SIGNED_SNAPSHOT_URL_REQUIRED")
    return value


def account_check(root):
    media.ensure_uid_available(root)


def reject_apt_bypass(raw):
    media.image.require(not re.search(r"(?:AllowUnauthenticated|AllowInsecureRepositories|AllowDowngradeToInsecureRepositories)\s+[\"']?true|"
                        r"(?:Check-Valid-Until|Check-Date)\s+[\"']?false", raw, re.I), "APT_AUTHENTICATION_OR_EXPIRY_BYPASS_FORBIDDEN")


def safe_remove(root, relative):
    relative = Path(relative)
    media.image.require(not relative.is_absolute() and ".." not in relative.parts and relative.parts, "RELATIVE_NEW_ROOT_PATH_REQUIRED")
    target = root / relative
    media.image.require(target.parent.resolve().is_relative_to(root.resolve()), "DERIVATION_DELETE_ESCAPE_FORBIDDEN")
    if target.is_symlink():
        target.unlink()
    elif target.is_dir():
        media.image.require(not os.path.ismount(target), "MOUNTED_DERIVATION_PATH_FORBIDDEN")
        shutil.rmtree(target)
    elif target.exists():
        target.unlink()


def execute(argv, *, root=None, timeout=1800):
    if root is not None:
        argv = ["chroot", str(root), "/usr/bin/env", "DEBIAN_FRONTEND=noninteractive", *map(str, argv)]
    env = {"PATH": media.PATH, "LC_ALL": "C", "TZ": "UTC", "HOME": "/root"}
    result = subprocess.run(list(map(str, argv)), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            env=env, timeout=timeout, check=False)
    text = result.stdout.decode("utf-8", "replace")
    print(text, end="", flush=True)
    media.image.require(result.returncode == 0, "LIVE_DERIVATION_COMMAND_FAILED:" + str(argv[-1]))
    return text


def provenance_path(root):
    return root.with_name(root.name + ".derivation.json")


def clone(source, target, snapshot):
    media.image.ensure_linux(); media.image.require(os.geteuid() == 0, "ROOT_LIVE_BUILDER_REQUIRED")
    source = approved(source, "source"); target = approved(target, "target", exists=False); snapshot_url(snapshot)
    account_check(source)
    for name in ("dev", "proc", "sys", "run", "tmp"):
        media.image.require(not os.path.ismount(source / name), "SOURCE_TRANSIENT_MOUNT_ACTIVE")
    audit = execute(["dpkg", "--audit"], root=source)
    media.image.require(not audit.strip(), "STABLE_SOURCE_DPKG_REQUIRED")
    before = media.image.sha(source / "var/lib/dpkg/status")
    execute(["cp", "-a", "--reflink=auto", "--", source, target])
    # cp -a preserves the source directory's owner. The NEW derivative is a
    # builder input, so its root itself must become root controlled as well.
    os.chown(target, 0, 0); target.chmod(0o755)
    media.image.require(before == media.image.sha(source / "var/lib/dpkg/status") == media.image.sha(target / "var/lib/dpkg/status"),
                        "SOURCE_PACKAGE_STATE_CHANGED_DURING_COPY")
    record = {"schemaVersion": 1, "state": "COPIED_OFFLINE_PRODUCT_ROOT", "source": str(source), "target": str(target),
              "snapshot": snapshot, "sourceDpkgStatusSha256": before, "sourceModified": False,
              "installerUid": media.UID, "installerGid": media.UID, "productionAdmission": False}
    media.image.atomic_json(provenance_path(target), record)
    return record


def strip_product(root):
    system = root / "etc/systemd/system"
    for path in sorted(system.rglob("*"), key=lambda p: len(p.parts), reverse=True):
        if not path.exists() and not path.is_symlink():
            continue
        name = path.name
        remove = name.startswith("dotger-") or name in ("data.mount", "efi.mount", "os\\x2dstate.mount", "os-state.mount", "var.mount", "tmp.mount",
                 "docker.service.d", "containerd.service.d", "systemd-bless-boot.service", "getty@tty1.service", "serial-getty@ttyS0.service")
        if path.is_symlink():
            remove = remove or "dotger-" in os.readlink(path) or name in ("docker.service", "docker.socket", "containerd.service",
                    "systemd-networkd.service", "systemd-resolved.service")
        if remove:
            safe_remove(root, path.relative_to(root))
    for pattern in ("usr/local/bin/dotger-*", "usr/local/libexec/dotger-*"):
        for path in root.glob(pattern):
            safe_remove(root, path.relative_to(root))
    for relative in ("etc/dotger", "usr/local/lib/dotger", "usr/share/dotger", "usr/lib/dotger-packages.tsv",
                     "usr/lib/dracut/modules.d/95dotger-verity", "etc/systemd/system-generators/dotger-generator"):
        safe_remove(root, relative)


@contextmanager
def isolated_dev(root):
    """Same four-character-device tmpfs pattern as offline-dev.sh; no binds."""
    target = root / "dev"
    media.image.require(not os.path.ismount(target) and not target.is_symlink(), "NEW_ROOT_DEV_ALREADY_MOUNTED")
    execute(["mount", "-t", "tmpfs", "-o", "mode=0755,nosuid", "tmpfs", target])
    try:
        for name, minor in (("null", 3), ("zero", 5), ("random", 8), ("urandom", 9)):
            os.mknod(target / name, stat.S_IFCHR | 0o666, os.makedev(1, minor))
            (target / name).chmod(0o666)
        media.image.require({p.name for p in target.iterdir()} == {"null", "zero", "random", "urandom"}, "FOUR_CHARACTER_DEVICES_ONLY")
        yield
    finally:
        execute(["umount", target])


def prepare(target, snapshot):
    media.image.ensure_linux(); media.image.require(os.geteuid() == 0, "ROOT_LIVE_BUILDER_REQUIRED")
    root = approved(target, "target"); snapshot_url(snapshot)
    record = media.image.json_read(provenance_path(root))
    media.image.require(record.get("target") == str(root) and record.get("snapshot") == snapshot
                        and record.get("state") == "COPIED_OFFLINE_PRODUCT_ROOT", "MATCHING_CLONE_PROVENANCE_REQUIRED")
    account_check(root)
    strip_product(root)
    for file in (root / "etc/apt/sources.list.d").glob("*"):
        if file.is_file() or file.is_symlink(): safe_remove(root, file.relative_to(root))
    media.overlay_file(root, "etc/apt/sources.list", "deb [signed-by=/usr/share/keyrings/debian-archive-keyring.gpg] " + snapshot + " trixie main\n")
    for file in (root / "etc/apt/apt.conf.d").glob("*"):
        if file.is_file():
            raw = file.read_text(errors="replace")
            reject_apt_bypass(raw)
    safe_remove(root, "etc/resolv.conf")
    shutil.copyfile("/etc/resolv.conf", root / "etc/resolv.conf"); (root / "etc/resolv.conf").chmod(0o644)
    media.overlay_file(root, "usr/sbin/policy-rc.d", "#!/bin/sh\nexit 101\n", 0o755)
    with isolated_dev(root):
        execute(["apt-get", *APT, "-o", "APT::Update::Error-Mode=any", "update"], root=root, timeout=1800)
        versions = {}
        for package in PACKAGES:
            candidate = execute(["apt-cache", "policy", package], root=root)
            match = re.search(r"^  Candidate: (\S+)$", candidate, re.M)
            media.image.require(match is not None and match.group(1) != "(none)", "PINNED_SNAPSHOT_PACKAGE_UNAVAILABLE")
            versions[package] = match.group(1)
        execute(["apt-get", *APT, "install", "--yes", "--no-install-recommends", *[name + "=" + value for name, value in versions.items()],
                 *[package + "-" for package in REMOVE]], root=root, timeout=2400)
        audit = execute(["dpkg", "--audit"], root=root)
        media.image.require(not audit.strip(), "DERIVED_DPKG_AUDIT_REQUIRED")
        kernels = sorted((root / "boot").glob("vmlinuz-*"))
        media.image.require(len(kernels) == 1, "ONE_PINNED_LIVE_KERNEL_REQUIRED")
        version = kernels[0].name.removeprefix("vmlinuz-")
        media.overlay_file(root, "etc/initramfs-tools/conf.d/dotger-live", "MODULES=most\nCOMPRESS=gzip\n")
        execute(["mkinitramfs", "-o", "/tmp/dotger-live-initrd.img", version], root=root, timeout=900)
    inputs = BASE / root.name.replace("live-root", "live-inputs")
    media.image.require(not inputs.exists() and not inputs.is_symlink(), "NEW_LIVE_INPUTS_DIRECTORY_REQUIRED")
    inputs.mkdir(mode=0o700)
    media.copy_file(kernels[0], inputs / "vmlinuz")
    media.copy_file(root / "tmp/dotger-live-initrd.img", inputs / "live-initrd.img")
    listing = media.run(["lsinitramfs", inputs / "live-initrd.img"], int(time.time()))
    media.image.require("scripts/live" in listing.splitlines() and version in listing, "ACTUAL_LIVE_BOOT_INITRD_REQUIRED")
    return finish(root, snapshot)


def finish(target, snapshot):
    """Resume post-package cleanup only, retaining independently checked inputs."""
    media.image.ensure_linux(); media.image.require(os.geteuid() == 0, "ROOT_LIVE_BUILDER_REQUIRED")
    root = approved(target, "target"); snapshot_url(snapshot)
    record = media.image.json_read(provenance_path(root))
    media.image.require(record.get("target") == str(root) and record.get("snapshot") == snapshot
                        and record.get("state") == "COPIED_OFFLINE_PRODUCT_ROOT", "MATCHING_CLONE_PROVENANCE_REQUIRED")
    for name in ("dev", "proc", "sys", "run", "tmp"):
        media.image.require(not os.path.ismount(root / name), "TRANSIENT_LIVE_MOUNT_REMAINS")
    # This ownership change applies only to the checked NEW derivative, never
    # to its original product source or an arbitrary operator-provided path.
    os.chown(root, 0, 0); root.chmod(0o755)
    audit = execute(["dpkg", "--audit"], root=root)
    media.image.require(not audit.strip(), "DERIVED_DPKG_AUDIT_REQUIRED")
    kernels = sorted((root / "boot").glob("vmlinuz-*"))
    media.image.require(len(kernels) == 1, "ONE_PINNED_LIVE_KERNEL_REQUIRED")
    version = kernels[0].name.removeprefix("vmlinuz-")
    inputs = BASE / root.name.replace("live-root", "live-inputs")
    media.image.require(inputs.is_dir() and not inputs.is_symlink(), "PREPARED_LIVE_INPUTS_REQUIRED")
    media.image.require(media.image.sha(media.regular(inputs / "vmlinuz")) == media.image.sha(kernels[0]), "LIVE_KERNEL_COPY_MISMATCH")
    listing = media.run(["lsinitramfs", media.regular(inputs / "live-initrd.img")], int(time.time()))
    media.image.require("scripts/live" in listing.splitlines() and version in listing, "ACTUAL_LIVE_BOOT_INITRD_REQUIRED")
    versions = {}
    for package in PACKAGES:
        installed = execute(["dpkg-query", "-W", "-f=${Status}\t${Version}", package], root=root)
        media.image.require(installed.startswith("install ok installed\t"), "LIVE_PACKAGE_NOT_INSTALLED")
        versions[package] = installed.split("\t", 1)[1].strip()
    safe_remove(root, "usr/sbin/policy-rc.d")
    safe_remove(root, "etc/resolv.conf"); media.overlay_file(root, "etc/resolv.conf", "# Offline development installer: no automatic network.\n")
    media.overlay_file(root, "etc/hostname", "dotger-installer-dev\n")
    raw_inventory = execute(["dpkg-query", "-W", "-f=${Status}\t${Package}\t${Version}\n"], root=root)
    inventory = "\n".join(line.removeprefix("install ok installed\t") for line in raw_inventory.splitlines()
                          if line.startswith("install ok installed\t")) + "\n"
    media.overlay_file(root, "usr/lib/dotger-live-packages.tsv", inventory)
    for relative in ("proc", "sys", "dev", "run", "tmp", "var/log", "var/cache/apt/archives"):
        directory = root / relative
        media.image.require(not directory.is_symlink() and not os.path.ismount(directory), "TRANSIENT_LIVE_MOUNT_REMAINS")
        for child in directory.iterdir(): safe_remove(root, child.relative_to(root))
    for relative in ("etc/machine-id", "var/lib/dbus/machine-id"):
        safe_remove(root, relative); media.overlay_file(root, relative, "", 0o444)
    account_check(root); media.root_audit(root, version)
    record.update({"state": "DEV_LIVE_INPUTS_PREPARED", "kernelVersion": version, "requestedPackages": versions,
                   "liveRoot": str(root), "liveRootSha256": media.tree_digest(root),
                   "kernel": {"path": str(inputs / "vmlinuz"), "sha256": media.image.sha(inputs / "vmlinuz")},
                   "initrd": {"path": str(inputs / "live-initrd.img"), "sha256": media.image.sha(inputs / "live-initrd.img")},
                   "tools": media.tool_inputs(), "implementationSha256": media.implementation_digest(),
                   "bootTested": False, "productionAdmission": False})
    media.image.atomic_json(inputs / "prepared.json", record)
    return record


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("copy", "prepare", "finish"))
    parser.add_argument("--source", type=Path)
    parser.add_argument("--target", type=Path, required=True)
    parser.add_argument("--snapshot", required=True)
    args = parser.parse_args()
    if args.command == "copy":
        record = clone(args.source, args.target, args.snapshot)
    else:
        record = {"prepare": prepare, "finish": finish}[args.command](args.target, args.snapshot)
    print(json.dumps(record, sort_keys=True, indent=2))


if __name__ == "__main__":
    main()
