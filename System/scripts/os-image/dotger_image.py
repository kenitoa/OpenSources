#!/usr/bin/env python3
"""Dotger Linux image, installer and A/B transaction tools.

The normal workflow uses new regular files in an explicit private workspace.
The separate apply-device command is deliberately never invoked by image tests.
It requires a short-lived inventory-bound plan and explicit local confirmation.
No command writes UEFI variables or generates production signing keys.
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
from concurrent.futures import ThreadPoolExecutor
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "oskit"))
import oskit

MIB, GIB = oskit.MIB, oskit.GIB
OS_BYTES, RECOVERY_BYTES, HASH_BUDGET = 8 * GIB, 4 * GIB, 256 * MIB
PROFILE = "dotger-amd64-uefi-v1"
MAX_UKI = 192 * MIB
MAX_METADATA = MIB
ZERO_CHUNK = bytes(MIB)
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,95}\Z")


class Rejected(ValueError):
    pass


def require(condition, message):
    if not condition:
        raise Rejected(message)


def name(value):
    require(isinstance(value, str) and NAME.fullmatch(value), "INVALID_NAME")
    return value


def run(argv, *, pass_fds=(), timeout=1800):
    """No shell, inherited stdin, environment credentials, or uncontrolled PATH."""
    tool = shutil.which(argv[0], path="/usr/sbin:/usr/bin:/sbin:/bin")
    require(tool is not None, "MISSING_TOOL:" + argv[0])
    result = subprocess.run([tool, *map(str, argv[1:])], stdin=subprocess.DEVNULL,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            timeout=timeout, check=False, pass_fds=pass_fds,
                            env={"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LC_ALL": "C", "HOME": "/nonexistent"})
    if result.returncode:
        raise Rejected("TOOL_FAILED:" + argv[0] + ":" + result.stderr.decode("utf-8", "replace")[-2048:])
    return result.stdout.decode("utf-8", "strict")


def json_read(path):
    path = Path(path)
    require(not path.is_symlink() and path.is_file(), "REGULAR_METADATA_REQUIRED")
    with path.open("rb") as stream:
        return oskit.strict_json(stream.read(MAX_METADATA + 1))


def sync_dir(path):
    if os.name != "nt":
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def atomic_json(path, value, *, replace=False, mode=0o600):
    path = Path(path)
    require(path.parent.is_dir() and not path.parent.is_symlink(), "PRIVATE_PARENT_REQUIRED")
    require(not path.is_symlink(), "LINK_PATH_FORBIDDEN")
    raw = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode() + b"\n"
    require(len(raw) <= MAX_METADATA, "METADATA_TOO_LARGE")
    temporary = path.parent / ("." + path.name + "." + uuid.uuid4().hex)
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    os.fchmod(fd, mode) if hasattr(os, "fchmod") else None
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(raw); stream.flush(); os.fsync(stream.fileno())
        if replace:
            os.replace(temporary, path)
        else:
            os.link(temporary, path)
            temporary.unlink()
        sync_dir(path.parent)
    finally:
        if temporary.exists():
            temporary.unlink()


def sha(path):
    with oskit.regular_fd(Path(path)) as stream:
        return oskit.hash_region(stream, 0, os.fstat(stream.fileno()).st_size)


def independent_checks(checks):
    """Bounded independent read-only checks; collect every failure before return."""
    results, failures = {}, []
    with ThreadPoolExecutor(max_workers=4) as executor:
        pending = [(key, executor.submit(check)) for key, check in checks]
        for key, future in pending:
            try:
                results[key] = future.result()
            except Exception as exc:
                failures.append(str(exc))
    require(not failures, "VALIDATION_FAILED:" + " | ".join(failures))
    return results


def output_path(path, workspace):
    return oskit.checked_path(Path(path), Path(workspace), exists=False)


def ensure_linux():
    require(sys.platform == "linux", "LINUX_REQUIRED")


def audit_root(tree):
    """Release inputs must be prepared clean roots, never the running VM root."""
    tree = Path(tree).resolve(strict=True)
    require(tree != Path("/") and (tree / "usr").is_dir(), "PREPARED_ROOT_TREE_REQUIRED")
    require(not any(x in tree.parts for x in (".runtime", "proc", "sys")), "LIVE_ROOT_FORBIDDEN")
    for relative in ("etc/machine-id", "var/lib/dbus/machine-id"):
        item = tree / relative
        require(not item.exists() or item.stat().st_size == 0, "DEVICE_MACHINE_ID_PRESENT:" + relative)
    for pattern in ("etc/ssh/ssh_host_*_key", "etc/dotger/*.key", "data/system/*", "root/.ssh/*",
                    "var/lib/cloud/instances/*", "etc/ssl/private/*.key", "root/.aws/credentials",
                    "root/.docker/config.json", "root/.bash_history", "etc/apt/auth.conf", "etc/apt/auth.conf.d/*"):
        require(not list(tree.glob(pattern)), "DEVICE_SECRET_PRESENT:" + pattern)
    shadow = tree / "etc/shadow"
    if shadow.exists():
        for row in shadow.read_text("utf-8").splitlines():
            fields = row.split(":")
            require(len(fields) >= 2 and fields[1].startswith(("!", "*")), "ACTIVE_PASSWORD_PRESENT_IN_ROOT")
    for relative in ("proc", "sys", "dev", "run"):
        item = tree / relative
        require(not item.exists() or not any(item.iterdir()), "LIVE_MOUNT_CONTENT_PRESENT:" + relative)
    return tree


def verity_args(metadata):
    return ["--format=1", "--hash=sha256", "--data-block-size=4096", "--hash-block-size=4096",
            "--data-blocks=" + str(metadata["dataBytes"] // 4096),
            "--hash-offset=" + str(metadata["hashOffsetBytes"]), "--salt=" + metadata["salt"]]


def build_slot(tree, output, workspace, kind):
    ensure_linux()
    root = audit_root(tree)
    target = output_path(output, workspace)
    total = OS_BYTES if kind == "os" else RECOVERY_BYTES
    data_bytes = total - HASH_BUDGET
    fd = os.open(target, os.O_RDWR | os.O_CREAT | os.O_EXCL, 0o600)
    os.ftruncate(fd, total); os.fsync(fd); os.close(fd)
    metadata = {"schemaVersion": 1, "kind": kind, "path": target.name, "slotBytes": total,
                "dataBytes": data_bytes, "hashOffsetBytes": data_bytes, "hashBudgetBytes": HASH_BUDGET,
                "algorithm": "sha256", "dataBlockBytes": 4096, "hashBlockBytes": 4096,
                "salt": os.urandom(32).hex(), "filesystemUuid": str(uuid.uuid4()),
                "builderSourceSha256": sha(Path(__file__)), "verityToolVersion": run(["veritysetup", "--version"]).strip()}
    packages = root / "usr/lib/dotger-packages.tsv"
    if packages.is_file():
        metadata["packageInventorySha256"] = sha(packages)
    run(["mke2fs", "-q", "-t", "ext4", "-b", "4096", "-U", metadata["filesystemUuid"],
         "-L", "DOTGER_" + kind.upper(), "-E", "lazy_itable_init=0,lazy_journal_init=0", "-d", root,
         target, str(data_bytes // 4096)])
    report = run(["veritysetup", "format", *verity_args(metadata), target, target])
    matches = re.findall(r"^Root hash:\s*([a-f0-9]{64})\s*$", report, re.MULTILINE)
    require(len(matches) == 1, "VERITY_ROOT_HASH_MISSING")
    metadata["rootHash"] = matches[0]
    checks = independent_checks([("verity", lambda: verify_verity(target, metadata)), ("sha256", lambda: sha(target))])
    metadata["sha256"] = checks["sha256"]
    atomic_json(target.with_suffix(target.suffix + ".json"), metadata)
    return metadata


def validate_root(metadata, kind):
    total = OS_BYTES if kind == "os" else RECOVERY_BYTES
    require(metadata["slotBytes"] == total and metadata["dataBytes"] == total - HASH_BUDGET
            and metadata["hashOffsetBytes"] == total - HASH_BUDGET
            and metadata["hashBudgetBytes"] == HASH_BUDGET, "ROOT_GEOMETRY_MISMATCH")
    require(metadata["algorithm"] == "sha256" and metadata["dataBlockBytes"] == 4096
            and metadata["hashBlockBytes"] == 4096, "ROOT_VERITY_PROFILE_MISMATCH")
    oskit.digest(metadata["rootHash"]); oskit.digest(metadata["salt"]); oskit.digest(metadata["sha256"])
    safe_relative(metadata["path"])


def verify_verity(path, metadata):
    run(["veritysetup", "verify", *verity_args(metadata), path, path, metadata["rootHash"]])


def safe_relative(value):
    require(isinstance(value, str) and NAME.fullmatch(value) and value not in (".", ".."), "BASENAME_REQUIRED")
    return value


def manifest_create(directory, release, sequence, epoch, require_secure_boot, *, live_updater_v1=False):
    directory = Path(directory).resolve(strict=True)
    name(release)
    require(sequence >= 1 and epoch >= 1, "POSITIVE_SEQUENCE_EPOCH_REQUIRED")
    roots = {"os": json_read(directory / "rootfs.img.json"),
             "recovery": json_read(directory / "recovery.img.json")}
    for kind, metadata in roots.items():
        validate_root(metadata, kind)
    ukis = {}
    for slot in ("A", "B", "R"):
        item = directory / (slot + ".efi")
        require(0 < item.stat().st_size <= MAX_UKI, "UKI_SIZE_LIMIT")
        ukis[slot] = {"path": item.name, "sha256": sha(item), "bytes": item.stat().st_size}
    manager = directory / "bootx64.efi"
    result = {"schemaVersion": 1, "compatible": PROFILE, "release": release,
              "releaseSequence": sequence, "dataEpoch": epoch, "requireSecureBoot": require_secure_boot,
              "roots": roots, "ukis": ukis,
              "bootManager": {"path": manager.name, "sha256": sha(manager), "bytes": manager.stat().st_size},
              "slotResolver": "dotger-gpt-v1", "layoutVersion": 1, "minimumGate": 2,
              "runtimeIdentities": {"control": {"uid": 991, "gid": 991}},
              "rollback": {"sourceReleases": [], "dataClass": "R2"}}
    if live_updater_v1:
        result['updateProtocol'] = 'dotger-live-executor-v1'
    if require_secure_boot:
        auxiliary = ("secureboot-build-report.json", "dotger-stub.efi", "dotger-manager.efi", "manager.crt", "uki.crt")
        result["secureBoot"] = {"files": {item: {"sha256": sha(directory / item), "bytes": (directory / item).stat().st_size}
                                          for item in auxiliary}}
    atomic_json(directory / "release-manifest.json", result)
    return result


def verify_release(directory, certificate, expected_certificate_sha256, *, verity=True, verify_contents=True):
    """The public certificate fingerprint must arrive through an independent trust path."""
    directory = Path(directory).resolve(strict=True)
    certificate = Path(certificate).resolve(strict=True)
    oskit.digest(expected_certificate_sha256)
    manifest_path = directory / "release-manifest.json"
    # Snapshot small trust inputs before validation, so a pathname swap cannot
    # cause a verified manifest to be replaced with a different parsed manifest.
    with tempfile.TemporaryDirectory(prefix="dotger-admission-") as temporary:
        temporary = Path(temporary)
        for source, basename in ((certificate, "signer.pem"), (manifest_path, "manifest.json"),
                                 (directory / "release-manifest.p7s", "signature.der")):
            with oskit.regular_fd(source) as stream:
                raw = stream.read(MAX_METADATA + 1)
            require(len(raw) <= MAX_METADATA, "TRUST_INPUT_TOO_LARGE")
            (temporary / basename).write_bytes(raw)
        openssl = shutil.which("openssl", path="/usr/sbin:/usr/bin:/sbin:/bin")
        require(openssl is not None, "MISSING_TOOL:openssl")
        der = subprocess.run([openssl, "x509", "-in", str(temporary / "signer.pem"), "-outform", "DER"],
                             check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=10).stdout
        require(hashlib.sha256(der).hexdigest() == expected_certificate_sha256, "RELEASE_CERTIFICATE_PIN_MISMATCH")
        # -nointern rejects certificates embedded in the signature. Trust is
        # the exact independently pinned DER signer, not -noverify by itself.
        run(["openssl", "cms", "-verify", "-binary", "-inform", "DER", "-in", temporary / "signature.der",
             "-content", temporary / "manifest.json", "-nointern", "-certfile", temporary / "signer.pem",
             "-noverify", "-out", "/dev/null"], timeout=30)
        manifest = json_read(temporary / "manifest.json")
    require(manifest["schemaVersion"] == 1 and manifest["compatible"] == PROFILE
            and manifest["layoutVersion"] == 1 and manifest["slotResolver"] == "dotger-gpt-v1", "UNSUPPORTED_RELEASE")
    require(manifest.get("runtimeIdentities") == {"control": {"uid": 991, "gid": 991}}, "UNSUPPORTED_RUNTIME_IDENTITIES")
    name(manifest["release"])
    require(type(manifest["requireSecureBoot"]) is bool and type(manifest["dataEpoch"]) is int
            and manifest["dataEpoch"] >= 1 and type(manifest["releaseSequence"]) is int
            and manifest["releaseSequence"] >= 1, "INVALID_RELEASE_POLICY")
    files = []
    for kind in ("os", "recovery"):
        metadata = manifest["roots"][kind]
        validate_root(metadata, kind)
        files.append((metadata, metadata["slotBytes"]))
    require(set(manifest["ukis"]) == {"A", "B", "R"}, "EXACT_UKI_SET_REQUIRED")
    for metadata in [*manifest["ukis"].values(), manifest["bootManager"]]:
        safe_relative(metadata["path"]); oskit.digest(metadata["sha256"])
        require(type(metadata["bytes"]) is int and 0 < metadata["bytes"] <= MAX_UKI, "EFI_SIZE_LIMIT")
        files.append((metadata, metadata["bytes"]))
    checks = []
    for metadata, length in files:
        item = directory / metadata["path"]
        if verify_contents:
            require(not item.is_symlink() and item.stat().st_nlink == 1 and item.stat().st_size == length, "RELEASE_FILE_SIZE_OR_LINK")
            def check_digest(item=item, expected=metadata["sha256"]):
                require(sha(item) == expected, "RELEASE_FILE_HASH_MISMATCH:" + item.name)
            checks.append(("file:" + item.name, check_digest))
    require(verify_contents or not verity, "CONTENT_VERIFICATION_REQUIRED_FOR_VERITY")
    if verity:
        for kind in ("os", "recovery"):
            metadata = manifest["roots"][kind]
            checks.append(("verity:" + kind, lambda metadata=metadata: verify_verity(directory / metadata["path"], metadata)))
    independent_checks(checks)
    if manifest["requireSecureBoot"]:
        module_path = Path(__file__).resolve().parents[1] / "secureboot/secureboot.py"
        require(module_path.is_file(), "SECUREBOOT_ADMISSION_TOOL_MISSING")
        spec = importlib.util.spec_from_file_location("dotger_secureboot_admission", module_path)
        module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = module
        spec.loader.exec_module(module)
        module.verify_release_efi(directory, manifest)
    return manifest


def copy_region(source, target, offset, length, expected_hash=None, *, fresh_sparse=False, progress=None):
    """Copy from held file descriptors; zero skipping is allowed only for new images."""
    if fresh_sparse and expected_hash is not None and hasattr(os, "SEEK_DATA"):
        require(stat.S_ISREG(os.fstat(source.fileno()).st_mode) and stat.S_ISREG(os.fstat(target.fileno()).st_mode)
                and os.fstat(source.fileno()).st_size == length
                and os.fstat(target.fileno()).st_size >= offset + length, "NEW_REGULAR_REGION_REQUIRED")
        copy_new_sparse_filesystem(source, target, offset, length)
        actual = oskit.hash_region(target, offset, length)
        require(actual == expected_hash, "TARGET_FULL_REGION_READBACK_MISMATCH")
        return actual
    source.seek(0); target.seek(offset)
    remaining = length
    result = hashlib.sha256()
    if progress is not None:
        progress("writing", 0, length)
    while remaining:
        chunk = source.read(min(MIB, remaining))
        require(bool(chunk), "SOURCE_TRUNCATED")
        require(len(chunk) <= remaining, "SOURCE_EXCEEDS_REGION")
        result.update(chunk)
        if fresh_sparse and chunk == ZERO_CHUNK[:len(chunk)]:
            target.seek(len(chunk), os.SEEK_CUR)
        else:
            require(target.write(chunk) == len(chunk), "SHORT_WRITE")
        remaining -= len(chunk)
        if progress is not None:
            progress("writing", length - remaining, length)
    if progress is not None:
        progress("syncing", length, length)
    target.flush(); os.fsync(target.fileno())
    require(expected_hash is None or result.hexdigest() == expected_hash, "SOURCE_CHANGED_DURING_WRITE")
    on_bytes = None
    if progress is not None:
        def on_bytes(done):
            progress("readback", done, length)
        on_bytes(0)
    require(oskit.hash_region(target, offset, length, on_bytes=on_bytes) == result.hexdigest(), "TARGET_READBACK_MISMATCH")
    return result.hexdigest()


def copy_new_sparse_filesystem(source, target, offset, length):
    """Copy and read back every allocated extent into an untouched image region.

    This optimization is only for newly created regular image files. Linux holes
    are guaranteed zero; physical-device writing never takes this path. Roots
    with authenticated full hashes still use copy_region and full readback.
    """
    import errno
    require(stat.S_ISREG(os.fstat(target.fileno()).st_mode), "SPARSE_REQUIRES_NEW_REGULAR_IMAGE")
    if not hasattr(os, "SEEK_DATA"):
        return copy_region(source, target, offset, length, fresh_sparse=True)
    try:
        next_data = os.lseek(target.fileno(), offset, os.SEEK_DATA)
        require(next_data >= offset + length, "SPARSE_DESTINATION_NOT_EMPTY")
    except OSError as exc:
        if exc.errno not in (errno.ENXIO,):
            return copy_region(source, target, offset, length, fresh_sparse=True)
    position = 0
    while position < length:
        try:
            start = os.lseek(source.fileno(), position, os.SEEK_DATA)
        except OSError as exc:
            if exc.errno == errno.ENXIO:
                break
            return copy_region(source, target, offset, length, fresh_sparse=True)
        if start >= length:
            break
        end = min(os.lseek(source.fileno(), start, os.SEEK_HOLE), length)
        source.seek(start); target.seek(offset + start)
        remaining = end - start
        written_hash = hashlib.sha256()
        while remaining:
            chunk = source.read(min(MIB, remaining))
            require(bool(chunk), "SOURCE_TRUNCATED")
            require(target.write(chunk) == len(chunk), "SHORT_WRITE")
            written_hash.update(chunk); remaining -= len(chunk)
        target.flush(); os.fsync(target.fileno())
        require(oskit.hash_region(target, offset + start, end - start) == written_hash.hexdigest(), "EXTENT_READBACK_MISMATCH")
        position = end


def make_ext4(path, length, tree, label, filesystem_uuid):
    fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_RDWR, 0o600)
    os.ftruncate(fd, length); os.close(fd)
    run(["mke2fs", "-q", "-t", "ext4", "-b", "4096", "-U", filesystem_uuid, "-L", label,
         "-E", "lazy_itable_init=0,lazy_journal_init=0", "-d", tree, path, str(length // 4096)])


def format_esp(path, sector):
    require(sector in (512, 4096), "SUPPORTED_LOGICAL_SECTOR_REQUIRED")
    run(["mkfs.vfat", "-F", "32", "-S", str(sector), "-s", str(4096 // sector), "-n", "DOTGER_ESP", path])


def intent(manifest, transaction, *, state="committed", source_epoch=None):
    return {"schemaVersion": 1, "transactionId": transaction, "state": state,
            "sourceEpoch": source_epoch or manifest["dataEpoch"], "targetEpoch": manifest["dataEpoch"],
            "targetRelease": manifest["release"]}


def gate_result(os_intent, data_intent, release, epoch):
    """Gate v2: a signed R0/R1 roundtrip may keep the exact prior release usable."""
    if os_intent != data_intent:
        return "BLOCKED_INTENT_MISMATCH"
    allowed = os_intent.get("compatibleReleases")
    canonical = dict(os_intent)
    canonical.pop("compatibleReleases", None)
    base = oskit.data_gate(canonical, canonical, canonical.get("targetRelease"), epoch)
    if base not in ("NORMAL_RUNTIME", "MIGRATION_ONLY"):
        return base
    if allowed is not None:
        if (not isinstance(allowed, list) or not 1 <= len(allowed) <= 2
                or any(not isinstance(x, str) or not NAME.fullmatch(x) for x in allowed) or len(set(allowed)) != len(allowed)
                or canonical["targetRelease"] not in allowed or canonical["state"] != "committed"
                or canonical["sourceEpoch"] != canonical["targetEpoch"]):
            return "BLOCKED_INVALID_INTENT"
        return "NORMAL_RUNTIME" if release in allowed else "BLOCKED_INCOMPATIBLE_RELEASE"
    return base if release == canonical["targetRelease"] else "BLOCKED_INCOMPATIBLE_RELEASE"




def stage_state_filesystem(part_name, manifest, geometry, directory, install_id, data_uuid, transaction, network_configuration=None):
    """Prepare one private regular FS; callers decide its final target offset."""
    require(part_name in ("OS_STATE", "DATA"), "STATE_FILESYSTEM_ROLE_REQUIRED")
    temp = Path(directory)
    part = next(p for p in geometry["partitions"] if p["name"] == part_name)
    tree = temp / (part_name + ".tree"); tree.mkdir(mode=0o700)
    if part_name == "OS_STATE":
        tree.chmod(0o755)
        atomic_json(tree / "migration.json", intent(manifest, transaction), mode=0o644)
        atomic_json(tree / "installation.json", {"schemaVersion": 1, "installId": install_id,
            "dataUuid": data_uuid, "diskGuid": geometry["diskGuid"], "partitions": geometry["partitions"]})
        (tree / "install.conf").write_text("DATA_UUID=" + data_uuid + "\nINSTALL_ID=" + install_id + "\n")
        (tree / "machine-id").write_text(install_id.replace("-", "") + "\n")
        (tree / "machine-id").chmod(0o444)
        if network_configuration is not None:
            atomic_json(tree / "network.json", network_configuration, mode=0o644)
        atomic_json(tree / "current-release.json", {"slot": "A", "release": manifest["release"],
            "releaseSequence": manifest["releaseSequence"], "dataEpoch": manifest["dataEpoch"], "minimumGate": 2,
            "accepted": False, "rootHash": manifest["roots"]["os"]["rootHash"],
            "ukiSha256": manifest["ukis"]["A"]["sha256"]})
    else:
        (tree / ".dotger-gate").mkdir(mode=0o755)
        (tree / ".dotger-gate").chmod(0o755)
        atomic_json(tree / ".dotger-gate/migration.json", intent(manifest, transaction), mode=0o644)
        (tree / ".dotger-install-id").write_text(install_id + "\n")
        for path in ("system", "runtime/docker", "runtime/containerd", "privileged/hostd", "privileged/update"):
            (tree / path).mkdir(mode=0o700, parents=True, exist_ok=True)
        tree.chmod(0o755)
        os.chown(tree / "system", 991, 991)
        # Persistent state belongs to its fixed image UID, never
        # the UID of the workstation user invoking a builder.
        for path in ("db", "identity", "jobs", "inventory"):
            child = tree / "system" / path
            child.mkdir(mode=0o700); os.chown(child, 991, 991)
        (tree / "runtime").chmod(0o755)
    filesystem = temp / (part_name + ".ext4")
    make_ext4(filesystem, part["lengthBytes"], tree, "DOTGER_" + part_name,
              data_uuid if part_name == "DATA" else str(uuid.uuid4()))
    return filesystem



def stage_esp_filesystem(manifest, directory, staging, sector):
    """Keep the factory B and common A/B loader policy identical in both modes."""
    directory, temp = Path(directory), Path(staging)
    esp = temp / "esp.fat"
    with esp.open("xb") as stream:
        stream.truncate(GIB)
    format_esp(esp, sector)
    for folder in ("::/EFI", "::/EFI/BOOT", "::/EFI/systemd", "::/EFI/Linux", "::/EFI/dotger", "::/EFI/dotger/factory", "::/loader"):
        run(["mmd", "-i", esp, folder])
    for destination in ("::/EFI/BOOT/BOOTX64.EFI", "::/EFI/systemd/systemd-bootx64.efi"):
        run(["mcopy", "-i", esp, directory / manifest["bootManager"]["path"], destination])
    for slot in ("A", "B", "R"):
        # The factory B copy must not outrank A at the identical image
        # version. It is not a candidate until a formal update stages it.
        destination = "::/EFI/dotger/factory/B.efi" if slot == "B" else "::/EFI/Linux/" + entry_name(manifest["releaseSequence"], slot, blessed=slot == "R")
        run(["mcopy", "-i", esp, directory / manifest["ukis"][slot]["path"], destination])
    config = temp / "loader.conf"
    config.write_text("default dotger-os-*.efi\ntimeout 3\neditor no\nauto-entries no\nauto-firmware no\n", encoding="ascii")
    run(["mcopy", "-i", esp, config, "::/loader/loader.conf"])
    return esp



def install_image(directory, certificate, pin, output, workspace, size_gib=64, sector=512, *, size_bytes=None, network_configuration=None):
    ensure_linux()
    require(os.geteuid() == 0, "IMAGE_FILESYSTEM_OWNERSHIP_REQUIRES_ROOT_BUILDER")
    if network_configuration is not None:
        import network
        network.validate(network_configuration)
    target = output_path(output, workspace)
    manifest = verify_release(directory, certificate, pin)
    directory = Path(directory).resolve(strict=True)
    oskit.create_image(target, Path(workspace), size_bytes if size_bytes is not None else size_gib * GIB, sector)
    install_id, data_uuid = str(uuid.uuid4()), str(uuid.uuid4())
    transaction = "install_" + uuid.uuid4().hex
    with tempfile.TemporaryDirectory(prefix=".dotger-install-", dir=target.parent) as temp:
        temp = Path(temp)
        with oskit.regular_fd(target, writable=True) as disk:
            geometry = oskit.inspect_image(disk, sector)
            parts = {p["name"]: p for p in geometry["partitions"]}
            for part_name, kind in (("OS_A", "os"), ("OS_B", "os"), ("RECOVERY", "recovery")):
                metadata = manifest["roots"][kind]
                with oskit.regular_fd(directory / metadata["path"]) as source:
                    copy_region(source, disk, parts[part_name]["startBytes"], metadata["slotBytes"], metadata["sha256"], fresh_sparse=True)
            for part_name in ("OS_STATE", "DATA"):
                filesystem = stage_state_filesystem(part_name, manifest, geometry, temp,
                    install_id, data_uuid, transaction, network_configuration)
                with filesystem.open("rb") as source:
                    copy_new_sparse_filesystem(source, disk, parts[part_name]["startBytes"], parts[part_name]["lengthBytes"])
            esp = stage_esp_filesystem(manifest, directory, temp, sector)
            with esp.open("rb") as source:
                copy_new_sparse_filesystem(source, disk, parts["ESP"]["startBytes"], GIB)
            oskit.inspect_image(disk, sector)
    result = {"result": "INSTALL_IMAGE_CREATED", "image": str(target), "installId": install_id,
              "release": manifest["release"], "diskGuid": geometry["diskGuid"], "dataUuid": data_uuid,
              "secureBootRequired": manifest["requireSecureBoot"], "firmwareKeysChanged": False,
              "bootTested": False, "hardwareAccepted": False,
              "schemaVersion": 1, "format": "dotger-complete-image-receipt-v1", "completeImage": True,
              "imageBytes": target.stat().st_size, "imageSha256": sha(target), "partitions": geometry["partitions"],
              "filesystemsInitialized": ["ESP", "OS_A", "OS_B", "RECOVERY", "OS_STATE", "DATA"],
              "releaseDirectory": str(directory), "releaseManifestSha256": sha(directory / "release-manifest.json"),
              "certificate": str(Path(certificate).resolve(strict=True)), "certificateSha256": pin,
              "roots": manifest["roots"], "ukis": manifest["ukis"], "bootManager": manifest["bootManager"]}
    result["networkConfiguration"] = network_configuration
    atomic_json(target.with_suffix(target.suffix + ".installation.json"), result)
    return result


def entry_name(sequence, slot, *, blessed=False):
    require(type(sequence) is int and 1 <= sequence <= 999999999999 and slot in ("A", "B", "R"), "INVALID_ENTRY")
    return "dotger-%s-%012d-%s%s.efi" % ("recovery" if slot == "R" else "os", sequence, slot.lower(), "" if blessed else "+3-0")


def private_directory(path, *, root_required=False):
    path = Path(path)
    require(not path.is_symlink() and path.is_dir(), "PRIVATE_DIRECTORY_REQUIRED")
    resolved = path.resolve(strict=True)
    for item in (path, *path.parents):
        require(not item.is_symlink(), "LINK_PATH_FORBIDDEN")
    if os.name != "nt":
        st = path.stat()
        require(st.st_mode & 0o022 == 0, "WRITABLE_PRIVATE_DIRECTORY")
        if root_required:
            require(os.geteuid() == 0 and st.st_uid == 0, "ROOT_OWNERSHIP_REQUIRED")
            for ancestor in (path, *path.parents):
                parent_stat = ancestor.stat()
                require(parent_stat.st_uid == 0 and (parent_stat.st_mode & 0o022 == 0
                        or (ancestor != path and parent_stat.st_mode & stat.S_ISVTX)), "UNTRUSTED_PRIVILEGED_ANCESTOR")
    return resolved


@contextmanager
def transaction_lock(state):
    state = private_directory(state)
    total = 0
    for item in state.rglob("*.json"):
        require(not item.is_symlink() and item.is_file(), "STATE_LINK_FORBIDDEN")
        total += item.stat().st_size
    require(total < 8 * MIB, "OS_STATE_SHARED_JOURNAL_BUDGET_EXHAUSTED")
    fd = os.open(state / ".update.lock", os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        if os.name != "nt":
            import fcntl
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield state
    finally:
        os.close(fd)


def stage_uki(esp, directory, manifest, slot, transaction):
    esp = private_directory(esp)
    staging = esp / "EFI/dotger/staging" / transaction
    staging.mkdir(parents=True, mode=0o700, exist_ok=False)
    target = staging / (slot + ".efi")
    metadata = manifest["ukis"][slot]
    with oskit.regular_fd(Path(directory) / metadata["path"]) as source:
        fd = os.open(target, os.O_CREAT | os.O_EXCL | os.O_RDWR, 0o600)
        with os.fdopen(fd, "w+b") as output:
            copy_region(source, output, 0, metadata["bytes"], metadata["sha256"])
    sync_dir(staging); sync_dir(staging.parent)
    return target


def prepare_update(image, workspace, directory, certificate, pin, active_slot, esp, state, *, sector=512):
    require(active_slot in ("A", "B"), "ACTIVE_SLOT_REQUIRED")
    manifest = verify_release(directory, certificate, pin)
    target_slot = "B" if active_slot == "A" else "A"
    current = json_read(Path(state) / "current-release.json")
    require(current.get("accepted") is True and current["slot"] == active_slot
            and manifest["releaseSequence"] > current["releaseSequence"], "STALE_OR_UNACCEPTED_SOURCE_OR_RELEASE")
    require(manifest["dataEpoch"] == current["dataEpoch"], "R2_REQUIRES_EXPLICIT_MIGRATION_WORKFLOW")
    require(manifest.get("minimumGate", 0) >= 2 and current.get("minimumGate", 0) >= 2,
            "GATE_V2_BRIDGE_REQUIRED")
    require(manifest["rollback"]["dataClass"] in ("R0", "R1")
            and current["release"] in manifest["rollback"]["sourceReleases"], "ROUNDTRIP_CONTRACT_REQUIRED")
    transaction = "update_" + uuid.uuid4().hex
    with transaction_lock(state) as state:
        require(not (state / "pending-update.json").exists(), "PENDING_UPDATE_EXISTS")
        journal = {"schemaVersion": 1, "transactionId": transaction, "phase": "WRITE_INTENT",
                   "sourceSlot": active_slot, "targetSlot": target_slot, "sourceRelease": current["release"],
                   "release": manifest["release"], "releaseSequence": manifest["releaseSequence"],
                   "dataEpoch": manifest["dataEpoch"], "rootSha256": manifest["roots"]["os"]["sha256"],
                   "rootHash": manifest["roots"]["os"]["rootHash"],
                   "ukiSha256": manifest["ukis"][target_slot]["sha256"], "createdAt": int(time.time()),
                   "entry": entry_name(manifest["releaseSequence"], target_slot), "quarantinedEntries": []}
        atomic_json(state / "pending-update.json", journal)
        linux = private_directory(esp) / "EFI/Linux"
        require(linux.is_dir() and not linux.is_symlink(), "ESP_SCAN_DIRECTORY_REQUIRED")
        for old in linux.glob("dotger-os-*-" + target_slot.lower() + "*.efi"):
            # Only exact product entry names. Never remove unrelated ESP files.
            require(re.fullmatch(r"dotger-os-\d{12}-" + target_slot.lower() + r"(?:\+\d+-\d+)?\.efi", old.name), "UNEXPECTED_PRODUCT_ENTRY")
            quarantine = Path(esp) / "EFI/dotger/quarantine" / transaction
            quarantine.mkdir(parents=True, exist_ok=True, mode=0o700)
            archived_hash = sha(old)
            os.rename(old, quarantine / old.name)
            sync_dir(linux); sync_dir(quarantine)
            journal["quarantinedEntries"].append({"path": str((quarantine / old.name).relative_to(esp)), "sha256": archived_hash})
            atomic_json(state / "pending-update.json", journal, replace=True)
        if hasattr(os, "statvfs"):
            capacity = os.statvfs(esp)
            require(capacity.f_bavail * capacity.f_frsize >= manifest["ukis"][target_slot]["bytes"] + 128 * MIB,
                    "ESP_RESERVED_CAPACITY_REQUIRED")
        oskit.stage_slot(Path(image), Path(directory) / manifest["roots"]["os"]["path"], Path(workspace),
                         sector, active_slot, target_slot, manifest["roots"]["os"]["sha256"])
        staged = stage_uki(esp, directory, manifest, target_slot, transaction)
        journal.update({"phase": "PREPARED", "stagedUki": str(staged), "bootArmed": False})
        atomic_json(state / "pending-update.json", journal, replace=True)
    return journal


def actual_maintenance(transaction):
    import maintenance
    require(re.fullmatch(r"update_[a-f0-9]{32}", transaction), "LIVE_UPDATE_TRANSACTION_REQUIRED")
    path = Path(os.environ.get("DOTGER_MAINTENANCE_DIR", "/run/dotger-maintenance"))
    maintenance.check(path, transaction.removeprefix("update_"))
    return maintenance, path


@contextmanager
def maintenance_lease(transaction, *, offline_lab=False):
    if offline_lab:
        yield None
        return
    import maintenance
    require(re.fullmatch(r"update_[a-f0-9]{32}", transaction), "LIVE_UPDATE_TRANSACTION_REQUIRED")
    path = Path(os.environ.get("DOTGER_MAINTENANCE_DIR", "/run/dotger-maintenance"))
    with maintenance.lease(path, transaction.removeprefix("update_")) as admission:
        yield admission


def arm_update(esp, state, data, transaction, maintenance_receipt, *, offline_lab=False):
    """Publication is the arm point; prepared images are outside the scan path."""
    with transaction_lock(state) as state, maintenance_lease(transaction, offline_lab=offline_lab):
        journal = json_read(state / "pending-update.json")
        require(journal["transactionId"] == transaction and journal["phase"] == "PREPARED", "PREPARED_TRANSACTION_REQUIRED")
        receipt = json_read(maintenance_receipt)
        require(receipt.get("transactionId") == transaction and receipt.get("newMutationsBlocked") is True
                and receipt.get("activeJobs") == 0 and receipt.get("unknownJobs") == 0
                and receipt.get("workloadsStopped") is True and 0 <= int(time.time()) - receipt.get("createdAt", 0) < 300,
                "FRESH_DRAINED_MAINTENANCE_RECEIPT_REQUIRED")
        if not offline_lab:
            import workloads
            workloads.verify_stopped(state, transaction, receipt)
            journal["dockerSocket"] = receipt["dockerSocket"]
        expected = intent({"dataEpoch": journal["dataEpoch"], "release": journal["release"]}, transaction)
        expected["compatibleReleases"] = [journal["sourceRelease"], journal["release"]]
        # A partial pair deliberately blocks old and new normal services.
        atomic_json(state / "migration.json", expected, replace=True, mode=0o644)
        gate = private_directory(data) / ".dotger-gate"
        require(gate.is_dir() and not gate.is_symlink(), "DATA_GATE_DIRECTORY_REQUIRED")
        atomic_json(gate / "migration.json", expected, replace=True, mode=0o644)
        require(json_read(state / "migration.json") == json_read(gate / "migration.json"), "INTENT_PAIR_MISMATCH")
        source = Path(esp) / "EFI/dotger/staging" / transaction / (journal["targetSlot"] + ".efi")
        require(str(source.resolve()) == journal["stagedUki"] and sha(source) == journal["ukiSha256"], "STAGED_UKI_CHANGED")
        destination = Path(esp) / "EFI/Linux" / journal["entry"]
        require(not destination.exists(), "ENTRY_ALREADY_EXISTS")
        config = Path(esp) / "loader/loader.conf"
        require(config.read_text("ascii").splitlines()[0] == "default dotger-os-*.efi", "COMMON_AB_DEFAULT_REQUIRED")
        journal["phase"] = "ARM_INTENT"
        atomic_json(state / "pending-update.json", journal, replace=True)
        os.rename(source, destination)
        sync_dir(source.parent); sync_dir(destination.parent)
        journal.update({"phase": "ARMED", "bootArmed": True, "armedAt": int(time.time()), "offlineImageLab": offline_lab})
        atomic_json(state / "pending-update.json", journal, replace=True)
    return journal


def bless_update(esp, state, data, transaction, boot_slot, release, health_receipt, *, offline_lab=False):
    if not (Path(state) / "pending-update.json").exists():
        terminal = json_read(Path(state) / (transaction + ".json"))
        require(terminal.get("phase") == "BLESSED" and terminal.get("targetSlot") == boot_slot
                and terminal.get("release") == release, "MATCHING_BLESSED_HISTORY_REQUIRED")
        if terminal.get("completionFinalized") is True:
            return terminal  # Idempotent terminal replay; never repeats mutations.
        with transaction_lock(state) as state, maintenance_lease(transaction, offline_lab=offline_lab) as admission:
            require(not (state / "pending-update.json").exists(), "ANOTHER_PENDING_UPDATE")
            current = json_read(state / "current-release.json")
            require(current.get("accepted") is True and current["slot"] == boot_slot and current["release"] == release,
                    "CURRENT_BLESSED_SOURCE_CHANGED")
            require(gate_result(json_read(state / "migration.json"), json_read(Path(data) / ".dotger-gate/migration.json"),
                                release, current["dataEpoch"]) == "NORMAL_RUNTIME", "DATA_GATE_BLOCKED")
            if not offline_lab:
                import health as host_health
                import workloads
                observed = host_health.probe(Path("/etc/dotger/boot-policy.json"))
                require(observed["slot"] == boot_slot and observed["release"] == release
                        and observed["rootHash"] == terminal["rootHash"], "CURRENT_BLESSED_BOOT_CHANGED")
                policies = json_read(state / (transaction + ".workloads.json"))
                require(policies["phase"] == "RESTORED", "FINAL_RESUME_REQUIRES_RESTORED_POLICIES")
                workloads.restore_workloads(state, transaction, terminal["dockerSocket"], admission=admission)
                admission.resume()
            terminal["completionFinalized"] = True
            atomic_json(state / (transaction + ".json"), terminal, replace=True)
        return terminal
    with transaction_lock(state) as state, maintenance_lease(transaction, offline_lab=offline_lab) as admission:
        journal = json_read(state / "pending-update.json")
        require(journal["transactionId"] == transaction and journal["phase"] in ("ARMED", "ARM_INTENT", "BLESSED"), "ARMED_TRANSACTION_REQUIRED")
        require((journal["targetSlot"], journal["release"]) == (boot_slot, release), "CURRENT_BOOT_PAIR_MISMATCH")
        completing = journal["phase"] == "BLESSED"
        health = json_read(health_receipt) if not completing else None
        if not offline_lab:
            import health as host_health
            observed = host_health.probe(Path("/etc/dotger/boot-policy.json"))
            require((completing or observed["bootId"] == health.get("bootId")) and observed["slot"] == boot_slot
                    and observed["release"] == release and observed["rootHash"] == journal["rootHash"],
                    "ACTUAL_RUNNING_HOST_DIFFERS_FROM_HEALTH_RECEIPT")
        if not completing:
            require(health.get("transactionId") == transaction and health.get("slot") == boot_slot
                and health.get("release") == release and health.get("stableSeconds", 0) >= 30
                and health.get("dataGate") == "NORMAL_RUNTIME" and health.get("verityVerified") is True
                and health.get("dockerReady") is True and health.get("controlReady") is True
                and 0 <= int(time.time()) - health.get("observedAt", 0) < 60, "FRESH_HOST_HEALTH_REQUIRED")
        os_intent = json_read(state / "migration.json")
        data_intent = json_read(Path(data) / ".dotger-gate/migration.json")
        require(gate_result(os_intent, data_intent, release, journal["dataEpoch"]) == "NORMAL_RUNTIME", "DATA_GATE_BLOCKED")
        pattern = "dotger-os-%012d-%s*.efi" % (journal["releaseSequence"], boot_slot.lower())
        matches = list((Path(esp) / "EFI/Linux").glob(pattern))
        require(len(matches) == 1 and sha(matches[0]) == journal["ukiSha256"], "CURRENT_ENTRY_AMBIGUOUS")
        # +0-3 is valid for the currently running third attempt.
        target = matches[0].parent / entry_name(journal["releaseSequence"], boot_slot, blessed=True)
        if matches[0] != target:
            require(not target.exists(), "BLESSED_ENTRY_ALREADY_EXISTS")
            os.rename(matches[0], target); sync_dir(target.parent)
        atomic_json(state / "current-release.json", {"slot": boot_slot, "release": release,
                    "releaseSequence": journal["releaseSequence"], "dataEpoch": journal["dataEpoch"], "minimumGate": 2,
                    "accepted": True, "rootHash": journal.get("rootHash"), "ukiSha256": journal["ukiSha256"]}, replace=True)
        journal.update({"phase": "BLESSED", "blessedAt": int(time.time())})
        history = state / (transaction + ".json")
        if history.exists():
            previous = json_read(history)
            require(previous.get("phase") == "BLESSED" and all(previous.get(field) == journal.get(field)
                    for field in ("transactionId", "targetSlot", "release", "ukiSha256", "rootHash")), "CONFLICTING_TERMINAL_HISTORY")
            journal = previous
        else:
            atomic_json(history, journal)
        atomic_json(state / "pending-update.json", journal, replace=True)
        for archived in journal.get("quarantinedEntries", []):
            relative = Path(archived["path"])
            require(not relative.is_absolute() and ".." not in relative.parts
                    and relative.parts[:3] == ("EFI", "dotger", "quarantine"), "QUARANTINE_PATH_INVALID")
            obsolete = Path(esp) / relative
            if obsolete.exists() or obsolete.is_symlink():
                require(sha(obsolete) == archived["sha256"], "QUARANTINE_CHANGED_REVIEW_REQUIRED")
                obsolete.unlink(); sync_dir(obsolete.parent)
        if not offline_lab:
            import workloads
            workloads.restore_workloads(state, transaction, journal["dockerSocket"], admission=admission)
        (state / "pending-update.json").unlink(); sync_dir(state)
        if not offline_lab:
            admission.resume()
        journal["completionFinalized"] = True
        atomic_json(state / (transaction + ".json"), journal, replace=True)
    return journal


def abort_prepared(esp, state, data, transaction, *, offline_lab=False):
    """Explicitly cancel before publication, preserving the running source root."""
    with transaction_lock(state) as state, maintenance_lease(transaction, offline_lab=offline_lab) as admission:
        journal = json_read(state / "pending-update.json")
        require(journal["transactionId"] == transaction and journal["phase"] in ("PREPARED", "ABORTED"), "ONLY_UNARMED_PREPARED_CAN_ABORT")
        current = json_read(state / "current-release.json")
        require(current.get("accepted") is True and (current["slot"], current["release"]) ==
                (journal["sourceSlot"], journal["sourceRelease"]), "ACCEPTED_SOURCE_REQUIRED")
        require(gate_result(json_read(state / "migration.json"), json_read(Path(data) / ".dotger-gate/migration.json"),
                            current["release"], current["dataEpoch"]) == "NORMAL_RUNTIME", "SOURCE_DATA_GATE_BLOCKED")
        if not offline_lab:
            import health
            observed = health.probe(Path("/etc/dotger/boot-policy.json"))
            require((observed["slot"], observed["release"], observed["rootHash"]) ==
                    (current["slot"], current["release"], current["rootHash"]), "ACTUAL_SOURCE_BOOT_REQUIRED")
        destination = Path(esp) / "EFI/Linux" / journal["entry"]
        require(not destination.exists(), "PUBLISHED_CANDIDATE_CANNOT_USE_PREPARED_ABORT")
        staged = Path(esp) / "EFI/dotger/staging" / transaction / (journal["targetSlot"] + ".efi")
        if staged.exists() or staged.is_symlink():
            require(sha(staged) == journal["ukiSha256"], "STAGED_UKI_CHANGED")
            staged.unlink(); sync_dir(staged.parent)
        journal.update({"phase": "ABORTED", "abortedAt": int(time.time()), "bootArmed": False})
        history = state / (transaction + ".json")
        if history.exists():
            previous = json_read(history)
            require(previous.get("phase") == "ABORTED" and previous.get("transactionId") == transaction, "CONFLICTING_ABORT_HISTORY")
            journal = previous
        else:
            atomic_json(history, journal)
        atomic_json(state / "pending-update.json", journal, replace=True)
        if not offline_lab and (state / (transaction + ".workloads.json")).exists():
            import workloads
            receipt = json_read(state / (transaction + ".maintenance.json")) if (state / (transaction + ".maintenance.json")).exists() else None
            require(receipt is not None, "PARTIAL_WORKLOAD_STOP_REQUIRES_REVIEW")
            workloads.restore_workloads(state, transaction, receipt["dockerSocket"], admission=admission)
        (state / "pending-update.json").unlink(); sync_dir(state)
        if not offline_lab:
            admission.resume()
    return journal


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    build = commands.add_parser("build-slot")
    for key in ("root-tree", "output", "workspace"):
        build.add_argument("--" + key, type=Path, required=True)
    build.add_argument("--kind", choices=("os", "recovery"), required=True)
    manifest = commands.add_parser("manifest")
    manifest.add_argument("--directory", type=Path, required=True)
    manifest.add_argument("--release", required=True)
    manifest.add_argument("--sequence", type=int, required=True)
    manifest.add_argument("--epoch", type=int, required=True)
    manifest.add_argument("--development-sb-off", action="store_true")
    manifest.add_argument("--live-updater-v1", action="store_true", help="Assert both signed roots include the v1 updater boot protocol")
    for command in ("verify-release", "install-image", "prepare-update"):
        child = commands.add_parser(command)
        for key in ("directory", "certificate"):
            child.add_argument("--" + key, type=Path, required=True)
        child.add_argument("--certificate-sha256", required=True)
        if command != "verify-release":
            child.add_argument("--workspace", type=Path, required=True)
            child.add_argument("--sector", type=int, choices=(512, 4096), default=512)
        if command == "install-image":
            child.add_argument("--output", type=Path, required=True)
            child.add_argument("--size-gib", type=int, default=64)
            child.add_argument("--size-bytes", type=int)
            child.add_argument("--network-configuration", type=Path)
        if command == "prepare-update":
            for key in ("image", "esp", "state"):
                child.add_argument("--" + key, type=Path, required=True)
            child.add_argument("--active-slot", choices=("A", "B"), required=True)
    for command in ("arm-update", "bless-update", "abort-prepared"):
        child = commands.add_parser(command)
        for key in ("esp", "state", "data"):
            child.add_argument("--" + key, type=Path, required=True)
        child.add_argument("--transaction", required=True)
        child.add_argument("--offline-image-lab", action="store_true", help="Only detached image fixtures; does not prove runtime admission drain")
        if command == "arm-update":
            child.add_argument("--maintenance-receipt", type=Path, required=True)
        elif command == "bless-update":
            child.add_argument("--boot-slot", choices=("A", "B"), required=True)
            child.add_argument("--release", required=True)
            child.add_argument("--health-receipt", type=Path, required=True)
    args = parser.parse_args()
    try:
        if args.command == "build-slot":
            result = build_slot(args.root_tree, args.output, args.workspace, args.kind)
        elif args.command == "manifest":
            result = manifest_create(args.directory, args.release, args.sequence, args.epoch, not args.development_sb_off,
                                     live_updater_v1=args.live_updater_v1)
        elif args.command == "verify-release":
            result = verify_release(args.directory, args.certificate, args.certificate_sha256)
        elif args.command == "install-image":
            result = install_image(args.directory, args.certificate, args.certificate_sha256,
                                   args.output, args.workspace, args.size_gib, args.sector, size_bytes=args.size_bytes,
                                   network_configuration=json_read(args.network_configuration) if args.network_configuration else None)
        elif args.command == "prepare-update":
            result = prepare_update(args.image, args.workspace, args.directory, args.certificate, args.certificate_sha256,
                                    args.active_slot, args.esp, args.state, sector=args.sector)
        elif args.command == "arm-update":
            result = arm_update(args.esp, args.state, args.data, args.transaction, args.maintenance_receipt, offline_lab=args.offline_image_lab)
        elif args.command == "bless-update":
            result = bless_update(args.esp, args.state, args.data, args.transaction, args.boot_slot, args.release, args.health_receipt, offline_lab=args.offline_image_lab)
        else:
            result = abort_prepared(args.esp, args.state, args.data, args.transaction, offline_lab=args.offline_image_lab)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
        print(json.dumps({"result": "REJECTED", "error": str(exc)}), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
