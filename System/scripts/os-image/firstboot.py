#!/usr/bin/env python3
"""Bless the first installed A trial only after locally observed host health."""
import json
from pathlib import Path
import os
import uuid

import dotger_image as image
import health


def accept(state=Path("/os-state"), esp=Path("/efi")):
    current = image.json_read(state / "current-release.json")
    if current.get("accepted") is True:
        return {"state": "ALREADY_ACCEPTED"}
    image.require(not (state / "pending-update.json").exists() and current["slot"] == "A", "FIRST_INSTALL_ONLY")
    initial = image.json_read(state / "migration.json")
    transaction = initial["transactionId"]
    receipt_path = state / "first-boot-health.json"
    # A prior boot's receipt is evidence of that boot only. Collect a complete
    # new stable window even when a power loss left a healthy old receipt.
    fresh = state / (".first-boot-health-" + uuid.uuid4().hex + ".json")
    receipt = health.collect(Path("/etc/dotger/boot-policy.json"), transaction, fresh)
    image.require(receipt["slot"] == "A" and receipt["release"] == current["release"]
                  and receipt["rootHash"] == current["rootHash"] and receipt["dataEpoch"] == current["dataEpoch"], "FIRST_BOOT_ROOT_MISMATCH")
    os.replace(fresh, receipt_path); image.sync_dir(state)
    with image.transaction_lock(state):
        entries = list((esp / "EFI/Linux").glob("dotger-os-%012d-a*.efi" % current["releaseSequence"]))
        image.require(len(entries) == 1 and image.sha(entries[0]) == current["ukiSha256"], "FIRST_BOOT_ENTRY_MISMATCH")
        blessed = entries[0].parent / image.entry_name(current["releaseSequence"], "A", blessed=True)
        if entries[0] != blessed:
            image.require(not blessed.exists(), "CONFLICTING_FIRST_BOOT_ENTRY")
            os.rename(entries[0], blessed); image.sync_dir(blessed.parent)
        current.update({"accepted": True, "bootId": receipt["bootId"]})
        image.atomic_json(state / "current-release.json", current, replace=True)
    return {"state": "FIRST_BOOT_HOST_ACCEPTED", "release": current["release"],
            "observations": receipt, "physicalHardwareAccepted": False}


if __name__ == "__main__":
    print(json.dumps(accept()))
