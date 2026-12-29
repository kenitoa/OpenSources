"""Bounded evidence intake and append-only journals; no device or firmware writes.

An independently pinned CMS witness authenticates observations, not hardware truth.
TPM/physical provenance remains the witness operator's responsibility.
"""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import tempfile
import uuid

ARTIFACT_BLOCK_BYTES = 64 * 1024


class Rejected(ValueError):
    pass


def require(value, code):
    if not value:
        raise Rejected(code)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode()


def _pairs(pairs):
    result = {}
    for key, value in pairs:
        require(key not in result, "DUPLICATE_JSON_KEY")
        result[key] = value
    return result


@contextmanager
def open_evidence(path, limit):
    """Read a bounded regular file to completion and check identity on exit."""
    path = Path(path).absolute()
    for component in (path, *path.parents):
        require(not component.is_symlink(), "SYMLINK_REJECTED")
    before = path.lstat()
    require(stat.S_ISREG(before.st_mode) and before.st_nlink == 1 and before.st_size <= limit,
            "EVIDENCE_FILE_INVALID")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    with os.fdopen(os.open(path, flags), "rb") as stream:
        opened = os.fstat(stream.fileno())
        require((before.st_dev, before.st_ino, before.st_size) == (opened.st_dev, opened.st_ino, opened.st_size)
                and opened.st_nlink == 1, "EVIDENCE_FILE_CHANGED")
        yield stream, before.st_size
        require(stream.tell() == before.st_size, "EVIDENCE_FILE_CHANGED")
    after = path.lstat()
    require(after.st_nlink == 1 and (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns) ==
            (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns), "EVIDENCE_FILE_CHANGED")


def read_file(path, limit=1024 * 1024):
    with open_evidence(path, limit) as (stream, size):
        return stream.read(size + 1)


def file_fingerprint(path, limit):
    with open_evidence(path, limit) as (stream, size):
        checksum = hashlib.sha256()
        for offset in range(0, size, ARTIFACT_BLOCK_BYTES):
            checksum.update(stream.read(min(ARTIFACT_BLOCK_BYTES, size - offset)))
        return {"bytes": size, "sha256": checksum.hexdigest()}


def read_json(path):
    return json.loads(read_file(path), object_pairs_hook=_pairs)


def utc(value):
    require(isinstance(value, str) and value.endswith("Z"), "UTC_TIMESTAMP_REQUIRED")
    result = datetime.fromisoformat(value[:-1] + "+00:00")
    require(result.utcoffset().total_seconds() == 0, "UTC_TIMESTAMP_REQUIRED")
    return result


def now():
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def sync_directory(path):
    if os.name != "nt":
        descriptor = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)


def write_new(path, data):
    """Publish fully fsynced bytes atomically, refusing replacement."""
    path = Path(path).absolute()
    require(all(not component.is_symlink() for component in path.parents), "OUTPUT_PARENT_SYMLINK_REJECTED")
    require(path.parent.is_dir() and not path.parent.is_symlink(), "OUTPUT_PARENT_INVALID")
    temporary = path.parent / (".pending-" + uuid.uuid4().hex)
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.link(temporary, path)  # Atomic create, never replace an existing event.
    finally:
        temporary.unlink(missing_ok=True)
    sync_directory(path.parent)


class Journal:
    def __init__(self, directory):
        self.directory = Path(directory).absolute()

    @contextmanager
    def locked(self, create=False):
        if create:
            self.directory.mkdir(mode=0o700)
        require(self.directory.is_dir() and not self.directory.is_symlink(), "JOURNAL_INVALID")
        require(all(not component.is_symlink() for component in self.directory.parents), "JOURNAL_PARENT_SYMLINK_REJECTED")
        if os.name != "nt":
            info = self.directory.stat()
            require(info.st_uid == os.getuid() and not stat.S_IMODE(info.st_mode) & 0o077,
                    "PRIVATE_JOURNAL_REQUIRED")
        lock = self.directory / ".lock"
        try:
            lock.mkdir(mode=0o700)
        except FileExistsError as error:
            raise Rejected("JOURNAL_LOCKED_NO_AUTOMATIC_STALE_LOCK_TAKEOVER") from error
        try:
            yield self
        finally:
            lock.rmdir()
            sync_directory(self.directory)

    def events(self):
        paths = sorted(self.directory.glob("*.json"))
        require(len(paths) <= 10000, "JOURNAL_BUDGET_EXCEEDED")
        previous, result = "0" * 64, []
        for number, path in enumerate(paths, 1):
            require(path.name == f"{number:06d}.json", "JOURNAL_SEQUENCE_INVALID")
            data = read_file(path)
            event = json.loads(data, object_pairs_hook=_pairs)
            require(set(event) == {"sequence", "previousSha256", "recordedAt", "event", "data"}
                    and event["sequence"] == number and event["previousSha256"] == previous,
                    "JOURNAL_CHAIN_INVALID")
            utc(event["recordedAt"])
            previous = digest(data)
            result.append(event)
        return result, previous

    def append(self, kind, data):
        events, previous = self.events()
        event = {"sequence": len(events) + 1, "previousSha256": previous,
                 "recordedAt": now(), "event": kind, "data": data}
        payload = canonical(event)
        require(len(payload) <= 1024 * 1024, "JOURNAL_EVENT_TOO_LARGE")
        write_new(self.directory / f"{len(events) + 1:06d}.json", payload)
        return digest(payload)


def artifact_path(directory, name):
    require(isinstance(name, str) and "\\" not in name and ":" not in name,
            "ARTIFACT_PATH_INVALID")
    relative = Path(name)
    require(not relative.is_absolute() and relative.parts and
            all(part not in (".", "..") for part in relative.parts), "ARTIFACT_PATH_INVALID")
    path = Path(directory) / relative
    require(path.resolve().is_relative_to(Path(directory).resolve()), "ARTIFACT_PATH_ESCAPE")
    return path


def verify_artifacts(receipt, directory):
    artifacts = receipt.get("artifacts")
    require(type(artifacts) is list and 1 <= len(artifacts) <= 128, "RAW_ARTIFACTS_REQUIRED")
    paths, total = set(), 0
    for item in artifacts:
        require(type(item) is dict and set(item) == {"path", "bytes", "sha256", "kind"},
                "ARTIFACT_SCHEMA_INVALID")
        require(item["path"] not in paths and isinstance(item["kind"], str) and item["kind"],
                "DUPLICATE_ARTIFACT")
        paths.add(item["path"])
        require(type(item["bytes"]) is int and 0 <= item["bytes"] <= 64 * 1024 * 1024,
                "ARTIFACT_DIGEST_MISMATCH")
        total += item["bytes"]
        require(total <= 512 * 1024 * 1024, "ARTIFACT_DIGEST_MISMATCH")
        fingerprint = file_fingerprint(artifact_path(directory, item["path"]), item["bytes"])
        require(fingerprint["bytes"] == item["bytes"] and fingerprint["sha256"] == item["sha256"],
                "ARTIFACT_DIGEST_MISMATCH")


def verify_receipt(path, signature, certificate, certificate_pin, *, kind, scope="physical",
                   openssl="openssl"):
    require(re.fullmatch(r"[a-f0-9]{64}", certificate_pin or ""), "INDEPENDENT_WITNESS_PIN_REQUIRED")
    payload, signature_bytes, certificate_bytes = read_file(path), read_file(signature), read_file(certificate)
    receipt = json.loads(payload, object_pairs_hook=_pairs)
    require(receipt.get("schemaVersion") == 1 and receipt.get("kind") == kind
            and receipt.get("scope") == scope and scope in ("physical", "vm", "wan"),
            "EVIDENCE_KIND_OR_SCOPE_MISMATCH")
    require(re.fullmatch(r"[a-f0-9]{32}", receipt.get("runId", "")), "RUN_ID_REQUIRED")
    observed = utc(receipt.get("observedAt"))
    require(observed <= datetime.now(timezone.utc), "FUTURE_OBSERVATION_REJECTED")
    verify_artifacts(receipt, Path(path).parent)
    with tempfile.TemporaryDirectory(prefix="dotger-witness-") as temporary:
        directory = Path(temporary)
        content, cms, cert, output = (directory / name for name in ("receipt.json", "receipt.cms", "witness.crt", "verified"))
        content.write_bytes(payload)
        cms.write_bytes(signature_bytes)
        cert.write_bytes(certificate_bytes)
        der = subprocess.run([openssl, "x509", "-in", str(cert), "-outform", "DER"],
                             check=True, capture_output=True, timeout=15).stdout
        require(digest(der) == certificate_pin, "WITNESS_CERTIFICATE_PIN_MISMATCH")
        subprocess.run([openssl, "cms", "-verify", "-binary", "-inform", "DER", "-in", str(cms),
                        "-content", str(content), "-nointern", "-certfile", str(cert), "-noverify", "-out", str(output)],
                       check=True, capture_output=True, timeout=30)
        require(output.read_bytes() == payload, "WITNESS_CONTENT_MISMATCH")
    receipt["_evidenceSha256"] = digest(payload)
    receipt["_witnessSha256"] = certificate_pin
    return receipt
