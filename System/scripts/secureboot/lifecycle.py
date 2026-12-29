#!/usr/bin/env python3
"""Operator-assisted SB1 db lifecycle. Never calls SetVariable/efi-updatevar.

Only public DER certificates and exact removal requests are staged. Firmware UI
actions remain external; signed readback and cold-boot evidence advance state.
"""
from __future__ import annotations

import argparse
from collections import Counter
import copy
from datetime import datetime, timedelta, timezone
import importlib.util
import json
from pathlib import Path
import re
import subprocess
import sys
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "acceptance"))
import evidence as ev

ROLES = ("manager", "uki")
BOOT_PATHS = ("manager", "fallback", "A", "B", "R", "installer", "externalRecovery")
X509 = "a5c059a1-94e4-4aa7-87b5-ab155c2bf072"


def pin(value):
    ev.require(isinstance(value, str) and re.fullmatch(r"[a-f0-9]{64}", value), "SHA256_PIN_REQUIRED")
    return value


def identifier(value):
    ev.require(isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,95}", value), "IDENTIFIER_INVALID")
    return value


def keyset(value):
    ev.require(type(value) is dict and set(value) == set(ROLES), "ROLE_KEYSET_REQUIRED")
    for value_pin in value.values():
        pin(value_pin)
    ev.require(len(set(value.values())) == 2, "DISTINCT_ROLE_CERTIFICATES_REQUIRED")
    return value


def db_entries(inventory):
    return Counter((item["typeGuid"], entry["ownerGuid"], entry["payloadSha256"])
                   for item in inventory["variables"]["db"]["lists"] for entry in item["entries"])


def validate_inventory(inventory):
    ev.require(type(inventory) is dict and inventory.get("schemaVersion") == 1
               and inventory.get("status") in ("OBSERVED", "REVIEW_REQUIRED")
               and inventory.get("twoPassConsistent") is True
               and inventory.get("firmwareWrites") is False, "LIVE_INVENTORY_REQUIRED")
    variables = inventory.get("variables", {})
    ev.require(set(variables) == {"PK", "KEK", "db", "dbx", "SecureBoot", "SetupMode"}, "SIX_VARIABLES_REQUIRED")
    ev.require(variables["SecureBoot"].get("value") == 1 and variables["SetupMode"].get("value") == 0,
               "SECURE_BOOT_ENFORCING_REQUIRED")
    for name in ("PK", "KEK", "db", "dbx"):
        variable = variables[name]
        pin(variable.get("rawSha256"))
        ev.require(type(variable.get("lists")) is list and type(variable.get("attributes")) is int,
                   "PARSED_PUBLIC_DATABASE_REQUIRED")
        for item in variable["lists"]:
            pin(item.get("sha256"))
            pin(item.get("headerSha256"))
            ev.require(type(item.get("headerBytes")) is int and item["headerBytes"] >= 0,
                       "SIGNATURE_LIST_HEADER_REQUIRED")
            if item["typeGuid"] == X509:
                ev.require(item["headerBytes"] == 0 and item["headerSha256"] == ev.digest(b""),
                           "X509_EMPTY_HEADER_REQUIRED")
            for entry in item["entries"]:
                pin(entry["payloadSha256"])
    ev.require(variables["PK"]["lists"] and variables["KEK"]["lists"], "OEM_OWNERSHIP_REQUIRED")
    return inventory


def contains(inventory, keys):
    present = {item[2] for item in db_entries(inventory) if item[0] == X509}
    return set(keys.values()).issubset(present)


def compare_inventory(before, after, *, add=None, remove=None):
    validate_inventory(before)
    validate_inventory(after)
    for name in ("PK", "KEK", "dbx"):
        ev.require(before["variables"][name]["rawSha256"] == after["variables"][name]["rawSha256"],
                   "OEM_TRUST_CHANGED_" + name)
    ev.require(before["variables"]["db"]["attributes"] == after["variables"]["db"]["attributes"],
               "DB_ATTRIBUTES_CHANGED")
    # Unknown OEM list headers can carry semantics beyond their entry payloads.
    # Preserve every non-X509 list byte-for-byte, including empty lists; only
    # the explicitly staged X509 certificates may be added or retired.
    opaque = lambda inventory: Counter((item["typeGuid"], item["sha256"])
                                      for item in inventory["variables"]["db"]["lists"]
                                      if item["typeGuid"] != X509)
    ev.require(opaque(before) == opaque(after), "OEM_OPAQUE_DB_LIST_CHANGED")
    old, new = db_entries(before), db_entries(after)
    if add:
        added = new - old
        ev.require(not (old - new) and len(added) == len(add)
                   and all(count == 1 and entry[0] == X509 for entry, count in added.items())
                   and {entry[2] for entry in added} == set(add.values()), "APPEND_ONLY_EXACT_KEYSET_REQUIRED")
    else:
        removed = {entry: count for entry, count in old.items() if entry[0] == X509 and entry[2] in set(remove.values())}
        ev.require(set(entry[2] for entry in removed) == set(remove.values()), "OLD_KEY_DEPENDENCY_NOT_OBSERVED")
        ev.require(new == old - Counter(removed), "EXACT_OLD_CERTIFICATE_REMOVAL_REQUIRED")


def current(journal):
    events, head = journal.events()
    ev.require(events and events[0]["event"] == "created", "COHORT_NOT_INITIALIZED")
    state = copy.deepcopy(events[-1]["data"]["state"])
    return state, head


def record(journal, operation, state, proof=None):
    return journal.append(operation, {"state": state, "evidenceSha256": proof})


def init(journal, cohort, devices, witness_pin, active=None):
    identifier(cohort)
    ev.require(1 <= len(devices) <= 32 and len(devices) == len(set(devices)), "BOUNDED_DISTINCT_COHORT_REQUIRED")
    for device in devices:
        identifier(device)
    pin(witness_pin)
    if active is not None:
        keyset(active)
    state = {"schemaVersion": 1, "cohortId": cohort, "devices": devices, "witnessSha256": witness_pin,
             "activeSigners": active, "candidateSigners": None, "inventories": {}, "inventoryTimes": {},
             "bootEvidence": {}, "recoveryEvidence": {}, "usedRuns": [], "pending": None,
             "phase": "baseline_pending", "firmwareWrites": False, "productionAdmission": False}
    with journal.locked(create=True):
        record(journal, "created", state)
    return state


def accept_receipt(state, receipt, kind):
    ev.require(receipt.get("kind") == kind and receipt.get("scope") == "physical"
               and receipt.get("_witnessSha256") == state["witnessSha256"], "PINNED_PHYSICAL_WITNESS_REQUIRED")
    device = receipt.get("deviceId")
    ev.require(device in state["devices"] and receipt.get("runId") not in state["usedRuns"], "UNKNOWN_DEVICE_OR_REPLAY")
    observed = ev.utc(receipt["observedAt"])
    ev.require(observed <= datetime.now(timezone.utc)
               and (datetime.now(timezone.utc) - observed).total_seconds() <= 86400,
               "FRESH_OBSERVATION_REQUIRED")
    state["usedRuns"].append(receipt["runId"])
    return device


def observe_inventory(state, receipt, phase):
    device = accept_receipt(state, receipt, "firmware-inventory")
    ev.require(receipt.get("source") == "linux-efivarfs-v1", "LIVE_COLLECTOR_REQUIRED")
    inventory = validate_inventory(receipt.get("inventory"))
    if phase == "baseline":
        ev.require(state["phase"] == "baseline_pending" and device not in state["inventories"], "BASELINE_STATE_INVALID")
        if state["activeSigners"]:
            ev.require(contains(inventory, state["activeSigners"]), "ACTIVE_SIGNERS_NOT_IN_DB")
        state["inventories"][device] = inventory
        if set(state["inventories"]) == set(state["devices"]):
            state["phase"] = "active" if state["activeSigners"] else "unregistered"
    else:
        pending = state["pending"]
        ev.require(pending and pending["approved"] and pending["operation"] == phase
                   and device not in pending["observed"], "APPROVED_OPERATION_REQUIRED")
        ev.require(ev.utc(receipt["observedAt"]) > ev.utc(pending["approvedAt"]), "READBACK_MUST_FOLLOW_APPROVAL")
        compare_inventory(state["inventories"][device], inventory,
                          add=pending["keys"] if phase == "add" else None,
                          remove=state["activeSigners"] if phase == "retire" else None)
        state["inventories"][device] = inventory
        pending["observed"].append(device)
        if set(pending["observed"]) == set(state["devices"]):
            state["phase"] = "trust_added" if phase == "add" else "retired_pending_validation"
            state["candidateSigners"] = pending["keys"]
            state["pending"] = None
            state["bootEvidence"] = {}
    state["inventoryTimes"][device] = receipt["observedAt"]


def stage(journal, state, head, operation, certificate_paths=None, openssl="openssl"):
    ev.require(state["pending"] is None, "OPERATION_ALREADY_PENDING")
    if operation == "add":
        ev.require(state["phase"] in ("unregistered", "active"), "ADD_STATE_INVALID")
        public, identities = {}, []
        for role in ROLES:
            payload = ev.read_file(certificate_paths[role], 65536)
            # DER only, parsed by OpenSSL: arbitrary files/private keys are rejected.
            result = subprocess.run([openssl, "x509", "-inform", "DER", "-outform", "DER"],
                                    input=payload, capture_output=True, check=True, timeout=15)
            ev.require(result.stdout == payload, "EXACT_DER_CERTIFICATE_REQUIRED")
            pubkey = subprocess.run([openssl, "x509", "-inform", "DER", "-pubkey", "-noout"],
                                    input=payload, capture_output=True, check=True, timeout=15).stdout
            identities.append(ev.digest(pubkey))
            public[role] = payload
        ev.require(len(set(identities)) == 2, "DISTINCT_ROLE_PUBLIC_KEYS_REQUIRED")
        keys = keyset({role: ev.digest(value) for role, value in public.items()})
        for inventory in state["inventories"].values():
            ev.require(not set(keys.values()).intersection(entry[2] for entry in db_entries(inventory)), "NEW_CERTIFICATES_REQUIRED")
    else:
        ev.require(state["phase"] == "candidate_validated" and state["activeSigners"]
                   and set(state["bootEvidence"]) == set(state["devices"]), "K1_ALL_PATHS_VALIDATION_REQUIRED")
        keys, public = state["candidateSigners"], {}
    identifier_stage = uuid.uuid4().hex
    directory = journal.directory / "stages" / identifier_stage
    directory.mkdir(parents=True, mode=0o700)
    for role, payload in public.items():
        ev.write_new(directory / (role + ".cer"), payload)
    manifest = {"schemaVersion": 1, "cohortId": state["cohortId"], "devices": state["devices"],
                "operation": operation, "journalHeadSha256": head, "keys": keys,
                "removeKeys": state["activeSigners"] if operation == "retire" else None,
                "inventorySha256": {device: ev.digest(ev.canonical(value)) for device, value in state["inventories"].items()},
                "createdAt": ev.now(), "expiresAt": (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat().replace("+00:00", "Z"),
                "method": "firmware-ui-append-db" if operation == "add" else "firmware-ui-remove-exact-dotger-certificates",
                "firmwareWrites": False, "preserve": ["PK", "KEK", "dbx", "unrelated-db-entries"]}
    payload = ev.canonical(manifest)
    ev.write_new(directory / "operation.json", payload)
    state["pending"] = {"operation": operation, "stageId": identifier_stage, "stageSha256": ev.digest(payload),
                        "keys": keys, "approved": False, "observed": []}
    return {"stageSha256": ev.digest(payload), "review": str(directory / "operation.json")}


def approve(journal, state, approved_sha):
    pending = state["pending"]
    ev.require(pending and not pending["approved"] and pending["stageSha256"] == approved_sha,
               "EXACT_STAGE_APPROVAL_REQUIRED")
    directory = journal.directory / "stages" / pending["stageId"]
    payload = ev.read_file(directory / "operation.json")
    ev.require(ev.digest(payload) == approved_sha, "STAGED_MANIFEST_CHANGED")
    manifest = json.loads(payload)
    ev.require(ev.utc(manifest["expiresAt"]) > datetime.now(timezone.utc), "STAGE_APPROVAL_EXPIRED")
    if pending["operation"] == "add":
        for role, expected in pending["keys"].items():
            ev.require(ev.digest(ev.read_file(directory / (role + ".cer"))) == expected, "STAGED_CERTIFICATE_CHANGED")
    pending["approved"], pending["approvedAt"] = True, ev.now()
    return {"operatorDirectory": str(directory), "firmwareWrites": False,
            "next": "Perform only the reviewed OEM firmware UI operation, then capture signed readback."}


def cancel_stage(state, approved_sha):
    pending = state["pending"]
    ev.require(pending and not pending["approved"] and pending["stageSha256"] == approved_sha,
               "ONLY_EXACT_UNAPPROVED_STAGE_CAN_BE_CANCELLED")
    state["pending"] = None
    return {"cancelledStageSha256": approved_sha, "firmwareWrites": False}


def observe_boot(state, receipt):
    device = accept_receipt(state, receipt, "secureboot-boot-validation")
    ev.require(state["phase"] in ("trust_added", "candidate_validated", "retired_pending_validation"), "BOOT_STATE_INVALID")
    ev.require(device not in state["bootEvidence"] and ev.utc(receipt["observedAt"]) > ev.utc(state["inventoryTimes"][device]),
               "FRESH_COLD_BOOT_AFTER_READBACK_REQUIRED")
    ev.require(receipt.get("coldBoot") is True and receipt.get("secureBoot") == 1 and receipt.get("setupMode") == 0,
               "ENFORCING_COLD_BOOT_REQUIRED")
    records = receipt.get("paths", {})
    ev.require({"bootlog", "signature-verification"}.issubset(item["kind"] for item in receipt.get("artifacts", [])),
               "RAW_BOOT_AND_SIGNATURE_LOGS_REQUIRED")
    ev.require(set(records) == set(BOOT_PATHS), "ALL_BOOT_AND_RECOVERY_PATHS_REQUIRED")
    for path, value in records.items():
        role = "manager" if path in ("manager", "fallback") else "uki"
        ev.require(value.get("success") is True and value.get("signatureCount") == 1
                   and value.get("verificationSource") == "sbverify-exact-certificate"
                   and value.get("signerSha256") == state["candidateSigners"][role]
                   and re.fullmatch(r"[a-f0-9-]{36}", value.get("bootId", "")), "K1_ONLY_BOOT_PATH_REQUIRED")
        pin(value.get("fileSha256"))
    negative = receipt.get("negativeTests", {})
    ev.require(negative.get("unsignedDenied") is True and negative.get("unknownKeyDenied") is True,
               "NEGATIVE_BOOT_EVIDENCE_REQUIRED")
    retiring = state["phase"] == "retired_pending_validation"
    if retiring:
        ev.require(negative.get("oldKeyDenied") is True, "K0_REJECTION_REQUIRED")
    state["bootEvidence"][device] = receipt["_evidenceSha256"]
    if set(state["bootEvidence"]) == set(state["devices"]):
        if retiring or state["activeSigners"] is None:
            state["activeSigners"] = state["candidateSigners"]
            state["candidateSigners"] = None
            state["phase"] = "active"
            state["recoveryEvidence"] = {}
        else:
            state["phase"] = "candidate_validated"


def observe_recovery(state, receipt):
    device = accept_receipt(state, receipt, "secureboot-recovery-drill")
    ev.require(state["phase"] == "active" and receipt.get("activeSigners") == state["activeSigners"], "ACTIVE_KEYSET_RECOVERY_REQUIRED")
    ev.require({"bootlog", "incident-audit"}.issubset(item["kind"] for item in receipt.get("artifacts", [])),
               "RAW_RECOVERY_AND_INCIDENT_LOGS_REQUIRED")
    required = ("externalRecoveryBooted", "internalRecoveryBooted", "dataPreserved", "signingIssuancePaused",
                "compromisedCredentialsRotated", "approvalJournalReconciled")
    ev.require(all(receipt.get(field) is True for field in required), "INCOMPLETE_INCIDENT_RECOVERY_DRILL")
    ev.require(ev.utc(receipt["observedAt"]) > ev.utc(state["inventoryTimes"][device]), "RECOVERY_MUST_FOLLOW_READBACK")
    state["recoveryEvidence"][device] = receipt["_evidenceSha256"]


def capture(args):
    spec = importlib.util.spec_from_file_location("dotger_firmware_inventory", Path(__file__).parents[1] / "firmware-inventory/inventory.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    inventory = module.live_inventory()
    validate_inventory(inventory)
    args.output.mkdir(mode=0o700)
    payload = ev.canonical(inventory)
    ev.write_new(args.output / "inventory.json", payload)
    receipt = {"schemaVersion": 1, "kind": "firmware-inventory", "scope": args.scope,
               "deviceId": identifier(args.device), "runId": uuid.uuid4().hex, "observedAt": ev.now(),
               "source": "linux-efivarfs-v1", "inventory": inventory,
               "artifacts": [{"path": "inventory.json", "bytes": len(payload), "sha256": ev.digest(payload), "kind": "firmware-inventory"}]}
    ev.write_new(args.output / "receipt.json", ev.canonical(receipt))
    return {"receipt": str(args.output / "receipt.json"), "witnessSignatureRequired": True, "firmwareWrites": False}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("init", "capture", "baseline", "stage-add", "stage-retire", "approve", "cancel-stage", "observe-add", "observe-retire", "observe-boot", "observe-recovery", "status"))
    parser.add_argument("--journal", type=Path)
    parser.add_argument("--cohort")
    parser.add_argument("--devices", help="Comma-separated immutable device aliases")
    parser.add_argument("--current-manager-pin")
    parser.add_argument("--current-uki-pin")
    parser.add_argument("--manager-certificate", type=Path)
    parser.add_argument("--uki-certificate", type=Path)
    parser.add_argument("--approve-stage-sha256")
    parser.add_argument("--receipt", type=Path)
    parser.add_argument("--signature", type=Path)
    parser.add_argument("--witness-certificate", type=Path)
    parser.add_argument("--witness-pin")
    parser.add_argument("--openssl", default="openssl")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--device")
    parser.add_argument("--scope", choices=("physical", "vm"))
    args = parser.parse_args()
    try:
        if args.command == "capture":
            ev.require(args.output is not None and args.scope is not None, "CAPTURE_OUTPUT_AND_SCOPE_REQUIRED")
            result = capture(args)
        else:
            ev.require(args.journal is not None, "JOURNAL_REQUIRED")
            journal = ev.Journal(args.journal)
            if args.command == "init":
                active = None if args.current_manager_pin is None and args.current_uki_pin is None else keyset({"manager": args.current_manager_pin, "uki": args.current_uki_pin})
                result = init(journal, args.cohort, (args.devices or "").split(","), args.witness_pin, active)
            else:
                with journal.locked():
                    state, head = current(journal)
                    if args.command == "status":
                        result = {"state": state, "journalHeadSha256": head,
                                  "operationalEvidenceComplete": state["phase"] == "active"
                                  and set(state["bootEvidence"]) == set(state["devices"])
                                  and set(state["recoveryEvidence"]) == set(state["devices"]),
                                  "productionAdmission": False}
                    else:
                        proof = None
                        if args.command.startswith("stage-"):
                            result = stage(journal, state, head, args.command[6:],
                                           {"manager": args.manager_certificate, "uki": args.uki_certificate}, args.openssl)
                        elif args.command == "approve":
                            result = approve(journal, state, args.approve_stage_sha256)
                        elif args.command == "cancel-stage":
                            result = cancel_stage(state, args.approve_stage_sha256)
                        else:
                            kind = "firmware-inventory" if args.command in ("baseline", "observe-add", "observe-retire") else (
                                "secureboot-boot-validation" if args.command == "observe-boot" else "secureboot-recovery-drill")
                            ev.require(all((args.receipt, args.signature, args.witness_certificate, args.witness_pin)), "SIGNED_WITNESS_RECEIPT_REQUIRED")
                            receipt = ev.verify_receipt(args.receipt, args.signature, args.witness_certificate, args.witness_pin,
                                                        kind=kind, openssl=args.openssl)
                            proof = receipt["_evidenceSha256"]
                            if kind == "firmware-inventory":
                                files = [item for item in receipt["artifacts"] if item["kind"] == "firmware-inventory"]
                                ev.require(len(files) == 1 and ev.read_json(ev.artifact_path(args.receipt.parent, files[0]["path"])) == receipt["inventory"],
                                           "INVENTORY_ARTIFACT_BINDING_MISMATCH")
                                observe_inventory(state, receipt, "baseline" if args.command == "baseline" else args.command[8:])
                            elif kind == "secureboot-boot-validation":
                                observe_boot(state, receipt)
                            else:
                                observe_recovery(state, receipt)
                            result = {"phase": state["phase"], "deviceId": receipt["deviceId"], "firmwareWrites": False}
                        result["journalHeadSha256"] = record(journal, args.command, state, proof)
        print(json.dumps(result, sort_keys=True))
        return 0
    except (ev.Rejected, OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as error:
        # Raw command stderr/certificates/PINs never cross this boundary.
        print(json.dumps({"error": str(error) if isinstance(error, ev.Rejected) else type(error).__name__, "firmwareWrites": False}))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
