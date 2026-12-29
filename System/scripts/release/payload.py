#!/usr/bin/env python3
"""Export only authenticated Linux binaries and the current web entry assets.

This is an offline builder input, not a bootable OS image or a release signature.
Failed private staging directories are retained; existing outputs are never replaced.
"""
from __future__ import annotations

import argparse
import ctypes
import errno
import hashlib
from html.parser import HTMLParser
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat
import struct
import sys
import uuid


REPOSITORY_ROOT = Path(__file__).absolute().parents[2]
BINARIES = ("dotger-control", "dotger-worker", "dotger-hostd", "dotger-backup",
            "dotger-fleet", "dotger-agent", "dotger-bootcheck")
SHA256 = re.compile(r"[a-f0-9]{64}\Z")
ASSET = re.compile(r"/assets/[A-Za-z0-9][A-Za-z0-9._-]*\.(?:js|css)\Z")


class PayloadError(ValueError):
    pass


def require(condition, code):
    if not condition:
        raise PayloadError(code)


def _is_link(info):
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, "st_file_attributes", 0)
                                            & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400))


def _path(value):
    path = Path(value)
    require(".." not in path.parts, "PAYLOAD_PATH_TRAVERSAL")
    path = path.absolute()
    root = REPOSITORY_ROOT.absolute()
    require(path.is_relative_to(root) and path != root, "PAYLOAD_WORKSPACE_PATH_REQUIRED")
    return path


def _directory(path):
    for current in reversed((path, *path.parents)):
        info = current.lstat()
        require(stat.S_ISDIR(info.st_mode) and not _is_link(info), "PAYLOAD_DIRECTORY_LINK_OR_TYPE")


def _identity(info):
    # Python 3.12 Windows lstat exposes creation time through st_ctime while
    # fstat may expose last-write time. File ID/size/mtime plus content hashes
    # remain comparable; Unix additionally checks inode change time.
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns,
            info.st_ctime_ns if os.name != "nt" else None, info.st_mode, info.st_nlink)


def _open_regular(path, limit):
    _directory(path.parent)
    before = path.lstat()
    require(stat.S_ISREG(before.st_mode) and not _is_link(before) and before.st_nlink == 1,
            "PAYLOAD_REGULAR_SINGLE_LINK_FILE_REQUIRED")
    require(0 < before.st_size <= limit, "PAYLOAD_FILE_SIZE_LIMIT")
    descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0))
    stream = os.fdopen(descriptor, "rb")
    try:
        require(_identity(os.fstat(descriptor)) == _identity(before), "PAYLOAD_SOURCE_CHANGED")
    except BaseException:
        stream.close()
        raise
    return stream, before


def _read_regular(path, limit):
    stream, before = _open_regular(path, limit)
    with stream:
        raw = stream.read(limit + 1)
        require(len(raw) <= limit and _identity(os.fstat(stream.fileno())) == _identity(before)
                and _identity(path.lstat()) == _identity(before), "PAYLOAD_SOURCE_CHANGED")
    return raw, _identity(before)


def _hash_regular(path, limit):
    stream, before = _open_regular(path, limit)
    digest, prefix, count = hashlib.sha256(), b"", 0
    with stream:
        while block := stream.read(1 << 20):
            count += len(block)
            require(count <= limit, "PAYLOAD_FILE_SIZE_LIMIT")
            if not prefix:
                prefix = block[:64]
            digest.update(block)
        require(count == before.st_size and _identity(os.fstat(stream.fileno())) == _identity(before)
                and _identity(path.lstat()) == _identity(before), "PAYLOAD_SOURCE_CHANGED")
    return {"bytes": count, "sha256": digest.hexdigest(), "identity": _identity(before)}, prefix


def _json(raw):
    def pairs(items):
        result = {}
        for key, value in items:
            require(key not in result, "PAYLOAD_DUPLICATE_JSON_KEY")
            result[key] = value
        return result

    def constant(_):
        raise PayloadError("PAYLOAD_JSON_INVALID")

    try:
        return json.loads(raw, object_pairs_hook=pairs, parse_constant=constant)
    except (UnicodeError, json.JSONDecodeError, RecursionError) as error:
        raise PayloadError("PAYLOAD_JSON_INVALID") from error


def _elf(prefix, architecture="amd64"):
    require(architecture in ("amd64", "arm64"), "PAYLOAD_ARCHITECTURE_INVALID")
    require(len(prefix) == 64 and prefix[:7] == b"\x7fELF\x02\x01\x01"
            and struct.unpack_from("<H", prefix, 16)[0] in (2, 3)
            and struct.unpack_from("<H", prefix, 18)[0] == {"amd64": 62, "arm64": 183}[architecture]
            and struct.unpack_from("<I", prefix, 20)[0] == 1
            and struct.unpack_from("<H", prefix, 52)[0] == 64, "PAYLOAD_LINUX_" + architecture.upper() + "_ELF_REQUIRED")


class _EntryAssets(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.assets = set()

    def handle_starttag(self, tag, attrs):
        require(len({key for key, _ in attrs}) == len(attrs), "PAYLOAD_DUPLICATE_HTML_ATTRIBUTE")
        values = dict(attrs)
        references = [(key, value) for key, value in attrs if key in ("src", "href", "srcset")]
        if tag == "script":
            require(values.get("type") == "module" and "src" in values, "PAYLOAD_WEB_SCRIPT_POLICY")
        for key, value in references:
            require(isinstance(value, str) and ASSET.fullmatch(value), "PAYLOAD_WEB_ASSET_REFERENCE_INVALID")
            allowed = (tag == "script" and key == "src" and value.endswith(".js")) or (
                tag == "link" and key == "href" and (
                    (values.get("rel") == "stylesheet" and value.endswith(".css")) or
                    (values.get("rel") == "modulepreload" and value.endswith(".js"))))
            require(allowed, "PAYLOAD_WEB_ASSET_REFERENCE_INVALID")
            self.assets.add(value.removeprefix("/"))

    handle_startendtag = handle_starttag


def _fsync_directory(path):
    if os.name == "nt":
        return False  # Python's Windows stdlib does not expose directory FlushFileBuffers.
    descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0))
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)
    return True


def _copy_verified(source, destination, metadata, mode):
    stream, before = _open_regular(source, metadata["bytes"])
    digest, count = hashlib.sha256(), 0
    with stream, destination.open("xb") as target:
        require(_identity(before) == metadata["identity"], "PAYLOAD_SOURCE_CHANGED")
        while block := stream.read(1 << 20):
            count += len(block)
            require(count <= metadata["bytes"], "PAYLOAD_SOURCE_CHANGED")
            digest.update(block)
            target.write(block)
        require(count == metadata["bytes"] and digest.hexdigest() == metadata["sha256"]
                and _identity(os.fstat(stream.fileno())) == metadata["identity"]
                and _identity(source.lstat()) == metadata["identity"], "PAYLOAD_SOURCE_CHANGED")
        os.chmod(destination, mode)
        target.flush()
        os.fsync(target.fileno())


def _publish(staging, output):
    if os.name == "nt":
        # Windows rename refuses an existing destination, including an empty directory.
        os.rename(staging, output)
    elif sys.platform.startswith("linux"):
        # POSIX rename alone can replace an existing empty directory. Do not
        # silently weaken the no-replacement contract on concurrent publication.
        library = ctypes.CDLL(None, use_errno=True)
        rename = getattr(library, "renameat2", None)
        require(rename is not None, "PAYLOAD_ATOMIC_NOREPLACE_UNAVAILABLE")
        rename.argtypes = (ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint)
        rename.restype = ctypes.c_int
        if rename(-100, os.fsencode(staging), -100, os.fsencode(output), 1) != 0:
            code = ctypes.get_errno()
            raise OSError(code, os.strerror(code))
    else:
        raise PayloadError("PAYLOAD_ATOMIC_NOREPLACE_UNAVAILABLE")


def prepare_payload(release_dir, output, max_bytes=128 << 20, architecture="amd64", *, workspace_web=False):
    require(type(architecture) is str and architecture in ("amd64", "arm64"), "PAYLOAD_ARCHITECTURE_INVALID")
    require(type(max_bytes) is int and 0 < max_bytes <= 1 << 30, "PAYLOAD_TOTAL_SIZE_LIMIT_INVALID")
    release_dir, output = _path(release_dir), _path(output)
    _directory(release_dir)
    _directory(output.parent)
    require(not output.exists() and not output.is_symlink(), "PAYLOAD_OUTPUT_ALREADY_EXISTS")
    require(not output.is_relative_to(release_dir) and not release_dir.is_relative_to(output),
            "PAYLOAD_SOURCE_OUTPUT_OVERLAP")
    # The sibling web workspace is a fixed read-only input. Do not traverse the
    # System/apps junction or copy its dist tree into the release beforehand.
    web = REPOSITORY_ROOT.parent / "Apps/web/dist" if workspace_web else release_dir / "web"
    _directory(web)
    manifest_path = release_dir / "build-manifest.json"
    raw_manifest, manifest_identity = _read_regular(manifest_path, 1 << 20)
    manifest_sha = hashlib.sha256(raw_manifest).hexdigest()
    manifest = _json(raw_manifest)
    require(isinstance(manifest, dict) and set(manifest) == {"version", "builtAt", "artifacts"}
            and isinstance(manifest["version"], str) and isinstance(manifest["builtAt"], str)
            and isinstance(manifest["artifacts"], list) and 7 <= len(manifest["artifacts"]) <= 14,
            "PAYLOAD_BUILD_MANIFEST_INVALID")
    source_prefix = release_dir.relative_to(REPOSITORY_ROOT.absolute()).as_posix()
    selected, seen = {}, set()
    linux_platform = "linux-" + architecture
    platforms = ((linux_platform, ""), ("windows-amd64", ".exe")) if architecture == "amd64" else ((linux_platform, ""),)
    allowed = {source_prefix + "/bin/" + platform + "/" + name + suffix: (platform, name)
               for platform, suffix in platforms for name in BINARIES}
    for artifact in manifest["artifacts"]:
        require(isinstance(artifact, dict) and set(artifact) == {"path", "bytes", "sha256"}
                and isinstance(artifact["path"], str) and artifact["path"] in allowed
                and artifact["path"] not in seen and type(artifact["bytes"]) is int
                and 0 < artifact["bytes"] <= max_bytes and isinstance(artifact["sha256"], str)
                and SHA256.fullmatch(artifact["sha256"]), "PAYLOAD_BUILD_ARTIFACT_INVALID")
        seen.add(artifact["path"])
        platform, name = allowed[artifact["path"]]
        if platform == linux_platform:
            selected[name] = artifact
    require(set(selected) == set(BINARIES), "PAYLOAD_EXACT_LINUX_BINARY_SET_REQUIRED")
    sources = []
    total = 0
    for name in BINARIES:
        source = release_dir / ("bin/" + linux_platform) / name
        artifact = selected[name]
        # Manifest paths resolve only to this exact fixed source; no arbitrary
        # path, even another valid binary with matching bytes, is substituted.
        require(REPOSITORY_ROOT.absolute() / PurePosixPath(artifact["path"]) == source,
                "PAYLOAD_BUILD_SOURCE_PATH_MISMATCH")
        metadata, prefix = _hash_regular(source, min(artifact["bytes"], max_bytes))
        require(metadata["bytes"] == artifact["bytes"] and metadata["sha256"] == artifact["sha256"],
                "PAYLOAD_BUILD_SHA256_MISMATCH")
        _elf(prefix, architecture)
        total += metadata["bytes"]
        require(total <= max_bytes, "PAYLOAD_TOTAL_SIZE_LIMIT")
        sources.append((source, name, metadata, 0o755))
    index, identity = _read_regular(web / "index.html", 1 << 20)
    try:
        parser = _EntryAssets()
        parser.feed(index.decode("utf-8"))
        parser.close()
    except UnicodeError as error:
        raise PayloadError("PAYLOAD_WEB_UTF8_REQUIRED") from error
    require(any(name.endswith(".js") for name in parser.assets), "PAYLOAD_WEB_ENTRY_REQUIRED")
    sources.append((web / "index.html", "web/index.html",
                    {"bytes": len(index), "sha256": hashlib.sha256(index).hexdigest(), "identity": identity}, 0o644))
    total += len(index)
    for relative in sorted(parser.assets):
        source = web / relative
        metadata, _ = _hash_regular(source, min(max_bytes, 32 << 20))
        total += metadata["bytes"]
        require(total <= max_bytes, "PAYLOAD_TOTAL_SIZE_LIMIT")
        sources.append((source, "web/" + relative, metadata, 0o644))
    files = [{"path": relative, "bytes": metadata["bytes"], "sha256": metadata["sha256"],
              "mode": format(mode, "04o")} for _, relative, metadata, mode in sources]
    public_manifest = {"schemaVersion": 1, "format": "dotger-linux-runtime-payload-v1",
                       "architecture": linux_platform, "sourceReleaseDirectory": source_prefix,
                       "sourceBuildManifestSha256": manifest_sha, "payloadBytes": total, "files": files}
    public_raw = (json.dumps(public_manifest, sort_keys=True, separators=(",", ":")) + "\n").encode("utf-8")
    require(total + len(public_raw) <= max_bytes, "PAYLOAD_TOTAL_SIZE_LIMIT")
    staging = output.parent / (".payload-staging-" + uuid.uuid4().hex)
    staging.mkdir(mode=0o700)
    for source, relative, metadata, mode in sources:
        destination = staging / relative
        destination.parent.mkdir(mode=0o755, parents=True, exist_ok=True)
        _copy_verified(source, destination, metadata, mode)
    with (staging / "payload-manifest.json").open("xb") as target:
        target.write(public_raw)
        os.chmod(staging / "payload-manifest.json", 0o644)
        target.flush()
        os.fsync(target.fileno())
    after, after_identity = _read_regular(manifest_path, 1 << 20)
    require(after_identity == manifest_identity and hashlib.sha256(after).hexdigest() == manifest_sha,
            "PAYLOAD_BUILD_MANIFEST_CHANGED")
    directory_sync = True
    for directory in sorted((p for p in staging.rglob("*") if p.is_dir()), key=lambda p: len(p.parts), reverse=True):
        directory_sync = _fsync_directory(directory) and directory_sync
    directory_sync = _fsync_directory(staging) and directory_sync
    _directory(output.parent)
    _publish(staging, output)
    directory_sync = _fsync_directory(output.parent) and directory_sync
    return {"schemaVersion": 1, "state": "CLEAN_LINUX_PAYLOAD_PUBLISHED", "output": str(output),
            "sourceBuildManifestSha256": manifest_sha, "manifestSha256": hashlib.sha256(public_raw).hexdigest(),
            "fileCount": len(files) + 1, "payloadBytes": total, "totalBytes": total + len(public_raw),
            "directoryFsync": "completed" if directory_sync else "unsupported_windows_stdlib",
            "bootableOSImage": False}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--release-dir", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--max-bytes", type=int, default=128 << 20)
    parser.add_argument("--architecture", choices=("amd64", "arm64"), default="amd64")
    parser.add_argument("--workspace-web", action="store_true", help="use the sibling Apps/web/dist build")
    args = parser.parse_args()
    try:
        print(json.dumps(prepare_payload(args.release_dir, args.output, args.max_bytes, args.architecture,
                                         workspace_web=args.workspace_web), sort_keys=True))
    except (PayloadError, OSError) as error:
        code = str(error) if isinstance(error, PayloadError) else ("PAYLOAD_OUTPUT_ALREADY_EXISTS" if error.errno in (errno.EEXIST, errno.ENOTEMPTY) else "PAYLOAD_FILESYSTEM_OPERATION_FAILED")
        print(json.dumps({"state": "PAYLOAD_EXPORT_FAILED", "error": code}), file=sys.stderr)
        raise SystemExit(1)


if __name__ == "__main__":
    main()
