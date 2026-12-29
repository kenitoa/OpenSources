#!/usr/bin/env python3
"""Publish a new, audited physical-SSD development preview download folder.

No USB, SSD, firmware, signing key or existing output is modified. The public
catalog/checksums provide file integrity, not an independent release signature.
"""
from __future__ import annotations

import argparse
import hashlib
import html
import importlib.util
import json
import os
from pathlib import Path
import re
import sys
import uuid


def _module(name):
    spec = importlib.util.spec_from_file_location("dotger_release_" + name, Path(__file__).with_name(name + ".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


payload = _module("payload")
usb_image = _module("usb_image")
PHYSICAL_PROFILE = "development-physical-ssd-stream-v1"
ISO_NAME = "dotger-os-preview-amd64.iso"
CATALOG_NAME = "catalog.json"
SUPPORT_NAMES = ("README.ko.md", "verify.py", "index.html")
RELEASE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,95}\Z")


class PublishError(ValueError):
    pass


def require(value, code):
    if not value:
        raise PublishError(code)


VERIFIER = r'''#!/usr/bin/env python3
"""Read-only, streaming verification of this download folder. Never writes a device."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import sys

ISO = "dotger-os-preview-amd64.iso"
SUPPORT = {"README.ko.md", "verify.py", "index.html"}
SHA = re.compile(r"[a-f0-9]{64}\Z")
MAX_IMAGE = 2 << 30

def check(value, code):
    if not value:
        raise ValueError(code)

def regular(path, maximum, capture=False):
    before = path.lstat()
    check(stat.S_ISREG(before.st_mode) and not path.is_symlink() and before.st_nlink == 1
          and not getattr(before, "st_file_attributes", 0) & 0x400
          and 0 < before.st_size <= maximum, "REGULAR_BOUNDED_FILE_REQUIRED")
    descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0))
    digest, count, result = hashlib.sha256(), 0, bytearray()
    with os.fdopen(descriptor, "rb") as stream:
        opened = os.fstat(stream.fileno())
        fields = ("st_dev", "st_ino", "st_size", "st_mtime_ns")
        check(all(getattr(before, key) == getattr(opened, key) for key in fields), "FILE_CHANGED")
        while block := stream.read(1 << 20):
            count += len(block)
            check(count <= maximum, "FILE_SIZE_LIMIT")
            digest.update(block)
            if capture:
                result.extend(block)
        after, named = os.fstat(stream.fileno()), path.lstat()
        check(count == opened.st_size and all(getattr(opened, key) == getattr(after, key)
              == getattr(named, key) for key in fields)
              and opened.st_ctime_ns == after.st_ctime_ns and not path.is_symlink(), "FILE_CHANGED")
    return digest.hexdigest(), count, bytes(result)

def decode(raw):
    def pairs(rows):
        result = {}
        for key, value in rows:
            check(key not in result, "DUPLICATE_CATALOG_KEY")
            result[key] = value
        return result
    def invalid(_):
        raise ValueError("CATALOG_INVALID")
    return json.loads(raw, object_pairs_hook=pairs, parse_constant=invalid)

def verify(directory, expected_catalog_sha256=None):
    directory = Path(directory).absolute()
    for component in (directory, *directory.parents):
        info = component.lstat()
        check(stat.S_ISDIR(info.st_mode) and not component.is_symlink()
              and not getattr(info, "st_file_attributes", 0) & 0x400, "DIRECTORY_LINK_FORBIDDEN")
    digest, _, raw = regular(directory / "catalog.json", 65536, True)
    if expected_catalog_sha256 is not None:
        check(SHA.fullmatch(expected_catalog_sha256) and digest == expected_catalog_sha256,
              "OUT_OF_BAND_CATALOG_SHA256_MISMATCH")
    catalog = decode(raw)
    keys = {"schemaVersion", "format", "product", "release", "status", "profile", "architecture",
            "firmwareSecureBootMode", "productionAdmission", "physicalHardwareAccepted",
            "minimumMemoryAccepted", "sourceReceiptSha256", "image", "supportFiles", "requirements",
            "structuralAudit", "checksumScope"}
    check(isinstance(catalog, dict) and set(catalog) == keys and catalog["schemaVersion"] == 1
          and catalog["format"] == "dotger-usb-download-v1" and catalog["product"] == "Dotger OS"
          and isinstance(catalog["release"], str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,95}", catalog["release"])
          and catalog["status"] == "development-preview"
          and catalog["profile"] == "development-physical-ssd-stream-v1"
          and catalog["architecture"] == "x86_64-uefi" and catalog["firmwareSecureBootMode"] == "disabled-required"
          and catalog["productionAdmission"] is False and catalog["physicalHardwareAccepted"] is False
          and catalog["minimumMemoryAccepted"] is False and isinstance(catalog["sourceReceiptSha256"], str)
          and SHA.fullmatch(catalog["sourceReceiptSha256"])
          and catalog["checksumScope"] == "integrity-only-no-independent-signature", "CATALOG_POLICY_INVALID")
    check(catalog["requirements"] == {"targetMinBytes": 64 << 30, "targetMaxBytes": 1 << 40,
          "usbMinBytes": 4000000000, "installationNetworkRequired": False, "applicationImagesMayRequireNetwork": True},
          "CATALOG_REQUIREMENTS_INVALID")
    check(catalog["structuralAudit"] == {"scope": "file-structure-only", "uefiUsbBootStructureVerified": True,
          "uefiOpticalBootStructureVerified": True, "primaryGPTVerified": True, "backupGPTVerified": True,
          "physicalBootTested": False}, "CATALOG_AUDIT_SCOPE_INVALID")
    image = catalog["image"]
    check(isinstance(image, dict) and set(image) == {"file", "bytes", "sha256"} and image["file"] == ISO
          and type(image["bytes"]) is int and 0 < image["bytes"] <= MAX_IMAGE
          and isinstance(image["sha256"], str) and SHA.fullmatch(image["sha256"]), "CATALOG_IMAGE_INVALID")
    support = catalog["supportFiles"]
    check(isinstance(support, dict) and set(support) == SUPPORT, "CATALOG_SUPPORT_INVALID")
    actual = {"catalog.json": digest}
    for name, expected in {ISO: image, **support}.items():
        check(isinstance(expected, dict) and set(expected) == ({"file", "bytes", "sha256"} if name == ISO else {"bytes", "sha256"})
              and type(expected["bytes"]) is int and 0 < expected["bytes"] <= (MAX_IMAGE if name == ISO else 131072)
              and isinstance(expected["sha256"], str) and SHA.fullmatch(expected["sha256"]), "CATALOG_FILE_INVALID")
        observed, count, _ = regular(directory / name, MAX_IMAGE if name == ISO else 131072)
        check(count == expected["bytes"] and observed == expected["sha256"], "DOWNLOAD_SHA256_MISMATCH")
        actual[name] = observed
    _, _, sums = regular(directory / "SHA256SUMS", 8192, True)
    entries = {}
    for line in sums.decode("ascii").splitlines():
        match = re.fullmatch(r"([a-f0-9]{64})  ([A-Za-z0-9._-]+)", line)
        check(match is not None and match[2] not in entries, "CHECKSUM_FILE_INVALID")
        entries[match[2]] = match[1]
    check(entries == actual, "CHECKSUM_FILE_MISMATCH")
    return {"state": "DOWNLOAD_FILES_SHA256_VERIFIED", "catalogSha256": digest, "imageSha256": image["sha256"],
            "imageBytes": image["bytes"], "outOfBandCatalogPinChecked": expected_catalog_sha256 is not None,
            "scope": "file-integrity-only", "independentSignatureVerified": False,
            "usbWritten": False, "physicalHardwareAccepted": False, "productionAdmission": False}

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--directory", type=Path, default=Path(__file__).absolute().parent)
    parser.add_argument("--expected-catalog-sha256")
    args = parser.parse_args()
    try:
        print(json.dumps(verify(args.directory, args.expected_catalog_sha256), sort_keys=True))
        return 0
    except (ValueError, OSError, TypeError, KeyError, UnicodeError, RecursionError):
        print(json.dumps({"state": "DOWNLOAD_VERIFICATION_FAILED", "usbWritten": False}), file=sys.stderr)
        return 1

if __name__ == "__main__":
    sys.exit(main())
'''


def _readme(release, size, digest):
    return f'''# Dotger OS 개발 미리보기 — USB 설치 안내

릴리스 `{release}` · 다운로드 {size:,}바이트 ({size / (1 << 30):.3f}GiB)

**개발 미리보기입니다. USB를 만들면 선택한 USB 전체 내용이 삭제됩니다. 설치를 승인하면 대상 SSD의 모든 파티션과 데이터가 삭제됩니다.** Windows와 OEM 복구 영역도 지워집니다. 듀얼 부트와 데이터 보존 재설치는 지원하지 않습니다. 먼저 별도 장치에 백업하고 복원할 수 있는지 확인하세요.

## 설치 전 확인

- **부팅 환경**은 Secure Boot가 꺼진 UEFI x86_64입니다. ARM과 Legacy BIOS는 지원하지 않습니다. Windows가 있는 다른 디스크를 보존한다면 펌웨어 설정을 변경하기 전에 BitLocker 복구 키를 확보하고 장비 제조사 안내를 확인하세요.
- **설치 USB**는 4GB 이상, **전용 SSD**는 실제 용량 64GiB~1TiB의 내장 SATA/NVMe 장치가 필요합니다. 시판 64GB SSD는 하한인 68,719,476,736바이트보다 작습니다. 외장 USB 디스크나 사용 중인 장치는 제외됩니다.
- **설치기 시작 시 가용 메모리**는 MemAvailable 3GiB 이상이어야 합니다. 장착한 RAM의 총량과 다릅니다. 실제 USB·SSD 설치와 장비별 최소 RAM은 검증이 남아 있습니다.
- **유선 NIC와 IPv4 설정**이 필요합니다. DHCP 또는 고정 IPv4를 선택하세요. OS 파일은 ISO에 포함되어 있어 인터넷 없이 오프라인 설치가 가능합니다. 관리 화면은 같은 네트워크에 연결된 다른 PC에서 엽니다.

## 다운로드 확인

`{ISO_NAME}`, `catalog.json`, `SHA256SUMS`, `verify.py`, `index.html`, 이 안내 파일을 같은 폴더에 받습니다. Python 3.10 이상에서 다음 읽기 전용 검사를 실행합니다.

```text
python -B verify.py --directory .
```

별도 신뢰 경로로 공개 카탈로그 SHA-256을 받은 경우 `--expected-catalog-sha256 지문64자리`를 추가할 수 있습니다. 확인기는 파일을 스트리밍으로 읽을 뿐 USB·SSD·펌웨어에 기록하지 않습니다.

ISO SHA-256 `{digest}`

이 외부 체크섬은 전송 중 손상 여부를 확인합니다. 독립 릴리스 서명이 없으므로 배포자 인증이나 악성 재배포 방지를 입증하지 않습니다. 같은 다운로드 위치에서 받은 체크섬만으로 출처를 신뢰하지 마십시오.

## USB에서 SSD로 설치

1. ISO를 Rufus의 **DD 이미지 모드**로 기록합니다. ISO9660·하이브리드 GPT 구조를 보존해야 하므로 파일만 복사하거나 ISO 추출 모드로 바꾸지 않습니다. USB 대상과 용량을 다시 확인합니다.
2. USB의 UEFI 항목으로 부팅합니다. 설치 화면에서 모델·용량·전체 식별자를 대조해 전용 SSD를 선택하고 관리용 유선 NIC와 IPv4를 설정합니다. 새 DATA 파티션의 예상 용량도 확인합니다.
3. 이미지 준비가 끝나면 대상과 전체 삭제 경고를 다시 확인합니다. **준비 취소**를 원하면 삭제 확인란을 비워 두고 Enter를 누릅니다. 진행하려면 10분 안에 해당 화면의 `ERASE` 문구 전체를 정확히 입력합니다. 승인 후에는 취소할 수 없습니다.
4. 쓰기와 재읽기의 진행률은 각각 표시됩니다. SSD 전체를 쓰고 다시 읽으므로 이 두 단계에서만 SSD 용량의 두 배를 전송합니다. **재읽기 100% 이후에도 `written_readback_verified` 완료 표시를 기다리세요.** `submitted`는 접수 상태입니다. 진행이 멈추거나 결과가 불명확하면 전원과 USB 연결을 유지하고 삭제 요청을 반복하지 마세요.
5. 완료 후 정상 종료 안내가 나오면 `POWER OFF`를 입력합니다. **전원이 완전히 꺼진 뒤 USB를 제거**하고 SSD에서 **콜드 부팅**합니다.

## 첫 부팅과 관리 화면

Docker와 관리 서비스가 자동 시작됩니다. 부팅 상태 검사를 확인하고 같은 관리망의 다른 PC 브라우저에서 장비 콘솔에 표시된 `https://장비이름.local:8443` 주소를 엽니다. 콘솔의 TLS 인증서 SHA-256 지문을 대조한 뒤 일회용 owner 등록 코드와 사용자 이름, 12자 이상의 비밀번호로 첫 소유자 계정을 만듭니다. 등록 코드를 다른 사람과 공유하거나 로그에 남기지 마세요.

- 등록 코드는 15분 뒤 만료됩니다. 첫 등록 전에는 장비 콘솔에서 `R`을 눌러 관리 서비스를 재시작하고 코드를 재발급받을 수 있습니다.
- 연결이 어려우면 `D`로 관리 NIC·IPv4·서비스·DATA 용량을 확인합니다. `N`과 `P`로 페이지를 이동하고 `B`로 등록 화면에 돌아옵니다. Docker 브리지 주소는 관리용으로 사용할 수 없습니다.

앱 이미지를 받으려면 레지스트리 연결이 필요할 수 있습니다. SSD에는 OS 슬롯 A와 B에 각각 8GiB, Recovery에 4GiB, EFI에 1GiB, OS 상태에 64MiB를 할당합니다. 파티션 정렬과 메타데이터 공간을 제외한 나머지가 DATA입니다.

## 검증 범위

게시 도구는 ISO9660·GPT·EFI 부팅 파일 구조와 파일 SHA-256을 검사합니다. 실제 USB 펌웨어 부팅·물리 SSD 설치·전원 차단 복구·OEM Secure Boot 키·WAN 다중 장비·장기 안정성은 별도 검증이 필요합니다. `productionAdmission=false`, `physicalHardwareAccepted=false`를 유지합니다.
'''.encode("utf-8")


def _index(release, size, digest):
    return f'''<!doctype html>
<html lang="ko"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Dotger OS 개발 미리보기 다운로드</title>
<style>body{{max-width:850px;margin:32px auto;padding:0 20px;font:17px/1.65 system-ui,sans-serif;color:#152b28;background:#f7faf8;word-break:keep-all;overflow-wrap:anywhere}}h1,h2{{line-height:1.3}}h1{{font-size:clamp(1.6rem,5vw,2.2rem)}}h2{{font-size:1.3rem;margin-top:1.6em}}a{{color:#075a55}}.notice{{padding:16px;border:2px solid #a86509;background:#fff7df}}li{{margin:10px 0}}a:focus-visible{{outline:3px solid #097c74;outline-offset:4px}}</style></head>
<body><main><h1>Dotger OS 개발 미리보기</h1><p>릴리스 <strong>{html.escape(release)}</strong> · UEFI x86_64 · {size / (1 << 30):.3f}GiB</p>
<p class="notice"><strong>선택한 USB와 전용 SSD의 전체 내용이 삭제됩니다.</strong> Windows와 OEM 복구 영역도 지워집니다. 별도 장치에 백업하고 복원을 확인하세요. Secure Boot가 꺼진 환경이 필요합니다. 펌웨어 변경 전 BitLocker 복구 키를 확보하세요.</p>
<p><a href="{ISO_NAME}" download>USB 설치 ISO 다운로드 ({size:,}바이트)</a></p>
<ul><li><a href="README.ko.md">설치 안내와 USB·SSD 전체 삭제 경고</a></li><li><a href="verify.py" download>읽기 전용 Python 검증기</a></li><li><a href="SHA256SUMS" download>SHA256SUMS</a></li><li><a href="catalog.json" download>공개 릴리스 카탈로그</a></li></ul>
<p>ISO SHA-256 <code>{digest}</code></p>
<p>체크섬은 파일 무결성을 확인합니다. 독립 배포자 서명은 제공되지 않습니다.</p>
<h2>설치 전 확인</h2>
<ul><li>4GB 이상 USB와 실제 용량 64GiB~1TiB인 내장 SATA/NVMe SSD를 준비하세요.</li>
<li>설치기 시작 시 가용 메모리 MemAvailable 3GiB 이상이 필요합니다. 실물 장비와 최소 RAM 검증은 남아 있습니다.</li>
<li>인터넷 없이 오프라인 설치가 가능하며 유선 NIC와 IPv4 설정이 필요합니다. 앱 이미지는 별도 네트워크가 필요할 수 있습니다.</li></ul>
<h2>설치와 첫 연결</h2>
<ol><li>Rufus DD 이미지 모드로 USB를 만들고 부팅하세요. SSD 식별자를 확인한 뒤 관리용 DHCP 또는 고정 IPv4를 선택하세요.</li>
<li>삭제 확인란에서 빈 채로 Enter를 누르면 준비 취소를 요청합니다. 진행하려면 <code>ERASE</code> 문구 전체를 입력하세요. 제출 후에는 요청을 반복하지 마세요.</li>
<li>재읽기 100% 이후에도 <code>written_readback_verified</code> 표시를 기다리세요. 안내에 따라 <code>POWER OFF</code>를 입력하고 전원이 완전히 꺼진 뒤 USB를 제거하세요.</li>
<li>SSD로 부팅하면 관리 서비스가 자동 시작됩니다. 같은 망의 다른 PC에서 콘솔의 HTTPS 관리 주소(8443 포트)와 TLS 지문을 확인하세요. 첫 등록 코드는 15분간 유효합니다. 등록 전 <kbd>R</kbd>로 재발급하고 <kbd>D</kbd>로 연결 상태를 진단하세요.</li></ol>
</main></body></html>
'''.encode("utf-8")


def _write(path, raw, mode=0o644):
    with path.open("xb") as stream:
        stream.write(raw)
        os.chmod(path, mode)
        stream.flush()
        os.fsync(stream.fileno())


def publish_release(iso, receipt, output, expected_receipt_sha256, max_iso_bytes=2 << 30):
    require(isinstance(expected_receipt_sha256, str) and payload.SHA256.fullmatch(expected_receipt_sha256),
            "PUBLISH_EXPECTED_RECEIPT_SHA256_REQUIRED")
    require(type(max_iso_bytes) is int and 0 < max_iso_bytes <= 2 << 30, "PUBLISH_IMAGE_BUDGET_INVALID")
    iso, receipt, output = payload._path(iso), payload._path(receipt), payload._path(output)
    payload._directory(output.parent)
    require(not os.path.lexists(output), "PUBLISH_OUTPUT_ALREADY_EXISTS")
    require(not iso.is_relative_to(output) and not receipt.is_relative_to(output), "PUBLISH_SOURCE_OUTPUT_OVERLAP")
    raw_receipt, receipt_identity = payload._read_regular(receipt, 2 << 20)
    require(hashlib.sha256(raw_receipt).hexdigest() == expected_receipt_sha256, "PUBLISH_RECEIPT_SHA256_MISMATCH")
    metadata = payload._json(raw_receipt)
    require(isinstance(metadata, dict) and metadata.get("schemaVersion") == 1
            and metadata.get("result") == "DEVELOPMENT_INSTALLER_ISO_ASSEMBLED"
            and metadata.get("profile") == PHYSICAL_PROFILE and metadata.get("productionAdmission") is False
            and metadata.get("physicalHardwareAccepted") is False
            and isinstance(metadata.get("release"), str) and RELEASE_NAME.fullmatch(metadata["release"]),
            "PUBLISH_PHYSICAL_PREVIEW_RECEIPT_REQUIRED")
    policy = metadata.get("policy")
    require(isinstance(policy, dict) and policy.get("schemaVersion") == 1
            and policy.get("profile") == PHYSICAL_PROFILE and policy.get("productionAdmission") is False
            and ("release" not in policy or policy["release"] == metadata["release"]), "PUBLISH_POLICY_MISMATCH")
    if "inputs" in metadata:
        require(isinstance(metadata["inputs"], dict) and metadata["inputs"].get("profile") == PHYSICAL_PROFILE,
                "PUBLISH_SOURCE_PROFILE_MISMATCH")
    require(type(metadata.get("isoBytes")) is int and 0 < metadata["isoBytes"] <= max_iso_bytes
            and isinstance(metadata.get("isoSha256"), str) and payload.SHA256.fullmatch(metadata["isoSha256"]),
            "PUBLISH_RECEIPT_IMAGE_INVALID")
    stream, before = payload._open_regular(iso, max_iso_bytes)
    stream.close()
    require(before.st_size == metadata["isoBytes"], "PUBLISH_IMAGE_SIZE_MISMATCH")
    # This real structural audit is mandatory. A renamed file or a receipt from
    # the existing virtio-only release cannot authorize a physical preview.
    audit = usb_image.audit_iso(iso)
    require(audit.get("scope") == "file-structure-only" and audit.get("sha256") == metadata["isoSha256"]
            and audit.get("bytes") == metadata["isoBytes"]
            and all(audit.get(key) is True for key in ("uefiUsbBootStructureVerified", "uefiOpticalBootStructureVerified",
                                                       "primaryGPTVerified", "backupGPTVerified"))
            and audit.get("physicalHardwareAccepted") is False and audit.get("productionAdmission") is False,
            "PUBLISH_ISO_AUDIT_MISMATCH")
    size, digest, release = audit["bytes"], audit["sha256"], metadata["release"]
    label = release
    if "installerRevision" in metadata:
        revision = metadata["installerRevision"]
        require(type(revision) is str and re.fullmatch(r"live[1-9][0-9]{0,3}", revision)
                and metadata.get("installedPayloadReused") is True, "PUBLISH_INSTALLER_REVISION_INVALID")
        label += " · USB 설치기 " + revision + " (설치되는 OS는 동일)"
    support = {"README.ko.md": _readme(label, size, digest), "verify.py": VERIFIER.encode("utf-8"),
               "index.html": _index(label, size, digest)}
    require(all(0 < len(raw) <= 131072 for raw in support.values()), "PUBLISH_SUPPORT_BUDGET_EXCEEDED")
    catalog = {"schemaVersion": 1, "format": "dotger-usb-download-v1", "product": "Dotger OS", "release": release,
               "status": "development-preview", "profile": PHYSICAL_PROFILE, "architecture": "x86_64-uefi",
               "firmwareSecureBootMode": "disabled-required", "productionAdmission": False,
               "physicalHardwareAccepted": False, "minimumMemoryAccepted": False,
               "sourceReceiptSha256": expected_receipt_sha256,
               "image": {"file": ISO_NAME, "bytes": size, "sha256": digest},
               "supportFiles": {name: {"bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()} for name, raw in support.items()},
               "requirements": {"targetMinBytes": 64 << 30, "targetMaxBytes": 1 << 40, "usbMinBytes": 4000000000,
                                "installationNetworkRequired": False, "applicationImagesMayRequireNetwork": True},
               "structuralAudit": {"scope": "file-structure-only", "uefiUsbBootStructureVerified": True,
                                   "uefiOpticalBootStructureVerified": True, "primaryGPTVerified": True,
                                   "backupGPTVerified": True, "physicalBootTested": False},
               "checksumScope": "integrity-only-no-independent-signature"}
    raw_catalog = (json.dumps(catalog, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n").encode("utf-8")
    require(len(raw_catalog) <= 65536, "PUBLISH_CATALOG_BUDGET_EXCEEDED")
    catalog_sha = hashlib.sha256(raw_catalog).hexdigest()
    support[CATALOG_NAME] = raw_catalog
    checksums = {ISO_NAME: digest, **{name: hashlib.sha256(raw).hexdigest() for name, raw in support.items()}}
    support["SHA256SUMS"] = "".join(checksums[name] + "  " + name + "\n" for name in sorted(checksums)).encode("ascii")
    staging = output.parent / (".download-staging-" + uuid.uuid4().hex)
    staging.mkdir(mode=0o700)
    payload._copy_verified(iso, staging / ISO_NAME,
                           {"bytes": size, "sha256": digest, "identity": payload._identity(before)}, 0o644)
    # Read the newly written destination independently, rather than relying on
    # the copy loop's digest or on any unchanged source pathname.
    copied, _ = payload._hash_regular(staging / ISO_NAME, max_iso_bytes)
    require(copied["bytes"] == size and copied["sha256"] == digest, "PUBLISH_COPIED_IMAGE_SHA256_MISMATCH")
    for name, raw in support.items():
        _write(staging / name, raw)
    after, after_identity = payload._read_regular(receipt, 2 << 20)
    require(after_identity == receipt_identity and hashlib.sha256(after).hexdigest() == expected_receipt_sha256,
            "PUBLISH_RECEIPT_CHANGED")
    directory_sync = payload._fsync_directory(staging)
    payload._directory(output.parent)
    payload._publish(staging, output)
    directory_sync = payload._fsync_directory(output.parent) and directory_sync
    return {"schemaVersion": 1, "state": "DEVELOPMENT_PREVIEW_DOWNLOAD_PUBLISHED", "output": str(output),
            "catalogSha256": catalog_sha, "isoSha256": digest, "isoBytes": size,
            "sourceReceiptSha256": expected_receipt_sha256, "fileCount": 6,
            "totalBytes": size + sum(len(raw) for raw in support.values()),
            "directoryFsync": "completed" if directory_sync else "unsupported_windows_stdlib",
            "physicalHardwareAccepted": False, "productionAdmission": False}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--iso", type=Path, required=True)
    parser.add_argument("--receipt", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--expected-receipt-sha256", required=True)
    parser.add_argument("--max-iso-bytes", type=int, default=2 << 30)
    args = parser.parse_args()
    try:
        print(json.dumps(publish_release(args.iso, args.receipt, args.output,
                                         args.expected_receipt_sha256, args.max_iso_bytes), sort_keys=True))
        return 0
    except (PublishError, payload.PayloadError, usb_image.AuditError, OSError, ValueError):
        print(json.dumps({"state": "DOWNLOAD_PUBLICATION_FAILED", "productionAdmission": False}), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
