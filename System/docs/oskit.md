# 오프라인 설치·A/B 도구

`python scripts/oskit/oskit.py --help`로 실행한다. 이 도구는 **새 regular file의 GPT 컨테이너**, 비활성 slot의 고정 크기 payload 기록·readback, DATA gate 정책 검사와 읽기 전용 UEFI 상태 관측을 구현한다. 물리 디스크 설치·파일시스템 생성·UKI 서명·부팅 활성화는 제공하지 않는다. 출력은 항상 운영 준비 여부를 구분한다.

## 레이아웃 확인

```powershell
python scripts/oskit/oskit.py layout --size-gib 64 --sector 4096
python -m unittest discover -s scripts/oskit -p test_oskit.py -v
```

레이아웃은 기존 설치기 명세와 동일한 1GiB ESP, 8GiB A/B 각각, 4GiB Recovery, 64MiB OS_STATE, 나머지 DATA다. 512e/4Kn을 지원한다. 테스트는 실제 64/128GiB의 위치 계산과 GPT CRC를 검증하며, 파일 기록 시험은 명시적인 작은 시험 geometry를 사용한다. 대용량 운영 이미지를 만들거나 현재 VM을 수정하지 않는다.

## 컨테이너와 payload 기록

`create-container --workspace <기존-개별-작업폴더> --output <그-안의-새.raw> --size-gib 64`는 새 파일만 만든다. 기존 파일·symlink/junction·하드링크·workspace 밖·`.runtime`는 거부한다. 64GiB 파일의 sparse 처리와 실제 디스크 여유는 파일시스템에 따라 다르므로 용량이 충분한 별도 빌드 저장소에서 실행한다. 실제 장치 경로는 열지 않는다. 정상 생성 후에도 ESP/DATA filesystem과 OS가 없어서 부팅 가능한 이미지가 아니다. 제품 partition type GUID 확정 전용 프로필과 구별하기 위해 Linux generic GPT type을 쓰는 별도 offline profile이다.

`inspect-container --workspace <폴더> --image <파일.raw>`는 protective MBR·주/보조 GPT header/table CRC·양쪽 동일성·정확한 파티션 위치와 이름·고유 PARTUUID를 검사한다.

`stage-slot --workspace <폴더> --image <파일.raw> --source <정확히8GiB.img> --active-slot A --target-slot B --expected-sha256 <인증된-전체파일해시>`는 입력과 대상이 모두 같은 workspace의 regular file일 때만 기록한다. 입력 전체 hash를 먼저 검사하고, 기록 중 hash·fsync·대상 readback 후 다시 GPT를 검사한다. 실패한 inactive bytes는 신뢰하지 않으며 arm하지 않는다. active-slot은 오프라인 호출자가 지정하는 값으로 실제 부팅 슬롯 검출을 대신하지 않는다. 입력 hash의 독립 인증, RAUC CMS/TUF 검증, PE signature와 root verity pair 검증은 후속 필수 계층이다. 이 명령은 활성화하거나 firmware를 수정하지 않는다.

자기 프로세스 간 배타 잠금과 최종 inode 검사를 사용하지만, 호스트 파일시스템을 임의 변경하는 공격자와 경쟁하는 privileged installer의 안전 경계로 사용하지 않는다. 작업 폴더의 접근 권한은 실행 계정에 제한한다. 중간 실패 파일은 진단을 위해 남기며 자동 덮어쓰기·재시도하지 않는다.

## DATA gate

`data-gate --os-intent <파일> --data-intent <파일> --release <id> --epoch <정수>`는 두 journal의 exact schema와 동일 transaction/state/epoch/release를 검사한다. committed 일치만 exit 0, prepared의 migration-only는 exit 10, 불일치·구버전·미지원 schema는 exit 20이다. 이 정책 함수는 구현됐지만 현재 mutable 개발 VM의 서비스 시작 앞에 설치되지 않았다. 두 journal의 crash-safe 생성·initrd root resolver·migration 실행 capability·gate 전에 Docker/SQLite가 열리지 않는 시스템 통합을 완료해야 실제 R2 보호가 된다.

## Secure Boot 관측

`secureboot-status`는 고정된 UEFI 변수 4개와 lockdown을 읽기만 한다. Windows나 비UEFI에서는 unknown으로 보고한다. SecureBoot=1·SetupMode=0·AuditMode!=1 관측과 전체 체인 인증을 분리한다. Audit/Deployed 변수가 없으면 모델 검증 필요로 표시한다. db/dbx inventory, 실제 UKI signer, 음성 부팅, TPM attestation을 검사하지 않으므로 이 결과만으로 Secure Boot 인수를 통과시키지 않는다.

## 관리 서비스의 초기 DATA gate

`internal/bootguard`와 `dotger-bootcheck`는 같은 dual-intent 정책을 실제 서비스 시작 경계에 제공한다. control/worker/hostd는 `--boot-policy` 또는 `DOTGER_BOOT_POLICY_FILE`이 설정되면 인증서·SQLite·원장을 열기 전에 gate를 실행한다. 빈 설정은 기존 개발 실행을 보존한다. configured policy가 없거나 손상됐으면 시작하지 않는다. Linux의 root 소유·group/other 쓰기 금지·regular single-link 파일과 모든 부모 디렉터리의 신뢰를 검사하고 중복/미지 JSON 필드·부재 필드·불일치를 거부한다. Windows에서는 configured 운영 gate를 지원하지 않아 거부한다.

`requireSecureBoot=true`는 SecureBoot=1/SetupMode=0/AuditMode=0 관측을 필수로 한다. AuditMode가 없는 모델은 현재 이 엄격한 구현에서 차단되므로 별도 검토한 모델 프로필을 구현해야 한다. firmware 변수 관측만으로 서명 체인 전체를 인증하지 않는다.

`os/profiles/immutable/`의 예시는 자동 설치되지 않는다. 실제 immutable root가 제공하는 release/epoch 정책과 root 전용 OS_STATE·DATA intent를 만든 뒤 Docker/containerd/control/worker/hostd 각각에 drop-in을 설치한다. Docker가 자체 restart policy로 DATA를 먼저 쓰지 않도록 Docker/containerd에도 gate를 반드시 연결한다. 현재 VM에는 이 예시·바이너리·drop-in을 배포하지 않았으며 기존 VM 인수 결과로 새 gate의 Linux 실기 통과를 주장하지 않는다. migration-only는 일반 서비스를 거부하는 상태일 뿐 migration 실행기를 자동으로 허용하지 않는다. 임의로 intent를 committed로 바꾸는 복구 버튼은 제공하지 않는다.

## 운영 이미지의 남은 게이트

물리 설치 UI와 block-device 안전 실행기, 서명된 live/root 이미지 생성, hardened manager/stub, initrd resolver, dm-verity 연결, LUKS 초기화, RAUC custom backend·ESP arm/health/bless, 독립 Recovery와 실제 정전·firmware 시험은 미완료다. 기존 94개 installer 및 112개 A/B 인수는 이 오프라인 도구 테스트로 합격 처리하지 않는다. 상세 계약은 [설치기](../ResearchData/OS_Research/planning/13_physical_installer_specification.md), [A/B](../ResearchData/OS_Research/planning/14_ab_update_specification.md), [Secure Boot](../ResearchData/OS_Research/planning/15_secure_boot_specification.md)를 따른다.
