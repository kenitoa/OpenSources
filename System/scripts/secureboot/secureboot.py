#!/usr/bin/env python3
"""Pinned EFI build, UKI composition, development signing and release inspection.

Never writes firmware variables. Production HSM admission is deliberately separate
from local byte-level verification; a JSON 'hardened' flag is never accepted.
"""
from __future__ import annotations

import argparse
import difflib
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import shlex
import stat
import struct
import subprocess
import sys
import tarfile
import tempfile
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[2]
LOCK = ROOT / "os/secureboot/source.lock.json"
BUILDS_LOCK = ROOT / "os/secureboot/builds.lock.json"
DISABLED_STUB_BITS = (
    "PICK_UP_CREDENTIALS", "PICK_UP_SYSEXTS", "PICK_UP_CONFEXTS", "CMDLINE_ADDONS",
    "CMDLINE_SMBIOS", "DEVICETREE_ADDONS", "MULTI_PROFILE_UKI",
)
DISABLED_LOADER_BITS = ("XBOOTLDR", "LOAD_DRIVER", "DEVICETREE", "SECUREBOOT_ENROLL", "RETAIN_SHIM")
FORBIDDEN_STUB_STRINGS = (b"io.systemd.stub.kernel-cmdline-extra", b"\\loader\\addons", b".confext.raw")
HEX64 = re.compile(r"[0-9a-f]{64}\Z")


class PolicyError(ValueError):
    pass


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def canonical(value: object) -> bytes:
    return (json.dumps(value, sort_keys=True, separators=(",", ":")) + "\n").encode()


def tree_manifest(root: Path) -> dict[str, str]:
    result = {}
    for path in sorted(root.rglob("*")):
        if path.is_symlink():
            if not path.resolve().is_relative_to(root.resolve()):
                raise PolicyError("source symlink escaped prepared root")
            result[path.relative_to(root).as_posix()] = "symlink:" + os.readlink(path)
        elif path.is_file() and path.relative_to(root).as_posix() not in ("dotger-source.json", "dotger-hardening.patch"):
            result[path.relative_to(root).as_posix()] = sha(path.read_bytes())
    return result


def read_json(path: Path) -> dict:
    def pairs(values):
        out = {}
        for key, value in values:
            if key in out:
                raise PolicyError(f"duplicate JSON key: {key}")
            out[key] = value
        return out
    value = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=pairs)
    if not isinstance(value, dict):
        raise PolicyError("expected JSON object")
    return value


def write_new(path: Path, value: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("xb") as stream:
        stream.write(value)
        stream.flush()
        os.fsync(stream.fileno())


def run(argv: list[str], cwd: Path | None = None) -> str:
    # No shell; stderr is bounded and never contains private-key bytes.
    result = subprocess.run(argv, cwd=cwd, check=False, capture_output=True, text=True,
                            stdin=subprocess.DEVNULL, timeout=1800)
    if result.returncode:
        raise PolicyError(f"{Path(argv[0]).name} failed ({result.returncode}): {(result.stdout + result.stderr)[-6000:]}")
    return result.stdout.strip()


def replace_once(source: str, old: str, new: str) -> str:
    if source.count(old) != 1:
        raise PolicyError(f"source anchor drift: {old[:100]}")
    return source.replace(old, new, 1)


def replace_function(source: str, name: str, body: str) -> str:
    match = re.search(r"^static [^\n]*\b" + re.escape(name) + r"\(", source, re.M)
    if not match:
        raise PolicyError(f"missing function {name}")
    start = source.index("{", match.start())
    # Only used on pinned, verified C sources. Scan comments/strings as well.
    token = re.compile(r'//[^\n]*|/\*.*?\*/|"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'|[{}]', re.S)
    depth = 0
    for part in token.finditer(source, start):
        if part.group() == "{":
            depth += 1
        elif part.group() == "}":
            depth -= 1
            if depth == 0:
                return source[:start + 1] + "\n" + body.rstrip() + "\n}" + source[part.end():]
    raise PolicyError(f"unterminated function {name}")


def harden_stub(source: str, profile: str) -> str:
    for bit in DISABLED_STUB_BITS:
        source = re.sub(r"^.*EFI_STUB_FEATURE_" + bit + r"\s*\|[^\n]*\n", "", source, flags=re.M)
    source = replace_function(source, "process_arguments", """        /* DOTGER: LoadOptions, shell arguments and @profile are never inputs. */
        *ret_profile = 0;
        *ret_cmdline = NULL;""")
    for name in ("cmdline_append_and_measure_smbios", "generate_sidecar_initrds", "load_all_addons"):
        source = replace_function(source, name, "        /* DOTGER: external input path removed at compile time. */")
    anchor = "        /* Get the base sections */"
    guard = """        /* DOTGER: no profile sections, even when selected profile would be zero. */
        for (size_t i = 0; i < n_section_table; i++)
                if (memcmp(section_table[i].Name, ".profile", 8) == 0)
                        return log_error_status(EFI_SECURITY_VIOLATION, "Dotger rejects multi-profile UKIs.");

"""
    source = replace_once(source, anchor, guard + anchor)
    source = replace_once(source, "        if (!PE_SECTION_VECTOR_IS_SET(sections + UNIFIED_SECTION_LINUX))", """        if (!PE_SECTION_VECTOR_IS_SET(sections + UNIFIED_SECTION_INITRD) ||
            !PE_SECTION_VECTOR_IS_SET(sections + UNIFIED_SECTION_CMDLINE))
                return log_error_status(EFI_SECURITY_VIOLATION, "Dotger requires embedded initrd and cmdline.");

        if (!PE_SECTION_VECTOR_IS_SET(sections + UNIFIED_SECTION_LINUX))""")
    # All code that can open companion files is now unreachable. Remove direct
    # callers too, so compiler/linker cannot retain these paths through a rebase.
    for line in (
        "        load_all_addons(image, loaded_image, uname, &cmdline_addons, &dt_addons, &n_dt_addons, &initrd_addons, &n_initrd_addons, &ucode_addons, &n_ucode_addons);",
        "        cmdline_append_and_measure_addons(cmdline_addons, &cmdline, &parameters_measured);",
        "        cmdline_append_and_measure_smbios(&cmdline, &parameters_measured);",
        "        install_addon_devicetrees(&dt_state, dt_addons, n_dt_addons, &parameters_measured);",
        "        generate_sidecar_initrds(loaded_image, initrds, &parameters_measured, &sysext_measured, &confext_measured);",
        "        measure_and_append_ucode_addons(&all_initrds, &n_all_initrds, ucode_addons, n_ucode_addons, &parameters_measured);",
        "        measure_and_append_initrd_addons(&all_initrds, &n_all_initrds, initrd_addons, n_initrd_addons, &parameters_measured);",
    ):
        source = replace_once(source, line, "        /* DOTGER: external input disabled. */")
    return insert_identity(source, "stub", profile)


def insert_identity(source: str, role: str, profile: str) -> str:
    marker = f"DOTGER-EFI-v1:{role}:{profile}:systemd-257.13"
    enforcement = """        bool dotger_setup = true, dotger_audit = false;
        if (!secure_boot_enabled() ||
            efivar_get_boolean_u8(MAKE_GUID_PTR(EFI_GLOBAL_VARIABLE), u"SetupMode", &dotger_setup) != EFI_SUCCESS ||
            dotger_setup)
                return log_error_status(EFI_SECURITY_VIOLATION, "Dotger requires Secure Boot and an observed non-Setup mode.");
        EFI_STATUS dotger_audit_status = efivar_get_boolean_u8(MAKE_GUID_PTR(EFI_GLOBAL_VARIABLE), u"AuditMode", &dotger_audit);
        if ((dotger_audit_status != EFI_SUCCESS && dotger_audit_status != EFI_NOT_FOUND) || dotger_audit)
                return log_error_status(EFI_SECURITY_VIOLATION, "Dotger rejects Audit mode or unreadable mode state.");
""" if profile == "production" else ""
    source = replace_once(source, '        EFI_STATUS err;\n\n        err = BS->HandleProtocol(image,',
                          f'        EFI_STATUS err;\n\n        log_info("{marker}");\n' +
                          enforcement +
                          '\n        err = BS->HandleProtocol(image,') if role == "stub" else source
    if role == "manager":
        source = replace_once(source, "        init_usec = time_usec();", f'        log_info("{marker}");\n' +
                              enforcement +
                              "        init_usec = time_usec();")
    return source


def harden_manager(source: str, profile: str) -> str:
    for bit in DISABLED_LOADER_BITS:
        source = re.sub(r"^.*EFI_LOADER_FEATURE_" + bit + r"\s*\|[^\n]*\n", "", source, flags=re.M)
    body = """        /* DOTGER: only Type 2 entries on the boot ESP. No Type 1,
         * XBOOTLDR, drivers, shell, generic OS chainload or firmware key writes. */
        config_load_defaults(config, root_dir);
        config->editor = false;
        config->secure_boot_enroll = ENROLL_OFF;
        config->auto_entries = false;
        config_load_type2_entries(config, loaded_image->DeviceHandle, root_dir);
        sort_pointer_array((void **) config->entries, config->n_entries, (compare_pointer_func_t) boot_entry_compare);
        if (config->n_entries == 0)
                return;
        config_write_entries_to_variable(config);
        generate_boot_entry_titles(config);
        config_select_default_entry(config);"""
    source = replace_function(source, "config_load_all_entries", body)
    source = replace_once(source, "        (void) load_drivers(image, loaded_image, root_dir);", "        /* DOTGER: external EFI drivers disabled. */")
    source = replace_once(source, "        shim_retain_protocol();", "        /* DOTGER: direct firmware db profile; no shim protocol retention. */")
    source = replace_once(source, "        err = shim_load_image(parent_image, path, &image);", "        err = BS->LoadImage(false, parent_image, path, NULL, 0, &image);")
    source = replace_once(source, "        assert(entry);\n\n        /* If this loader entry", """        assert(entry);
        if (entry->type != LOADER_UNIFIED_LINUX || entry->profile != 0 || entry->initrd || entry->devicetree)
                return log_error_status(EFI_SECURITY_VIOLATION, "Dotger permits only embedded UKI entries.");

        /* If this loader entry""")
    source = replace_once(source, "        assert(filename);\n\n        _cleanup_(file_closep) EFI_FILE *handle = NULL;", """        assert(filename);
        if (!startswith_no_case(filename, u"dotger-"))
                return;

        _cleanup_(file_closep) EFI_FILE *handle = NULL;""")
    source = replace_once(source, "        /* Find base profile */", """        for (size_t i = 0; i < n_section_table; i++)
                if (memcmp(section_table[i].Name, ".profile", 8) == 0)
                        return;

        /* Find base profile */""") if "        /* Find base profile */" in source else replace_once(source, "        /* Find base profile */", "")
    # The pinned upstream spells this anchor in lower case.
    source = replace_once(source, "for (unsigned profile = 0; profile < UNIFIED_PROFILES_MAX; profile ++)", "for (unsigned profile = 0; profile < 1; profile ++)")
    source = replace_once(source, "if (entry->type == LOADER_SECURE_BOOT_KEYS && config.secure_boot_enroll != ENROLL_OFF)", "if (false) /* DOTGER: firmware enrollment is not an OS feature */")
    return insert_identity(source, "manager", profile)


def prepare(archive: Path, output: Path, profile: str) -> dict:
    if sys.platform != "linux":
        raise PolicyError("source preparation requires Linux: upstream test filenames are not Windows-compatible")
    lock = read_json(LOCK)
    if sha(archive.read_bytes()) != lock["sha256"]:
        raise PolicyError("source archive SHA-256 mismatch")
    if output.exists():
        raise PolicyError("source output must not exist")
    output.mkdir(parents=True)
    # Preserve upstream build symlinks, but only when their resolved targets stay
    # inside this fresh tree. No archive member can traverse an earlier symlink.
    links = []
    with tarfile.open(archive) as stream:
        for member in stream:
            parts = Path(member.name).parts
            if not parts or parts[0] != lock["archivePrefix"] or ".." in parts:
                raise PolicyError("unsafe source archive member")
            if len(parts) == 1:
                continue
            target = output.joinpath(*parts[1:])
            if member.isdir():
                target.mkdir(parents=True, exist_ok=True)
            elif member.isfile():
                target.parent.mkdir(parents=True, exist_ok=True)
                content = stream.extractfile(member)
                if content is None:
                    raise PolicyError("missing archive content")
                target.write_bytes(content.read())
                target.chmod(member.mode & 0o777)
            elif member.issym() or member.islnk():
                links.append(member)
            else:
                raise PolicyError("special archive member")
    for member in links:
        target = output.joinpath(*Path(member.name).parts[1:])
        target.parent.mkdir(parents=True, exist_ok=True)
        if member.issym():
            resolved = (target.parent / member.linkname).resolve()
            if Path(member.linkname).is_absolute() or not resolved.is_relative_to(output.resolve()):
                raise PolicyError("unsafe source symlink")
            target.symlink_to(member.linkname)
        else:
            link_parts = Path(member.linkname).parts
            if not link_parts or link_parts[0] != lock["archivePrefix"] or ".." in link_parts:
                raise PolicyError("unsafe source hardlink")
            linked = output.joinpath(*link_parts[1:])
            if not linked.resolve().is_relative_to(output.resolve()) or not linked.is_file():
                raise PolicyError("missing source hardlink target")
            os.link(linked, target)
    changes = []
    for name, digest in lock["files"].items():
        path = output / name
        original = path.read_bytes()
        if sha(original) != digest:
            raise PolicyError(f"pinned source mismatch: {name}")
        text = original.decode()
        patched = harden_stub(text, profile) if name.endswith("stub.c") else harden_manager(text, profile)
        path.write_text(patched, encoding="utf-8", newline="\n")
        changes.extend(difflib.unified_diff(text.splitlines(True), patched.splitlines(True), fromfile="a/" + name, tofile="b/" + name))
    patch = "".join(changes).encode()
    (output / "dotger-hardening.patch").write_bytes(patch)
    tree = tree_manifest(output)
    report = {"schemaVersion": 1, "upstreamVersion": lock["version"], "sourceArchiveSha256": lock["sha256"],
              "profile": profile, "patchSha256": sha(patch), "transformSha256": sha(Path(__file__).read_bytes()),
              "modifiedFiles": {name: sha((output / name).read_bytes()) for name in lock["files"]},
              "sourceTreeSha256": sha(canonical(tree)), "sourceFileCount": len(tree)}
    (output / "dotger-source.json").write_bytes(canonical(report))
    return report


def refresh_prepared(archive: Path, source: Path, profile: str) -> dict:
    """Revalidate EVERY source member before refreshing local build metadata.

    No source bytes are rewritten. This supports build-tool-only maintenance
    without trusting an old JSON flag or re-extracting thousands of files.
    """
    lock = read_json(LOCK)
    if sha(archive.read_bytes()) != lock["sha256"]:
        raise PolicyError("source archive SHA-256 mismatch")
    expected = {}
    changes = []
    modified = {}
    with tarfile.open(archive) as stream:
        for member in stream:
            parts = Path(member.name).parts
            if not parts or parts[0] != lock["archivePrefix"] or ".." in parts:
                raise PolicyError("unsafe source archive member")
            relative = Path(*parts[1:]).as_posix()
            if len(parts) == 1 or member.isdir():
                continue
            if member.issym():
                expected[relative] = "symlink:" + member.linkname
                continue
            if not member.isfile():
                raise PolicyError("refresh does not support archive special/hardlink entries")
            data = stream.extractfile(member).read()
            if relative in lock["files"]:
                if sha(data) != lock["files"][relative]:
                    raise PolicyError("pinned source member mismatch")
                text = data.decode()
                patched = harden_stub(text, profile) if relative.endswith("stub.c") else harden_manager(text, profile)
                changes.extend(difflib.unified_diff(text.splitlines(True), patched.splitlines(True), fromfile="a/" + relative, tofile="b/" + relative))
                data = patched.encode()
                modified[relative] = sha(data)
            expected[relative] = sha(data)
    if tree_manifest(source) != expected:
        raise PolicyError("existing source differs from exact pinned archive plus current hardening")
    patch = "".join(changes).encode()
    report = {"schemaVersion": 1, "upstreamVersion": lock["version"], "sourceArchiveSha256": lock["sha256"],
              "profile": profile, "patchSha256": sha(patch), "transformSha256": sha(Path(__file__).read_bytes()),
              "modifiedFiles": modified, "sourceTreeSha256": sha(canonical(expected)), "sourceFileCount": len(expected)}
    (source / "dotger-hardening.patch").write_bytes(patch)
    (source / "dotger-source.json").write_bytes(canonical(report))
    return report


def pe_sections(data: bytes) -> dict[str, bytes]:
    if len(data) < 0x40 or data[:2] != b"MZ":
        raise PolicyError("not a PE image")
    offset = struct.unpack_from("<I", data, 0x3c)[0]
    if offset + 24 > len(data) or data[offset:offset + 4] != b"PE\0\0":
        raise PolicyError("invalid PE header")
    machine, count = struct.unpack_from("<HH", data, offset + 4)
    optional = struct.unpack_from("<H", data, offset + 20)[0]
    if machine != 0x8664 or not 1 <= count <= 64:
        raise PolicyError("only bounded x86_64 PE images supported")
    opt = offset + 24
    if optional < 112 or opt + optional > len(data) or struct.unpack_from("<H", data, opt)[0] != 0x20b:
        raise PolicyError("invalid PE32+ optional header")
    if struct.unpack_from("<H", data, opt + 68)[0] != 10:
        raise PolicyError("expected EFI application subsystem")
    table = opt + optional
    if table + count * 40 > len(data):
        raise PolicyError("truncated section table")
    sections = {}
    ranges = []
    for i in range(count):
        at = table + i * 40
        name = data[at:at + 8].rstrip(b"\0").decode("ascii", errors="strict")
        virtual, _, size, raw = struct.unpack_from("<IIII", data, at + 8)
        if not name or name in sections or name.startswith("/") or (size and (raw < table + count * 40 or raw + size > len(data))):
            raise PolicyError("duplicate, malformed or out-of-bounds PE section")
        if size and any(raw < end and start < raw + size for start, end in ranges):
            raise PolicyError("overlapping PE sections")
        if size:
            ranges.append((raw, raw + size))
        sections[name] = data[raw:raw + min(virtual, size)] if size else b""
    return sections


def inspect(path: Path) -> dict:
    data = path.read_bytes()
    sections = pe_sections(data)
    return {"fileSha256": sha(data), "length": len(data), "sections": {key: {"length": len(value), "sha256": sha(value)} for key, value in sections.items()}}


def pe_execution_headers(data: bytes) -> dict:
    pe_sections(data)
    offset = struct.unpack_from("<I", data, 0x3c)[0]
    optional = struct.unpack_from("<H", data, offset + 20)[0]
    opt = offset + 24
    table = opt + optional
    count = struct.unpack_from("<H", data, offset + 6)[0]
    sections = {}
    for index in range(count):
        at = table + index * 40
        name = data[at:at + 8].rstrip(b"\0").decode("ascii")
        virtual, address = struct.unpack_from("<II", data, at + 8)
        flags = struct.unpack_from("<I", data, at + 36)[0]
        sections[name] = {"virtualSize": virtual, "address": address, "flags": flags}
    return {"entryPoint": struct.unpack_from("<I", data, opt + 16)[0],
            "imageBase": struct.unpack_from("<Q", data, opt + 24)[0],
            "sectionAlignment": struct.unpack_from("<I", data, opt + 32)[0],
            "fileAlignment": struct.unpack_from("<I", data, opt + 36)[0],
            "dllCharacteristics": struct.unpack_from("<H", data, opt + 70)[0], "sections": sections}


def build(source: Path, build_dir: Path, output: Path, reuse_build: bool = False) -> dict:
    if sys.platform != "linux":
        raise PolicyError("EFI builds require the isolated Linux builder")
    if output.exists() or (build_dir.exists() and not reuse_build):
        raise PolicyError("output must be new; existing objects require explicit --reuse-build")
    if reuse_build:
        info = read_json(build_dir / "meson-info/meson-info.json")
        if Path(info.get("directories", {}).get("source", "")).resolve() != source.resolve() or build_dir.is_symlink():
            raise PolicyError("existing Meson objects belong to a different source tree")
    report = read_json(source / "dotger-source.json")
    lock = read_json(LOCK)
    if report.get("sourceArchiveSha256") != lock["sha256"] or report.get("transformSha256") != sha(Path(__file__).read_bytes()):
        raise PolicyError("untrusted or stale source preparation")
    for name, digest in report["modifiedFiles"].items():
        if sha((source / name).read_bytes()) != digest:
            raise PolicyError("prepared source changed")
    if report.get("sourceTreeSha256") != sha(canonical(tree_manifest(source))):
        raise PolicyError("prepared source tree changed")
    flags = ["--buildtype=release", "-Dauto_features=disabled", "-Dmode=release", "-Dbootloader=enabled", "-Defi=true", "-Dtpm=true",
             "-Dman=disabled", "-Dhtml=disabled", "-Dtests=false", "-Dinstall-tests=false", "-Dtranslations=false",
             "-Dfirstboot=false", "-Dsysusers=false", "-Dtmpfiles=false", "-Dhwdb=false", "-Dukify=enabled", "-Ddbus=disabled",
             # The direct firmware-db profile does not consume a distro SBAT
             # policy. Do not invent a public distribution/source URL. A future
             # shim profile must provide real vendor SBAT metadata explicitly.
             "-Dsbat-distro="]
    run(["meson", "setup", *(["--reconfigure"] if reuse_build else []), str(build_dir), str(source), *flags])
    run(["ninja", "-C", str(build_dir), "src/boot/systemd-bootx64.efi", "src/boot/linuxx64.efi.stub"])
    output.mkdir(parents=True)
    artifacts = {}
    for role, original, target in (("manager", "systemd-bootx64.efi", "dotger-manager.efi"), ("stub", "linuxx64.efi.stub", "dotger-stub.efi")):
        data = (build_dir / "src/boot" / original).read_bytes()
        marker = f"DOTGER-EFI-v1:{role}:{report['profile']}:systemd-257.13".encode("utf-16-le")
        if marker not in data and marker.decode("utf-16-le").encode() not in data:
            raise PolicyError("compiled identity marker absent")
        if role == "stub" and any(value in data or value.decode().encode("utf-16-le") in data for value in FORBIDDEN_STUB_STRINGS):
            raise PolicyError("disabled external-input code survived in compiled stub")
        (output / target).write_bytes(data)
        artifacts[role] = {"file": target, **inspect(output / target)}
    report.update({"artifacts": artifacts, "mesonArguments": flags,
                   "tools": {tool: {"version": run([tool, "--version"]).splitlines()[0],
                                    "sha256": sha(Path(shutil.which(tool)).resolve().read_bytes())}
                             for tool in ("meson", "ninja", "gcc", "ld", "objcopy")},
                   "firmwareBootVerified": False, "productionAdmission": False})
    (output / "build-report.json").write_bytes(canonical(report))
    shutil.copy2(source / "dotger-hardening.patch", output / "dotger-hardening.patch")
    return report


def validate_metadata(value: dict, cmdline: str) -> None:
    required = {"schemaVersion", "release", "slot", "rootHash", "hashOffsetBytes", "rootBytes", "slotBytes", "resolver"}
    if set(value) != required or value["schemaVersion"] != 1 or value["slot"] not in ("A", "B", "R") or value["resolver"] != "dotger-gpt-v1":
        raise PolicyError("unsupported .dotger contract")
    if not isinstance(value["release"], str) or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,95}", value["release"]):
        raise PolicyError("invalid release")
    if not isinstance(value["rootHash"], str) or not HEX64.fullmatch(value["rootHash"]):
        raise PolicyError("invalid verity root hash")
    expected_root = (3840 if value["slot"] == "R" else 7936) * 1024 * 1024
    expected_slot = (4 if value["slot"] == "R" else 8) * 1024 ** 3
    if any(type(value[key]) is not int for key in ("rootBytes", "hashOffsetBytes", "slotBytes")) or value["rootBytes"] != expected_root or value["hashOffsetBytes"] != expected_root or value["slotBytes"] != expected_slot:
        raise PolicyError("layout-v1 verity geometry mismatch")
    parts = cmdline.split()
    keys = [part.split("=", 1)[0] for part in parts]
    if len(keys) != len(set(keys)) or any(ch in cmdline for ch in "\r\n\x00\"'") or len(cmdline) > 4096:
        raise PolicyError("ambiguous kernel command line")
    needed = {"dotger.slot=" + value["slot"], "dotger.roothash=" + value["rootHash"],
              "dotger.hashoffset=" + str(value["hashOffsetBytes"]), "root=dotger", "rootfstype=ext4", "module.sig_enforce=1", "ro"}
    if not needed.issubset(parts) or any(key in keys for key in ("init", "rdinit", "initrd", "rw", "rd.break", "rd.shell")):
        raise PolicyError("missing binding or unsafe kernel command line")
    allowed = {part.split("=", 1)[0] for part in needed} | {
        "console", "loglevel", "panic", "panic_on_oops", "quiet", "systemd.show_status",
        "systemd.log_level", "rd.udev.log_level", "lockdown", "noresume", "audit",
    }
    if not set(keys).issubset(allowed) or any(part.startswith("lockdown=") and part not in ("lockdown=integrity", "lockdown=confidentiality") for part in parts):
        raise PolicyError("kernel parameter is outside the fixed product allowlist")


def trusted_build(report_path: Path, profile: str) -> dict:
    """An immutable-tool policy, independent of the release's supplied JSON.

    Whole report and EFI hashes are registered after an actual controlled build.
    A release signature or a self-declared profile cannot add a trusted build.
    """
    if not BUILDS_LOCK.is_file():
        raise PolicyError("no independently approved EFI builds configured")
    policy = read_json(BUILDS_LOCK)
    if policy.get("schemaVersion") != 1 or not isinstance(policy.get("builds"), list) or len(policy["builds"]) > 32:
        raise PolicyError("invalid trusted EFI build policy")
    digest = sha(report_path.read_bytes())
    candidates = [value for value in policy["builds"] if value.get("profile") == profile and value.get("buildReportSha256") == digest]
    if len(candidates) != 1:
        raise PolicyError("build report is not independently pinned in the trusted tool policy")
    approved = candidates[0]
    report = read_json(report_path)
    for role in ("manager", "stub"):
        if report.get("artifacts", {}).get(role, {}).get("fileSha256") != approved.get(role + "Sha256"):
            raise PolicyError("known build report has unexpected executable hashes")
    return approved


def verify_uki(path: Path, stub: Path, report_path: Path, metadata: dict | None = None) -> dict:
    report = read_json(report_path)
    if report.get("sourceArchiveSha256") != read_json(LOCK)["sha256"] or report.get("profile") not in ("development", "production"):
        raise PolicyError("stale or unknown hardened build report")
    if report["profile"] == "production":
        trusted_build(report_path, "production")
    elif report.get("transformSha256") != sha(Path(__file__).read_bytes()):
        trusted_build(report_path, "development")
    if sha(stub.read_bytes()) != report.get("artifacts", {}).get("stub", {}).get("fileSha256"):
        raise PolicyError("reference stub does not match trusted build report")
    original = pe_sections(stub.read_bytes())
    sections = pe_sections(path.read_bytes())
    original_headers = pe_execution_headers(stub.read_bytes())
    candidate_headers = pe_execution_headers(path.read_bytes())
    if any(original_headers[key] != candidate_headers[key] for key in original_headers if key != "sections"):
        raise PolicyError("UKI changed hardened stub execution headers")
    for name, data in original.items():
        if name not in (".sbat", ".osrel") and sections.get(name) != data:
            raise PolicyError(f"UKI changed hardened stub section {name}")
        if name not in (".sbat", ".osrel") and candidate_headers["sections"].get(name) != original_headers["sections"][name]:
            raise PolicyError(f"UKI relocated or changed permissions of hardened section {name}")
    if ".profile" in sections or any(name not in original and name not in (".linux", ".initrd", ".cmdline", ".osrel", ".uname", ".dotger", ".sbat") for name in sections):
        raise PolicyError("unsupported external/profile section")
    if any(not sections.get(name) for name in (".linux", ".initrd", ".cmdline", ".osrel", ".uname", ".dotger")):
        raise PolicyError("UKI missing required sections")
    value = json.loads(sections[".dotger"].rstrip(b"\0"))
    cmdline = sections[".cmdline"].rstrip(b"\0").decode()
    validate_metadata(value, cmdline)
    if metadata is not None and value != metadata:
        raise PolicyError("UKI metadata differs from approved root binding")
    return {"profile": report["profile"], "metadata": value, **inspect(path), "signatureVerified": False, "firmwareBootVerified": False, "productionAdmission": False}


def build_uki(args) -> dict:
    metadata = read_json(args.metadata)
    cmdline = args.cmdline_file.read_text(encoding="utf-8").strip()
    validate_metadata(metadata, cmdline)
    if args.output.exists():
        raise PolicyError("UKI output already exists")
    with tempfile.TemporaryDirectory(prefix="dotger-uki-") as temporary:
        directory = Path(temporary)
        config = directory / "ukify.conf"
        config.write_text("[UKI]\n", encoding="ascii")
        meta = directory / "dotger.json"
        meta.write_bytes(canonical(metadata))
        run([args.ukify, "--config=" + str(config), "build", "--stub=" + str(args.stub), "--linux=" + str(args.kernel),
             "--initrd=" + str(args.initrd), "--cmdline=" + cmdline, "--os-release=@" + str(args.os_release_file),
             "--uname=" + args.uname, "--section=.dotger:@" + str(meta), "--output=" + str(args.output)])
    return verify_uki(args.output, args.stub, args.build_report, metadata)


def verify_signature(image: Path, certificate: Path) -> dict:
    output = run(["sbverify", "--cert", str(certificate), str(image)])
    # A single fresh signature prevents accidental dual-sign key-rotation output.
    listing = run(["sbverify", "--list", str(image)])
    if len(re.findall(r"^signature\s+\d+", listing, re.M)) != 1:
        raise PolicyError("exactly one Authenticode signature is required")
    der = subprocess.run(["openssl", "x509", "-in", str(certificate), "-outform", "DER"], check=True, capture_output=True).stdout
    if "Signature verification OK" not in output:
        raise PolicyError("signature verifier did not report success")
    return {"signedFileSha256": sha(image.read_bytes()), "certificateSha256": sha(der), "signatureVerified": True, "firmwareBootVerified": False}


def verify_release_efi(directory: Path, manifest: dict) -> dict:
    """Inspect a CMS-authenticated release manifest; caller verifies that CMS first.

    This proves signed bytes and hardened build correspondence. It cannot prove
    a physical firmware's db enrollment, dbx compatibility, or a successful boot.
    """
    directory = Path(directory)
    names = {"secureboot-build-report.json", "dotger-stub.efi", "dotger-manager.efi", "manager.crt", "uki.crt"}
    entries = manifest.get("secureBoot", {}).get("files", {})
    if set(entries) != names:
        raise PolicyError("release missing exact Secure Boot supporting artifact set")
    for name, entry in entries.items():
        path = directory / name
        if path.is_symlink() or not path.is_file() or path.stat().st_nlink != 1:
            raise PolicyError("Secure Boot supporting artifacts must be unlinked regular files")
        if path.stat().st_size != entry.get("bytes") or sha(path.read_bytes()) != entry.get("sha256"):
            raise PolicyError("Secure Boot supporting artifact hash mismatch")
    report_path = directory / "secureboot-build-report.json"
    report = read_json(report_path)
    if report.get("profile") != "production" or report.get("sourceArchiveSha256") != read_json(LOCK)["sha256"]:
        raise PolicyError("Secure Boot release requires current hardened production build")
    trusted_build(report_path, "production")
    results = {}
    for slot in ("A", "B", "R"):
        root = manifest["roots"]["recovery" if slot == "R" else "os"]
        expected = {"schemaVersion": 1, "release": manifest["release"], "slot": slot, "rootHash": root["rootHash"],
                    "hashOffsetBytes": root["hashOffsetBytes"], "rootBytes": root["dataBytes"], "slotBytes": root["slotBytes"], "resolver": "dotger-gpt-v1"}
        path = directory / manifest["ukis"][slot]["path"]
        result = verify_uki(path, directory / "dotger-stub.efi", report_path, expected)
        osrel = {}
        for line in pe_sections(path.read_bytes())[".osrel"].rstrip(b"\0").decode().splitlines():
            if not line.strip() or line.lstrip().startswith("#"):
                continue
            key, separator, raw = line.partition("=")
            if not separator or key in osrel or not re.fullmatch(r"[A-Z_][A-Z_0-9]*", key):
                raise PolicyError("ambiguous embedded os-release")
            values = shlex.split(raw)
            if len(values) != 1:
                raise PolicyError("invalid embedded os-release value")
            osrel[key] = values[0]
        sequence = manifest.get("releaseSequence")
        if type(sequence) is not int or not 1 <= sequence <= 999999999999:
            raise PolicyError("releaseSequence outside supported 12-digit range")
        expected_version = f"{sequence:012d}"
        if osrel.get("IMAGE_ID") != "dotger" or osrel.get("ID") != "dotger" or osrel.get("IMAGE_VERSION") != expected_version or osrel.get("VERSION_ID") != expected_version:
            raise PolicyError("embedded os-release does not bind Type 2 ordering to approved release sequence")
        result.update(verify_signature(path, directory / "uki.crt"))
        results[slot] = result
    reference = directory / "dotger-manager.efi"
    if sha(reference.read_bytes()) != report.get("artifacts", {}).get("manager", {}).get("fileSha256"):
        raise PolicyError("manager reference does not match hardened build")
    manager = directory / manifest["bootManager"]["path"]
    if pe_sections(manager.read_bytes()) != pe_sections(reference.read_bytes()) or pe_execution_headers(manager.read_bytes()) != pe_execution_headers(reference.read_bytes()):
        raise PolicyError("manager differs from hardened build")
    results["manager"] = verify_signature(manager, directory / "manager.crt")
    return {"profile": "SB1-direct-db", "artifacts": results, "firmwareKeysChanged": False,
            "firmwareBootVerified": False, "physicalAcceptanceVerified": False, "productionAdmission": False}


def sign_dev(args) -> dict:
    if args.output.exists():
        raise PolicyError("signed output already exists")
    if args.profile != "development":
        raise PolicyError("file-key signing is development-only")
    data = args.input.read_bytes()
    pe_sections(data)
    # Reject pre-signed input: a K0+K1 binary is not a K1-only rotation artifact.
    offset = struct.unpack_from("<I", data, 0x3c)[0] + 24
    if struct.unpack_from("<II", data, offset + 112 + 4 * 8) != (0, 0):
        raise PolicyError("sign only fresh unsigned PE input")
    if sys.platform != "win32" and stat.S_IMODE(args.key.stat().st_mode) & 0o077:
        raise PolicyError("development private key must have mode 0600 or stricter")
    run(["sbsign", "--key", str(args.key), "--cert", str(args.certificate), "--output", str(args.output), str(args.input)])
    if pe_sections(args.output.read_bytes()) != pe_sections(data) or pe_execution_headers(args.output.read_bytes()) != pe_execution_headers(data):
        raise PolicyError("development signing changed executable content")
    return {"profile": "development", "unsignedFileSha256": sha(data), **verify_signature(args.output, args.certificate), "productionAdmission": False}


def manifest_signature(args) -> dict:
    data = args.manifest.read_bytes()
    if len(data) > 1024 * 1024:
        raise PolicyError("manifest exceeds 1 MiB")
    read_json(args.manifest)
    der = subprocess.run(["openssl", "x509", "-in", str(args.certificate), "-outform", "DER"], check=True, capture_output=True).stdout
    digest = sha(der)
    if args.command == "sign-manifest-dev":
        if args.signature.exists():
            raise PolicyError("signature output already exists")
        if sys.platform != "win32" and stat.S_IMODE(args.key.stat().st_mode) & 0o077:
            raise PolicyError("development key must have mode 0600 or stricter")
        run(["openssl", "cms", "-sign", "-binary", "-md", "sha256", "-nosmimecap", "-in", str(args.manifest),
             "-signer", str(args.certificate), "-inkey", str(args.key), "-outform", "DER", "-out", str(args.signature)])
    elif digest != args.certificate_sha256:
        raise PolicyError("manifest signer certificate does not match independent DER pin")
    # The independent exact certificate pin is the trust anchor. Do not replace
    # this with the certificate embedded in the untrusted CMS object.
    with tempfile.TemporaryDirectory(prefix="dotger-cms-") as temporary:
        verified = Path(temporary) / "content"
        run(["openssl", "cms", "-verify", "-binary", "-inform", "DER", "-in", str(args.signature),
             "-content", str(args.manifest), "-nointern", "-certfile", str(args.certificate), "-noverify", "-out", str(verified)])
        if verified.read_bytes() != data:
            raise PolicyError("CMS verified content mismatch")
    return {"manifestSha256": sha(data), "signatureSha256": sha(args.signature.read_bytes()), "certificateSha256": digest,
            "signatureVerified": True, "productionAdmission": False}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    fetch = sub.add_parser("fetch")
    fetch.add_argument("--output", type=Path, required=True)
    prep = sub.add_parser("prepare")
    prep.add_argument("--archive", type=Path, required=True)
    prep.add_argument("--output", type=Path, required=True)
    prep.add_argument("--profile", choices=("development", "production"), required=True)
    refresh = sub.add_parser("refresh-prepared")
    refresh.add_argument("--archive", type=Path, required=True)
    refresh.add_argument("--source", type=Path, required=True)
    refresh.add_argument("--profile", choices=("development", "production"), required=True)
    builder = sub.add_parser("build")
    for name in ("source", "build-dir", "output"):
        builder.add_argument("--" + name, type=Path, required=True)
    builder.add_argument("--reuse-build", action="store_true")
    uki = sub.add_parser("build-uki")
    for name in ("stub", "build-report", "kernel", "initrd", "cmdline-file", "os-release-file", "metadata", "output"):
        uki.add_argument("--" + name, type=Path, required=True)
    uki.add_argument("--uname", required=True)
    uki.add_argument("--ukify", default="ukify")
    verifier = sub.add_parser("verify-uki")
    for name in ("image", "stub", "build-report"):
        verifier.add_argument("--" + name, type=Path, required=True)
    signing = sub.add_parser("sign-dev")
    for name in ("input", "key", "certificate", "output"):
        signing.add_argument("--" + name, type=Path, required=True)
    signing.add_argument("--profile", choices=("development",), required=True)
    signature = sub.add_parser("verify-signature")
    for name in ("image", "certificate"):
        signature.add_argument("--" + name, type=Path, required=True)
    inspection = sub.add_parser("inspect")
    inspection.add_argument("image", type=Path)
    for command in ("sign-manifest-dev", "verify-manifest"):
        cms = sub.add_parser(command)
        for name in ("manifest", "signature", "certificate"):
            cms.add_argument("--" + name, type=Path, required=True)
        if command == "sign-manifest-dev":
            cms.add_argument("--key", type=Path, required=True)
        else:
            cms.add_argument("--certificate-sha256", required=True)
    args = parser.parse_args()
    try:
        if args.command == "fetch":
            lock = read_json(LOCK)
            with urlopen(lock["url"], timeout=90) as response:
                data = response.read(32 * 1024 * 1024 + 1)
            if len(data) > 32 * 1024 * 1024 or sha(data) != lock["sha256"]:
                raise PolicyError("source download does not match lock")
            write_new(args.output, data)
            result = {"sourceArchiveSha256": sha(data), "length": len(data)}
        elif args.command == "prepare":
            result = prepare(args.archive, args.output, args.profile)
        elif args.command == "refresh-prepared":
            result = refresh_prepared(args.archive, args.source, args.profile)
        elif args.command == "build":
            result = build(args.source.resolve(), args.build_dir.resolve(), args.output.resolve(), args.reuse_build)
        elif args.command == "build-uki":
            result = build_uki(args)
        elif args.command == "verify-uki":
            result = verify_uki(args.image, args.stub, args.build_report)
        elif args.command == "sign-dev":
            result = sign_dev(args)
        elif args.command == "verify-signature":
            result = verify_signature(args.image, args.certificate)
        elif args.command in ("sign-manifest-dev", "verify-manifest"):
            result = manifest_signature(args)
        else:
            result = inspect(args.image)
        print(json.dumps(result, indent=2))
        return 0
    except (PolicyError, OSError, ValueError, KeyError, struct.error) as error:
        print(f"secureboot: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
