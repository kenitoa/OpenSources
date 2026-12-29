#!/usr/bin/env python3
"""Validate per-install wired IPv4 DHCP/static settings and render networkd."""
import argparse
import ipaddress
import json
import os
from pathlib import Path
import re
import tempfile

import dotger_image as image


def mac(value):
    image.require(isinstance(value, str) and re.fullmatch(r"[0-9a-f]{2}(?::[0-9a-f]{2}){5}", value)
                  and value != "00:00:00:00:00:00" and int(value[:2], 16) & 1 == 0, "UNICAST_WIRED_MAC_REQUIRED")
    return value


def available(root=Path("/sys/class/net")):
    result = []
    for interface in root.iterdir():
        if not (interface / "device").exists() or (interface / "wireless").exists():
            continue
        if (interface / "type").read_text().strip() != "1":
            continue
        value = mac((interface / "address").read_text().strip().lower())
        result.append({"name": interface.name, "mac": value})
    image.require(len({item["mac"] for item in result}) == len(result), "DUPLICATE_WIRED_MAC")
    return result


def validate(value):
    image.require(isinstance(value, dict) and type(value.get("schemaVersion")) is int
                  and value.get("schemaVersion") == 1 and value.get("mode") in ("dhcp", "static"), "INVALID_WIRED_PROFILE")
    fields = {"schemaVersion", "mode", "mac", "dns"}
    if value["mode"] == "static":
        fields |= {"address", "gateway"}
    image.require(set(value) == fields, "UNSUPPORTED_NETWORK_FIELD")
    mac(value["mac"])
    image.require(isinstance(value["dns"], list) and len(value["dns"]) <= 3, "BOUNDED_DNS_LIST_REQUIRED")
    for address in value["dns"]:
        image.require(isinstance(address, str), "DNS_ADDRESS_STRING_REQUIRED")
        parsed = ipaddress.IPv4Address(address)
        image.require(str(parsed) == address and not parsed.is_unspecified and not parsed.is_multicast
                      and not parsed.is_loopback and int(parsed) != 0xffffffff, "INVALID_DNS_ADDRESS")
    image.require(len(set(value["dns"])) == len(value["dns"]), "DUPLICATE_DNS_ADDRESS")
    if value["mode"] == "static":
        image.require(isinstance(value["address"], str), "STATIC_ADDRESS_STRING_REQUIRED")
        interface = ipaddress.IPv4Interface(value["address"])
        image.require(str(interface) == value["address"] and 8 <= interface.network.prefixlen <= 30
                      and interface.ip not in (interface.network.network_address, interface.network.broadcast_address)
                      and not interface.ip.is_loopback and not interface.ip.is_multicast and not interface.ip.is_link_local
                      and not interface.ip.is_unspecified, "INVALID_STATIC_INTERFACE")
        if value["gateway"] is not None:
            image.require(isinstance(value["gateway"], str), "GATEWAY_STRING_REQUIRED")
            gateway = ipaddress.IPv4Address(value["gateway"])
            image.require(str(gateway) == value["gateway"] and gateway in interface.network and gateway not in (interface.ip, interface.network.network_address,
                          interface.network.broadcast_address), "GATEWAY_MUST_BE_OTHER_HOST_IN_SUBNET")
    return value


def render(value):
    validate(value)
    result = "[Match]\nMACAddress=" + value["mac"] + "\n\n[Network]\nIPv6AcceptRA=no\nLinkLocalAddressing=no\nLLMNR=no\nMulticastDNS=yes\n"
    result += "DHCP=ipv4\n" if value["mode"] == "dhcp" else "DHCP=no\nAddress=" + value["address"] + "\n"
    if value["mode"] == "static" and value["gateway"] is not None:
        result += "Gateway=" + value["gateway"] + "\n"
    for address in value["dns"]:
        result += "DNS=" + address + "\n"
    return result + "\n[DHCPv4]\nUseHostname=no\n"


def publication_candidate(value):
    """Offer only a fixed address, never a lease that can change after reboot."""
    validate(value)
    if value["mode"] != "static":
        return ""
    ip = ipaddress.IPv4Interface(value["address"]).ip
    allowed = ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")
    return str(ip) if any(ip in ipaddress.IPv4Network(block) for block in allowed) else ""


def install(source, output, *, candidate_only=False):
    interfaces = available()
    if Path(source).exists():
        value = validate(image.json_read(source))
        image.require(value["mac"] in {item["mac"] for item in interfaces}, "CONFIGURED_WIRED_NIC_ABSENT")
    else:
        image.require(len(interfaces) == 1, "EXPLICIT_MANAGEMENT_NIC_REQUIRED")
        value = {"schemaVersion": 1, "mode": "dhcp", "mac": interfaces[0]["mac"], "dns": []}
    output = Path(output)
    image.private_directory(output.parent, root_required=True)
    image.require(not output.is_symlink(), "NETWORK_OUTPUT_LINK_FORBIDDEN")
    fd, temporary = tempfile.mkstemp(prefix=".dotger-network-", dir=output.parent)
    with os.fdopen(fd, "w", encoding="ascii") as stream:
        stream.write(render(value)); stream.flush(); os.fsync(stream.fileno())
    os.chmod(temporary, 0o644)
    os.replace(temporary, output); image.sync_dir(output.parent)
    if candidate_only:
        return publication_candidate(value)
    return {"mode": value["mode"], "mac": value["mac"]}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=Path("/os-state/network.json"))
    parser.add_argument("--output", type=Path, default=Path("/run/systemd/network/10-dotger-management.network"))
    parser.add_argument("--print-publish-candidate", action="store_true")
    args = parser.parse_args()
    result = install(args.source, args.output, candidate_only=args.print_publish_candidate)
    print(result if args.print_publish_candidate else json.dumps(result))
