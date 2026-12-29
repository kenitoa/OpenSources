#!/usr/bin/env python3
"""Two-signature, exact-byte admission for an externally configured PKCS#11 HSM.

The tool never creates an operational key, accepts a file private key or writes
firmware variables. Hardware/provider acceptance still requires a real HSM test.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from types import SimpleNamespace
from urllib.parse import unquote

import secureboot as sb


def utc(value: str) -> datetime:
    if not isinstance(value, str) or not value.endswith("Z"):
        raise sb.PolicyError("approval timestamps must be UTC ending Z")
    return datetime.fromisoformat(value[:-1] + "+00:00")


def certificate_identity(path: Path) -> tuple[str, str]:
    der = subprocess.run(["openssl", "x509", "-in", str(path), "-outform", "DER"],
                         capture_output=True, check=True, timeout=10).stdout
    public = subprocess.run(["openssl", "x509", "-in", str(path), "-pubkey", "-noout"],
                            capture_output=True, check=True, timeout=10).stdout
    spki = subprocess.run(["openssl", "pkey", "-pubin", "-outform", "DER"], input=public,
                         capture_output=True, check=True, timeout=10).stdout
    return sb.sha(der), sb.sha(spki)


def validate_request(request: dict, *, image_sha: str, signer_sha: str, role: str,
                     profile: str, now: datetime) -> None:
    fields = {"schemaVersion", "requestId", "nonce", "role", "profile", "release", "unsignedFileSha256",
              "certificateSha256", "issuedAt", "expiresAt"}
    if set(request) != fields or request["schemaVersion"] != 1:
        raise sb.PolicyError("invalid signing request schema")
    if not re.fullmatch(r"[a-f0-9]{32}", request["requestId"]) or not re.fullmatch(r"[a-f0-9]{64}", request["nonce"]):
        raise sb.PolicyError("request ID and nonce must be unpredictable fixed hex values")
    if request["role"] != role or request["profile"] != profile or profile != "production":
        raise sb.PolicyError("signing role/profile mismatch")
    if request["unsignedFileSha256"] != image_sha or request["certificateSha256"] != signer_sha:
        raise sb.PolicyError("approved bytes or signer certificate mismatch")
    if not isinstance(request["release"], str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,95}", request["release"]):
        raise sb.PolicyError("invalid approved release")
    issued, expires = utc(request["issuedAt"]), utc(request["expiresAt"])
    if issued > now or expires <= now or not 0 < (expires - issued).total_seconds() <= 900:
        raise sb.PolicyError("approval is future, expired or longer than 15 minutes")


def validate_key_uri(uri: str, provider: str) -> None:
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", provider) or not uri.startswith("pkcs11:"):
        raise sb.PolicyError("only an explicitly named PKCS#11 provider is supported")
    decoded = unquote(uri).lower()
    if "?" in decoded or any(ord(ch) < 32 for ch in decoded) or any(value in decoded for value in ("pin-", "password", "secret")):
        raise sb.PolicyError("HSM URI may not contain PIN values or PIN sources")


def sync_directory(path: Path) -> None:
    descriptor = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def approve_and_sign(args) -> dict:
    # Freeze the request and PE once, so mutable upload/CAS paths cannot change
    # between approval verification and provider use.
    with tempfile.TemporaryDirectory(prefix="dotger-admission-") as temporary:
        frozen = SimpleNamespace(**vars(args))
        frozen.request = Path(temporary) / "request.json"
        request_bytes = args.request.read_bytes()
        if len(request_bytes) > 65536:
            raise sb.PolicyError("approval request exceeds 64 KiB")
        frozen.request.write_bytes(request_bytes)
        frozen.input = Path(temporary) / "unsigned.efi"
        if args.input.stat().st_size > 192 * 1024 * 1024:
            raise sb.PolicyError("EFI input exceeds 192 MiB")
        frozen.input.write_bytes(args.input.read_bytes())
        return _approve_and_sign(frozen)


def _approve_and_sign(args) -> dict:
    if sys.platform != "linux":
        raise sb.PolicyError("HSM signer requires the isolated Linux signing service")
    validate_key_uri(args.key_uri, args.provider)
    if len(args.approval_signature) != 2 or len(args.approver_certificate) != 2 or len(args.approver_sha256) != 2:
        raise sb.PolicyError("exactly two independently pinned approver signatures required")
    if args.output.exists() or args.output.is_symlink():
        raise sb.PolicyError("signing output must be a new file")
    if not args.output.parent.is_dir() or args.output.parent.is_symlink() or args.output.parent.stat().st_mode & 0o077:
        raise sb.PolicyError("signer output parent must be a private 0700 directory")
    if not args.journal.is_dir() or args.journal.is_symlink() or args.journal.stat().st_mode & 0o077:
        raise sb.PolicyError("signer journal must be a private 0700 directory")
    data = args.input.read_bytes()
    sb.pe_sections(data)
    # Fresh unsigned input prevents accidental signing of K0+K1 images.
    import struct
    optional = struct.unpack_from("<I", data, 0x3c)[0] + 24
    if struct.unpack_from("<II", data, optional + 112 + 4 * 8) != (0, 0):
        raise sb.PolicyError("provider only signs fresh unsigned input")
    request = sb.read_json(args.request)
    signer_sha, _ = certificate_identity(args.certificate)
    report = sb.read_json(args.build_report)
    if report.get("profile") != "production":
        raise sb.PolicyError("provider only accepts hardened production profile")
    sb.trusted_build(args.build_report, "production")
    validate_request(request, image_sha=sb.sha(data), signer_sha=signer_sha, role=args.role,
                     profile=report["profile"], now=datetime.now(timezone.utc))
    if args.role == "uki":
        result = sb.verify_uki(args.input, args.reference, args.build_report)
        if result["metadata"]["release"] != request["release"]:
            raise sb.PolicyError("approved release differs from UKI")
    else:
        if report.get("sourceArchiveSha256") != sb.read_json(sb.LOCK)["sha256"]:
            raise sb.PolicyError("stale hardened manager build")
        if data != args.reference.read_bytes() or sb.sha(data) != report.get("artifacts", {}).get("manager", {}).get("fileSha256"):
            raise sb.PolicyError("manager bytes differ from approved hardened build")
    approvers = []
    for signature, certificate, pin in zip(args.approval_signature, args.approver_certificate, args.approver_sha256):
        digest, identity = certificate_identity(certificate)
        if digest != pin:
            raise sb.PolicyError("approver certificate DER pin mismatch")
        sb.manifest_signature(SimpleNamespace(command="verify-manifest", manifest=args.request, signature=signature,
                                               certificate=certificate, certificate_sha256=pin))
        approvers.append(identity)
    if len(set(approvers)) != 2:
        raise sb.PolicyError("approver certificates must contain two different public keys")
    # Reserve both nonce and request ID before the HSM call. An interrupted or
    # failed call remains ambiguous; neither marker is automatically cleared.
    event = {"schemaVersion": 1, "state": "signing", "requestSha256": sb.sha(args.request.read_bytes()),
             "requestId": request["requestId"], "nonceSha256": sb.sha(request["nonce"].encode()),
             "unsignedFileSha256": sb.sha(data), "certificateSha256": signer_sha, "approverSpkiSha256": approvers}
    nonce_path = args.journal / ("nonce-" + event["nonceSha256"] + ".json")
    event_path = args.journal / ("request-" + request["requestId"] + ".json")
    sb.write_new(nonce_path, sb.canonical(event))
    sync_directory(args.journal)
    sb.write_new(event_path, sb.canonical(event))
    sync_directory(args.journal)
    with tempfile.TemporaryDirectory(prefix="dotger-sign-", dir=args.output.parent) as temporary:
        isolated = Path(temporary)
        unsigned = isolated / "unsigned.efi"
        unsigned.write_bytes(data)
        signed = isolated / "signed.efi"
        # PIN is supplied by the service's protected provider integration, never
        # CLI, key URI, stdout or a request-controlled environment field.
        sb.run([args.sign_tool, "sign", "--private-key-source=provider:" + args.provider,
                "--private-key=" + args.key_uri, "--certificate=" + str(args.certificate),
                "--output=" + str(signed), str(unsigned)])
        result = sb.verify_signature(signed, args.certificate)
        if sb.pe_sections(signed.read_bytes()) != sb.pe_sections(data) or sb.pe_execution_headers(signed.read_bytes()) != sb.pe_execution_headers(data):
            raise sb.PolicyError("signer changed executable content")
        sb.write_new(args.output, signed.read_bytes())
        sync_directory(args.output.parent)
    event.update({"state": "signed", **result, "productionAdmission": False})
    # Separate append-only completion record preserves the reserved event.
    sb.write_new(args.journal / ("complete-" + request["requestId"] + ".json"), sb.canonical(event))
    sync_directory(args.journal)
    return event


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("input", "output", "request", "certificate", "reference", "build-report", "journal"):
        parser.add_argument("--" + key, type=Path, required=True)
    parser.add_argument("--approval-signature", type=Path, action="append", required=True)
    parser.add_argument("--approver-certificate", type=Path, action="append", required=True)
    parser.add_argument("--approver-sha256", action="append", required=True)
    parser.add_argument("--role", choices=("manager", "uki"), required=True)
    parser.add_argument("--key-uri", required=True)
    parser.add_argument("--provider", default="pkcs11")
    parser.add_argument("--sign-tool", default="systemd-sbsign")
    try:
        print(json.dumps(approve_and_sign(parser.parse_args()), indent=2))
        return 0
    except (sb.PolicyError, OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
        print(f"signer: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
