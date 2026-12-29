#!/usr/bin/env python3
"""Read-only live release admission and durable update-review journal.

No block writer, RAUC submission, maintenance mutation, arm or bless is exposed.
An authenticated plan is deliberately non-executable until a real device/RAUC
provenance provider and the remaining updater have been implemented.
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
from dataclasses import dataclass
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import time
import uuid

import dotger_image as image
import health

STATE = Path("/os-state")
POLICY = Path("/etc/dotger/boot-policy.json")
TRUST = Path("/etc/dotger/update-trust.json")
CERTIFICATE = Path("/etc/dotger/update-release.crt")
RELEASES = Path("/data/privileged/update/releases")
DATA_INTENT = Path("/data/.dotger-gate/migration.json")
PROFILE = "LIVE_ADMISSION_ONLY_NO_EXECUTION"
JOURNAL_FORMAT = "dotger-live-update-review-v1"
PLAN_FORMAT = "dotger-live-update-plan-v1"
LIMIT = 64 * 1024
PLAN_SECONDS = 300
_AUTHORITY = object()
require = image.require


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("ascii")


def digest(value):
    require(type(value) is str and re.fullmatch(r"[a-f0-9]{64}", value), "LIVE_UPDATE_DIGEST_REQUIRED")
    return value


def _root_linux():
    image.ensure_linux()
    require(os.geteuid() == 0, "LIVE_UPDATE_ROOT_REQUIRED")


def _directory(path):
    return image.private_directory(path, root_required=True)


def _file_metadata(info, *, private=False):
    require(stat.S_ISREG(info.st_mode) and info.st_uid == 0 and info.st_gid == 0
            and info.st_nlink == 1 and info.st_mode & 0o022 == 0
            and (not private or stat.S_IMODE(info.st_mode) == 0o600), "LIVE_UPDATE_UNTRUSTED_FILE")


def _unchanged_file(before, after, published):
    fields = ("st_dev", "st_ino", "st_size", "st_mtime_ns", "st_ctime_ns", "st_nlink")
    return all(getattr(before, key) == getattr(after, key) == getattr(published, key) for key in fields)


def _read(path, *, private=False):
    path = Path(path)
    _directory(path.parent)
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK)
    try:
        before = os.fstat(descriptor)
        _file_metadata(before, private=private)
        require(before.st_size <= LIMIT, "LIVE_UPDATE_METADATA_LIMIT")
        with os.fdopen(descriptor, "rb", closefd=False) as stream:
            raw = stream.read(LIMIT + 1)
        require(len(raw) <= LIMIT, "LIVE_UPDATE_METADATA_LIMIT")
        after = os.fstat(descriptor)
        published = path.lstat()
        _file_metadata(published, private=private)
        require(_unchanged_file(before, after, published), "LIVE_UPDATE_FILE_CHANGED")
        return image.oskit.strict_json(raw), hashlib.sha256(raw).hexdigest()
    finally:
        os.close(descriptor)


def _check_binary_file(path):
    """Reject special trust inputs before the existing crypto reader opens them."""
    _directory(path.parent)
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK)
    try:
        info = os.fstat(descriptor)
        _file_metadata(info)
        require(0 < info.st_size <= image.MAX_METADATA, "LIVE_UPDATE_TRUST_INPUT_LIMIT")
    finally:
        os.close(descriptor)


def _identifier(value, prefix):
    require(type(value) is str and re.fullmatch(prefix + r"_[a-f0-9]{32}", value), "LIVE_UPDATE_IDENTIFIER_REQUIRED")
    return value


def _guid(value):
    require(type(value) is str, "LIVE_UPDATE_BOOT_ID_REQUIRED")
    try:
        parsed = uuid.UUID(value)
    except ValueError:
        raise image.Rejected("LIVE_UPDATE_BOOT_ID_REQUIRED") from None
    require(str(parsed) == value and parsed.int != 0, "LIVE_UPDATE_BOOT_ID_REQUIRED")
    return value


def _no_pending():
    path = STATE / "pending-update.json"
    require(not path.exists() and not path.is_symlink(), "LIVE_UPDATE_PENDING_EXISTS")


def _observe_source():
    """Build facts from fixed root files and actual read-only kernel/API probes."""
    _root_linux()
    _no_pending()
    paths = (STATE / "current-release.json", POLICY, STATE / "migration.json", DATA_INTENT)
    values = [_read(path) for path in paths]
    current, policy, os_intent, data_intent = (value for value, _ in values)
    require(type(current) is dict and current.get("accepted") is True and current.get("slot") in ("A", "B")
            and type(current.get("releaseSequence")) is int and current["releaseSequence"] >= 1
            and type(current.get("dataEpoch")) is int and current["dataEpoch"] >= 1
            and type(current.get("minimumGate")) is int and current["minimumGate"] >= 2,
            "LIVE_UPDATE_ACCEPTED_GATE_V2_SOURCE_REQUIRED")
    image.name(current["release"])
    digest(current["rootHash"]); digest(current["ukiSha256"])
    require(type(policy) is dict and set(policy) == {"schemaVersion", "release", "epoch", "osIntent", "dataIntent", "requireSecureBoot"}
            and type(policy["schemaVersion"]) is int and policy["schemaVersion"] == 1
            and policy["osIntent"] == str(STATE / "migration.json") and policy["dataIntent"] == str(DATA_INTENT)
            and policy.get("release") == current["release"] and type(policy.get("epoch")) is int
            and policy["epoch"] == current["dataEpoch"]
            and type(policy.get("requireSecureBoot")) is bool, "LIVE_UPDATE_BOOT_POLICY_MISMATCH")
    require(type(os_intent) is dict and type(data_intent) is dict
            and image.gate_result(os_intent, data_intent, current["release"], current["dataEpoch"]) == "NORMAL_RUNTIME",
            "LIVE_UPDATE_SOURCE_DATA_GATE_BLOCKED")
    observed = health.probe(POLICY)
    require(type(observed) is dict and all(observed.get(k) == current[k] for k in ("slot", "release", "dataEpoch", "rootHash"))
            and type(observed.get("dataEpoch")) is int and observed.get("verityVerified") is True
            and observed.get("apparmorEnabled") is True and observed.get("dockerReady") is True
            and observed.get("controlReady") is True and observed.get("dataGate") == "NORMAL_RUNTIME"
            and type(observed.get("observedAt")) is int and 0 <= int(time.time()) - observed["observedAt"] < 30,
            "LIVE_UPDATE_ACTUAL_SOURCE_PROBE_MISMATCH")
    _guid(observed["bootId"])
    require(all(_read(path)[1] == saved[1] for path, saved in zip(paths, values)), "LIVE_UPDATE_SOURCE_CHANGED")
    _no_pending()
    return {**{key: current[key] for key in ("slot", "release", "releaseSequence", "dataEpoch", "minimumGate", "rootHash", "ukiSha256")},
            "bootId": observed["bootId"], "requireSecureBoot": policy["requireSecureBoot"],
            **dict(zip(("currentSha256", "policySha256", "osIntentSha256", "dataIntentSha256"), (v[1] for v in values)))}


@dataclass(frozen=True)
class ObservedPlan:
    """In-process admission authority; operator JSON is never accepted here."""
    value: dict
    _authority: object

    def __post_init__(self):
        require(self._authority is _AUTHORITY, "LIVE_UPDATE_OBSERVED_PLAN_REQUIRED")
        validate_plan(self.value)


def validate_plan(value):
    fields = {"schemaVersion", "format", "profile", "planId", "createdAt", "expiresAt", "source", "target",
              "executionEnabled", "targetDeviceVerified", "bundleAdmission", "planSha256"}
    require(type(value) is dict and set(value) == fields and type(value["schemaVersion"]) is int
            and value["schemaVersion"] == 1 and value["format"] == PLAN_FORMAT and value["profile"] == PROFILE,
            "LIVE_UPDATE_CLOSED_PLAN_REQUIRED")
    require(all(value[key] is False for key in ("executionEnabled", "targetDeviceVerified", "bundleAdmission")),
            "LIVE_UPDATE_EXECUTION_UNAVAILABLE")
    _identifier(value["planId"], "plan")
    require(type(value["createdAt"]) is int and value["createdAt"] > 0 and type(value["expiresAt"]) is int
            and value["expiresAt"] - value["createdAt"] == PLAN_SECONDS, "LIVE_UPDATE_PLAN_TIME_INVALID")
    source, target = value["source"], value["target"]
    source_fields = {"slot", "release", "releaseSequence", "dataEpoch", "minimumGate", "rootHash", "ukiSha256", "bootId",
                     "requireSecureBoot", "currentSha256", "policySha256", "osIntentSha256", "dataIntentSha256"}
    target_fields = {"slot", "release", "releaseSequence", "dataEpoch", "rootHash", "rootSha256", "ukiSha256",
                     "manifestSha256", "certificateSha256", "rollbackClass"}
    require(type(source) is dict and set(source) == source_fields and type(target) is dict and set(target) == target_fields,
            "LIVE_UPDATE_CLOSED_TUPLES_REQUIRED")
    require(source["slot"] in ("A", "B") and target["slot"] == ("B" if source["slot"] == "A" else "A")
            and type(source["requireSecureBoot"]) is bool and type(source["minimumGate"]) is int
            and source["minimumGate"] >= 2 and target["rollbackClass"] in ("R0", "R1"), "LIVE_UPDATE_TUPLE_POLICY_INVALID")
    for item in (source, target):
        image.name(item["release"])
        require(type(item["releaseSequence"]) is int and 1 <= item["releaseSequence"] <= 999999999999
                and type(item["dataEpoch"]) is int and item["dataEpoch"] >= 1, "LIVE_UPDATE_TUPLE_INTEGER_REQUIRED")
        for key, content in item.items():
            if key.endswith("Sha256") or key == "rootHash": digest(content)
    _guid(source["bootId"])
    require(target["releaseSequence"] > source["releaseSequence"] and target["dataEpoch"] == source["dataEpoch"],
            "LIVE_UPDATE_SOURCE_TARGET_PAIR_INVALID")
    body = {key: content for key, content in value.items() if key != "planSha256"}
    require(digest(value["planSha256"]) == hashlib.sha256(canonical(body)).hexdigest(), "LIVE_UPDATE_PLAN_HASH_MISMATCH")
    return value


def plan(release):
    """Read actual signed files/current host only; no target-device open."""
    _root_linux(); image.name(release)
    trust, trust_hash = _read(TRUST)
    require(type(trust) is dict and set(trust) == {"schemaVersion", "certificateSha256"}
            and type(trust["schemaVersion"]) is int and trust["schemaVersion"] == 1, "LIVE_UPDATE_TRUST_POLICY_REQUIRED")
    pin = digest(trust["certificateSha256"])
    directory = _directory(RELEASES / release)
    _check_binary_file(CERTIFICATE)
    _check_binary_file(directory / "release-manifest.p7s")
    before, before_hash = _read(directory / "release-manifest.json")
    manifest = image.verify_release(directory, CERTIFICATE, pin)
    require(manifest == before and _read(directory / "release-manifest.json")[1] == before_hash
            and _read(TRUST)[1] == trust_hash and manifest["release"] == release, "LIVE_UPDATE_ADMISSION_INPUT_CHANGED")
    source = _observe_source()
    require(manifest["releaseSequence"] > source["releaseSequence"] and manifest["dataEpoch"] == source["dataEpoch"]
            and type(manifest.get("minimumGate")) is int and manifest["minimumGate"] >= 2,
            "LIVE_UPDATE_NEW_SAME_EPOCH_GATE_V2_RELEASE_REQUIRED")
    rollback = manifest.get("rollback")
    require(type(rollback) is dict and set(rollback) == {"sourceReleases", "dataClass"}
            and rollback["dataClass"] in ("R0", "R1") and type(rollback["sourceReleases"]) is list
            and 1 <= len(rollback["sourceReleases"]) <= 128
            and all(type(item) is str for item in rollback["sourceReleases"])
            and source["release"] in rollback["sourceReleases"] and len(set(rollback["sourceReleases"])) == len(rollback["sourceReleases"]),
            "LIVE_UPDATE_AUTHENTICATED_ROUNDTRIP_REQUIRED")
    for item in rollback["sourceReleases"]: image.name(item)
    require(not source["requireSecureBoot"] or manifest["requireSecureBoot"] is True, "LIVE_UPDATE_SECURE_BOOT_DOWNGRADE_FORBIDDEN")
    slot = "B" if source["slot"] == "A" else "A"
    created = int(time.time())
    result = {"schemaVersion": 1, "format": PLAN_FORMAT, "profile": PROFILE, "planId": "plan_" + uuid.uuid4().hex,
              "createdAt": created, "expiresAt": created + PLAN_SECONDS, "source": source,
              "target": {"slot": slot, "release": release, "releaseSequence": manifest["releaseSequence"],
                         "dataEpoch": manifest["dataEpoch"], "rootHash": manifest["roots"]["os"]["rootHash"],
                         "rootSha256": manifest["roots"]["os"]["sha256"], "ukiSha256": manifest["ukis"][slot]["sha256"],
                         "manifestSha256": before_hash, "certificateSha256": pin, "rollbackClass": rollback["dataClass"]},
              "executionEnabled": False, "targetDeviceVerified": False, "bundleAdmission": False}
    result["planSha256"] = hashlib.sha256(canonical(result)).hexdigest()
    return ObservedPlan(result, _AUTHORITY)


@contextmanager
def _lock(directory):
    import fcntl
    descriptor = os.open(directory / ".live-review.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK, 0o600)
    try:
        _file_metadata(os.fstat(descriptor), private=True)
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield
    finally:
        os.close(descriptor)


def _seal(value):
    result = {key: item for key, item in value.items() if key != "recordSha256"}
    result["recordSha256"] = hashlib.sha256(canonical(result)).hexdigest()
    return result


def _validate_record(value):
    fields = {"schemaVersion", "format", "transactionId", "revision", "phase", "plan", "previousSha256", "updatedAt", "recordSha256"}
    require(type(value) is dict and set(value) == fields and type(value["schemaVersion"]) is int
            and value["schemaVersion"] == 1 and value["format"] == JOURNAL_FORMAT, "LIVE_UPDATE_CLOSED_JOURNAL_REQUIRED")
    _identifier(value["transactionId"], "update")
    validate_plan(value["plan"])
    require(type(value["revision"]) is int and value["revision"] >= 1 and type(value["updatedAt"]) is int
            and value["updatedAt"] >= value["plan"]["createdAt"], "LIVE_UPDATE_JOURNAL_VERSION_REQUIRED")
    require(value["phase"] in ("PLANNED", "CANCELLED", "RAUC_SUBMIT_INTENT", "SUBMIT_UNKNOWN", "NEEDS_ATTENTION"),
            "LIVE_UPDATE_UNPROVEN_COMPLETION_FORBIDDEN")
    require((value["revision"] == 1 and value["phase"] == "PLANNED" and value["previousSha256"] == "0" * 64)
            or (value["revision"] > 1 and digest(value["previousSha256"]) != "0" * 64), "LIVE_UPDATE_JOURNAL_CHAIN_REQUIRED")
    require(digest(value["recordSha256"]) == _seal(value)["recordSha256"], "LIVE_UPDATE_JOURNAL_HASH_MISMATCH")
    return value


class ReviewJournal:
    def __init__(self):
        _root_linux()
        self.directory = _directory(STATE / "update")
        self.path = self.directory / "live-review.json"

    def status(self):
        value, _ = _read(self.path, private=True)
        return _validate_record(value)

    def _publish(self, record, *, replace=False):
        _validate_record(record)
        raw = canonical(record) + b"\n"
        require(len(raw) <= LIMIT, "LIVE_UPDATE_METADATA_LIMIT")
        temporary = self.directory / (".live-review-" + uuid.uuid4().hex)
        descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
        try:
            with os.fdopen(descriptor, "wb") as stream:
                stream.write(raw); stream.flush(); os.fsync(stream.fileno())
            if replace:
                os.replace(temporary, self.path)
            else:
                os.link(temporary, self.path, follow_symlinks=False)
                temporary.unlink()
            image.sync_dir(self.directory)
        finally:
            if temporary.exists(): temporary.unlink()
        return record

    def create(self, observed):
        require(type(observed) is ObservedPlan and observed._authority is _AUTHORITY, "LIVE_UPDATE_OBSERVED_PLAN_REQUIRED")
        value = json.loads(canonical(observed.value))
        validate_plan(value)
        require(value["createdAt"] <= int(time.time()) < value["expiresAt"], "LIVE_UPDATE_PLAN_EXPIRED")
        with _lock(self.directory):
            return self._publish(_seal({"schemaVersion": 1, "format": JOURNAL_FORMAT, "transactionId": "update_" + uuid.uuid4().hex,
                        "revision": 1, "phase": "PLANNED", "plan": value, "previousSha256": "0" * 64, "updatedAt": int(time.time())}))

    def _change(self, expected_revision, expected_sha, phase, allowed):
        require(type(expected_revision) is int and expected_revision >= 1, "LIVE_UPDATE_EXPECTED_REVISION_REQUIRED")
        digest(expected_sha)
        with _lock(self.directory):
            previous = self.status()
            require(previous["revision"] == expected_revision and previous["recordSha256"] == expected_sha, "LIVE_UPDATE_CAS_CONFLICT")
            require(previous["phase"] in allowed, "LIVE_UPDATE_TRANSITION_FORBIDDEN")
            value = {**previous, "phase": phase, "revision": previous["revision"] + 1,
                     "previousSha256": previous["recordSha256"], "updatedAt": max(int(time.time()), previous["updatedAt"])}
            return self._publish(_seal(value), replace=True)

    def cancel(self, expected_revision, expected_sha):
        return self._change(expected_revision, expected_sha, "CANCELLED", {"PLANNED"})

    def preserve_interrupted_submission(self, expected_revision, expected_sha):
        """Conservative quarantine of a trusted on-disk intent; never resubmit."""
        return self._change(expected_revision, expected_sha, "SUBMIT_UNKNOWN", {"RAUC_SUBMIT_INTENT"})

    def reconcile(self):
        value = self.status()
        return {"schemaVersion": 1, "transactionId": value["transactionId"], "revision": value["revision"],
                "phase": value["phase"], "executionEnabled": False, "resubmitAllowed": False,
                "completionAccepted": False, "requiredObservation": "AUTHENTIC_RAUC_OPERATION_PROVIDER_UNAVAILABLE"
                if value["phase"] in ("RAUC_SUBMIT_INTENT", "SUBMIT_UNKNOWN") else "NONE"}


def submit(*_args, **_kwargs):
    raise image.Rejected("LIVE_UPDATE_EXECUTION_UNAVAILABLE_NO_RAUC_PROVIDER")


def accept_completion(*_args, **_kwargs):
    raise image.Rejected("LIVE_UPDATE_RAUC_PROVENANCE_PROVIDER_UNAVAILABLE")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    child = commands.add_parser("plan")
    child.add_argument("--release", required=True)
    child.add_argument("--record", action="store_true", help="Persist a new review only; no admission or execution")
    commands.add_parser("status")
    args = parser.parse_args()
    if args.command == "plan":
        observed = plan(args.release)
        result = ReviewJournal().create(observed) if args.record else observed.value
    else:
        result = ReviewJournal().reconcile()
    print(json.dumps(result, sort_keys=True))
    return 0


def entrypoint():
    try:
        return main()
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError, http.client.HTTPException):
        # Native crypto/health errors may contain paths or child stderr.
        print(json.dumps({"result": "REJECTED", "errorCode": "LIVE_UPDATE_ADMISSION_OR_JOURNAL_REJECTED",
                          "executionEnabled": False}), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(entrypoint())
