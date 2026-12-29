#!/usr/bin/env python3
"""Build a file-only, development UEFI installer ISO from pinned clean inputs.

No package installation, disk device writes, firmware changes or production
admission. The complete-image receipt is an admission prerequisite, not a way
to substitute a boot canary for an installation image.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import struct
import subprocess
import sys
import time

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "scripts/os-image"))
import dotger_image as image
import device_installer

TOOLS = ("cp", "mksquashfs", "grub-mkstandalone", "mkfs.vfat", "mmd", "mcopy",
         "xorriso", "lsinitramfs", "openssl", "veritysetup", "sbverify")
STREAM_PROFILE = "development-virtio-write-stream-v1"
PHYSICAL_STREAM_PROFILE = "development-physical-ssd-stream-v1"
STREAM_PROFILES = (STREAM_PROFILE, PHYSICAL_STREAM_PROFILE)
PROFILES = ("development-inventory", "development-virtio-write", *STREAM_PROFILES)
UID = 19000
PATH = "/usr/sbin:/usr/bin:/sbin:/bin"


def regular(path):
    path = Path(path)
    image.require(path.is_absolute() and not path.is_symlink(), "ABSOLUTE_REGULAR_INPUT_REQUIRED")
    st = path.stat()
    image.require(stat.S_ISREG(st.st_mode) and st.st_nlink == 1, "SINGLE_LINK_REGULAR_INPUT_REQUIRED")
    return path.resolve(strict=True)


def tree_digest(root):
    """Bind names, ownership, modes, safe links and content, excluding timestamps."""
    root = Path(root).resolve(strict=True)
    image.require(root.is_dir() and root != Path("/"), "CLEAN_INPUT_TREE_REQUIRED")
    rows, hardlinks = [], {}
    for item in [root, *sorted(root.rglob("*"), key=lambda p: p.relative_to(root).as_posix())]:
        st = item.lstat()
        relative = "." if item == root else item.relative_to(root).as_posix()
        record = [relative, stat.S_IMODE(st.st_mode), st.st_uid, st.st_gid]
        if stat.S_ISLNK(st.st_mode):
            record += ["link", os.readlink(item)]
        elif stat.S_ISDIR(st.st_mode):
            record += ["directory"]
        elif stat.S_ISREG(st.st_mode):
            identity = (st.st_dev, st.st_ino)
            if st.st_nlink > 1 and identity in hardlinks:
                record += ["hardlink", hardlinks[identity]]
            else:
                hardlinks[identity] = relative
                record += ["file", tree_file_digest(item, st)]
        else:
            raise image.Rejected("SPECIAL_INPUT_TREE_ENTRY:" + relative)
        rows.append(record)
    return hashlib.sha256(json.dumps(rows, ensure_ascii=True, separators=(",", ":")).encode()).hexdigest()


def tree_file_digest(path, expected):
    """Hash an inode in a trusted tree, including Debian's legitimate hardlinks.

    Standalone release inputs still require a single link. A root tree instead
    binds the hardlink relationship and verifies the opened inode did not move
    or change while it was read.
    """
    def identity(st):
        # Windows lstat/fstat expose different legacy ctime meanings. Linux is
        # the only builder platform and retains the inode change-time check.
        return (st.st_dev, st.st_ino, st.st_size, st.st_mode, st.st_uid,
                st.st_gid, st.st_nlink, st.st_mtime_ns, st.st_ctime_ns if os.name != "nt" else None)
    descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0))
    with os.fdopen(descriptor, "rb") as stream:
        before = os.fstat(stream.fileno())
        image.require(stat.S_ISREG(before.st_mode) and identity(before) == identity(expected), "LIVE_TREE_FILE_CHANGED")
        digest = hashlib.sha256()
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
        image.require(identity(os.fstat(stream.fileno())) == identity(before)
                      and identity(path.lstat()) == identity(before), "LIVE_TREE_FILE_CHANGED")
    return digest.hexdigest()


def tool_inputs():
    result = {}
    for name in TOOLS:
        tool = shutil.which(name, path=PATH)
        image.require(tool is not None, "MISSING_TOOL:" + name)
        result[name] = image.sha(Path(tool).resolve(strict=True))
    return result


def prepare_public_copy(tree, workspace):
    """Remove builder data only inside fresh, offline image copies."""
    workspace = Path(workspace).resolve(strict=True)
    image.require(tree.parent == workspace and tree.name in {"product-root", "live-root"}
                  and tree.resolve(strict=True) == tree and tree != Path("/")
                  and not tree.is_mount(), "NEW_PUBLIC_IMAGE_COPY_REQUIRED")
    for relative in ("var/log", "usr/lib/dotger-build-profile.json",
                     "usr/local/lib/dotger/os/secureboot/evidence",
                     "usr/local/lib/dotger/os/secureboot/VALIDATION.md",
                     "opt/dotger-updater/lib/python3.13/site-packages/securesystemslib/_vendor/ed25519/test_data"):
        path = tree / relative
        image.require(path.resolve(strict=False) == path and not path.is_mount(), "LINKED_PUBLIC_IMAGE_PATH")
        if path.is_dir():
            if relative == "var/log":
                for entry in path.rglob("*"):
                    if entry.is_file() or entry.is_symlink():
                        entry.unlink()
            else:
                shutil.rmtree(path)
        elif path.exists():
            image.require(path.is_file(), "UNEXPECTED_PUBLIC_IMAGE_FILE")
            path.unlink()


def check_public_copy(tree):
    for relative in ("usr/local/lib/dotger/os/secureboot/evidence",
                     "usr/local/lib/dotger/os/secureboot/VALIDATION.md",
                     "usr/lib/dotger-build-profile.json"):
        image.require(not (tree / relative).exists(), "BUILDER_RECORD_IN_IMAGE")
    image.require(not any(p.is_file() or p.is_symlink() for p in (tree / "var/log").rglob("*")),
                  "BUILD_LOG_IN_IMAGE")


def implementation_inputs():
    files = set()
    files.add(REPO / "scripts/secureboot/secureboot.py")
    for directory in ("scripts/installer-media", "scripts/os-image", "scripts/oskit", "os/installer"):
        files.update(p for p in (REPO / directory).glob("*.py") if not p.name.startswith("test_"))
    files.update(p for p in (REPO / "os/installer/live").glob("*") if p.suffix in (".service", ".conf"))
    # Review provenance for the image's Recovery identity hook.
    # These are hashed, not installed/executed by the live bootstrap. The
    # actual Recovery initrd bytes remain bound by its signed release UKI.
    files.update(p for p in (REPO / "os/installer/dracut/95dotger-verity").glob("*") if p.is_file())
    files.update(p for p in (REPO / "os/secureboot").rglob("*") if p.is_file() and "evidence" not in p.relative_to(REPO / "os/secureboot").parts)
    files.add(REPO / "os/overlay/usr/local/libexec/dotger-maintenance")
    files.add(REPO / "scripts/installer-stream/reader.py")
    return {p.relative_to(REPO).as_posix(): image.sha(p) for p in sorted(files)}


def implementation_digest():
    return hashlib.sha256(json.dumps(implementation_inputs(), sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def runtime_input_name(relative):
    """Exclude builder-only review provenance, not executable runtime code."""
    path = Path(relative)
    return ((relative.startswith(("scripts/os-image/", "scripts/oskit/", "scripts/secureboot/",
                                 "scripts/installer-media/", "os/installer/"))
             and path.suffix == ".py" and not path.name.startswith("test_"))
            or relative == "scripts/installer-stream/reader.py"
            or relative.startswith("os/secureboot/")
            or relative == "os/overlay/usr/local/libexec/dotger-maintenance")


def validate_lock(lock):
    fields = {"schemaVersion", "profile", "sourceDateEpoch", "kernelVersion", "liveRoot", "liveRootSha256",
              "kernel", "initrd", "completeImage", "receipt", "tools", "implementationSha256"}
    image.require(isinstance(lock, dict) and set(lock) == fields and type(lock["schemaVersion"]) is int
                  and lock["schemaVersion"] == 1, "INVALID_MEDIA_LOCK")
    image.require(lock["profile"] in PROFILES, "PRODUCTION_INSTALLER_UKI_LIVE_ROOT_TRUST_NOT_IMPLEMENTED")
    image.require(type(lock["sourceDateEpoch"]) is int and 946684800 <= lock["sourceDateEpoch"] <= 4102444800,
                  "BOUNDED_SOURCE_DATE_EPOCH_REQUIRED")
    image.require(isinstance(lock["kernelVersion"], str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.+_-]{1,95}", lock["kernelVersion"]),
                  "EXACT_KERNEL_VERSION_REQUIRED")
    for name in ("kernel", "initrd"):
        item = lock[name]
        image.require(isinstance(item, dict) and set(item) == {"path", "sha256"}, "PINNED_BOOT_INPUT_REQUIRED")
        image.oskit.digest(item["sha256"])
        image.require(isinstance(item["path"], str) and Path(item["path"]).is_absolute(), "ABSOLUTE_INPUT_REQUIRED")
    for name in ("liveRoot", "completeImage", "receipt"):
        image.require(isinstance(lock[name], str) and Path(lock[name]).is_absolute(), "ABSOLUTE_INPUT_REQUIRED")
    image.oskit.digest(lock["liveRootSha256"])
    image.oskit.digest(lock["implementationSha256"])
    image.require(isinstance(lock["tools"], dict) and set(lock["tools"]) == set(TOOLS), "EXACT_PINNED_TOOLCHAIN_REQUIRED")
    for digest in lock["tools"].values():
        image.oskit.digest(digest)
    return lock


def run(argv, epoch, *, timeout=1800):
    tool = shutil.which(str(argv[0]), path=PATH)
    image.require(tool is not None, "MISSING_TOOL:" + str(argv[0]))
    env = {"PATH": PATH, "LC_ALL": "C", "TZ": "UTC", "HOME": "/nonexistent",
           "SOURCE_DATE_EPOCH": str(epoch), "MTOOLS_SKIP_CHECK": "1"}
    if argv[0] == "mksquashfs":
        # Debian 13's squashfs-tools rejects SOURCE_DATE_EPOCH together with
        # explicit -mkfs-time/-all-time. Both fixed timestamps are passed below.
        env.pop("SOURCE_DATE_EPOCH")
    completed = subprocess.run([tool, *map(str, argv[1:])], stdin=subprocess.DEVNULL,
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env,
                               timeout=timeout, check=False)
    image.require(completed.returncode == 0, "MEDIA_TOOL_FAILED:" + str(argv[0]) + ":" + completed.stderr.decode("utf-8", "replace")[-2048:])
    return completed.stdout.decode("utf-8", "strict")


def copy_file(source, destination, mode=0o644):
    destination = Path(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    image.require(not destination.is_symlink() and not destination.exists(), "FRESH_OVERLAY_FILE_REQUIRED:" + str(destination))
    with regular(source).open("rb") as src, destination.open("xb") as dst:
        shutil.copyfileobj(src, dst, 1024 * 1024)
    destination.chmod(mode)


def safe_parents(root, relative):
    image.require(not Path(root).is_symlink(), "OVERLAY_ROOT_LINK_FORBIDDEN")
    current = Path(root)
    for part in Path(relative).parts:
        current /= part
        image.require(not current.is_symlink(), "OVERLAY_PARENT_LINK_FORBIDDEN:" + relative)
        if current.exists():
            image.require(current.is_dir(), "OVERLAY_DIRECTORY_REQUIRED:" + relative)
        else:
            current.mkdir()
        current.chmod(0o755)
    return current


def overlay_file(root, relative, content, mode=0o644):
    target = Path(root) / relative
    # Offline overlay must never follow an input root's absolute symlink into
    # the builder's own filesystem (e.g. /etc -> /etc).
    current = Path(root)
    for part in Path(relative).parts[:-1]:
        current /= part
        image.require(not current.is_symlink(), "OVERLAY_PARENT_LINK_FORBIDDEN:" + relative)
        current.mkdir(exist_ok=True)
    image.require(not target.is_symlink(), "OVERLAY_LINK_FORBIDDEN:" + relative)
    if target.exists():
        image.require(target.is_file(), "OVERLAY_REGULAR_FILE_REQUIRED")
    target.write_text(content, encoding="utf-8", newline="\n")
    target.chmod(mode)
    return target


def root_audit(root, version):
    original = Path(root)
    image.require(original.is_absolute() and not original.is_symlink(), "TRUSTED_LIVE_ROOT_REQUIRED")
    for parent in [original, *original.parents]:
        st = parent.lstat()
        image.require(stat.S_ISDIR(st.st_mode) and st.st_uid == 0 and not st.st_mode & 0o022,
                      "ROOT_CONTROLLED_LIVE_INPUT_PATH_REQUIRED")
    root = image.audit_root(root)
    for relative in ("usr/bin/python3", "usr/bin/systemctl", "usr/bin/systemd-run", "usr/lib/live/boot", "usr/lib/modules/" + version,
                     "etc/passwd", "etc/group", "etc/shadow"):
        image.require((root / relative).exists(), "LIVE_ROOT_COMPONENT_REQUIRED:" + relative)
    # Zero /etc/machine-id is already checked by audit_root. A clean live root
    # must not carry the installed OS's mutating services or a remote login.
    for pattern in ("etc/systemd/system/dotger-*.service", "etc/ssh/ssh_host_*", "root/.ssh/*"):
        image.require(not list(root.glob(pattern)), "INSTALLED_OR_DEVICE_ROOT_FORBIDDEN:" + pattern)
    for relative in ("etc/fstab", "etc/crypttab"):
        target = root / relative
        if target.exists():
            image.require(not target.is_symlink() and not any(line.strip() and not line.lstrip().startswith("#")
                          for line in target.read_text().splitlines()), "LIVE_AUTOMOUNT_CONFIGURATION_FORBIDDEN:" + relative)
    for relative in ("usr/sbin/mdadm", "usr/sbin/lvm", "usr/sbin/multipath", "usr/bin/dockerd"):
        image.require(not (root / relative).exists(), "LIVE_AUTOMATIC_STORAGE_ENGINE_FORBIDDEN:" + relative)
    return root


def ensure_uid_available(root):
    for relative, columns in (("etc/passwd", (2, 3)), ("etc/group", (2,))):
        path = root / relative
        image.require(path.is_file() and not path.is_symlink(), "REGULAR_ACCOUNT_DATABASE_REQUIRED")
        for row in path.read_text().splitlines():
            fields = row.split(":")
            image.require(len(fields) > max(columns) and fields[0] != "dotger-installer"
                          and all(fields[column] != str(UID) for column in columns), "DEDICATED_UID_GID_CONFLICT")
    for item in [root, *root.rglob("*")]:
        st = item.lstat()
        image.require(st.st_uid != UID and st.st_gid != UID, "PREEXISTING_INSTALLER_UID_GID_FILE_OWNERSHIP")


def add_account(root):
    ensure_uid_available(root)
    for relative, expected in (("etc/passwd", 7), ("etc/group", 4), ("etc/shadow", 9)):
        path = root / relative
        image.require(path.is_file() and not path.is_symlink(), "REGULAR_ACCOUNT_DATABASE_REQUIRED")
        lines = path.read_text().splitlines()
        for line in lines:
            fields = line.split(":")
            image.require(len(fields) == expected and fields[0] != "dotger-installer", "DEDICATED_ACCOUNT_CONFLICT")
            if relative != "etc/shadow":
                image.require(fields[2] != str(UID), "DEDICATED_UID_GID_CONFLICT")
        suffix = {"etc/passwd": f"dotger-installer:x:{UID}:{UID}:Local installer:/nonexistent:/usr/sbin/nologin",
                  "etc/group": f"dotger-installer:x:{UID}:", "etc/shadow": "dotger-installer:!:0:0:99999:7:::"}[relative]
        overlay_file(root, relative, "\n".join(lines + [suffix]) + "\n", 0o600 if relative == "etc/shadow" else 0o644)


def install_overlay(root, policy):
    root.chmod(0o755)
    safe_parents(root, "etc")
    add_account(root)
    safe_parents(root, "usr/local/lib")
    safe_parents(root, "etc/systemd/system")
    safe_parents(root, "etc/tmpfiles.d")
    library = root / "usr/local/lib/dotger-installer"
    image.require(not library.exists() and not library.is_symlink(), "FRESH_LIBRARY_REQUIRED")
    copy_file(REPO / "scripts/secureboot/secureboot.py", library / "scripts/secureboot/secureboot.py")
    for directory in ("scripts/os-image", "scripts/oskit", "os/installer", "scripts/installer-media"):
        for source in sorted((REPO / directory).glob("*.py")):
            if source.name.startswith("test_"):
                continue
            copy_file(source, library / directory / source.name)
    for source in sorted((REPO / "os/secureboot").rglob("*")):
        if source.is_file() and "evidence" not in source.relative_to(REPO / "os/secureboot").parts:
            copy_file(source, library / "os/secureboot" / source.relative_to(REPO / "os/secureboot"))
    copy_file(REPO / "os/overlay/usr/local/libexec/dotger-maintenance", library / "os/overlay/usr/local/libexec/dotger-maintenance")
    if policy["profile"] in STREAM_PROFILES:
        copy_file(REPO / "scripts/installer-stream/reader.py", library / "scripts/installer-stream/reader.py")
        all_inputs = implementation_inputs()
        runtime_inputs = {name: digest for name, digest in all_inputs.items() if runtime_input_name(name)}
        image.require(hashlib.sha256(json.dumps(all_inputs, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
                      == policy["implementationSha256"], "STREAM_IMPLEMENTATION_CHANGED")
        overlay_file(root, "etc/dotger-installer/implementation-binding.json", json.dumps({
            "schemaVersion": 1, "builderInputs": all_inputs, "runtimeInputs": runtime_inputs},
            sort_keys=True, separators=(",", ":")) + "\n")
        for relative, expected in runtime_inputs.items():
            image.require(image.sha(library / relative) == expected, "STREAM_COPIED_RUNTIME_CHANGED")
    for source in (REPO / "os/installer/live").glob("*.service"):
        unit = source.read_text()
        if source.name == "dotger-installer-console.service":
            image.require(policy["profile"] in PROFILES, "DEVELOPMENT_PROFILE_REQUIRED")
            unit = unit.replace("--profile development-inventory", "--profile " + policy["profile"])
        if source.name == "dotger-installerd.service" and policy["profile"] in STREAM_PROFILES:
            unit = unit.replace("StandardOutput=journal\n", "StandardOutput=journal+console\n")
        overlay_file(root, "etc/systemd/system/" + source.name, unit)
    overlay_file(root, "etc/tmpfiles.d/dotger-installer.conf", (REPO / "os/installer/live/dotger-installer-tmpfiles.conf").read_text())
    # The overlay root holds the ISO until systemd pivots to the exitrd.
    # Defer this one mount to systemd-shutdown instead of racing umount.target.
    overlay_file(root, "etc/systemd/system/run-live-medium.mount.d/10-dotger-live.conf",
                 "[Unit]\nDefaultDependencies=no\n")
    overlay_file(root, "etc/dotger-installer/media-policy.json", json.dumps(policy, sort_keys=True, separators=(",", ":")) + "\n")
    system = root / "etc/systemd/system"
    for name in ("docker.service", "docker.socket", "containerd.service", "udisks2.service", "multipathd.service",
                 "lvm2-monitor.service", "mdmonitor.service", "ssh.service", "sshd.service", "live-config.service",
                 "NetworkManager.service", "systemd-networkd.service", "systemd-resolved.service", "getty@tty1.service",
                 "getty@tty2.service", "getty@tty3.service", "getty@tty4.service", "getty@tty5.service", "getty@tty6.service",
                 "serial-getty@.service", "getty@.service", "debug-shell.service", "emergency.service", "rescue.service"):
        target = system / name
        image.require(not target.exists() and not target.is_symlink(), "LIVE_SERVICE_OVERRIDE_CONFLICT:" + name)
        target.symlink_to("/dev/null")
    # The derivative inherits Debian package defaults. Even a readonly UI must
    # not permit unrelated scrub/trim/repartition/boot-firmware background work
    # or unattended package changes on a machine's other installed disks.
    for name in ("e2scrub_all.timer", "e2scrub_all.service", "e2scrub_reap.service", "e2scrub@.service",
                 "fstrim.timer", "fstrim.service", "systemd-repart.service", "systemd-pstore.service",
                 "systemd-boot-update.service", "systemd-boot-random-seed.service",
                 "apt-daily.timer", "apt-daily.service", "apt-daily-upgrade.timer", "apt-daily-upgrade.service"):
        target = system / name
        image.require(not target.exists() and not target.is_symlink(), "LIVE_SERVICE_OVERRIDE_CONFLICT:" + name)
        target.symlink_to("/dev/null")
    wants = system / "multi-user.target.wants"
    image.require(not wants.is_symlink(), "WANTS_LINK_FORBIDDEN")
    wants.mkdir(exist_ok=True)
    for name in ("dotger-installer-prepare.service", "dotger-installerd.service", "dotger-installer-console.service"):
        (wants / name).symlink_to("../" + name)
    # The UI is UID19000. Builder umask077 must not turn its Python import tree
    # into root-only directories, including deeply nested newly copied files.
    library.chmod(0o755)
    for item in library.rglob("*"):
        if item.is_dir() and not item.is_symlink():
            item.chmod(0o755)


def squash(source, output, epoch):
    return run(["mksquashfs", source, output, "-noappend", "-all-root", "-no-xattrs", "-comp", "gzip",
                "-b", "1048576", "-processors", "1", "-mem", "256M", "-mkfs-time", epoch, "-all-time", epoch,
                "-no-exports", "-no-progress", "-Xcompression-level", "1"], epoch)


def grub_configuration(media_id):
    image.require(re.fullmatch(r"[a-f0-9]{32}", media_id) is not None, "MEDIA_ID_REQUIRED")
    return ("set timeout=0\nset default=0\n"
            "search --no-floppy --file --set=root /dotger/" + media_id + ".marker\n"
            "menuentry 'Dotger development installer - Secure Boot OFF' {\n"
            " linux /live/vmlinuz boot=live live-media-path=/live noswap nopersistence "
            "systemd.unit=multi-user.target systemd.gpt_auto=0 rd.systemd.gpt_auto=0 "
            "console=tty0 console=ttyS0,115200 nomodeset\n"
            " initrd /live/initrd.img\n}\n")


def normalize_fat16_timestamps(path, epoch):
    """mmd uses wall time. Normalize only FAT16 directory timestamp fields."""
    moment = time.gmtime(epoch)
    image.require(1980 <= moment.tm_year <= 2107, "FAT_TIMESTAMP_RANGE")
    date = ((moment.tm_year - 1980) << 9) | (moment.tm_mon << 5) | moment.tm_mday
    clock = (moment.tm_hour << 11) | (moment.tm_min << 5) | (moment.tm_sec // 2)
    with Path(path).open("r+b") as stream:
        boot = stream.read(512)
        sector, cluster_sectors, reserved, fats, entries = struct.unpack_from("<HBHBH", boot, 11)
        fat_sectors = struct.unpack_from("<H", boot, 22)[0]
        image.require(sector == 512 and cluster_sectors > 0 and fats == 2 and fat_sectors > 0
                      and boot[54:62] == b"FAT16   ", "EXPECTED_FAT16_IMAGE_REQUIRED")
        root_offset = (reserved + fats * fat_sectors) * sector
        data_offset = root_offset + ((entries * 32 + sector - 1) // sector) * sector
        stream.seek(reserved * sector); fat = stream.read(fat_sectors * sector)
        visited = set()

        def directory(offset, length):
            stream.seek(offset); raw = bytearray(stream.read(length))
            children = []
            for position in range(0, length, 32):
                row = raw[position:position + 32]
                if not row or row[0] == 0:
                    break
                if row[0] == 0xe5 or row[11] == 0x0f:
                    continue
                raw[position + 13] = 0
                struct.pack_into("<HHH", raw, position + 14, clock, date, date)
                struct.pack_into("<HH", raw, position + 22, clock, date)
                if row[11] & 0x10 and row[0] != ord("."):
                    children.append(struct.unpack_from("<H", row, 26)[0])
            stream.seek(offset); stream.write(raw)
            for first in children:
                cluster = first
                while 2 <= cluster < 0xfff8:
                    image.require(cluster not in visited and cluster * 2 + 2 <= len(fat), "INVALID_FAT_DIRECTORY_CHAIN")
                    visited.add(cluster)
                    directory(data_offset + (cluster - 2) * cluster_sectors * sector, cluster_sectors * sector)
                    cluster = struct.unpack_from("<H", fat, cluster * 2)[0]
                image.require(cluster >= 0xfff8, "BROKEN_FAT_DIRECTORY_CHAIN")

        directory(root_offset, entries * 32)
        stream.flush(); os.fsync(stream.fileno())


def assemble_iso(stage, workspace, output, epoch, media_id):
    """Pure regular-file assembly; also exercised by the opt-in tool fixture."""
    stage, workspace, output = Path(stage), Path(workspace), Path(output)
    image.require(not output.exists() and not output.is_symlink(), "NEW_ISO_REQUIRED")
    config = workspace / "grub.cfg"
    config.write_text(grub_configuration(media_id), encoding="ascii")
    config.chmod(0o644)
    os.utime(config, (epoch, epoch))
    efi = workspace / "BOOTX64.EFI"
    run(["grub-mkstandalone", "--format=x86_64-efi", "--output=" + str(efi), "--locales=", "--fonts=",
         "--modules=part_gpt part_msdos fat iso9660 normal linux search search_fs_file", "boot/grub/grub.cfg=" + str(config)], epoch)
    os.utime(efi, (epoch, epoch))
    fat = workspace / "efi.img"
    with fat.open("xb") as stream:
        stream.truncate(32 * image.MIB)
    run(["mkfs.vfat", "--invariant", "-F", "16", "-i", media_id[:8], "-n", "DOTGER_EFI", fat], epoch)
    run(["mmd", "-i", fat, "::/EFI", "::/EFI/BOOT"], epoch)
    run(["mcopy", "-m", "-i", fat, efi, "::/EFI/BOOT/BOOTX64.EFI"], epoch)
    normalize_fat16_timestamps(fat, epoch)
    for path in [stage, *stage.rglob("*")]:
        image.require(not path.is_symlink(), "ISO_STAGE_LINK_FORBIDDEN")
        os.utime(path, (epoch, epoch))
    stamp = time.strftime("%Y%m%d%H%M%S00", time.gmtime(epoch))
    run(["xorriso", "-no_rc", "-as", "mkisofs", "-iso-level", "3", "-r", "-J", "-V", "DOTGER_INSTALL",
         "--modification-date=" + stamp, "--set_all_file_dates", stamp, "--gpt_disk_guid", media_id,
         "-partition_offset", "16", "-append_partition", "2", "0xef", fat,
         "-appended_part_as_gpt", "-e", "--interval:appended_partition_2:all::", "-no-emul-boot",
         "-no-pad", "-o", output, stage], epoch)
    with output.open("rb") as stream:
        os.fsync(stream.fileno())
    return {"isoSha256": image.sha(output), "isoBytes": output.stat().st_size,
            "efiSha256": image.sha(efi), "efiFatSha256": image.sha(fat)}


def checked_live_root(lock):
    live_root = root_audit(lock["liveRoot"], lock["kernelVersion"])
    image.require(tree_digest(live_root) == lock["liveRootSha256"], "LIVE_ROOT_INPUT_CHANGED")
    for field in ("kernel", "initrd"):
        image.require(image.sha(regular(lock[field]["path"])) == lock[field]["sha256"], "PINNED_BOOT_INPUT_CHANGED:" + field)
    listing = run(["lsinitramfs", lock["initrd"]["path"]], lock["sourceDateEpoch"])
    image.require(any(line in ("scripts/live", "./scripts/live") for line in listing.splitlines())
                  and lock["kernelVersion"] in listing, "MATCHING_LIVE_BOOT_INITRD_REQUIRED")
    image.require(not any(Path(line).name in ("mdadm", "lvm", "multipath", "cryptroot") for line in listing.splitlines()),
                  "LIVE_INITRD_AUTOMATIC_STORAGE_FORBIDDEN")
    return live_root


def build(lock, workspace, output):
    image.ensure_linux()
    image.require(os.geteuid() == 0, "ROOT_MEDIA_BUILDER_REQUIRED")
    lock = validate_lock(lock)
    image.require(tool_inputs() == lock["tools"], "PINNED_TOOLCHAIN_CHANGED")
    image.require(implementation_digest() == lock["implementationSha256"], "INSTALLER_IMPLEMENTATION_CHANGED")
    workspace = Path(workspace)
    image.require(workspace.is_absolute() and not workspace.exists() and not workspace.is_symlink(), "NEW_PRIVATE_WORKSPACE_REQUIRED")
    workspace.parent.resolve(strict=True)
    workspace.mkdir(mode=0o700)
    workspace = image.private_directory(workspace, root_required=True)
    output = image.output_path(output, workspace)
    source = regular(lock["completeImage"])
    receipt_path = regular(lock["receipt"])
    receipt = device_installer.validate_image_receipt(source, receipt_path, allow_virtio=True)
    live_root = checked_live_root(lock)
    release = image.verify_release(receipt["releaseDirectory"], receipt["certificate"], receipt["certificateSha256"])
    epoch = lock["sourceDateEpoch"]
    media_id = hashlib.sha256(json.dumps(lock, sort_keys=True, separators=(",", ":")).encode()).hexdigest()[:32]
    payload = workspace / "payload-tree"; payload.mkdir(mode=0o700)
    release_dir = Path(receipt["releaseDirectory"]).resolve(strict=True)
    # Copy only authenticated manifest-listed files, never arbitrary siblings.
    manifest = release
    paths = {"release-manifest.json", "release-manifest.p7s"}
    paths.update(item["path"] for item in [*manifest["roots"].values(), *manifest["ukis"].values(), manifest["bootManager"]])
    paths.update(manifest.get("secureBoot", {}).get("files", {}))
    for relative in sorted(paths):
        image.safe_relative(relative)
        copy_file(release_dir / relative, payload / "release" / relative)
    copy_file(receipt["certificate"], payload / "release-cert.pem")
    admission = {key: receipt[key] for key in ("schemaVersion", "format", "result", "completeImage", "imageBytes",
                 "imageSha256", "filesystemsInitialized", "releaseManifestSha256", "certificateSha256", "release", "roots", "ukis", "bootManager")}
    image.atomic_json(payload / "complete-image-admission.json", admission, mode=0o644)
    image.require(image.verify_release(payload / "release", payload / "release-cert.pem", receipt["certificateSha256"]) == release,
                  "COPIED_RELEASE_CHANGED")
    stage = workspace / "iso-tree"; (stage / "live").mkdir(parents=True); (stage / "dotger").mkdir()
    payload_file = stage / "dotger/installer-payload.squashfs"
    squash(payload, payload_file, epoch)
    policy = {"schemaVersion": 1, "profile": lock["profile"], "mediaId": media_id, "uiUid": UID,
              "payloadSha256": image.sha(payload_file), "releaseManifestSha256": receipt["releaseManifestSha256"],
              "certificateSha256": receipt["certificateSha256"], "productionAdmission": False}
    if lock["profile"] in STREAM_PROFILES:
        policy["implementationSha256"] = lock["implementationSha256"]
    result = assemble_live(lock, workspace, output, live_root, policy)
    result.update({"sourceImageSha256": receipt["imageSha256"], "release": release["release"]})
    image.atomic_json(output.with_suffix(output.suffix + ".json"), result)
    return result


def assemble_live(lock, workspace, output, live_root, policy):
    """Finish the live system and EFI media around the staged installer payload."""
    epoch, media_id = lock["sourceDateEpoch"], policy["mediaId"]
    stage = workspace / "iso-tree"
    live = workspace / "live-root"
    run(["cp", "-a", "--reflink=auto", "--", live_root, live], epoch)
    image.require(tree_digest(live) == lock["liveRootSha256"], "COPIED_LIVE_ROOT_CHANGED")
    prepare_public_copy(live, workspace)
    install_overlay(live, policy)
    check_public_copy(live)
    # SquashFS must retain the dedicated account's ownership; -all-root only
    # normalizes file ownership, not the numeric passwd/group identity.
    squash(live, stage / "live/filesystem.squashfs", epoch)
    copy_file(lock["kernel"]["path"], stage / "live/vmlinuz")
    copy_file(lock["initrd"]["path"], stage / "live/initrd.img")
    for field, filename in (("kernel", "vmlinuz"), ("initrd", "initrd.img")):
        image.require(image.sha(stage / "live" / filename) == lock[field]["sha256"], "COPIED_BOOT_INPUT_CHANGED")
    (stage / "dotger" / (media_id + ".marker")).write_text(media_id + "\n", encoding="ascii")
    (stage / "dotger/media.json").write_text(json.dumps({"schemaVersion": 1, "mediaId": media_id}) + "\n", encoding="ascii")
    pending_iso = workspace / ".installer-pending.iso"
    result = assemble_iso(stage, workspace, pending_iso, epoch, media_id)
    os.link(pending_iso, output); pending_iso.unlink(); image.sync_dir(output.parent)
    result.update({"schemaVersion": 1, "result": "DEVELOPMENT_INSTALLER_ISO_ASSEMBLED", "profile": lock["profile"],
                   "mediaId": media_id, "sourceDateEpoch": epoch, "inputs": lock, "policy": policy,
                   "implementationInputs": implementation_inputs(),
                   "bootTested": False, "physicalHardwareAccepted": False, "productionAdmission": False})
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    inspect = commands.add_parser("inspect-inputs")
    inspect.add_argument("--live-root", type=Path, required=True)
    inspect.add_argument("--kernel", type=Path, required=True)
    inspect.add_argument("--initrd", type=Path, required=True)
    assembly = commands.add_parser("build")
    assembly.add_argument("--lock", type=Path, required=True)
    assembly.add_argument("--workspace", type=Path, required=True)
    assembly.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.command == "inspect-inputs":
        image.ensure_linux()
        result = {"liveRoot": str(args.live_root.resolve(strict=True)), "liveRootSha256": tree_digest(args.live_root),
                  "kernel": {"path": str(regular(args.kernel)), "sha256": image.sha(args.kernel)},
                  "initrd": {"path": str(regular(args.initrd)), "sha256": image.sha(args.initrd)}, "tools": tool_inputs(),
                  "implementationSha256": implementation_digest()}
    else:
        result = build(image.json_read(args.lock), args.workspace, args.output)
    print(json.dumps(result, sort_keys=True, indent=2))


if __name__ == "__main__":
    main()
