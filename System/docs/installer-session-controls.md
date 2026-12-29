# 설치 세션 취소와 정상 종료

## dev2 설치기 교정판 live1

dev2는 설치 파일을 해제한 뒤에도 부팅용 SquashFS가 실행 중인 루트의 하위 계층으로 남았다. USB 매체에는 이 파일이 있고 루트에서는 이 파일을 loop 장치로 읽는다. 따라서 루트를 계속 사용하는 동안에는 USB와 loop 장치를 모두 해제할 수 없었다.

live1은 설치기에서 읽기 전용 매체를 확인한 뒤 [systemd의 initrd 종료 인터페이스](https://systemd.io/INITRD_INTERFACE/)를 준비한다. `/run/initramfs`가 root 전용의 빈 디렉터리인지 확인하고 이 위치에만 32MiB 한도의 tmpfs를 마운트한다. 기존 `/run`의 실행 제한은 변경하지 않는다. 설치된 Debian의 종료 프로그램, 동적 로더와 의존 라이브러리를 복사하고 그 안에서 라이브러리 탐색을 검증한 뒤 마지막에 `shutdown` 진입점을 만든다. 기존 종료 환경이 있거나 준비가 실패하면 `LIVE_EXITRD_UNAVAILABLE`을 기록한다. 이 경우 새 종료 검사를 통과할 수 없다.

1. `LIVE_EXITRD_READY`는 종료용 환경 준비를 뜻한다. 복사한 파일의 총 바이트 수를 기록하며 실제 메모리 사용량과는 구분한다.
2. 콘솔과 broker 중지 후 기존 식별 검사로 설치 파일을 해제한다. 부팅 매체에만 `DefaultDependencies=no`를 적용해 `umount.target`에서 너무 일찍 해제하지 않도록 한다.
3. [systemd 257.13](https://github.com/systemd/systemd/blob/v257.13/src/shutdown/shutdown.c#L415-L549)은 전환 전에도 마운트와 loop 장치 해제를 시도한다. 이때 [일시적인 사용 중 정보](https://github.com/systemd/systemd/blob/v257.13/src/shutdown/detach-loopback.c#L164-L196)가 남을 수 있다. 전환 후 RAM에서 실행되는 종료 프로그램은 이전 루트와 남은 마운트, loop 장치를 정리한다. 설치기에서 장치 번호를 지정해 강제 분리하지 않는다.
4. [검증 도구](../scripts/release/README.md#virtual-ssd-selection-and-shutdown)는 준비와 설치 파일 해제, 루트 전환, 이전 루트 해제 시도, 최종 파일시스템·loop 분리 완료와 전원 종료 순서를 검사한다. 전환 전후 재시도 횟수를 별도로 기록한다. 종료 실패를 무시했다는 메시지가 있거나 로그가 끊기면 실패로 판정한다.

**전원이 완전히 꺼진 뒤 USB를 제거한다.** 설치 파일 해제 또는 RAM으로의 전환만으로는 USB를 제거할 수 없다.

## dev2의 진행 표시

제출 후 5초마다 상태를 확인한다. 단계가 바뀌거나 진행률이 다음 5% 구간에 들어가면 표시를 갱신한다. 수치가 같아도 60초마다 경과 시간을 보여 준다. 120초 동안 변화가 없으면 해당 정체 구간에서 한 번만 주의 문구를 출력한다. 긴 인증·디스크 동기화 중에도 전원과 USB를 유지한다. 설치를 재요청하지 않는다. 성공은 기록 후 재읽기 검증이 끝난 경우에만 표시한다.

## 2026-12-29 dev1 이후 소스의 설치 매체 종료

12월 dev1의 가상 USB 종료 기록에는 `loop0`가 사용 중이었다는 경고가 남았다. 이 기록만으로는 live 루트와 설치용 payload 중 어느 쪽인지 구분할 수 없다. 기존 ISO와 검증 기록은 그대로 두었다.

새 소스에서 준비 서비스는 설치용 SquashFS의 읽기 전용 보안 옵션과 backing 파일을 확인하고 `LIVE_PAYLOAD_IS_LOOP0` 또는 `LIVE_PAYLOAD_IS_NOT_LOOP0`를 기록한다. systemd 실행 ID와 마운트 정보를 해당 부팅의 `/run/dotger-installer/payload-mount.json`에 보관한다. 중지 순서는 콘솔과 broker가 먼저이고 준비 서비스가 그 뒤를 따른다.

준비 서비스는 종료 시 같은 실행 ID, 매체 정책, 마운트 네임스페이스와 ID, 장치, inode, 옵션, backing 파일이 확인된 경우에만 고정된 `/run/dotger-installer/payload`의 정상 마운트 해제를 한 번 요청한다. 강제 해제와 지연 해제, loop 장치 번호를 통한 분리, live 루트나 작업 공간 해제를 시도하지 않는다.

- `LIVE_PAYLOAD_RELEASED`는 payload의 정상 마운트 해제 요청이 성공했다는 뜻이다. live 루트 종료와 loop 장치의 최종 분리는 별도로 확인한다.
- `LIVE_PAYLOAD_RELEASE_SKIPPED`는 보관 기록이 없거나 해당 경로가 더 이상 마운트 지점이 아닌 경우다.
- `LIVE_PAYLOAD_RELEASE_UNCONFIRMED`는 식별 정보 불일치, 사용 중, 시간 초과 등으로 정상 해제를 확인하지 못했다는 뜻이다. 원시 명령 출력은 표시하지 않는다.

dev2의 4GB 가상 USB에서 부팅 로그가 `/run/live/medium//live/filesystem.squashfs`를 `/dev/loop0`로 연결한 것을 확인했다. 설치 파일은 별도 장치로 연결됐고 `LIVE_PAYLOAD_IS_NOT_LOOP0`, `LIVE_PAYLOAD_AUTHENTICATED`, `LIVE_PAYLOAD_RELEASED` 순서로 기록됐다. 설치 파일 마운트 해제 후에도 systemd 종료 중 live 루트용 `loop0`가 사용 중이라는 경고가 발생했다. 게스트의 전원 종료와 프로세스 종료를 확인했다. 강제 분리는 시도하지 않았다. 이후 [live1의 SATA·NVMe 가상 시험](installer-live1-20261229.md)에서 최종 분리까지 확인했다.

## 2026-12-29 설치 전 점검과 진행 표시

아래 변경은 새 빌드용 소스에 포함된다. 이전 R2 ISO는 그대로 유지했다.

1. 스트림 설치기의 후보 목록에서 실행기와 같은 디스크 규격 검사를 적용한다. 물리 프로필은 64GiB~1TiB 내장 SATA/NVMe SSD, 실험용 virtio 스트림은 정확히 64GiB가 필요하다. 논리 섹터는 512 또는 4096바이트이며 크기가 섹터 경계에 맞아야 한다. 디스크를 제외한 사유와 사용 중인 장치에 관한 안내도 이 단계에서 확인할 수 있다.
2. 선택 화면에 장치 전체 식별자, 논리 섹터 크기, 관측한 파티션 수와 파일시스템 종류, 새 DATA 파티션의 예상 크기가 표시된다. 표시되지 않은 파일시스템에도 데이터가 있을 수 있다. 설치 전 다른 장치에 백업하고 확인한다. 설치는 Windows, OEM 복구 영역을 포함해 선택한 디스크 전체를 지운다. 한 번씩 쓰고 다시 읽으므로 이 두 단계의 전송량만 디스크 크기의 두 배다.
3. 시작 시 필요한 3GiB 가용 메모리와 설치 준비 시 재확인하는 여유량을 구분한다. 목록에서 현재 가용 RAM과 작업 공간을 보여 준다. 준비 시점의 1GiB RAM·512MiB 작업 공간 여유를 확인할 수 없으면 목록 조회만 허용한다. 실제 최소 RAM과 지원 장비는 별도 시험이 필요하다.
4. 관리 NIC와 IPv4 설정을 확인한다. 이미지 준비 전 디스크 서명·크기·식별자가 바뀌거나 NIC가 사라지면 메뉴에서 장치를 다시 확인한다. 이미 준비가 시작된 뒤의 오류나 응답 유실은 자동으로 재시도하지 않는다.
5. `target-summary-v1`을 알린 설치기에서는 준비 후 장치 정보가 선택 당시와 일치해야 삭제 확인을 요청한다. 10분짜리 계획의 남은 시간을 표시한다. 만료, EOF, 입력 중단, 문구 불일치 시 삭제 요청을 보내지 않는다. 준비 취소는 아래 절차에 따라 처리한다.

### 쓰기 및 재읽기

`apply-progress`를 알린 설치기에서는 제출 후 같은 planId의 `status`를 5초마다 읽는다. `submitted` 응답에 선택적으로 포함되는 `progress`는 현재 단계 `phase`, 그 단계의 처리량 `completedBytes`, 단계 전체 크기 `totalBytes`, 마지막 변화 이후 경과 시간 `unchangedSeconds`로 구성된다.

| 단계 | 의미 |
| --- | --- |
| `checking_source` | 원본·설치 계획·네트워크 검사 |
| `checking_target` | 대상 재검사와 단독 열기 |
| `writing` | 실제 쓰기가 끝난 바이트 수 |
| `syncing` | 장치에 쓰기 반영 대기 |
| `readback` | 다시 읽어 해시에 반영한 바이트 수 |
| `checking_layout` | 파티션과 장치 재검사, 영수증 처리 |

두 단계의 백분율은 각각 따로 계산한다. **재읽기 100%도 완료 증거가 아니다.** 이전처럼 원장과 저장 상태에 `written_readback_verified`가 확인된 경우에만 정상 종료를 제안한다. 120초 동안 진행 수치에 변화가 없으면 안내를 표시한다. 이때도 전원과 USB를 유지하고 삭제 요청을 반복하지 않는다. 제출 후 콘솔을 중단해도 쓰기는 계속될 수 있다. 진행 정보는 현재 설치 한 건만 메모리에 유지하며 청크마다 디스크에 기록하지 않는다. 실패 시 마지막 단계를 보존하되 명령의 원시 오류 내용은 콘솔에 내보내지 않는다. 작업 공간은 tmpfs이며 정전 후 복구 가능한 영구 원장은 아직 제공하지 않는다.

### 검증 범위

Windows에서 Python 단위 검사로 장치 변경, 초과 용량, 만료·취소, 읽기 결과 손상, 진행 표시와 재제출 차단을 확인했다. 스트림 리더는 한 구간에서 읽을 수 있는 청크의 중복 복사를 줄였다. 32MiB 합성 데이터와 1MiB 청크를 사용하고 `pread`를 모의한 Windows Python 3.12 `tracemalloc` 비교에서 길이와 SHA가 동일했다. 파일 구간 피크 할당은 4,194,804바이트에서 2,097,626바이트로, 빈 구간은 3,145,979바이트에서 2,097,418바이트로 줄었다. 이 측정 범위는 리더의 Python 할당에 한정된다. 새 ISO의 Linux 설치, 전체 메모리, 실제 USB·SSD 성능, 정전과 부팅은 검증하지 않았다.

2026-10-25 소스 프로토콜 추가다. 기존 R2 ISO의 기능이 아니다. inventory의 capability를 확인하고 사용하는 선택 기능이며 루트 broker가 작업 잠금과 고정 작업 공간을 다시 검사한다.

## 준비 취소

`cancel-prepared-plan`이 광고된 경우 `{"operation":"cancel-plan","planId":"plan_<32 lowercase hex>"}`만 보낸다. 일치하는 `plan_ready` 계획이며 제출 상태 파일이 없을 때만 허용한다. broker는 계획 SHA에 결속된 취소 영수증을 먼저 보존한 다음 준비 marker를 취소 상태로 바꾼다. 쓰기를 시작한 작업·결과 불명 작업은 취소하지 않는다.

응답은 `state=cancelled`, 같은 planId, `targetWritesStarted=false`다. 다음 메뉴는 새로운 planId로 명시적으로 준비한다. 취소 기록과 계획 파일을 삭제하지 않는다. 이전 취소가 3회 이하일 때만 다시 준비하므로 한 부팅에서 최대 4개 계획을 준비할 수 있다. tmpfs 용량 검사는 매번 유지한다. 영수증이 없거나 계획 해시가 바뀌면 재준비하지 않는다. 응답이 불명확하면 자동 재전송하지 않는다.

## 완료 후 정상 종료

`poweroff-after-readback`이 광고되고 기록·상태가 모두 `written_readback_verified`일 때만 사용자가 `POWER OFF`를 입력할 수 있다. 요청은 `{"operation":"poweroff","confirmation":"POWER OFF"}`다. broker는 재전송을 차단하는 shutdown intent를 남긴 뒤 고정된 systemd timer로 3초 후 poweroff를 요청한다. 임의 명령·타이머·경로는 받지 않는다. 새 live root에는 `/usr/bin/systemd-run`이 필요하다.

성공 응답 `poweroff_scheduled`는 종료 예약이지 실제 전원 종료의 증거가 아니다. **전원이 완전히 꺼진 뒤 USB를 제거한다.** 요청/응답 불명 시 자동 재전송하거나 곧바로 USB를 제거하지 않는다. 쓰기 전 오류의 종료 UI, 강제 정전 복구, 자동 재부팅은 이 기능에 포함되지 않는다. 현재 테스트는 프로세스 호출을 모의한 계약 검증이며 새 ISO의 실제 종료 인수는 남아 있다.
