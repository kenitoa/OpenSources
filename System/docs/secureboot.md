# Secure Boot build and verification

## 실제 구현 범위

`scripts/secureboot/secureboot.py`는 systemd 257.13 원본 archive의 SHA-256을 고정하고, 정확한 소스 anchor를 확인한 뒤 제품용 EFI patch를 생성한다. 별도 Linux builder에서 manager와 stub를 실제로 컴파일하고 UKI를 조립한다. firmware의 PK·KEK·db·dbx를 읽거나 변경하는 명령은 이 도구에 없다.

제품 manager는 boot ESP의 `dotger-*.efi` Type 2 UKI만 열거한다. Type 1, XBOOTLDR, 다른 OS·EFI shell 자동 항목, 외부 EFI driver, 자동 키 등록을 제거했다. UKI 적재는 firmware `LoadImage()`를 직접 사용한다. OEM db 신뢰를 유지하는 프로필이므로 다른 제조사 signer의 실행까지 독점적으로 차단한다는 뜻은 아니다.

stub는 LoadOptions·shell 인자·`@profile`을 무시하고 `.profile` UKI를 거부한다. 전역·UKI별 addon, SMBIOS 추가 명령행, sidecar credential·raw·sysext·confext를 커널 실행 전에 차단했다. 지원하지 않는 feature bit도 제거했다. embedded kernel·initrd·cmdline은 필수다. production 빌드는 SecureBoot=1, 관측 가능한 SetupMode=0, AuditMode가 존재하면 0인 상태를 요구한다. development 빌드는 부팅 개발 전용이다.

이 구현은 **HSM 운영 인수·물리 장비의 db 등록·dbx 호환·TPM 원격 증명·물리 설치 완료를 증명하지 않는다.** 자동 출력의 `firmwareBootVerified`, `physicalAcceptanceVerified`, `productionAdmission`은 증거 없이 true가 되지 않는다.

## 격리 Linux 빌드

기존 장비의 DATA를 가진 실행 OS를 빌더로 사용하지 않는다. 새 작업 디렉터리와 Debian 13 Linux builder에서 실행한다. 필요한 도구는 Python 3, meson, ninja, gcc, binutils, pkg-config, Jinja2, pyelftools 및 systemd configure가 요구하는 개발 패키지다. UKI 조립에는 ukify 257, 개발 서명 시험에는 OpenSSL과 sbsigntool이 필요하다.

```sh
python3 scripts/secureboot/secureboot.py fetch --output /build/input/systemd-v257.13.tar.gz
python3 scripts/secureboot/secureboot.py prepare \
  --archive /build/input/systemd-v257.13.tar.gz \
  --output /build/source --profile development
python3 scripts/secureboot/secureboot.py build \
  --source /build/source --build-dir /build/objects --output /build/efi
```

source·object·output 디렉터리는 기본적으로 새 경로여야 한다. `--reuse-build`는 기존 Meson cache가 같은 source 경로에 속한다는 것을 확인한 뒤 명시적으로 재구성할 때만 사용한다. 출력은 항상 새 경로다. 최종 EFI는 release optimization과 section garbage collection을 사용해 제거한 외부 입력 코드가 binary에 남지 않게 한다. Windows는 upstream 파일 이름 제약 때문에 전체 source 준비·EFI 빌드를 실행하지 않는다. 이 제한은 일반 Python 단위검사에 적용되지 않는다.

산출물은 `dotger-manager.efi`, `dotger-stub.efi`, `build-report.json`, `dotger-hardening.patch`다. report에는 원본 archive·변환기·patch·source tree의 해시, compiler/링커 버전, PE 각 section 해시를 기록한다. source 준비 후 다른 upstream 파일 하나라도 변경되면 빌드를 거부한다.

검토용 patch는 `os/secureboot/patches/development.patch`, `production.patch`에도 보관한다. 빌드 도구만 갱신했을 때 `refresh-prepared --archive ... --source ... --profile ...`는 기존 source의 **모든 파일·내부 symlink**를 pinned archive+현재 변환 결과와 비교한 후 metadata만 재생성한다. 소스 변경이나 추가 파일을 자동 승인하지 않는다.

배포 시 exact patched source, 적용 license·SPDX notice, patch, tool inventory를 함께 제공한다. GitHub HTTPS archive pin은 별도 upstream detached signature 검증과 같다고 표시하지 않는다. source pin은 release 담당자의 독립 검토 대상이다. [upstream source](https://github.com/systemd/systemd/tree/v257.13), [systemd-stub](https://www.freedesktop.org/software/systemd/man/257/systemd-stub.html).

## root와 UKI 결속

root 이미지 도구가 만든 metadata에서 다음 `.dotger` 문서를 생성한다. A/B는 rootBytes=8321499136, slotBytes=8589934592이고 R은 각각 4026531840, 4294967296이다. 아래 rootHash는 형식 설명이며 실제 출력값으로 대체한다.

```json
{
  "schemaVersion": 1,
  "release": "dotger-release-id",
  "slot": "A",
  "rootHash": "<실제 64자리 소문자 SHA-256 verity root>",
  "hashOffsetBytes": 8321499136,
  "rootBytes": 8321499136,
  "slotBytes": 8589934592,
  "resolver": "dotger-gpt-v1"
}
```

서명된 cmdline에는 동일한 `dotger.slot`, `dotger.roothash`, `dotger.hashoffset`와 `root=dotger ro rootfstype=ext4 module.sig_enforce=1`을 넣는다. 중복 키, init/rdinit/initrd override, rescue 명령행과 고정 allowlist 밖의 입력은 거부한다. 장비별 PARTUUID나 DATA 암호화 비밀을 공용 UKI에 넣지 않는다.

```sh
python3 scripts/secureboot/secureboot.py build-uki \
  --stub /build/efi/dotger-stub.efi --build-report /build/efi/build-report.json \
  --kernel /build/vmlinuz --initrd /build/initrd-A.img \
  --cmdline-file /build/cmdline-A.txt --os-release-file /build/os-release \
  --uname '<실제 kernel release>' --metadata /build/dotger-A.json \
  --output /build/release/A.efi
```

ukify는 명시한 빈 설정 파일을 사용해 빌더 host의 기본 ukify 설정을 상속하지 않는다. 생성 뒤 원본 hardened stub의 모든 실행 section, entry point, image base, section 주소·크기·권한이 보존됐는지 검사한다. `.linux/.initrd/.cmdline/.osrel/.uname/.dotger`가 모두 있어야 하고 알 수 없는 추가 section과 profile은 거부한다. `hardened: true` 같은 자기 선언만으로 통과하지 않는다. [ukify](https://www.freedesktop.org/software/systemd/man/257/ukify.html).

## 개발 서명과 독립 검증

개발 키는 저장소 밖의 private builder 경로에 별도로 생성하고 owner만 읽을 수 있게 한다. 운영 키 생성 명령을 자동 실행하지 않는다. 실제 운영 서명은 별도 HSM·승인 서비스가 담당해야 한다.

```sh
python3 scripts/secureboot/secureboot.py sign-dev --profile development \
  --input /build/release/A.efi --output /build/release/A.signed.efi \
  --key /private/lab/uki.key --certificate /private/lab/uki.crt
python3 scripts/secureboot/secureboot.py verify-signature \
  --image /build/release/A.signed.efi --certificate /private/lab/uki.crt
```

이미 서명된 입력은 거부하고 새 unsigned bytes부터 시작한다. 출력은 정확한 공개 인증서로 검증하며 Authenticode 서명은 한 개만 허용한다. K0+K1 이중 서명을 K1-only 키 교체로 잘못 발행하지 않는다. 전체 파일 SHA-256과 DER 인증서 지문은 서로 구분한다. 펌웨어 dbx에 쓸 Authenticode 해시를 일반 파일 SHA-256으로 대체하는 기능은 제공하지 않는다.

manifest 개발 서명은 `sign-manifest-dev --manifest ... --signature ... --certificate ... --key ...`, 검증은 `verify-manifest --manifest ... --signature ... --certificate ... --certificate-sha256 <독립 DER pin>`을 사용한다. 검증은 CMS 안에 들어 있는 인증서를 신뢰하지 않고 `-nointern`과 독립적으로 고정한 exact certificate를 사용한다.

## 설치기·A/B release admission

CMS로 인증된 release manifest의 `requireSecureBoot=true`이면 다음 다섯 보조파일의 전체 파일 해시와 길이도 manifest에 결속한다.

```text
secureboot-build-report.json
dotger-stub.efi
dotger-manager.efi
manager.crt
uki.crt
```

`verify_release_efi(directory, manifest)`는 pinned source에 해당하는 production profile인지 확인하고, A/B/R의 root hash·slot·geometry·release, UKI 실행 코드, manager reference와 실제 단일 서명을 검사한다. Type 2 정렬에 사용하는 `.osrel`의 ID/IMAGE_ID와 12자리 IMAGE_VERSION/VERSION_ID도 manifest releaseSequence와 일치해야 한다. CMS 서명·root image readback·verity는 설치기 도구가 별도로 검사한다. 이 검사는 실제 firmware db에 그 키가 등록됐다는 증거나 물리 모델 인수를 대신하지 않는다.

production은 release가 제공한 build-report를 그 자체로 신뢰하지 않는다. immutable tool의 `os/secureboot/builds.lock.json`에 **실제 빌드 report 전체·manager·stub의 SHA-256**을 별도로 고정한다. 해당 목록에 없는 report, stock stub를 이름만 바꾼 reference, development report의 profile만 바꾼 파일은 거부한다. HSM adapter도 같은 목록을 사용한다. build 명령은 이 목록을 자동 수정하지 않는다. 이번 목록은 실제 source patch·compiler·binary 검사를 마친 두 빌드에만 해당한다.

검증 도구만 유지보수한 뒤에도 독립적으로 고정된 기존 core는 계속 검증할 수 있다. normal OS update는 승인된 core로 새 kernel/initrd UKI를 만든다. 새로운 boot core의 허용 목록 갱신은 별도 검토·trust bridge가 필요하며 일반 root update가 임의로 확장하지 않는다. 이 목록은 compile provenance 정책으로, 아직 수행하지 않은 firmware·물리 장비 인수 증거는 아니다.

`requireSecureBoot=false`는 개발 이미지다. 해당 이미지를 production으로 자동 승격하거나 hardened 빌드 이름만 바꿔 통과시키지 않는다.

## 키 운영·복구

초기 프로필은 기존 OEM PK/KEK/db/dbx를 보존하고 소유자가 지원 firmware의 Add/Append db 경로로 manager·UKI 공개 인증서를 추가한다. 미등록 USB가 자기 키를 신뢰시키는 순환 절차는 사용하지 않는다. 코드에 firmware variable 쓰기 API를 추가하지 않는다.

정상 교체는 K1 db 추가 → 모든 manager/A/B/R/설치·외부 Recovery를 K1-only로 준비 → 실제 cold boot·fallback·Recovery → K0 의존성 0 확인 → 권한 있는 K0 신뢰 제거·폐기 순서다. OEM KEK 권한 없는 원격 서비스가 자동 dbx 변경을 보장하지 않는다. R2 DATA migration과 키 폐기는 같은 전환으로 묶지 않는다.

`scripts/secureboot/signer.py`는 운영 서명 서비스의 명령행 adapter를 제공한다. 두 개의 독립 pinned approver 공개키가 같은 요청을 CMS로 승인해야 한다. 요청에는 정확한 unsigned 파일 해시·서명 인증서 DER 해시·role·release·production profile·nonce·request ID·15분 이하 UTC 유효기간을 넣는다. 두 인증서의 SPKI가 같으면 두 사람으로 세지 않는다. 입력과 요청은 private 경로에 고정한 뒤 검사하며 HSM 호출 전에 nonce·request 원장을 fsync한다. 재실행은 기존 예약을 탈취하지 않고 중단돼도 자동 서명 재시도하지 않는다.

adapter는 PKCS#11 provider URI만 허용하고 PIN·PIN source·query가 포함된 URI와 파일 개인키를 거부한다. 기존 서명이 없는 approved hardened PE만 `systemd-sbsign` provider에 넘긴다. 출력은 exact certificate·단일 signature·실행 코드 동일성을 재검증한다. HSM PIN은 요청·CLI·환경 출력이 아닌 별도로 보호된 provider integration에서 제공해야 한다.

실제 HSM non-exportable 설정·인증·독립 두 사람의 운영·CAS ACL·원장 외부 보존·유출 대응·quorum backup·firmware 모델별 등록·폐기·키 교체는 후속 인수가 필요하다. software adapter 단위시험은 실물 HSM 인수가 아니다. 상세 정책은 `ResearchData/OS_Research/planning/15_secure_boot_specification.md`에 있다.

## 검증

```text
python -m unittest discover -s scripts/secureboot -p 'test_*.py'
```

단위검사는 metadata geometry, unsafe cmdline, 중복 JSON, PE 범위·중복·겹침, code/header 변조, profile·추가 payload, stale build report를 검사한다. 실제 compiler·ukify·서명 도구 검증과 OVMF·물리 장비 검증은 서로 별도 증거로 기록한다.

`smoke_signing.py --artifacts <빌드 출력> --lab-keys <폐기용 private 키 경로> --kernel <시험 kernel> --initrd <시험 initrd> --uname <kernel release> --output <새 시험 경로>`는 실제 ukify·sbsign·sbverify·OpenSSL을 실행한다. `manager/uki/release/unknown` 네 lab key/certificate 쌍을 사용한다. root hash는 명시적인 software fixture여서 OS 릴리스로 배포하거나 실제 boot 증거로 사용할 수 없다. 출력 report에 입력 코드·kernel·initrd·EFI hash, 각 positive/negative exit code를 기록한다.

## 2026-10-18 실제 검증 결과

최종 Python 도구에 대해 Windows와 격리된 Debian 13에서 단위검사 **38개**가 통과했다. 같은 최종 도구로 development core와 production guard core에 각각 실제 조립·서명·변조 거부 검사 **13개씩**을 다시 실행했고 모두 통과했다. 이 검사는 실제 OpenSSL·ukify·sbsign·sbverify 호출을 포함한다. HSM 호출은 포함하지 않는다.

별도의 OVMF 실험은 **8/8 통과**했다. production guard가 들어 있는 실제 manager와 stub을 폐기할 실험 키로 서명했다. `SecureBoot=1`, `SetupMode=0`, kernel lockdown의 `integrity` 모드를 관찰했고, 아래 거부 결과는 단순한 timeout 대신 firmware의 `Access Denied` 또는 `Security Violation`과 다음 단계 미실행을 함께 요구했다.

| 실험 | 관찰 |
| --- | --- |
| 신뢰된 manager → UKI → kernel/initrd | 두 EFI 실행 표식과 enforcing init 통과 |
| unsigned manager | firmware 거부, manager·stub 미실행 |
| 미등록 키 manager | firmware 거부, manager·stub 미실행 |
| 서명 후 `.text` 변조 manager | firmware 거부, manager·stub 미실행 |
| unsigned UKI | manager 실행 후 firmware 거부, stub 미실행 |
| 미등록 키 UKI | manager 실행 후 firmware 거부, stub 미실행 |
| 서명 후 `.text` 변조 UKI | manager 실행 후 firmware 거부, stub 미실행 |
| 외부 입력 주입 | 정상 embedded init 유지, 주입 실행 표식 없음 |

마지막 실험에는 db에 신뢰된 UKI 키로 서명한 addon의 추가 cmdline과 `/init`을 바꾸려는 initrd, SMBIOS 추가 cmdline, 전역·UKI별 credential/raw/sysext/confext를 넣었다. 원래 cmdline과 init이 유지됐다. 이 실험은 별도 최소 initrd를 사용하며 OS verity root나 DATA를 mount하지 않는다. 따라서 A/B OS 부팅·복구·물리 설치 검증과 구분한다.

기계 판독 증거는 `os/secureboot/evidence/`에 있다. `ovmf-lab.json`의 SHA-256은 `242f7919342e497819a5992048089b95b52459ff86ec464524112c2f7ac07610`이며, `ovmf-serial/`의 8개 로그는 report의 hash와 일치한다. 원본 production build report의 SHA-256은 `864d7a182048989f8287024eb31d104504fdff34085767ed92ed88dfd08e220d`로 그대로 유지했다. 원본 report의 `firmwareBootVerified=false`를 나중에 바꾸지 않았으며, 독립 OVMF report만 해당 실험 범위의 `firmwareBootVerified=true`를 기록한다. `physicalAcceptanceVerified`와 `productionAdmission`은 계속 false다.

최초 OVMF 시도는 관찰용 init의 BusyBox `od` 부분 읽기가 EFI variable의 속성 byte를 상태로 읽어 FAIL을 기록했다. 해당 증거를 보존한 채 5 byte 전체에서 상태 byte를 읽도록 수정했고, 새로운 payload와 새로운 VARS로 위 8개를 실행했다. 기대값을 낮추거나 최초 결과를 통과로 바꾸지 않았다.

## OVMF 실험 재현

이 절차는 운영 firmware 등록 절차가 아니다. Linux 준비 도구는 **존재하지 않는 새 output**에만 폐기할 PK·KEK 키와 새 VARS를 만든다. manager·UKI·unknown 키 역시 실험용으로 미리 준비한다. `virt-fw-vars`는 지정한 VARS 파일을 생성하며 host firmware를 쓰는 명령을 사용하지 않는다. 키가 포함된 Linux 작업 경로를 Windows로 복사하지 않는다. [virt-fw-vars 배포 man page](https://manpages.debian.org/trixie/python3-virt-firmware/virt-fw-vars.1.en.html).

```sh
python3 scripts/secureboot/prepare_firmware_lab.py \
  --output /home/dotger/phase3-secureboot/firmware-lab-v3 \
  --vars-template /build/edk2-i386-vars.fd \
  --artifacts /build/approved-production-core \
  --lab-keys /private/disposable-lab-keys \
  --systemd-build /build/production-objects
```

Linux에는 `virt-fw-vars`, `busybox-static`, 일치하는 kernel·서명된 efivarfs module, 앞서 설명한 빌드·서명 도구가 필요하다. 준비 도구의 `public-payload/`에는 서명된 실행 파일과 새 VARS만 들어간다. PK·KEK private key는 별도 `private-keys/`에 남는다. Windows 실험 도구는 정해진 public 파일 목록의 길이·hash를 검증해서 가져온다. 아래 VM launcher의 `phase3-a`는 기존 OS/DATA를 복제해 별도로 만든 현재 실험용 Linux VM이다.

```powershell
python scripts/secureboot/firmware_lab.py receive --name sb-lab-v3 `
  --remote /home/dotger/phase3-secureboot/firmware-lab-v3/public-payload
python scripts/secureboot/firmware_lab.py run --name sb-lab-v3
```

Windows 도구는 저장소의 QEMU와 OVMF CODE를 읽기 전용으로 사용하고, 각 사례마다 새 enrolled VARS 사본과 읽기 전용 virtual FAT를 만든다. 디스크는 사례의 ESP 디렉터리만 연결하며 NIC·host disk·기존 OS/DATA disk를 연결하지 않는다. QMP는 loopback에 한정하고 생성한 자신의 process만 종료한다. `.runtime/sb-lab-*/`에 argv·PID·serial·stderr·VARS·결과를 남기며, 원본 CODE와 pristine VARS hash가 바뀌면 전체 실험을 통과시키지 않는다. 2026-10-18 실행 후 이 두 입력의 hash가 보존됐다.

## 빌드 정책 유지와 남은 인수

이번에 고정한 두 core는 source patch와 compiler provenance를 검토한 실제 산출물이다. 향후 빌드 명령은 direct-db profile에서 사용하지 않는 SBAT distro 값을 비운다. 기존 실험 빌드의 LAB SBAT metadata가 들어 있는 report는 검증 hash를 보존하기 위해 수정하지 않았다. 새로운 core는 다시 빌드·검토하고 독립 allowlist에 등록해야 하며, 기존 allowlist에 자동으로 편입되지 않는다. shim을 도입한다면 실제 배포 주체의 SBAT metadata와 폐기 절차를 별도로 설계·인수해야 한다.

이 결과는 **실험용 firmware의 Secure Boot enforcing 체인과 외부 입력 차단**을 증명한다. 운영 키 발급·보관, 실제 PKCS#11 HSM, 두 승인자의 실운영, OEM 키를 유지하는 장비별 db 추가, dbx·키 교체·폐기, 물리 장비, TPM 원격 증명, 설치·A/B·Recovery 전체 OS 체인은 추가 인수가 필요하다. 실험용 인증서를 운영 trust anchor로 사용하지 않는다. 이 도구가 운영 키 생성이나 실제 firmware 변경을 자동 수행하지 않는다.

## 2026-10-24 소유자 키 수명주기 CLI

`scripts/secureboot/lifecycle.py`는 위 정책을 명령 가능한 cohort 상태 기계로 연결한다. firmware 쓰기 API, PK 초기화, db 덮어쓰기, dbx 쓰기, `efi-updatevar` 실행은 없다. 등록 후보는 **공개 DER 인증서 두 개**이며 폐기 후보는 정확한 Dotger 인증서 지문의 제거 요청이다. `.auth`로 OEM 권한을 만들어 내거나 MOK로 SB1을 대체하지 않는다. 지원 firmware의 소유자 Add/Append db·정확한 인증서 제거 메뉴에서만 소유자가 별도로 실행한다. 메뉴가 없으면 진행할 수 없다.

상태는 `baseline_pending → unregistered/active → approved add → trust_added → candidate_validated → approved retire → retired_pending_validation → active`다. 처음 등록하는 경우 K1 모든 경로 부팅 검증 후 바로 active가 된다. cohort의 **모든 장비**가 각 gate를 통과해야 다음 단계로 이동한다. 사용 중인 K0가 있다면 초기 `--current-manager-pin`, `--current-uki-pin`은 기존 commissioning 기록에서 확인한 **Dotger 전용 인증서**여야 한다. hash-only inventory가 인증서 소유자/OEM 역할을 추론해 주지 않으므로 독립 witness가 이 역할을 확인한다.

원장은 private 새 디렉터리에 순번·이전 event hash·관측 증거 hash를 결속한다. fsync한 임시 파일을 hard-link로 원자 발행하여 기존 event를 교체하지 않는다. 동시 실행은 디렉터리 lock으로 차단하고 stale lock·중단된 승인 작업을 자동 탈취하거나 재실행하지 않는다. crash 뒤 lock이 남으면 프로세스 종료와 event chain을 운영자가 먼저 조사한다. Windows는 해당 디렉터리의 NTFS ACL을 별도로 제한한다. 원장 전체를 수정할 수 있는 관리자에 대한 변조 방지는 독립 보존·외부 감사의 책임이다.

```sh
# 별도 증거 witness 인증서는 firmware signer와 다른 운영 역할이다.
python scripts/secureboot/lifecycle.py init --journal /private/sb-cohort \
  --cohort production-board-v1 --devices node-01,node-02 \
  --witness-pin '<독립 witness 인증서 DER SHA-256>' \
  --current-manager-pin '<기존 Dotger manager K0 DER SHA-256>' \
  --current-uki-pin '<기존 Dotger UKI K0 DER SHA-256>'

# 각 대상 Linux에서 읽기만 수행. 성공한 실제 efivarfs 수집만 발행한다.
python scripts/secureboot/lifecycle.py capture --scope physical --device node-01 \
  --output /private/new-node01-baseline

# witness가 실제 장비·수집 결과를 확인하고 detached CMS를 별도로 서명한다.
# 운영 개인키의 생성/보관/서명 절차는 조직의 HSM 서비스에 따른다.
python scripts/secureboot/lifecycle.py baseline --journal /private/sb-cohort \
  --receipt /private/new-node01-baseline/receipt.json \
  --signature /private/new-node01-baseline/receipt.cms \
  --witness-certificate /public/witness.crt --witness-pin '<동일한 독립 DER pin>'

# 모든 장비 baseline 이후, 서로 다른 공개키의 DER 인증서만 stage 가능.
python scripts/secureboot/lifecycle.py stage-add --journal /private/sb-cohort \
  --manager-certificate /public/manager-k1.cer --uki-certificate /public/uki-k1.cer
python scripts/secureboot/lifecycle.py approve --journal /private/sb-cohort \
  --approve-stage-sha256 '<검토한 operation.json 전체 파일 SHA-256>'
```

`stage-add`는 고정된 원장 head·cohort·장비별 baseline hash·정확한 DER 지문·1시간 유효기간을 `stages/<id>/operation.json`에 넣는다. `approve`가 출력한 경로에서 exact public payload를 취한다. source 또는 staged DER가 바뀌면 승인은 실패한다. 실제 OEM firmware UI 작업 후 **새로** `capture`하고 `observe-add`에 baseline과 동일한 receipt/signature/witness 인자를 전달한다. PK·KEK·dbx의 raw hash와 db attributes는 전후 동일해야 하며 기존 db entry의 중복 수를 보존하고 정확히 새 인증서 두 개만 추가되어야 한다. X509 list의 header는 비어 있어야 하며 비-X509 OEM list는 빈 list·opaque header를 포함한 전체 raw hash와 중복 수를 보존해야 한다. 미등록·미지원 관측을 fixture로 대체하지 않는다.

승인 전 잘못 stage한 후보는 `cancel-stage --approve-stage-sha256 <정확한 stage hash>`로 취소할 수 있고 기존 stage/event는 보존한다. 승인 뒤에는 firmware에서 실행됐는지 불명확하므로 이 명령으로 결과를 버리거나 자동 재시도하지 않는다. readback으로 결과를 먼저 확인한다.

`observe-boot`는 witness가 서명한 `kind=secureboot-boot-validation`, `scope=physical` receipt를 받는다. `deviceId`, 새 `runId`, UTC `observedAt`, `coldBoot=true`, `secureBoot=1`, `setupMode=0`와 `paths`의 `manager/fallback/A/B/R/installer/externalRecovery`가 모두 필요하다. 각 경로는 `success=true`, 정확한 K1 `signerSha256`, 최종 `fileSha256`, 실제 `bootId`, `signatureCount=1`, `verificationSource=sbverify-exact-certificate`를 기록한다. `negativeTests.unsignedDenied`, `unknownKeyDenied`도 true여야 한다. `artifacts`에는 각각 `bootlog`, `signature-verification` 종류의 실제 파일과 길이·SHA-256을 결속한다. 관측은 승인·readback 이후여야 하며 24시간보다 오래된 receipt와 run ID 재사용은 거부한다.

```sh
python scripts/secureboot/lifecycle.py observe-boot --journal /private/sb-cohort \
  --receipt /evidence/node01-k1-boot/receipt.json --signature /evidence/node01-k1-boot/receipt.cms \
  --witness-certificate /public/witness.crt --witness-pin '<독립 DER pin>'
# 모든 장비·복구 경로의 K1-only 부팅 증거가 없으면 아래 명령이 거부된다.
python scripts/secureboot/lifecycle.py stage-retire --journal /private/sb-cohort
python scripts/secureboot/lifecycle.py approve --journal /private/sb-cohort \
  --approve-stage-sha256 '<새 제거 요청 operation.json 전체 파일 SHA-256>'
```

소유자가 검토한 K0 인증서만 db에서 제거한 뒤 `observe-retire`로 새 signed inventory를 제출한다. unrelated db·PK·KEK·dbx 변경은 거부한다. 이 구현의 retirement 방식은 **db에서 K0 신뢰 제거**이며 dbx 배포를 자동 제공하지 않는다. OEM 권한의 dbx 갱신이 필요하면 OEM 도구·서명·복구 호환 인수를 별도로 수행한다. 모든 readback 후 다시 `observe-boot`를 제출하며 이번에는 `negativeTests.oldKeyDenied=true`가 추가로 필요하다. K0+K1 이중 서명을 K1-only 증거로 받지 않는다.

`observe-recovery`는 `kind=secureboot-recovery-drill` receipt에서 현재 `activeSigners`와 `externalRecoveryBooted/internalRecoveryBooted/dataPreserved/signingIssuancePaused/compromisedCredentialsRotated/approvalJournalReconciled=true`, `bootlog`·`incident-audit` raw artifact를 요구한다. 모든 장비의 현재 키 세대에 대한 incident drill이 있어야 `status.operationalEvidenceComplete=true`가 된다. `productionAdmission`은 별도 제품 인수의 책임이므로 항상 false다.

CMS 검증은 receipt 안의 인증서를 신뢰하지 않고 독립 DER pin, `openssl cms -verify -binary -nointern -certfile ... -noverify`로 exact witness 서명을 검증한다. 여기서 `-noverify`는 PKI 체인 대신 독립 exact certificate pin을 trust anchor로 쓰기 위한 것이다. 모든 raw artifact의 길이·해시, 상대경로·symlink·중복 JSON도 검사한다. witness는 사실을 확인하고 서명해야 하며 이 서명은 TPM 원격 증명이나 물리 장비 관측 자체를 만들어 내지 않는다. [OpenSSL CMS](https://docs.openssl.org/3.5/man1/openssl-cms/), [Linux efivarfs](https://docs.kernel.org/filesystems/efivarfs.html), [UEFI Secure Boot 규격](https://uefi.org/specs/UEFI/2.10/32_Secure_Boot_and_Driver_Signing.html). 2026-10-24 확인에서 UEFI HTML 직접 열람은 403이었고 기존 고정 조사 자료와 공식 검색 본문을 함께 사용했다.

추가 fixture 검사는 `python -B -X utf8 -m unittest discover -s scripts/acceptance -p 'test_*.py' -v`와 기존 Secure Boot 검사로 실행한다. ephemeral lab key로 실제 OpenSSL CMS·DER 검증을 시험하지만 운영 키·실제 firmware·HSM·물리 장비를 실행하지 않는다. 원래 128개 planned matrix와 과거 OVMF 증거를 수정하지 않는다. 실물·전원·메모리·WAN 인수 실행/증거 계약은 [hardware-acceptance.md](hardware-acceptance.md)를 따른다.
