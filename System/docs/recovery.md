# 복구와 데이터 보호

## 오프라인 DATA 진단

내부 복구 슬롯 R에서 아래 절차를 진행한다. SSD나 ESP 손상으로 복구 환경에 진입할 수 없다면 원본 SSD를 보존한다. **설치 USB를 사용해 새로 설치하면 기존 DATA를 포함해 선택한 SSD의 내용이 모두 삭제된다.**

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

독립 복구 환경과 백업 키가 있다면 [관리 DB 및 작업 키](backup.md), [이름 있는 볼륨](backup-web-and-volumes.md), [등록된 PostgreSQL·MySQL 앱](backup-application-recovery.md)의 범위를 구분하고 빈 경로에서 먼저 복원할 수 있는지 확인한다. 관리 DB 백업 하나로 컨테이너 볼륨과 장비 전체를 복원할 수 없다.

## 복구 장치 식별

`os/installer/dotger-recovery`는 읽기 전용 OS_STATE의 install.conf를 최대 4096B의 단일 regular 파일로 읽는다. symlink/특수 파일·읽는 동안 변경·누락/중복/미지원 필드·비정규/빈 UUID를 거절하고 DATA_UUID/INSTALL_ID 두 필드가 모두 있어야 한다. 진단 mountpoint도 root 소유의 private 디렉터리를 요구한다. 실패 시 원시 경로·파일 내용·명령 stderr 대신 일반 안내만 출력한다. EOF/입력 중단은 재부팅이나 수리를 실행하지 않는다. DATA 쓰기·암호 재설정·재설치 마법사는 여전히 제공하지 않는다.

## Docker가 시작되지 않을 때

권한이 있는 운영자용 Linux 터미널에서 다음 항목을 확인한다.

```sh
sudo systemctl status data.mount docker containerd
sudo journalctl -u data.mount -u docker -u containerd --no-pager -n 120
sudo findmnt /data
```

DATA 보호 검사가 실패하면 올바른 디스크가 연결됐는지, UUID와 설치 식별자가 일치하는지, 파일시스템이 읽기 전용으로 전환됐는지 확인한다. UUID와 설치 식별자를 임의로 바꾸거나 빈 디렉터리를 만들어 Docker를 강제로 시작하지 않는다.

`docker.service`와 `containerd.service`에는 data.mount 의존성과 guard가 적용되어 있다. `systemctl start docker`, Docker socket activation과 일반 재부팅으로 guard를 우회해서는 안 된다. guard 불일치는 운영 데이터 보호를 위한 실패다.

## 관리 웹만 실패할 때

서비스 상태와 로그를 대조해 중단된 구성요소를 확인한다. 로그를 외부에 공유하기 전에 인증 정보와 사용자 데이터를 제거한다.

```sh
sudo systemctl status dotger-hostd dotger-control dotger-worker
sudo journalctl -u dotger-hostd -u dotger-control -u dotger-worker --no-pager -n 120
sudo docker ps -a
```

기존 백업과 감사 기록을 보존한다. 인증 저장소나 TLS 개인키를 삭제해 소유권을 다시 등록하지 않는다.

## 백업 범위

SSH 개인키, 장비의 TLS 개인키 및 백업 키는 공개 저장소, 지원용 자료와 운영 로그에 포함하지 않는다.

관리 DB와 작업 vault에는 [자동 백업·분리 복원 CLI](backup.md)를 사용할 수 있다. Docker volume·fleet 원장/CA·전체 장비은 이 archive에 포함되지 않는다. 복원 marker가 남은 디렉터리는 control/worker 시작을 차단한다.
