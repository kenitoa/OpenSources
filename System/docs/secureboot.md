# Secure Boot 빌드와 키 관리

## 지원 범위

이 문서는 별도의 EFI 빌드 절차를 설명한다. 공개 USB 개발판은 Secure Boot를 끈 UEFI x86_64 환경에서 사용한다.

`scripts/secureboot/secureboot.py`는 systemd 257.13 원본 archive의 SHA-256을 고정하고, 정확한 소스 anchor를 확인한 뒤 제품용 EFI patch를 생성한다. 별도 Linux builder에서 manager와 stub를 실제로 컴파일하고 UKI를 조립한다. firmware의 PK·KEK·db·dbx를 읽거나 변경하는 명령은 이 도구에 없다.

제품 manager는 boot ESP의 `dotger-*.efi` Type 2 UKI만 열거한다. Type 1, XBOOTLDR, 다른 OS·EFI shell 자동 항목, 외부 EFI driver, 자동 키 등록을 제거했다. UKI 적재는 firmware `LoadImage()`를 직접 사용한다. OEM db 신뢰를 유지하는 프로필이므로 다른 제조사 signer의 실행까지 독점적으로 차단한다는 뜻은 아니다.

stub는 LoadOptions·shell 인자·`@profile`을 무시하고 `.profile` UKI를 거부한다. 전역·UKI별 addon, SMBIOS 추가 명령행, sidecar credential·raw·sysext·confext를 커널 실행 전에 차단했다. 지원하지 않는 feature bit도 제거했다. embedded kernel·initrd·cmdline은 필수다. production 빌드는 SecureBoot=1, 관측 가능한 SetupMode=0, AuditMode가 존재하면 0인 상태를 요구한다. development 빌드는 부팅 개발 전용이다.

이 구현은 **HSM 운영 인수·물리 장비의 db 등록·dbx 호환·TPM 원격 증명·물리 설치 완료를 증명하지 않는다.** 자동 출력의 `firmwareBootVerified`, `physicalAcceptanceVerified`, `productionAdmission`은 증거 없이 true가 되지 않는다.

## 격리 Linux 빌드

기존 장비의 DATA를 가진 실행 OS를 빌더로 사용하지 않는다. 새 작업 디렉터리와 Debian 13 Linux builder에서 실행한다. 필요한 도구는 Python 3, meson, ninja, gcc, binutils, pkg-config, Jinja2, pyelftools 및 systemd configure가 요구하는 개발 패키지다. UKI 조립에는 ukify 257, 개발 서명에는 OpenSSL과 sbsigntool이 필요하다.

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

## 서명과 독립 검증

개발 키는 저장소 밖의 private builder 경로에 별도로 생성하고 owner만 읽을 수 있게 한다. 운영 키 생성 명령을 자동 실행하지 않는다. 실제 운영 서명은 별도 HSM·승인 서비스가 담당해야 한다.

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

정상 교체는 K1 db 추가 → 모든 manager/A/B/R/설치·외부 Recovery를 K1-only로 준비 → 실제 cold boot·fallback·Recovery → K0 의존성 0 확인 → 권한 있는 K0 신뢰 제거·폐기 순서다. OEM KEK 권한 없는 원격 서비스가 자동 dbx 변경을 보장하지 않는다. DATA 마이그레이션과 키 폐기는 같은 전환으로 묶지 않는다.

`scripts/secureboot/signer.py`는 운영 서명 서비스의 명령행 adapter를 제공한다. 두 개의 독립 pinned approver 공개키가 같은 요청을 CMS로 승인해야 한다. 요청에는 정확한 unsigned 파일 해시·서명 인증서 DER 해시·role·release·production profile·nonce·request ID·15분 이하 UTC 유효기간을 넣는다. 두 인증서의 SPKI가 같으면 두 사람으로 세지 않는다. 입력과 요청은 private 경로에 고정한 뒤 검사하며 HSM 호출 전에 nonce·request 원장을 fsync한다. 재실행은 기존 예약을 탈취하지 않고 중단돼도 자동 서명 재시도하지 않는다.

adapter는 PKCS#11 provider URI만 허용하고 PIN·PIN source·query가 포함된 URI와 파일 개인키를 거부한다. 기존 서명이 없는 approved hardened PE만 `systemd-sbsign` provider에 넘긴다. 출력은 exact certificate·단일 signature·실행 코드 동일성을 재검증한다. HSM PIN은 요청·CLI·환경 출력이 아닌 별도로 보호된 provider integration에서 제공해야 한다.

실제 HSM non-exportable 설정·인증·독립 두 사람의 운영·CAS ACL·원장 외부 보존·유출 대응·quorum backup·firmware 모델별 등록·폐기·키 교체는 후속 인수가 필요하다.
