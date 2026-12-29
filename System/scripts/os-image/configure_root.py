#!/usr/bin/env python3
"""Write immutable public boot policy and UKI metadata for a prepared root."""
import argparse
from pathlib import Path
import json
import os
import dotger_image as image


def configure(root, release, epoch, secure_boot):
    root = image.audit_root(root)
    image.name(release)
    image.require(type(epoch) is int and epoch >= 1, "POSITIVE_EPOCH_REQUIRED")
    policy = {"schemaVersion": 1, "release": release, "epoch": epoch,
              "osIntent": "/os-state/migration.json", "dataIntent": "/data/.dotger-gate/migration.json",
              "requireSecureBoot": secure_boot}
    (root / "etc/dotger").mkdir(parents=True, exist_ok=True)
    image.atomic_json(root / "etc/dotger/boot-policy.json", policy, mode=0o644)
    return policy


def metadata(root_metadata, release, slot, sequence, output, serial_console=False):
    item = image.json_read(root_metadata)
    image.validate_root(item, "recovery" if slot == "R" else "os")
    value = {"schemaVersion": 1, "release": image.name(release), "slot": slot,
             "rootHash": item["rootHash"], "hashOffsetBytes": item["hashOffsetBytes"],
             "rootBytes": item["dataBytes"], "slotBytes": item["slotBytes"], "resolver": "dotger-gpt-v1"}
    image.atomic_json(output, value, mode=0o644)
    image.require(type(sequence) is int and 1 <= sequence <= 999999999999, "SEQUENCE_REQUIRED")
    console = "ttyS0,115200" if serial_console else "tty0"
    cmdline = "root=dotger ro rootfstype=ext4 module.sig_enforce=1 console=%s dotger.slot=%s dotger.roothash=%s dotger.hashoffset=%d\n" % (
        console, slot, item["rootHash"], item["hashOffsetBytes"])
    path = Path(output).with_suffix(".cmdline")
    with path.open("x", encoding="ascii") as stream:
        stream.write(cmdline); stream.flush(); os.fsync(stream.fileno())
    osrel = 'ID=dotger\nIMAGE_ID=dotger\nNAME="Dotger OS"\nPRETTY_NAME="Dotger OS %s"\nIMAGE_VERSION=%012d\nVERSION_ID=%012d\n' % (release, sequence, sequence)
    with Path(output).with_suffix(".osrel").open("x", encoding="ascii") as stream:
        stream.write(osrel); stream.flush(); os.fsync(stream.fileno())
    return value


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    child = commands.add_parser("policy")
    child.add_argument("--root", type=Path, required=True)
    child.add_argument("--release", required=True)
    child.add_argument("--epoch", type=int, required=True)
    child.add_argument("--development-sb-off", action="store_true")
    child = commands.add_parser("uki-metadata")
    child.add_argument("--root-metadata", type=Path, required=True)
    child.add_argument("--release", required=True)
    child.add_argument("--slot", choices=("A", "B", "R"), required=True)
    child.add_argument("--sequence", type=int, required=True)
    child.add_argument("--serial-console", action="store_true")
    child.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    result = configure(args.root, args.release, args.epoch, not args.development_sb_off) if args.command == "policy" else metadata(args.root_metadata, args.release, args.slot, args.sequence, args.output, args.serial_console)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
