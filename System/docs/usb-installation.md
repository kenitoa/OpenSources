# USB 설치와 자동 실행

**2026-12-29 설치기 교정판(dev2-live1)**은 [설치 ISO](../../dotger-os-preview-amd64.iso), [설치 안내](../artifacts/releases/dotger-os-preview-20261229-dev2-live1/README.ko.md), [가상 장비 검증 기록](installer-live1-20261229.md)을 확인한다. 설치할 OS는 dev2와 동일하며 부팅 USB를 해제하는 종료 절차가 바뀌었다. **USB 작성 시 해당 USB 전체가 지워지고 설치를 승인하면 선택한 SSD 전체가 지워진다. 전원이 완전히 꺼진 뒤 USB를 제거한다.**

**2026-12-29 두 번째 개발판(dev2)**은 [다운로드 폴더](../artifacts/releases/dotger-os-preview-20261229-dev2/index.html), [전용 SSD 설치 안내](../artifacts/releases/dotger-os-preview-20261229-dev2/README.ko.md), [운영 기능과 검증 범위](operations-upgrade-20261229.md)를 확인한다. 쓸 때 선택한 USB가 초기화되며 설치를 승인하면 선택한 SSD의 모든 파티션이 삭제된다.

2026-12-29 첫 개발판(dev1)은 [별도 다운로드 폴더](../artifacts/releases/dotger-os-preview-20261229-dev1/index.html), [설치 안내](../artifacts/releases/dotger-os-preview-20261229-dev1/README.ko.md), [검증 결과](platform-upgrade-20261229.md)를 확인한다. 4GB 가상 USB에서 새 64GiB 가상 SSD에 설치하고 USB 없이 부팅했다. 아래 R2의 설치·SSD 부팅 기록은 10월 이미지에만 해당한다.

2026-11-03 용량 기준: Docker 관리 인터페이스를 유지하며 설치 ISO를 제조사 표기 4GB USB 안에
수용한다. Windows 형태의 데스크톱은 이번 용량 작업에 추가하지 않는다.
개발용 VM과 설치 USB를 구분한 [보관·용량 정책](storage-and-usb-budget.md)을 참고한다.

새 소스의 개선/미완료 상태는 [50항목 진행표](installation-remediation-status-20261025.md)를 따른다. **기존 R2 다운로드에는 새 입력 검증·계획 취소·정상 종료 UI가 들어 있지 않다.** 듀얼 부트·데스크톱·Windows 앱·ARM/BIOS는 사용자 요구에 포함되었으나 현재 ISO가 지원한다는 뜻은 아니다.

설치 전에 Windows/사용자 파일/OEM 복구를 별도 장치에 백업하고 복구 가능한지 확인한다. Windows가 있는 다른 디스크를 보존할 경우 BitLocker 복구 키를 확보하고 장비 제조사의 부팅 설정 절차를 확인한다. 설치 메모리는 MemAvailable 3GiB gate가 있으며 4GiB VM 통과만으로 모든 4GiB PC의 설치 성공을 보장하지 않는다. 최초 등록 코드는 15분 뒤 만료되고, 등록 전 로컬 콘솔 `R`로 다시 발급한다. 등록 후 비밀번호 재설정 기능은 아니다.

설치 전 [Windows 설치 관점의 전체 점검 50항목](windows-style-installation-audit-20261025.md)을 함께 확인한다. 현재 개발판은 기존 Windows 보존 설치나 일반 PC 전체의 물리 호환성을 보장하지 않는다.

Dotger OS의 설치 흐름은 **ISO 다운로드 → USB 부팅 → SSD 설치 → USB 제거 →
SSD 부팅 때 Docker·관리 서비스 자동 실행**이다. 설치된 OS에 Node.js/npm/Go
개발 도구를 별도로 설치하거나 Windows에서 start.cmd를 실행할 필요가 없다.
관리 화면은 같은 네트워크의 다른 PC 브라우저로 연다. 대형 데스크톱과 로컬
브라우저를 포함하지 않는 Linux appliance 구성이다.

## 현재 릴리스 범위

새 `development-physical-ssd-stream-v1`은 UEFI x86_64·Secure Boot off의 개발
미리보기다. 기본 inventory-only와 virtio lab 프로필은 유지한다. 새 프로필은
장비가 SATA/NVMe라고 보고하는 nonremovable 전체 디스크만 후보로 받고 USB,
mounted/swap/holder/open FD, RAID/LVM 구성원, 안정된 serial/WWN 또는 diskseq가
없는 대상을 거절한다. 실제 물리 USB/SSD 인수는 장비 확보 뒤 별도로 수행한다.
운영 Secure Boot 지원이나 물리 인수 완료 표시로 승격하지 않는다.

교정판 [R2 개발 미리보기 ISO](../artifacts/releases/dotger-os-preview-20261024-r2/dotger-os-preview-amd64.iso)는
1,731,713,024B(약 1.613GiB)다. [다운로드 안내](../artifacts/releases/dotger-os-preview-20261024-r2/README.ko.md)와
[공개 catalog](../artifacts/releases/dotger-os-preview-20261024-r2/catalog.json)를 함께 제공한다.
R2는 가상 USB에서 빈 64GiB SATA SSD에 전체 기록·재읽기를 수행하고, 정상 종료 후
동일 SSD를 읽기 전용 원본으로 삼은 새 4GiB VM에서 USB 없이 부팅하는 시험을 통과했다.
Docker·관리 서비스 자동 시작, HTTPS 60초·새 부팅 상태 30초, AppArmor·verity·DATA 상태와
정상 종료를 [최종 검증 기록](../artifacts/evidence/usb-release-20261024-r2/validation.json)에 연결했다.
이는 물리 USB·SSD와 최소 RAM 인수를 대신하지 않는다.
첫 ISO는 설치 완료 영수증 오류로 배포를 보류했으며, 실패 기록과 교정판의 실제
검증 상태는 [릴리스 검증 기록](usb-release-validation.md)을 따른다.
다운로드 ISO는 2GiB 상한을 적용하며 최신 크기는 각 릴리스 catalog의 실측값을 따른다.
Linux runtime7개와 현재 web만 추출한 새 payload는약69MiB다. 이 payload만으로
OS가 부팅되는 것은 아니며 최종 ISO에는 커널·모듈·root/recovery가 함께 들어간다.

| 구분 | 기준 |
|---|---|
| 다운로드 | 단일 hybrid ISO,2GiB 이내여야 게시 가능 |
| 설치 USB | ISO 전체가 들어가는4GB 이상 매체, 기존 내용 삭제 |
| 설치 대상 | 실제64GiB 이상~1TiB SATA/NVMe,512/4096 논리 sector, 전체 내용 삭제 |
| OS 예약 공간 | A/B 각8GiB, Recovery4GiB, ESP1GiB, state64MiB; 나머지 DATA |
| 첫 실행 | OS 자체의 패키지 설치/온라인 download 불필요, 앱 이미지 pull은 별도 |
| 메모리 | 설치·후속 부팅은 4GiB VM에서 통과; stream 설치 준비 시 실제 MemAvailable 3GiB 이상 필요, 최소 RAM 인수는 미완료 |

시중 표기64GB는64GiB보다 작으므로 128GB급 이상의 전용 SSD를 권장한다.
디스크 모델 이름이 아닌 설치 화면의 실제 byte/GiB 용량으로 판단한다.
예약 파티션 크기, 파일의 실제 사용량과 다운로드
압축 크기는 서로 다른 값이다. Docker 이미지·앱 데이터가 늘면 DATA 사용량도 늘어난다.
현재 stream 설치기는 2GiB 작업 tmpfs와 1GiB 여유를 요구한다. 따라서 계획된
1536/2048MiB 설치 시험은 이 경로로 통과할 수 없으며 저메모리 지원 완료로 표시하지 않는다.

## 다운로드와 USB 만들기

배포 폴더의 `index.html`, `catalog.json`, `SHA256SUMS`, `verify.py`, 한국어 안내와
ISO를 함께 제공한다. `python verify.py` 또는 PowerShell `Get-FileHash -Algorithm
SHA256 IMAGE.iso`로 실측 해시를 비교한다. checksum은 전송 무결성 검사이며
독립적으로 확인한 공식 서명/신뢰 경로를 대신하지 않는다. 다운로드 catalog를
별도 신뢰 경로에서 확인했다면 verifier의 expected catalog SHA 옵션을 함께 쓴다.

**USB 기록은 선택한 USB 전체 내용을 지운다.** 실제 대상이 확인되지 않은 현재
작업에서 USB 기록을 실행하지 않는다. 사용자가 매체를 만들 때 Rufus의 장치
모델·용량을 확인하고 해당 ISO를 선택한 후 DD 이미지 모드로 기록한다. 이 ISO는
read-only iso9660 매체 관측을 요구하므로 추출 복사하는 ISO 모드로 바꾸지 않는다.
Rufus가 모든 배포판에 DD를 기본 권장한다는 뜻은 아니다.

## SSD 설치

1. 필요한 SSD 데이터를 먼저 백업한다. 개발 미리보기는 전체 삭제 새 설치이며
   데이터 보존 재설치·Windows 듀얼 부트·자동 파티션 축소를 제공하지 않는다.
2. UEFI 부팅 메뉴에서 USB를 선택한다. 현재 개발판은 Secure Boot를 끈 환경을
   관측해야 실행된다. 펌웨어 키를 자동 등록/초기화하는 명령은 제공하지 않는다.
3. 설치 화면에서 대상 모델·실제 크기·serial suffix를 확인하고 전용 SSD를 고른다.
   유선 NIC와 DHCP 또는 정적 IPv4 설정을 선택한다.
4. 서명 release·모든 root/verity·현재 대상 identity를 확인하는 준비를 기다린다.
   이때64GiB raw 파일을 RAM에 만들지 않고 인증된 입력을 순차 공급한다.
5. **선택 SSD 전체 데이터가 삭제됨**을 검토하고 화면에 나온 정확한 `ERASE ...`
   문구를 입력한다. 디스크 경로를 직접 입력하거나 자동 unmount하지 않는다.
6. 전체 기록·readback 성공을 확인한 뒤 정상 종료한다. USB를 제거하고 SSD로
   부팅한다. 결과 불명/실패면 원장을 보존하고 같은 erase 요청을 반복하지 않는다.

설치 중 `submitted`가 반복되는 것은 작업 접수 상태이며 완료 표시가 아니다.
별도의 기록·readback 성공 안내를 확인하고 종료한다. 이 상태에서 삭제 요청을
다시 입력하거나 설치 USB를 제거하지 않는다.

## 켠 뒤 바로 사용

첫 부팅에서 장비별 identity·TLS·vault·관리 DB를 새로 만들고 Docker와 관리
서비스를 자동 시작한다. root/verity·DATA binding·Docker·HTTPS를 새로 확인한다.
장비 콘솔의 HTTPS 주소와 인증서 지문을 확인하고 다른 PC에서 접속해 최초
소유자를 등록한다. 콘솔의 일회용 등록 코드, 사용자 이름과 12자 이상의
비밀번호를 입력한다. 코드는 15분 뒤 만료되며, 등록 전 만료됐다면 장비의
로컬 콘솔에서 `R`을 눌러 관리 서비스를 재시작하고 새 코드를 발급받는다.
최초 등록에는 이 로컬 콘솔 확인이 필요하다. 공통 기본 비밀번호나 자동
관리자 로그인은 없다.

서비스가 준비되지 않았다면 콘솔 상태와 진단을 확인한다. 부팅 메뉴가 보인 것과
제품 health/소유자 등록/앱 실행이 성공한 것은 구분한다. 앱 스토어·DB 컨테이너의
이미지는 별도 offline OCI pack이 없으면 최초 사용 시 네트워크가 필요하다.

## 빌드·검증·배포

`scripts/release/payload.py`는 최신 빌드의 정확한7개 Linux ELF와 현재 index가
참조하는 assets만 검증·추출한다. `build_usb.py`는 격리 Linux builder의 새
namespace에서 root/recovery·개발 CMS release·complete raw·hybrid ISO를 조립한다.
`usb_image.py`는 regular ISO 파일의 GPT/EFI/ElTorito/FAT 구조만 읽기 전용 검사한다.
`publish.py`는 receipt 해시·ISO 실측·명시한 개발 프로필·크기 상한을 확인하고
새 다운로드 디렉터리만 게시한다. 개인키·개인 DATA·시험 로그는 공개하지 않는다.

```powershell
python scripts/release/payload.py --release-dir .runtime/operations-release-20261024-cd7117ed --output NEW_PAYLOAD_DIRECTORY
python scripts/release/usb_image.py inspect NEW_INSTALLER.iso
# build/publish의 실제 경로·receipt digest는 해당 실행 기록에서 확인한다.
python -X utf8 -m unittest discover -s scripts/release -p test_*.py -v
```

기존 ISO와 원본 VM을 덮어쓰지 않는다. 새 릴리스에 문제가 있으면 배포를 보류하고
이전 검증 파일을 유지한다. 개발 키 서명·VM 통과를 OEM Secure Boot·물리·정전·
장기 안정성 인수로 바꾸지 않는다.

공식 근거:
[Debian USB 이미지 기록](https://www.debian.org/releases/stable/amd64/ch04s03.en.html),
[Debian 이미지 진위 검증](https://www.debian.org/CD/verify),
[Rufus FAQ](https://github.com/pbatard/rufus/wiki/FAQ).
