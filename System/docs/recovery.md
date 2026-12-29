# 개발 VM 복구와 데이터 보호

## 2026-12-29 dev1 이후 소스의 오프라인 DATA 진단

이 절차는 새 소스로 만든 **내부 Recovery 슬롯 R**에서 사용한다. 기존 12월 dev1과 이전 R2 ISO에는 새 검사 메뉴가 없다. SSD나 ESP 손상으로 Recovery에 진입할 수 없다면 SSD를 보존한다. 설치 USB에서 새로 설치하면 대상 SSD의 파티션과 DATA까지 지워진다. 현재 설치 USB에는 기존 DATA를 보존하는 재설치 기능이 없다.

1. 디스크가 자주 사라지거나 읽기 오류가 반복되면 전체 검사를 생략한다. 메뉴 `3`에서 `POWER OFF`를 정확히 입력해 정상 종료하고 원본을 오프라인으로 분리해 보존한다. 메뉴 `0`은 재부팅이다.
2. 메뉴 `1`에서 먼저 장치 연결 상태를 확인한다. 로컬 콘솔은 슬롯 R, 읽기 전용 ext4 루트, 실제 루트 장치와 검증 매퍼의 일치, verity 상태 V, 부팅 디스크의 OS_STATE 5번·DATA 6번 파티션을 확인한다. OS_STATE만 `ro,noload,nodev,nosuid,noexec`로 연결해 설치 식별 정보를 읽은 뒤 분리한다. DATA는 마운트하지 않는다.
3. `osState`의 슬롯과 인수 여부는 OS_STATE에 기록된 값이다. `recordedAccepted=false`이면 첫 부팅 점검 결과를 먼저 확인한다. `pendingUpdateRecord=true`이거나 `migrationState=prepared`이면 두 파티션의 사본을 함께 보존한다. 강제 슬롯 전환, 구버전 시작, 업데이트 기록 삭제를 피한다. `osState=null`은 기록을 판독할 수 없다는 뜻이다. OS_STATE 기록만으로 DATA의 버전 호환성과 부팅 가능 여부를 판정할 수 없다.
4. 장치가 안정적이고 UUID와 ext4가 일치하며 DATA가 마운트되지 않은 경우 메뉴 `2`에서 `CHECK`를 입력한다. Enter로 취소할 수 있다. 검사 중에는 Ctrl+C로 중단할 수 있다. 검사기는 최대 30분, 프로세스당 가상 주소 공간은 512MiB로 제한한다. 저장 장치 자체의 I/O 지연 때문에 중단 요청이 즉시 끝나지 않을 수 있다.

| `dataCheck` 결과 | 다음 조치 |
| --- | --- |
| `blocked`, `busy`, `changed` | 장치 식별, 마운트 상태, 사용 중인 장치를 점검한다. UUID 교체와 강제 마운트 해제를 피한다. |
| `journal_pending`, `external_journal` | 저널 재생과 전체 검사를 건너뛰었다. 전원 중단 이후의 미반영 기록을 손상으로 단정하지 않는다. 원본에서 저널을 재생하지 않는다. |
| `issues_reported` | 파일시스템 문제가 보고됐다. 수리는 수행하지 않았다. 원본을 오프라인으로 보존하고 독립 사본 또는 검증한 백업에서 복구한다. |
| `unavailable`, `timed_out`, `cancelled`, `inconclusive` | 검사 결론이 없다. 도구 누락이나 제한 초과도 여기에 해당한다. 원본을 보존하고 별도 환경에서 조사한다. |
| `no_errors_reported` | 이번 읽기 전용 검사에서 보고한 오류가 없다. 사용자 파일, 앱·DB 일관성, 설치 마커, 백업 복원 가능성은 별도 확인한다. |

검사기는 DATA를 읽기 전용·배타적으로 열고 장치 번호, 마운트 상태, [ext4 주 슈퍼블록](https://docs.kernel.org/filesystems/ext4/super.html)의 매직·UUID·저널 정보를 다시 확인한다. 조건이 맞을 때만 그 파일 디스크립터를 [e2fsck](https://man7.org/linux/man-pages/man8/e2fsck.8.html)의 `-f -n` 검사에 전달한다. 파일명과 원시 도구 출력은 수집하지 않는다. 결과를 반환하기 전에 장치와 슈퍼블록을 다시 대조한다. DATA 쓰기, 자동 수리, 암호 변경, Docker 실행은 허용하지 않는다.

독립 복구 환경과 백업 키가 있다면 [관리 DB 및 작업 키](backup.md), [이름 있는 볼륨](backup-web-and-volumes.md), [등록된 PostgreSQL·MySQL 앱](backup-application-recovery.md)의 범위를 구분하고 빈 경로에서 먼저 복원 시험을 한다. 관리 DB 백업 하나로 컨테이너 볼륨과 장비 전체를 복원할 수 없다. 아래 SSH 예시는 개발 VM 전용이다.

## 2026-10-25 immutable Recovery 소스 보강

`os/installer/dotger-recovery`는 읽기 전용 OS_STATE의 install.conf를 최대 4096B의 단일 regular 파일로 읽는다. symlink/특수 파일·읽는 동안 변경·누락/중복/미지원 필드·비정규/빈 UUID를 거절하고 DATA_UUID/INSTALL_ID 두 필드가 모두 있어야 한다. 진단 mountpoint도 root 소유의 private 디렉터리를 요구한다. 실패 시 원시 경로·파일 내용·명령 stderr 대신 일반 안내만 출력한다. EOF/입력 중단은 재부팅이나 수리를 실행하지 않는다. DATA 쓰기·암호 재설정·재설치 마법사는 여전히 제공하지 않는다. 아래 개발 VM 절차와 immutable Recovery는 서로 다른 실행 환경이다. 새 보강은 기존 R2 ISO에 포함되지 않았고 실제 Recovery 부팅/mount 인수는 남아 있다.

## Docker가 시작되지 않을 때

```powershell
python scripts/vm/ssh.py -- sudo systemctl status data.mount docker containerd
python scripts/vm/ssh.py -- sudo journalctl -u data.mount -u docker -u containerd --no-pager -n 120
python scripts/vm/ssh.py -- sudo /usr/local/libexec/dotger-data-guard
python scripts/vm/ssh.py -- sudo findmnt /data
```

data guard가 실패하면 `/data`에 새 디렉터리를 만들어 Docker를 강제로 시작하지 않는다. 올바른 VM DATA disk가 연결됐는지, UUID·install marker가 일치하는지, filesystem이 read-only로 내려갔는지 확인한다. UUID나 marker를 바꿔 실패를 덮는 것은 다른 장치의 데이터를 잘못 연결할 수 있다. 정상 종료 후 OS/DATA qcow2, backing image, UEFI variables를 함께 복사해 복구 사본을 확보한다.

`docker.service`와 `containerd.service`에는 data.mount 의존성과 guard가 적용되어 있다. `systemctl start docker`, Docker socket activation과 일반 재부팅으로 guard를 우회해서는 안 된다. guard 불일치는 운영 데이터 보호를 위한 실패다.

## 관리 웹만 실패할 때

SSH 복구 계정은 웹 DB 또는 Docker daemon이 작동하지 않아도 사용할 수 있다. 아래에서 고장 난 계층을 구분한다.

```powershell
python scripts/vm/ssh.py -- sudo systemctl status dotger-hostd dotger-control dotger-worker
python scripts/vm/ssh.py -- sudo journalctl -u dotger-hostd -u dotger-control -u dotger-worker --no-pager -n 120
python scripts/vm/ssh.py -- sudo docker ps -a
```

인증 저장소나 TLS key를 삭제해 소유권을 다시 등록하는 방식은 복구 절차가 아니다. 먼저 backup과 감사 기록을 보존하고, 장치 소유권을 확인하는 별도 절차를 수립한다. 초기 개발 단계에는 물리 현장용 독립 콘솔과 오프라인 reset workflow가 아직 없다.

## 백업 범위

VM이 **정상 종료한 상태**에서 다음을 함께 보존하면 개발 VM 전체를 재현하는 기초 사본이 된다.

- `.runtime/vm/os.qcow2`와 해당 backing `.cache/vm/debian-13-genericcloud-amd64.qcow2`
- `.runtime/vm/data.qcow2`
- `.runtime/vm/uefi-vars.fd`, `vm.json`
- 사용한 `os/versions.lock.json`, payload SHA256 inventory

SSH private key와 guest TLS identity는 별도 민감자료다. 공개 저장소, 지원 bundle 또는 일반 로그에 넣지 않는다. 실행 중 qcow2 복사는 일관된 backup이라고 보장할 수 없다. 개발 VM 전체 복사도 개별 DB와 volume의 application-consistent backup·독립 복원 시험을 대체하지 않는다.

관리 DB와 작업 vault에는 새 [자동 백업·분리 복원 CLI](backup.md)를 사용할 수 있다. Docker volume·fleet 원장/CA·전체 VM은 이 archive에 포함되지 않는다. 복원 marker가 남은 디렉터리는 control/worker 시작을 차단한다. [OS gate와 오프라인 도구](oskit.md) 및 [통합 배포 계약](phase2-integration.md)을 확인한다.

## 전원 차단과 rollback

호스트에서 QEMU 강제 종료는 전원 차단에 해당한다. 다음 부팅에서 ext4 journal recovery와 작업의 interrupted 상태를 확인해야 한다. 현재 profile은 writable Debian root와 단일 OS overlay를 사용하므로 A/B rollback 기능이 없다. 향후 OS slot 전환과 DATA restore는 별개로 구현하며, OS downgrade 시 schema 호환성을 확인해야 한다.

호스트 물리 디스크 초기화, WSL 설치·기능 활성화, Windows 재부팅, 운영 데이터 삭제는 이 개발 workflow에 포함되지 않는다.
