#!/usr/bin/env python3
"""Development ISO bootstrap and restricted local broker. No web listener."""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
from pathlib import Path
import re
import socket
import stat
import struct
import subprocess
import sys
import time

LIBRARY = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(LIBRARY / "scripts/os-image"))
import dotger_image as image

POLICY = Path("/etc/dotger-installer/media-policy.json")
RUNTIME = Path("/run/dotger-installer")
SOCKET = RUNTIME / "socket/installer.sock"
MEDIA_ROOTS = (Path("/run/live/medium"), Path("/lib/live/mount/medium"))
STREAM_PROFILE = "development-virtio-write-stream-v1"
PHYSICAL_STREAM_PROFILE = "development-physical-ssd-stream-v1"
STREAM_PROFILES = (STREAM_PROFILE, PHYSICAL_STREAM_PROFILE)
PROFILES = ("development-inventory", "development-virtio-write", *STREAM_PROFILES)
DIAGNOSTIC_CODES = frozenset((
    "LIVE_BOOTSTRAP_ROOT_REQUIRED", "DEVELOPMENT_UEFI_SECURE_BOOT_OFF_REQUIRED",
    "DEVELOPMENT_MEDIA_POLICY_REQUIRED", "CLOSED_DEVELOPMENT_PROFILE_REQUIRED", "MEDIA_ID_REQUIRED",
    "TRUSTED_ROOT_CONFIGURATION_REQUIRED", "RUNTIME_DIRECTORY_LINK_FORBIDDEN", "TRUSTED_RUNTIME_DIRECTORY_REQUIRED",
    "LIVE_BOOTSTRAP_ALREADY_ATTEMPTED", "MOUNTED_MEDIA_ID_MISMATCH", "EXACT_MEDIA_MOUNT_REQUIRED",
    "READ_ONLY_ISO_MEDIUM_REQUIRED", "EXACTLY_ONE_LIVE_MEDIUM_REQUIRED", "PAYLOAD_SQUASHFS_CHANGED",
    "PAYLOAD_ALREADY_MOUNTED", "COMPLETE_IMAGE_ADMISSION_REQUIRED", "PAYLOAD_SOURCE_PAIRING_CHANGED",
    "PAYLOAD_RELEASE_PAIRING_CHANGED", "RELEASE_CERTIFICATE_PIN_MISMATCH", "INVALID_RELEASE_POLICY",
    "RELEASE_FILE_SIZE_OR_LINK", "RELEASE_FILE_HASH_MISMATCH", "ROOT_VERITY_PROFILE_MISMATCH",
    "STREAM_MEMORY_OBSERVATION_REQUIRED", "STREAM_STAGING_OR_MEMORY_RESERVE_REQUIRED",
    "STREAM_WORK_ROOT_REQUIRED", "STREAM_WORK_MOUNTINFO_INVALID", "STREAM_WORK_PATH_UNTRUSTED",
    "STREAM_WORK_PATH_CHANGED", "STREAM_WORK_SETUP_UNTRUSTED", "STREAM_WORK_DEDICATED_MOUNT_REQUIRED",
    "STREAM_WORK_MOUNT_SECURITY_REQUIRED", "STREAM_WORK_EXACT_QUOTA_REQUIRED", "STREAM_WORK_BINDING_CHANGED",
    "STREAM_WORK_INITIAL_MEMORY_RESERVE_REQUIRED", "STREAM_WORK_FRESH_EMPTY_DIRECTORY_REQUIRED",
    "STREAM_WORK_SETUP_ALREADY_ATTEMPTED", "STREAM_WORK_FIXED_PATH_REQUIRED",
    "LIVE_MOUNT_PATH_UNTRUSTED", "LIVE_MOUNT_PATH_CHANGED", "LIVE_MOUNT_ID_AMBIGUOUS",
    "LIVE_HELD_MOUNT_REQUIRED", "LIVE_HELD_MOUNT_DEVICE_CHANGED",
    "STREAM_PAYLOAD_MOUNT_REQUIRED", "STREAM_PAYLOAD_BACKING_CHANGED",
))
PLAN_DIAGNOSTIC_CODES = DIAGNOSTIC_CODES | frozenset((
    "STREAM_POLICY_CHANGED", "STREAM_CONFIGURATION_CHANGED", "BOOTSTRAP_ADMISSION_REQUIRED",
    "STREAM_IMPLEMENTATION_CHANGED", "STREAM_RUNTIME_BINDING_REQUIRED", "STREAM_RUNTIME_CHANGED",
    "STREAM_PAYLOAD_CHANGED",
    "STREAM_PREPARATION_REQUIRES_REVIEW", "TARGET_CHANGED_DURING_PREPARATION",
))
PLAN_DIAGNOSTIC_TOOLS = frozenset((
    "openssl", "veritysetup", "mke2fs", "mkfs.ext4", "mkfs.vfat", "mcopy", "mmd", "findmnt", "lsblk",
))


def plan_rejection(phase, error):
    """Emit only closed classifications; a failed diagnostic cannot replace the error.

    This development serial record is advisory, never a plan/status/target-write
    authority. Unknown classes, messages, tools and errno values disclose nothing.
    Exception formatting, paths, argv, stderr and request values are never emitted.
    """
    phase = phase if type(phase) is str and phase in ("authenticate", "prepare_recipe", "plan_device") else "unknown"
    error_class = "UNKNOWN"
    for kind, label in ((image.Rejected, "REJECTED"), (ValueError, "VALUE_ERROR"),
                        (KeyError, "KEY_ERROR"), (TypeError, "TYPE_ERROR"),
                        (OSError, "OS_ERROR"), (FileNotFoundError, "FILE_NOT_FOUND"),
                        (PermissionError, "PERMISSION_DENIED"), (FileExistsError, "FILE_EXISTS"),
                        (NotADirectoryError, "NOT_A_DIRECTORY"), (IsADirectoryError, "IS_A_DIRECTORY"),
                        (TimeoutError, "TIMEOUT"), (InterruptedError, "INTERRUPTED"),
                        (BlockingIOError, "WOULD_BLOCK"), (RuntimeError, "RUNTIME_ERROR"),
                        (KeyboardInterrupt, "KEYBOARD_INTERRUPT"), (SystemExit, "SYSTEM_EXIT")):
        if type(error) is kind:
            error_class = label
            break
    number = None
    if error_class != "UNKNOWN" and isinstance(error, OSError):
        candidate = error.errno
        if type(candidate) is int and 1 <= candidate <= 4095:
            number = candidate
    code, tool = "STREAM_PLAN_FAILED", None
    if type(error) is image.Rejected and len(error.args) == 1:
        message = error.args[0]
        if type(message) is str and len(message) <= 4096:
            if message in PLAN_DIAGNOSTIC_CODES:
                code = message
            else:
                prefix, separator, suffix = message.partition(":")
                name, detail_separator, _ = suffix.partition(":")
                if separator and name in PLAN_DIAGNOSTIC_TOOLS and (
                        (prefix == "TOOL_FAILED" and detail_separator)
                        or (prefix == "MISSING_TOOL" and not detail_separator)):
                    code, tool = prefix, name
    value = {"stage": "STREAM_PLAN_REJECTED", "phase": phase, "errorClass": error_class,
             "errorCode": code, "errno": number, "tool": tool, "productionAdmission": False}
    try:
        print(json.dumps(value, sort_keys=True), flush=True)
    except BaseException:
        # The caller must still persist needs_attention and re-raise its original
        # exception, even if the serial/journal stream has closed or is interrupted.
        return False
    return True


def validate_policy(value):
    fields = {"schemaVersion", "profile", "mediaId", "uiUid", "payloadSha256", "releaseManifestSha256",
              "certificateSha256", "productionAdmission"}
    if isinstance(value, dict) and value.get("profile") in STREAM_PROFILES:
        fields.add("implementationSha256")
    image.require(isinstance(value, dict) and set(value) == fields and type(value["schemaVersion"]) is int
                  and value["schemaVersion"] == 1 and value["productionAdmission"] is False, "DEVELOPMENT_MEDIA_POLICY_REQUIRED")
    image.require(value["profile"] in PROFILES and value["uiUid"] == 19000 and type(value["uiUid"]) is int,
                  "CLOSED_DEVELOPMENT_PROFILE_REQUIRED")
    image.require(isinstance(value["mediaId"], str) and re.fullmatch(r"[a-f0-9]{32}", value["mediaId"]), "MEDIA_ID_REQUIRED")
    for field in ("payloadSha256", "releaseManifestSha256", "certificateSha256"):
        image.oskit.digest(value[field])
    if value["profile"] in STREAM_PROFILES:
        image.oskit.digest(value["implementationSha256"])
    return value


def root_json(path):
    path = Path(path)
    st = path.lstat()
    image.require(stat.S_ISREG(st.st_mode) and st.st_uid == 0 and st.st_nlink == 1 and not st.st_mode & 0o022,
                  "TRUSTED_ROOT_CONFIGURATION_REQUIRED")
    return image.json_read(path)


def held_mount(path):
    """Select the exact visible mount by a held directory FD, never row order.

    A service namespace may contain stacked records for the same target. The
    kernel FD mount ID selects one; every original filesystem/security check
    remains the caller's responsibility. This is a read-only snapshot, not a
    lease against another privileged mount writer.
    """
    import work
    original = Path(path)
    target = original.resolve(strict=True)
    before = target.lstat()
    image.require(stat.S_ISDIR(before.st_mode) and before.st_uid == 0
                  and not before.st_mode & 0o022, "LIVE_MOUNT_PATH_UNTRUSTED")
    descriptor = os.open(target, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        info = os.fstat(descriptor)
        image.require(stat.S_ISDIR(info.st_mode) and info.st_uid == 0
                      and not info.st_mode & 0o022
                      and (info.st_dev, info.st_ino) == (before.st_dev, before.st_ino),
                      "LIVE_MOUNT_PATH_CHANGED")
        namespace = work.namespace_id()
        with Path('/proc/self/mountinfo').open('rb') as source:
            raw = source.read(work.MAX_MOUNTINFO + 1)
        rows = work.parse_mounts(raw, target)
        mount_id = work.fd_mount_id(descriptor)
        image.require(len({row['mountId'] for row in rows}) == len(rows), "LIVE_MOUNT_ID_AMBIGUOUS")
        selected = [row for row in rows if row['mountId'] == mount_id]
        image.require(len(selected) == 1, "LIVE_HELD_MOUNT_REQUIRED")
        value = selected[0]
        image.require(value['root'] == '/'
                      and value['majorMinor'] == str(os.major(info.st_dev)) + ':' + str(os.minor(info.st_dev)),
                      "LIVE_HELD_MOUNT_DEVICE_CHANGED")
        after = target.lstat()
        held_after = os.fstat(descriptor)
        image.require(original.resolve(strict=True) == target
                      and (after.st_dev, after.st_ino, after.st_mode, after.st_uid, after.st_gid)
                      == (info.st_dev, info.st_ino, info.st_mode, info.st_uid, info.st_gid)
                      == (held_after.st_dev, held_after.st_ino, held_after.st_mode, held_after.st_uid, held_after.st_gid)
                      and work.namespace_id() == namespace and work.fd_mount_id(descriptor) == mount_id,
                      "LIVE_MOUNT_PATH_CHANGED")
        return {'target': str(target), 'source': value['source'], 'fstype': value['filesystem'],
                'options': ','.join(value['options']), 'superOptions': value['superOptions'],
                'mountId': mount_id, 'mountNamespace': namespace, 'device': info.st_dev, 'inode': info.st_ino}
    finally:
        os.close(descriptor)


def mounted_medium(policy, *, roots=MEDIA_ROOTS, observer=None):
    """Only live-boot's already-mounted optical/hybrid ISO, never mount devices."""
    if observer is None:
        observer = lambda root: {"filesystems": [held_mount(root)]}
    found = {}
    for root in roots:
        if not root.is_dir():
            continue
        marker = root / "dotger/media.json"
        if not marker.is_file() or marker.is_symlink():
            continue
        value = image.json_read(marker)
        image.require(value == {"schemaVersion": 1, "mediaId": policy["mediaId"]}, "MOUNTED_MEDIA_ID_MISMATCH")
        observed = observer(root)
        items = observed.get("filesystems", [])
        image.require(len(items) == 1, "EXACT_MEDIA_MOUNT_REQUIRED")
        mount = items[0]
        image.require(Path(mount["target"]).resolve(strict=True) == root.resolve(strict=True)
                      and mount["fstype"] == "iso9660" and "ro" in mount["options"].split(",")
                      and "rw" not in mount["options"].split(","), "READ_ONLY_ISO_MEDIUM_REQUIRED")
        st = root.stat()
        found[(st.st_dev, st.st_ino)] = root.resolve(strict=True)
    image.require(len(found) == 1, "EXACTLY_ONE_LIVE_MEDIUM_REQUIRED")
    return next(iter(found.values()))


def check_development_boot():
    variable = Path("/sys/firmware/efi/efivars/SecureBoot-8be4df61-93ca-11d2-aa0d-00e098032b8c")
    image.require(variable.is_file() and variable.read_bytes() == bytes([6, 0, 0, 0, 0]),
                  "DEVELOPMENT_UEFI_SECURE_BOOT_OFF_REQUIRED")


def directory(path, mode, group=0):
    path = Path(path)
    image.require(not path.is_symlink(), "RUNTIME_DIRECTORY_LINK_FORBIDDEN")
    path.mkdir(mode=mode, exist_ok=True)
    st = path.lstat()
    image.require(stat.S_ISDIR(st.st_mode) and st.st_uid == 0 and not st.st_mode & 0o022,
                  "TRUSTED_RUNTIME_DIRECTORY_REQUIRED")
    os.chown(path, 0, group); os.chmod(path, mode)


def authenticate_payload(policy, payload):
    payload = Path(payload)
    admission = root_json(payload / "complete-image-admission.json")
    image.require(admission.get("schemaVersion") == 1 and admission.get("format") == "dotger-complete-image-receipt-v1"
                  and admission.get("result") == "INSTALL_IMAGE_CREATED" and admission.get("completeImage") is True
                  and admission.get("filesystemsInitialized") == list(image.oskit.NAMES), "COMPLETE_IMAGE_ADMISSION_REQUIRED")
    image.require(admission["certificateSha256"] == policy["certificateSha256"]
                  and admission["releaseManifestSha256"] == policy["releaseManifestSha256"]
                  and image.sha(payload / "release/release-manifest.json") == policy["releaseManifestSha256"], "PAYLOAD_SOURCE_PAIRING_CHANGED")
    manifest = image.verify_release(payload / "release", payload / "release-cert.pem", policy["certificateSha256"])
    for field in ("roots", "ukis", "bootManager"):
        image.require(admission[field] == manifest[field], "PAYLOAD_RELEASE_PAIRING_CHANGED")
    return manifest


def runtime_implementation(policy):
    """Bind executable runtime bytes to the builder map, without shipping tests."""
    import hashlib
    import media
    binding = root_json(POLICY.with_name("implementation-binding.json"))
    image.require(set(binding) == {"schemaVersion", "builderInputs", "runtimeInputs"}
                  and type(binding["schemaVersion"]) is int and binding["schemaVersion"] == 1
                  and type(binding["builderInputs"]) is dict and type(binding["runtimeInputs"]) is dict
                  and 1 <= len(binding["builderInputs"]) <= 4096, "STREAM_RUNTIME_BINDING_INVALID")
    all_inputs = binding["builderInputs"]
    for relative, expected in all_inputs.items():
        image.require(type(relative) is str and 0 < len(relative) <= 4096
                      and "\\" not in relative and ":" not in relative
                      and all(part not in ("", ".", "..") for part in relative.split("/")),
                      "STREAM_RUNTIME_BINDING_INVALID")
        image.oskit.digest(expected)
    digest = hashlib.sha256(json.dumps(all_inputs, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    image.require(digest == policy["implementationSha256"], "STREAM_IMPLEMENTATION_CHANGED")
    expected_runtime = {name: value for name, value in all_inputs.items() if media.runtime_input_name(name)}
    image.require(binding["runtimeInputs"] == expected_runtime
                  and all(name in expected_runtime for name in (
                      "scripts/installer-media/live.py", "scripts/installer-media/media.py", "scripts/installer-media/work.py",
                      "scripts/installer-stream/reader.py", "scripts/os-image/stream_install.py",
                      "scripts/os-image/device_installer.py", "os/installer/installerd.py", "os/installer/tui.py")),
                  "STREAM_RUNTIME_BINDING_INVALID")
    for relative, expected in expected_runtime.items():
        target = LIBRARY / relative
        for parent in (target.parent, *target.parent.parents):
            if not parent.is_relative_to(LIBRARY):
                break
            st = parent.lstat()
            image.require(stat.S_ISDIR(st.st_mode) and st.st_uid == 0 and not st.st_mode & 0o022,
                          "STREAM_RUNTIME_PATH_UNTRUSTED")
        st = target.lstat()
        image.require(stat.S_ISREG(st.st_mode) and st.st_uid == 0 and st.st_nlink == 1
                      and not st.st_mode & 0o022, "STREAM_RUNTIME_PATH_UNTRUSTED")
        with image.oskit.regular_fd(target) as source:
            actual = hashlib.file_digest(source, "sha256").hexdigest()
        image.require(actual == expected, "STREAM_RUNTIME_CHANGED")
    return digest


def payload_mount(medium):
    """Observe the existing mount and its exact loop backing file; never mount."""
    payload = RUNTIME / "payload"
    mount = held_mount(payload)
    options = set(mount["options"].split(","))
    source = mount["source"]
    image.require(Path(mount["target"]).resolve(strict=True) == payload.resolve(strict=True)
                  and mount["fstype"] == "squashfs" and {"ro", "nodev", "nosuid", "noexec"} <= options
                  and "rw" not in options and type(source) is str
                  and re.fullmatch(r"/dev/loop[0-9]+", source), "STREAM_PAYLOAD_MOUNT_REQUIRED")
    backing = Path("/sys/class/block") / Path(source).name / "loop/backing_file"
    image.require(backing.read_text().strip() == str(medium / "dotger/installer-payload.squashfs"),
                  "STREAM_PAYLOAD_BACKING_CHANGED")
    return {"device": mount['device'], "inode": mount['inode'], "source": source,
            "mountId": mount['mountId'], "mountNamespace": mount['mountNamespace'],
            "options": sorted(options), "backing": str(medium / "dotger/installer-payload.squashfs")}


def remember_payload(medium):
    """Keep the prepare service's mount identity, independent of the broker namespace."""
    mount = payload_mount(medium)
    diagnostic("LIVE_PAYLOAD_IS_LOOP0" if mount["source"] == "/dev/loop0" else "LIVE_PAYLOAD_IS_NOT_LOOP0")
    invocation = os.environ.get("INVOCATION_ID", "")
    if re.fullmatch(r"[a-f0-9]{32}", invocation):
        image.atomic_json(RUNTIME / "payload-mount.json", {"invocation": invocation, "mount": mount})


def release_payload():
    """Stop only our own payload. Never detach a loop device or force a busy mount."""
    image.ensure_linux()
    image.require(os.geteuid() == 0, "LIVE_BOOTSTRAP_ROOT_REQUIRED")
    receipt = RUNTIME / "payload-mount.json"
    payload = RUNTIME / "payload"
    if not receipt.exists() or not os.path.ismount(payload):
        return "LIVE_PAYLOAD_RELEASE_SKIPPED"
    invocation = os.environ.get("INVOCATION_ID", "")
    image.require(re.fullmatch(r"[a-f0-9]{32}", invocation) and payload.resolve(strict=True) == payload,
                  "LIVE_PAYLOAD_OWNER_REQUIRED")
    recorded = root_json(receipt)
    medium = mounted_medium(validate_policy(root_json(POLICY)))
    image.require(recorded == {"invocation": invocation, "mount": payload_mount(medium)},
                  "LIVE_PAYLOAD_OWNER_REQUIRED")
    image.run(["umount", "--internal-only", "--no-canonicalize", "--", payload], timeout=15)
    return "LIVE_PAYLOAD_RELEASED"


def prepare():
    diagnostic("LIVE_BOOTSTRAP_STARTED")
    image.ensure_linux()
    image.require(os.geteuid() == 0, "LIVE_BOOTSTRAP_ROOT_REQUIRED")
    check_development_boot()
    diagnostic("DEVELOPMENT_SECURE_BOOT_OFF_CONFIRMED")
    policy = validate_policy(root_json(POLICY))
    directory(RUNTIME, 0o755)
    directory(RUNTIME / "socket", 0o750, policy["uiUid"])
    directory(RUNTIME / "work", 0o700)
    directory(RUNTIME / "payload", 0o700)
    image.require(not (RUNTIME / "configuration.json").exists(), "LIVE_BOOTSTRAP_ALREADY_ATTEMPTED")
    medium = mounted_medium(policy)
    diagnostic("LIVE_MEDIUM_LOCATED")
    import exitrd
    try:
        size = exitrd.prepare()
    except (OSError, image.Rejected, subprocess.TimeoutExpired):
        # Retain the standard shutdown path if this boot already owns an initrd.
        diagnostic("LIVE_EXITRD_UNAVAILABLE")
    else:
        print(json.dumps({"stage": "LIVE_EXITRD_READY", "bytes": size, "productionAdmission": False}), flush=True)
    squash = medium / "dotger/installer-payload.squashfs"
    image.require(not squash.is_symlink() and image.sha(squash) == policy["payloadSha256"], "PAYLOAD_SQUASHFS_CHANGED")
    diagnostic("LIVE_PAYLOAD_SHA256_VERIFIED")
    image.require(not os.path.ismount(RUNTIME / "payload"), "PAYLOAD_ALREADY_MOUNTED")
    image.run(["mount", "-t", "squashfs", "-o", "loop,ro,nodev,nosuid,noexec", squash, RUNTIME / "payload"])
    remember_payload(medium)
    diagnostic("LIVE_RELEASE_AUTHENTICATION_STARTED")
    manifest = authenticate_payload(policy, RUNTIME / "payload")
    diagnostic("LIVE_RELEASE_AUTHENTICATED")
    if policy["profile"] in STREAM_PROFILES:
        import work
        image.require(work.RUNTIME == RUNTIME, "STREAM_WORK_FIXED_PATH_REQUIRED")
        work.prepare_work()
        diagnostic("STREAM_WORKSPACE_MOUNT_READY")
    configuration = {"schemaVersion": 1, "workspace": str(RUNTIME / "work"),
                     "releaseDirectory": str(RUNTIME / "payload/release"), "certificate": str(RUNTIME / "payload/release-cert.pem"),
                     "certificateSha256": policy["certificateSha256"], "allowedUid": policy["uiUid"],
                     "allowVirtioLab": policy["profile"]!=PHYSICAL_STREAM_PROFILE}
    image.atomic_json(RUNTIME / "configuration.json", configuration)
    image.atomic_json(RUNTIME / "admission.json", {"schemaVersion": 1, "profile": policy["profile"],
                      "mediaId": policy["mediaId"], "release": manifest["release"], "productionAdmission": False})
    return {"state": "DEVELOPMENT_LIVE_PAYLOAD_AUTHENTICATED", "profile": policy["profile"], "writesStarted": False}


def broker_class(base):
    class LiveBroker(base):
        def __init__(self, configuration, policy):
            super().__init__(configuration)
            self.policy = validate_policy(policy)

        def candidates(self):
            values = super().candidates()
            observed = values
            if self.policy["profile"] in ("development-virtio-write", STREAM_PROFILE):
                values = {key: value for key, value in values.items()
                          if re.fullmatch(r"/dev/vd[a-z]+", value["path"]) is not None}
            elif self.policy["profile"]==PHYSICAL_STREAM_PROFILE:
                values={key:value for key,value in values.items() if value["transport"] in ("sata","nvme") and value.get("rotational") is False
                        and re.fullmatch(r"/dev/(?:sd[a-z]+|nvme[0-9]+n[0-9]+)",value["path"])}
            self.excluded_devices = list(getattr(self, "excluded_devices", []))
            self.excluded_devices.extend({"path": value["path"], "reason": "UNSUPPORTED_PROFILE_DEVICE"}
                                         for key, value in observed.items() if key not in values)
            if self.policy["profile"] in STREAM_PROFILES:
                import stream_install
                eligible = {}
                for key, device in values.items():
                    try:
                        stream_install.validate_target_geometry(device["size"], device["sector"], self.policy["profile"])
                    except image.Rejected as error:
                        self.excluded_devices.append({"path": device["path"], "reason": str(error)})
                    else:
                        eligible[key] = device
                return eligible
            return values

        def _authenticate_stream(self):
            # All paths are fixed by the root bootstrap, never by a request.
            import work
            image.require(work.RUNTIME == RUNTIME, "STREAM_WORK_FIXED_PATH_REQUIRED")
            observed_work = work.observe_work(getattr(self, "_stream_work_identity", None))
            self._stream_work_identity = observed_work
            current_policy = validate_policy(root_json(POLICY))
            image.require(current_policy == self.policy and current_policy["profile"] in STREAM_PROFILES,
                          "STREAM_POLICY_CHANGED")
            image.require(root_json(RUNTIME / "configuration.json") == self.configuration
                          and type(self.configuration["schemaVersion"]) is int
                          and self.configuration["schemaVersion"] == 1
                          and Path(self.configuration["workspace"]) == RUNTIME / "work"
                          and Path(self.configuration["releaseDirectory"]) == RUNTIME / "payload/release"
                          and Path(self.configuration["certificate"]) == RUNTIME / "payload/release-cert.pem"
                          and self.configuration["certificateSha256"] == current_policy["certificateSha256"]
                          and self.configuration["allowedUid"] == current_policy["uiUid"]
                          and self.configuration["allowVirtioLab"] is (current_policy["profile"]!=PHYSICAL_STREAM_PROFILE), "STREAM_CONFIGURATION_CHANGED")
            bootstrap = root_json(RUNTIME / "admission.json")
            image.require(set(bootstrap) == {"schemaVersion", "profile", "mediaId", "release", "productionAdmission"}
                          and type(bootstrap["schemaVersion"]) is int and bootstrap["schemaVersion"] == 1
                          and bootstrap.get("mediaId") == self.policy["mediaId"]
                          and bootstrap.get("profile") == current_policy["profile"]
                          and bootstrap.get("productionAdmission") is False, "BOOTSTRAP_ADMISSION_REQUIRED")
            implementation = runtime_implementation(current_policy)
            medium = mounted_medium(current_policy)
            before = payload_mount(medium)
            squash = medium / "dotger/installer-payload.squashfs"
            image.require(not squash.is_symlink() and image.sha(squash) == current_policy["payloadSha256"],
                          "PAYLOAD_SQUASHFS_CHANGED")
            manifest = authenticate_payload(current_policy, RUNTIME / "payload")
            admission_path = RUNTIME / "payload/complete-image-admission.json"
            admission = root_json(admission_path)
            image.require(bootstrap.get("release") == manifest["release"]
                          and payload_mount(medium) == before, "STREAM_PAYLOAD_CHANGED")
            return {"schemaVersion": 1, "mediaId": current_policy["mediaId"], "profile": current_policy["profile"],
                    "payloadSha256": current_policy["payloadSha256"],
                    "releaseManifestSha256": current_policy["releaseManifestSha256"],
                    "certificateSha256": current_policy["certificateSha256"],
                    "completeAdmissionSha256": image.sha(admission_path), "completeAdmission": admission,
                    "manifest": manifest, "implementationSha256": implementation}

        def _prepare_plan(self, target, network_configuration, public_plan_id):
            if self.policy["profile"] not in STREAM_PROFILES:
                return super()._prepare_plan(target, network_configuration, public_plan_id)
            marker = self.workspace / "stream-preparation.json"
            replacing_cancelled = False
            image.require(not marker.is_symlink(), "STREAM_PREPARATION_REQUIRES_REVIEW")
            if marker.exists():
                previous = root_json(marker)
                old_id = previous.get("planId")
                image.require(previous.get("state") == "cancelled" and type(old_id) is str
                              and re.fullmatch(r"plan_[a-f0-9]{32}", old_id), "STREAM_PREPARATION_REQUIRES_REVIEW")
                cancelled = root_json(self.workspace / (old_id + ".cancelled.json"))
                image.require(cancelled.get("planId") == old_id and cancelled.get("state") == "cancelled"
                              and cancelled.get("planSha256") == image.sha(self.workspace / (old_id + ".json"))
                              and not (self.workspace / (old_id + ".status.json")).exists(), "STREAM_CANCEL_REVIEW_REQUIRED")
                image.require(len(list(self.workspace.glob("plan_*.cancelled.json"))) <= 3,
                              "CANCELLED_PREPARATION_LIMIT_REBOOT_REQUIRED")
                replacing_cancelled = True
            record = {"schemaVersion": 1, "planId": public_plan_id, "state": "preparing",
                      "mediaId": self.policy["mediaId"], "targetWritesStarted": False}
            image.atomic_json(marker, record, replace=replacing_cancelled)
            phase = "authenticate"
            try:
                import stream_install
                import device_installer
                authenticated = self._authenticate_stream()
                phase = "prepare_recipe"
                recipe_path = stream_install.prepare_recipe(self.configuration["releaseDirectory"],
                    self.configuration["certificate"], self.configuration["certificateSha256"], RUNTIME,
                    self.workspace / public_plan_id, target["size"], target["sector"],
                    network_configuration, authenticated)
                phase = "plan_device"
                plan = device_installer.plan_stream_device(target["path"], recipe_path, RUNTIME, self.workspace,
                    self.workspace / (public_plan_id + ".json"),
                    allow_virtio=self.configuration["allowVirtioLab"],authenticated_media=authenticated)
                image.require(plan.get("target") == target, "TARGET_CHANGED_DURING_PREPARATION")
                record["state"] = "plan_ready"
                image.atomic_json(marker, record, replace=True)
                return plan
            except BaseException as exc:
                plan_rejection(phase, exc)
                record["state"] = "needs_attention"
                image.atomic_json(marker, record, replace=True)
                raise

        def _apply_plan(self, plan_path, confirmation):
            if self.policy["profile"] not in STREAM_PROFILES:
                return super()._apply_plan(plan_path, confirmation)
            import device_installer
            marker = self.workspace / "stream-preparation.json"
            record = root_json(marker)
            image.require(record.get("planId") == plan_path.stem and record.get("state") == "plan_ready",
                          "STREAM_PREPARATION_REQUIRES_REVIEW")
            record.update(state="applying", targetWritesStarted=False)
            image.atomic_json(marker, record, replace=True)
            try:
                observed = {}
                def admission_verifier():
                    value = self._authenticate_stream()
                    observed["media"] = value
                    return value
                result = device_installer.apply_stream_device(plan_path, RUNTIME, self.workspace, confirmation,
                    admission_verifier=admission_verifier, progress=self.running.report if self.running else None)
                import receipt_projection
                proof = receipt_projection.public_receipt(result)
                authenticated = observed.get("media")
                image.require(authenticated is not None and proof["release"] == authenticated["manifest"]["release"]
                              and proof["releaseManifestSha256"] == authenticated["releaseManifestSha256"]
                              and proof["certificateSha256"] == authenticated["certificateSha256"]
                              and proof["rootHashes"] == {name: authenticated["manifest"]["roots"][name]["rootHash"]
                                                          for name in ("os", "recovery")}, "STREAM_PUBLIC_RECEIPT_SOURCE_MISMATCH")
                record.update(state="written_readback_verified", targetWritesStarted=True)
                image.atomic_json(marker, record, replace=True)
                return receipt_projection.emit(result)
            except BaseException:
                # Unknown apply may already have changed the target. Preserve it.
                record.update(state="needs_attention", targetWritesStarted=None)
                image.atomic_json(marker, record, replace=True)
                raise

        def request(self, value):
            image.require(isinstance(value, dict), "INSTALLER_REQUEST_OBJECT_REQUIRED")
            if value.get("operation") == "cancel-plan":
                image.require(set(value) == {"operation", "planId"} and type(value["planId"]) is str
                              and re.fullmatch(r"plan_[a-f0-9]{32}", value["planId"]), "EXACT_CANCEL_PLAN_REQUIRED")
                image.require(self.policy["profile"] in STREAM_PROFILES, "STREAM_PREPARATION_REQUIRED")
                image.require(self.operation.acquire(blocking=False), "INSTALLER_BUSY")
                try:
                    import work
                    image.require(work.RUNTIME == RUNTIME and self.workspace == RUNTIME / "work",
                                  "STREAM_WORK_FIXED_PATH_REQUIRED")
                    work.observe_work(getattr(self, "_stream_work_identity", None))
                    marker_path = self.workspace / "stream-preparation.json"
                    marker = root_json(marker_path)
                    plan_id = value["planId"]
                    image.require(marker.get("planId") == plan_id and marker.get("state") == "plan_ready"
                                  and not (self.workspace / (plan_id + ".status.json")).exists(),
                                  "ONLY_UNSUBMITTED_PREPARATION_CAN_CANCEL")
                    event = {"schemaVersion": 1, "planId": plan_id, "state": "cancelled",
                             "planSha256": image.sha(self.workspace / (plan_id + ".json")),
                             "targetWritesStarted": False}
                    # The immutable reservation also blocks apply if power is
                    # lost before the cancelled marker can be published.
                    image.atomic_json(self.workspace / (plan_id + ".cancelled.json"), event)
                    marker.update(state="cancelled", targetWritesStarted=False)
                    image.atomic_json(marker_path, marker, replace=True)
                    return {"state": "cancelled", "planId": plan_id, "targetWritesStarted": False}
                finally:
                    self.operation.release()
            if value.get("operation") == "poweroff":
                image.require(set(value) == {"operation", "confirmation"}
                              and value["confirmation"] == "POWER OFF", "EXACT_POWEROFF_CONFIRMATION_REQUIRED")
                image.require(self.policy["profile"] in STREAM_PROFILES, "STREAM_COMPLETION_REQUIRED")
                image.require(self.operation.acquire(blocking=False), "INSTALLER_BUSY")
                try:
                    import work
                    image.require(work.RUNTIME == RUNTIME and self.workspace == RUNTIME / "work",
                                  "STREAM_WORK_FIXED_PATH_REQUIRED")
                    work.observe_work(getattr(self, "_stream_work_identity", None))
                    marker = root_json(self.workspace / "stream-preparation.json")
                    plan_id = marker.get("planId")
                    image.require(marker.get("state") == "written_readback_verified"
                                  and type(plan_id) is str and re.fullmatch(r"plan_[a-f0-9]{32}", plan_id),
                                  "VERIFIED_WRITE_REQUIRED_BEFORE_POWEROFF")
                    status = root_json(self.workspace / (plan_id + ".status.json"))
                    image.require(status.get("state") == "written_readback_verified" and status.get("planId", plan_id) == plan_id,
                                  "VERIFIED_WRITE_REQUIRED_BEFORE_POWEROFF")
                    # Reserve before submitting the fixed action. A lost reply or
                    # timeout must not schedule a second shutdown automatically.
                    image.atomic_json(self.workspace / "shutdown-intent.json",
                                      {"schemaVersion": 1, "planId": plan_id, "operation": "poweroff"})
                    image.run(["systemd-run", "--unit=dotger-installer-shutdown", "--on-active=3s",
                               "--timer-property=AccuracySec=1s", "--collect", "/usr/bin/systemctl", "--no-block", "poweroff"], timeout=10)
                    return {"state": "poweroff_scheduled", "usbRemovalAllowedAfterPowerOff": True}
                finally:
                    self.operation.release()
            if value.get("operation") in ("plan", "apply"):
                image.require(self.policy["profile"] in ("development-virtio-write", *STREAM_PROFILES), "INVENTORY_ONLY_NO_DISK_WRITES")
                if value["operation"] == "apply" and type(value.get("planId")) is str and re.fullmatch(r"plan_[a-f0-9]{32}", value["planId"]):
                    image.require(not (self.workspace / (value["planId"] + ".cancelled.json")).exists(), "CANCELLED_PLAN_CANNOT_APPLY")
                if value["operation"] == "plan" and self.policy["profile"] == "development-virtio-write":
                    # The existing planner makes a target-sized sparse image.
                    # Refuse low-memory/tmpfs sessions before any plan work.
                    minimum = sum(item.stat().st_size for item in Path(self.configuration["releaseDirectory"]).glob("*.img")) + 2 * image.GIB
                    available = os.statvfs(self.workspace)
                    image.require(available.f_bavail * available.f_frsize >= minimum, "INSTALLER_WORKSPACE_CAPACITY_REQUIRED")
            result = super().request(value)
            if value.get("operation") == "inventory" and self.policy["profile"] in STREAM_PROFILES:
                import stream_install
                result["capabilities"] = ["cancel-prepared-plan", "poweroff-after-readback",
                                          "target-summary-v1", "apply-progress"]
                try:
                    result["capacity"] = stream_install.staging_capacity(self.workspace)
                except (OSError, ValueError):
                    # Keep inspection available even if preparation must stop.
                    result["capacity"] = None
            return result
    return LiveBroker


def serve():
    image.ensure_linux()
    image.require(os.geteuid() == 0, "LIVE_BROKER_ROOT_REQUIRED")
    policy = validate_policy(root_json(POLICY))
    admission = root_json(RUNTIME / "admission.json")
    image.require(admission.get("mediaId") == policy["mediaId"] and admission.get("profile") == policy["profile"], "BOOTSTRAP_ADMISSION_REQUIRED")
    configuration = root_json(RUNTIME / "configuration.json")
    spec = importlib.util.spec_from_file_location("dotger_live_base_broker", LIBRARY / "os/installer/installerd.py")
    module = importlib.util.module_from_spec(spec); spec.loader.exec_module(module)
    broker = broker_class(module.Broker)(configuration, policy)
    socket_dir = SOCKET.parent.lstat()
    image.require(stat.S_ISDIR(socket_dir.st_mode) and socket_dir.st_uid == 0 and socket_dir.st_gid == policy["uiUid"]
                  and stat.S_IMODE(socket_dir.st_mode) == 0o750, "UI_SOCKET_TRAVERSAL_POLICY_REQUIRED")
    image.require(not SOCKET.exists() and not SOCKET.is_symlink(), "EXISTING_SOCKET_REQUIRES_OPERATOR_REVIEW")
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as server:
        server.bind(str(SOCKET)); os.chown(SOCKET, 0, policy["uiUid"]); os.chmod(SOCKET, 0o660)
        server.listen(4)
        while True:
            connection, _ = server.accept()
            with connection:
                connection.settimeout(15)
                _, uid, _ = struct.unpack("3i", connection.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
                if uid != policy["uiUid"]:
                    continue
                try:
                    raw = bytearray()
                    while b"\n" not in raw and len(raw) <= 32768:
                        chunk = connection.recv(4096)
                        if not chunk:
                            break
                        raw.extend(chunk)
                    image.require(len(raw) <= 32768 and raw.endswith(b"\n") and raw.count(b"\n") == 1, "INVALID_REQUEST_FRAME")
                    response = {"data": broker.request(image.oskit.strict_json(bytes(raw))), "error": None}
                except (OSError, ValueError, KeyError, TypeError) as exc:
                    response = {"data": None, "error": {"code": "INSTALLER_REQUEST_REJECTED", "message": str(exc)}}
                module.send_response(connection, response)


def diagnostic(stage, error_code=None):
    value = {"stage": stage, "productionAdmission": False}
    if error_code is not None:
        value["errorCode"] = error_code
    print(json.dumps(value, sort_keys=True), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("prepare", "serve", "wait-socket", "release-payload"))
    args = parser.parse_args()
    if args.command == "release-payload":
        try:
            diagnostic(release_payload())
        except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
            diagnostic("LIVE_PAYLOAD_RELEASE_UNCONFIRMED")
            raise SystemExit(1) from None
        return
    if args.command == "wait-socket":
        for _ in range(120):
            if SOCKET.exists() and stat.S_ISSOCK(SOCKET.lstat().st_mode):
                return
            time.sleep(0.5)
        raise image.Rejected("LOCAL_BROKER_SOCKET_TIMEOUT")
    if args.command == "prepare":
        try:
            print(json.dumps(prepare()), flush=True)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            # Only an allowlisted fixed rejection code is public.
            # Never put command output, paths, credentials or exception text on
            # this development serial channel.
            code = str(exc).split(":", 1)[0]
            if code not in DIAGNOSTIC_CODES:
                code = "LIVE_BOOTSTRAP_FAILED"
            diagnostic("LIVE_BOOTSTRAP_REJECTED", code)
            raise SystemExit(1) from None
    else:
        serve()


if __name__ == "__main__":
    main()
