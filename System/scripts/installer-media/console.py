#!/usr/bin/env python3
"""Keyboard console for an explicitly selected development media profile."""
import argparse
import importlib.util
import json
from pathlib import Path
import re
import socket
import sys

ROOT = Path(__file__).resolve().parents[2]
STREAM_PROFILE = "development-virtio-write-stream-v1"
PHYSICAL_STREAM_PROFILE = "development-physical-ssd-stream-v1"
STREAM_PROFILES = (STREAM_PROFILE, PHYSICAL_STREAM_PROFILE)
STREAM_PLAN_TIMEOUT_SECONDS = 7200
COMPLETED_SESSION_EXIT = 78


class StreamOutcomeUnknown(RuntimeError):
    """The request may have reached the broker; never resend mutations."""
    def __init__(self, operation=None, plan_id=None):
        super().__init__("STREAM_OPERATION_OUTCOME_UNKNOWN")
        self.operation = operation if operation in ("plan", "apply", "status", "inventory", "poweroff", "cancel-plan") else "unknown"
        self.plan_id = plan_id if operation in ("apply", "status") and type(plan_id) is str and re.fullmatch(r"plan_[a-f0-9]{32}", plan_id) else None


def stream_request(path, value):
    operation = value.get("operation")
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
            client.settimeout(15)
            client.connect(path)
            client.settimeout(STREAM_PLAN_TIMEOUT_SECONDS if operation == "plan" else 15)
            client.sendall(json.dumps(value).encode() + b"\n")
            with client.makefile("rb") as stream:
                raw = stream.readline(65537)
        if not raw.endswith(b"\n") or len(raw) > 65536:
            raise ValueError("STREAM_RESPONSE_INVALID")
        response = json.loads(raw)
        if type(response) is not dict or set(response) != {"data", "error"}:
            raise ValueError("STREAM_RESPONSE_INVALID")
    except (OSError, ValueError, KeyError, TypeError, KeyboardInterrupt):
        # A partial send or lost reply is not evidence that formatting/writing
        # never started. No retry loop or new plan is hidden in this client.
        raise StreamOutcomeUnknown(operation, value.get("planId")) from None
    if response["error"] is not None:
        message = response["error"].get("message") if type(response["error"]) is dict else None
        code = message if type(message) is str and re.fullmatch(r"[A-Z][A-Z0-9_]{0,95}", message) else "STREAM_REQUEST_REJECTED"
        raise RuntimeError(code)
    if type(response["data"]) is not dict:
        raise StreamOutcomeUnknown(operation, value.get("planId"))
    return response["data"]


def inspect_existing_status(socket_path, plan_id):
    """One explicit read of the known apply plan, never a replacement mutation."""
    if input("Type STATUS to read this plan's saved status, or Enter to keep it for review: ").strip() != "STATUS":
        return
    try:
        value = stream_request(socket_path, {"operation": "status", "planId": plan_id})
        state = value.get("state")
        if (value.get("planId", plan_id) != plan_id
                or state not in ("submitted", "needs_attention", "written_readback_verified")):
            raise RuntimeError("STREAM_SAVED_STATUS_INVALID")
        print("Saved installation state: " + state)
        print("Readback remains separate from first boot acceptance.")
    except (StreamOutcomeUnknown, RuntimeError):
        print("Saved status unavailable. Keep the session for review and do not resubmit.")


def safe_text(value):
    return "".join(character if 32 <= ord(character) < 127 else "?" for character in str(value))[:256]


def offer_poweroff(socket_path):
    try:
        answer = input("Type POWER OFF for normal shutdown, or Enter to keep this session for review: ").strip()
    except (EOFError, KeyboardInterrupt):
        return
    if answer != "POWER OFF":
        return
    try:
        result = stream_request(socket_path, {"operation": "poweroff", "confirmation": "POWER OFF"})
        if result != {"state": "poweroff_scheduled", "usbRemovalAllowedAfterPowerOff": True}:
            raise StreamOutcomeUnknown("poweroff")
        print("Normal shutdown scheduled. Remove the USB only after the machine is off.")
    except StreamOutcomeUnknown:
        print("Shutdown outcome unknown. Do not resubmit. Keep the USB connected until power-off is confirmed.")
    except RuntimeError:
        print("Normal shutdown could not be confirmed. Keep the USB connected and review this session.")


def inventory_console(request, socket):
    print("Dotger OS development installer - INVENTORY ONLY")
    print("Disk writes: DISABLED")
    print("1) Inspect candidate disks  0) Return")
    if input("Selection: ").strip() != "1":
        return
    inventory = request(socket, {"operation": "inventory"})
    print("Candidate disks (read-only observation):")
    devices = inventory["devices"]
    for number, device in enumerate(devices, 1):
        print("%d) %s | %.2f GiB | serial suffix %s | %s" % (
            number, safe_text(device["model"]), device["bytes"] / 1073741824,
            safe_text(device["serialSuffix"]), safe_text(device["transport"])))
    if not devices:
        print("No eligible candidate disks.")
    for nic in inventory["nics"]:
        print("Wired NIC %s | %s" % (safe_text(nic["name"]), safe_text(nic["mac"])))
    print("No target changes were requested.")
    input("Press Enter to return: ")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--socket", default="/run/dotger-installer/socket/installer.sock")
    parser.add_argument("--profile", required=True, choices=("development-inventory", "development-virtio-write", *STREAM_PROFILES))
    args = parser.parse_args()
    spec = importlib.util.spec_from_file_location("dotger_installer_tui", ROOT / "os/installer/tui.py")
    tui = importlib.util.module_from_spec(spec); spec.loader.exec_module(tui)
    if args.profile == "development-inventory":
        inventory_console(tui.request, args.socket)
    else:
        print("Dotger development %s profile - Secure Boot OFF" %
              ("PHYSICAL SATA/NVMe SSD WRITE" if args.profile==PHYSICAL_STREAM_PROFILE else "VIRTIO LAB WRITE"))
        if args.profile==PHYSICAL_STREAM_PROFILE:
            print("WARNING: Installation erases the ENTIRE selected SSD. Back up data first.")
            print("Physical hardware acceptance is pending. USB/removable targets are excluded.")
        sys.argv = [str(ROOT / "os/installer/tui.py"), "--socket", args.socket]
        if args.profile in STREAM_PROFILES:
            print("UEFI x86_64. Wired IPv4 and a second PC browser are needed for first setup.")
            print("Stream startup requires 3 GiB available RAM. Separate disk backup required.")
            print("A new preparation is allowed only after confirmed cancellation.")
            print("Plan verification may take up to 120 minutes. No automatic resubmission.")
            try:
                final_state = tui.main(request_client=stream_request)
            except StreamOutcomeUnknown as error:
                print("Outcome unknown. Keep this session and review the saved preparation/status.")
                print("Do not submit the plan or erase request again.")
                try:
                    if error.plan_id is not None:
                        inspect_existing_status(args.socket, error.plan_id)
                    input("Press Enter after recording this review requirement: ")
                finally:
                    raise SystemExit(COMPLETED_SESSION_EXIT)
            except (KeyboardInterrupt, EOFError):
                print("Console interrupted. A submitted install may still be running.")
                print("Keep power and USB connected. Do not resubmit the installation.")
                raise SystemExit(COMPLETED_SESSION_EXIT) from None
            except RuntimeError as error:
                print("Request rejected: " + safe_text(str(error)))
                print("Keep the saved session for review. The installer will not reopen automatically.")
                raise SystemExit(COMPLETED_SESSION_EXIT)
            if final_state is not None:
                if final_state == "written_readback_verified":
                    offer_poweroff(args.socket)
                print("This installation session is closed. The installer will not reopen automatically.")
                raise SystemExit(COMPLETED_SESSION_EXIT)
        else:
            tui.main()


if __name__ == "__main__":
    main()
