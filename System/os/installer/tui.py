#!/usr/bin/env python3
"""Keyboard-only ASCII console for the local installer broker."""
import argparse
from pathlib import Path
import json
import re
import socket
import sys
import time

GIB = 1 << 30
STALL_WARNING_SECONDS = 120
HEARTBEAT_SECONDS = 60
PHASE_NAMES = {
    "checking_source": "Authenticating the source and network settings",
    "checking_target": "Rechecking the selected disk",
    "writing": "Writing the disk",
    "syncing": "Flushing writes to the device",
    "readback": "Reading the disk back",
    "checking_layout": "Verifying the partition layout and receipt",
}
EXCLUSION_HELP = {
    "DISK_IN_USE": "Mounted, open, swap, RAID/LVM member or held by another device.",
    "AMBIGUOUS_DISK": "The disk and its partitions could not be identified safely.",
    "STABLE_ID_REQUIRED": "A readable serial or WWN is required.",
    "INCOMPLETE_OPEN_FD_OBSERVATION": "Could not rule out other processes using this disk.",
    "UNSUPPORTED_DISK_STATE": "Only writable, non-removable disks are eligible.",
    "UNSUPPORTED_TRANSPORT": "USB and external media are excluded.",
    "UNSUPPORTED_PROFILE_DEVICE": "Disk type or rotation does not match this installer.",
    "UNSUPPORTED_GEOMETRY": "Requires at least 64 GiB and 512 or 4096 byte sectors.",
    "STREAM_PHYSICAL_GEOMETRY_INVALID": "Requires an aligned SSD between 64 GiB and 1 TiB.",
    "STREAM_DEV_EXACT_64_GIB_REQUIRED": "The lab image requires exactly 64 GiB.",
}


def safe_text(value):
    """Bound terminal display only; never alter broker IDs or confirmation."""
    return "".join(character if 32 <= ord(character) < 127 else "?" for character in str(value)[:256])


def choose_number(prompt, maximum):
    """Reprompt before any mutation; EOF or zero is an explicit cancellation."""
    while True:
        try:
            value = input(prompt).strip()
        except (EOFError, KeyboardInterrupt):
            return 0
        if value.isascii() and value.isdecimal() and len(value) <= 9:
            number = int(value)
            if 0 <= number <= maximum:
                return number
        print("Enter a number from 0 to %d. No disk changes were requested." % maximum)


def network_settings(mac):
    # Use exactly the broker's schema/policy. This is form validation only;
    # root still validates the submitted value and observes the actual NIC.
    library = str(Path(__file__).resolve().parents[2] / "scripts/os-image")
    if library not in sys.path:
        sys.path.insert(0, library)
    import network
    while True:
        try:
            choice = input("Use IPv4 DHCP? [Y/n, 0 cancels]: ").strip().lower()
            if choice == "0":
                return None
            if choice not in ("", "y", "yes", "n", "no"):
                print("Choose Y, n, or 0.")
                continue
            settings = {"schemaVersion": 1, "mac": mac, "mode": "dhcp", "dns": []}
            if choice in ("n", "no"):
                settings.update(mode="static", address=input("IPv4 address/prefix: ").strip(),
                    gateway=input("Gateway (empty for local subnet only): ").strip() or None,
                    dns=[part.strip() for part in input("DNS IPv4 addresses, comma separated (optional): ").split(",") if part.strip()])
            return network.validate(settings)
        except ValueError as error:
            print("Network settings rejected: " + safe_text(str(error)))
            print("Correct the settings before preparing an image. No plan was submitted.")
        except (EOFError, KeyboardInterrupt):
            return None


def request(path, value):
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
        client.settimeout(3600)
        client.connect(path)
        client.sendall(json.dumps(value).encode() + b"\n")
        with client.makefile("rb") as stream:
            response = json.loads(stream.readline(65537))
    if response["error"]:
        raise RuntimeError(safe_text(response["error"]["message"]))
    return response["data"]


def show_inventory(inventory):
    for index, device in enumerate(inventory["devices"], 1):
        print("%d) %s | %.2f GiB | serial suffix %s | %s" % (
            index, safe_text(device["model"]), device["bytes"] / GIB,
            safe_text(device["serialSuffix"]), safe_text(device["transport"])))
        if device.get("stableId"):
            print("   Full device identity: " + safe_text(device["stableId"]))
        if "sectorBytes" in device:
            print("   Sector: %d bytes | Existing partitions: %d | Planned DATA: %.2f GiB" % (
                device["sectorBytes"], device["partitionCount"], device["dataPartitionBytes"] / GIB))
        if device.get("signatures"):
            print("   Existing filesystem signatures: " + safe_text(", ".join(device["signatures"])))
    for excluded in inventory.get("excludedDevices", []):
        reason = safe_text(excluded["reason"])
        print("Excluded %s: %s" % (safe_text(excluded["path"]), reason))
        if reason in EXCLUSION_HELP:
            print("   " + EXCLUSION_HELP[reason])
    if not inventory["devices"]:
        print("No eligible SSD. Required: internal SATA/NVMe SSD, 64 GiB to 1 TiB, not in use.")
    if "capacity" in inventory:
        capacity = inventory["capacity"]
        if capacity is None:
            print("Insufficient or unknown RAM / workspace reserve. Preparation blocked.")
            return False
        print("Available RAM: %.2f GiB | Installer workspace free: %.2f GiB" % (
            capacity["memAvailableBytes"] / GIB, capacity["filesystemAvailableBytes"] / GIB))
    return True


def confirm_plan(client, path, inventory, device, plan):
    if type(plan) is not dict:
        raise RuntimeError("INSTALLATION_PLAN_INVALID")
    plan_id = plan.get("planId")
    phrase = plan.get("confirmation")
    expires = plan.get("executeBefore")
    if (type(plan_id) is not str or not re.fullmatch(r"[A-Za-z0-9_-]{1,96}", plan_id)
            or type(phrase) is not str or not re.fullmatch(r"ERASE [A-F0-9]{6}", phrase)
            or (expires is not None and type(expires) is not int)
            or plan.get("destructiveScope", "ENTIRE_SELECTED_DISK") != "ENTIRE_SELECTED_DISK"
            or plan.get("backupVerified", False) is not False):
        raise RuntimeError("INSTALLATION_PLAN_INVALID")
    fields = ("model", "bytes", "serialSuffix")
    if "target-summary-v1" in inventory.get("capabilities", []):
        if (not re.fullmatch(r"plan_[a-f0-9]{32}", plan_id) or expires is None
                or "destructiveScope" not in plan or "backupVerified" not in plan):
            raise RuntimeError("INSTALLATION_PLAN_INVALID")
        fields += ("stableId", "sectorBytes", "partitionCount", "signatures", "transport", "dataPartitionBytes")
    for key in fields:
        if key not in plan or key not in device or plan[key] != device[key]:
            raise RuntimeError("INSTALLATION_TARGET_CHANGED")
    print("ENTIRE DISK WILL BE ERASED: %s | serial suffix %s | %.2f GiB" % (
        safe_text(device["model"]), safe_text(device["serialSuffix"]), device["bytes"] / GIB))
    if device.get("stableId"):
        print("Verify the full device identity again: " + safe_text(device["stableId"]))
    print("Backup has NOT been verified. Cancel now if any required data remains.")
    if expires is not None:
        print("Confirmation window: %d seconds remaining." % max(0, expires - int(time.time())))
    confirmation = ""
    if expires is None or time.time() < expires:
        try:
            confirmation = input("Type exactly '%s' to erase, or press Enter to cancel: " % phrase)
        except (EOFError, KeyboardInterrupt):
            print("Confirmation interrupted.")
    if expires is not None and time.time() >= expires:
        print("Confirmation expired. No erase was submitted.")
    elif confirmation == phrase:
        return confirmation
    if "cancel-prepared-plan" in inventory.get("capabilities", []):
        cancelled = client(path, {"operation": "cancel-plan", "planId": plan_id})
        if (cancelled != {"state": "cancelled", "planId": plan_id, "targetWritesStarted": False}
                or cancelled["targetWritesStarted"] is not False):
            raise RuntimeError("PREPARATION_CANCEL_UNVERIFIED")
        print("Preparation cancelled without a disk write. You may select another SSD or NIC from the menu.")
    return None


def progress_line(progress, size):
    if not isinstance(progress, dict):
        return None, "Waiting for a saved progress update", 0
    phase = progress.get("phase")
    done, total, idle = (progress.get(key) for key in ("completedBytes", "totalBytes", "unchangedSeconds"))
    if (type(phase) is not str or phase not in PHASE_NAMES
            or any(type(value) is not int or value < 0 for value in (done, total, idle))
            or total != (0 if phase == "checking_source" else size) or done > total):
        return None, "Waiting for a saved progress update", 0
    message = PHASE_NAMES[phase]
    percent = 0
    if phase in ("writing", "readback") and total:
        percent = done * 100 // total
        message += " | %.2f / %.2f GiB (%d%%)" % (done / GIB, total / GIB, percent)
    return (phase, percent // 5, idle >= STALL_WARNING_SECONDS), message, idle


def wait_for_result(client, path, plan_id, size):
    started = time.monotonic()
    previous, next_heartbeat = None, started
    print("Installation submitted. Do not resubmit or remove power.")
    while True:
        status = client(path, {"operation": "status", "planId": plan_id})
        if (type(status) is not dict or status.get("planId", plan_id) != plan_id
                or status.get("state") not in ("submitted", "needs_attention", "written_readback_verified")):
            raise RuntimeError("INSTALLATION_STATUS_INVALID")
        if status["state"] == "written_readback_verified":
            print(status["state"])
            print("Installation was written and read back successfully.")
            print("Shut down, remove the USB installer, then boot from the installed SSD.")
            print("Docker and management services start automatically. The console shows the HTTPS address.")
            print("Use that address from another PC to register the first owner with the local one-time code.")
            print("The initial code expires after 15 minutes. Press R on the SSD console to renew it before registration.")
            print("First boot health is checked separately. Keep the USB available for diagnosis.")
            return status["state"]
        # Keep polling every five seconds without scrolling four repeated lines
        # past the operator during a long authentication or disk flush.
        marker, message, idle = progress_line(status.get("progress"), size)
        now = time.monotonic()
        if marker != previous or now >= next_heartbeat or status["state"] == "needs_attention":
            elapsed = max(0, int(now - started))
            print("[%02d:%02d] %s" % (elapsed // 60, elapsed % 60, message))
            if idle >= STALL_WARNING_SECONDS and marker != previous:
                print("No progress update for %d seconds. This alone does not confirm a failure." % idle)
                print("The installer is checking status. Do not resubmit or remove power.")
            previous, next_heartbeat = marker, now + HEARTBEAT_SECONDS
        if status["state"] == "needs_attention":
            print(status["state"])
            print("Installation is NOT confirmed. Preserve the USB and saved status for review; do not retry erasing.")
            return status["state"]
        time.sleep(5)


def main(request_client=None):
    # A root-selected live profile may supply a bounded transport. CLI requests
    # cannot choose source mode, formatter arguments or retry policy.
    client = request if request_client is None else request_client
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--socket", default="/run/dotger-installer/installer.sock")
    arguments = parser.parse_args()
    print("Dotger OS installer: 1) Inspect disks  2) Fresh install  0) Exit")
    operation = choose_number("Selection: ", 2)
    if operation == 0:
        return
    inventory = client(arguments.socket, {"operation": "inventory"})
    devices = inventory["devices"]
    if not show_inventory(inventory) or operation == 1 or not devices:
        return
    index = choose_number("Dedicated SSD number (0 cancels): ", len(devices))
    if index == 0:
        return
    nics = inventory["nics"]
    if not nics:
        print("No eligible wired NIC. This installer requires a wired management interface.")
        print("No plan or disk write was requested.")
        return
    for number, nic in enumerate(nics, 1):
        print("%d) wired NIC %s | %s" % (number, safe_text(nic["name"]), safe_text(nic["mac"])))
    selected = choose_number("Management NIC number (0 cancels): ", len(nics))
    if selected == 0:
        return
    settings = network_settings(nics[selected - 1]["mac"])
    if settings is None:
        return
    device = devices[index - 1]
    print("Management: %s | %s | %s" % (safe_text(nics[selected - 1]["name"]), safe_text(settings["mac"]),
          safe_text(settings.get("address", "DHCP"))))
    if settings["mode"] == "static":
        print("Gateway: %s | DNS: %s" % (settings["gateway"] or "local subnet only", ", ".join(settings["dns"]) or "none"))
    print("Fresh install erases every partition, including Windows and OEM recovery data.")
    print("Dual boot, partition-only install and data-preserving reinstall are not supported.")
    print("Before changing firmware settings, retain any Windows BitLocker recovery key.")
    print("The complete %.2f GiB SSD will be written and read back (at least %.2f GiB disk I/O)." % (
        device["bytes"] / GIB, 2 * device["bytes"] / GIB))
    print("Preparing an authenticated image. No target write has started.")
    try:
        plan = client(arguments.socket, {"operation": "plan", "deviceId": device["id"], "network": settings})
    except RuntimeError as error:
        if str(error) not in ("CANDIDATE_EXPIRED", "MANAGEMENT_NIC_CHANGED"):
            raise
        print("Disk or NIC changed before preparation. Inspect the devices again from the menu.")
        print("No erase was submitted.")
        return
    confirmation = confirm_plan(client, arguments.socket, inventory, device, plan)
    if confirmation is None:
        return
    print("Installation plan: " + plan["planId"])
    client(arguments.socket, {"operation": "apply", "planId": plan["planId"], "confirmation": confirmation})
    return wait_for_result(client, arguments.socket, plan["planId"], device["bytes"])


if __name__ == "__main__":
    main()
