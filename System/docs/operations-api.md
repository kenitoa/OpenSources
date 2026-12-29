# 운영 서비스 API

기존 API 및 이미지 계약을 보존하는 추가 경로다. management HTTPS 세션·Host·
Origin·CSRF와 owner/admin 검사를 적용한다. 활성화·업데이트 실행·unknown
재조정에는 owner의 `reviewed:true`가 추가로 필요하다. 비밀·디스크 경로·URL·
셸·인증서 경로를 받지 않는다. HTTP 성공은 작업 접수이며 실제 완료는 원장
조회로 확인한다. 응답 유실 후 mutation을 자동 재제출하지 않는다.

## root 서비스 연결

`DOTGER_UPDATE_ENABLED=1`, `DOTGER_APPLICATION_RECOVERY_ENABLED=1` 또는
control의 대응 CLI 플래그로 개별 활성화한다. 기본값은 비활성이다. 실제 root
서비스·신뢰·복구 profile이 없으면 사용할 수 없다. client는 고정 Unix socket의
실제 peer UID0을 검사하고 Windows에서는 이 신뢰 경로를 제공하지 않는다.

| API | 입력 |
|---|---|
| GET `/api/v1/operations/update` | 없음, 현재 pending/최근 plan |
| POST 같은 경로 | `{operation,parameters,reviewed?}` |
| GET `/api/v1/operations/recovery` | 없음, set/job 원장 |
| POST 같은 경로 | `{operation,parameters,reviewed?}` |

update의 plan `{release}`, apply/cancel `{planId,planSha256}`, status/reconcile
`{}`만 허용한다. plan은 비동기 인증 후 `PLANNED`가 된 정확한 digest만 승인한다.
recovery는 profiles/status `{}`, create `{profileId}`, verify/restore `{setId}`,
activate `{setId,reviewDigest}`만 허용한다. 긴 작업은 root 서비스가 원장을 먼저
저장하고 비동기로 수행한다. control은 intent와 응답 결과를 감사 기록한다.

## fleet 확장

원래 array 목록 endpoint는 유지한다. 새 device-pages/command-pages/audit-pages는
`{items,nextCursor}`를 반환한다. limit 1–100, 불투명 cursor를 사용하며 결과마다
현재 사용자의 권한을 다시 검사한다. command-pages에는 deviceId도 필요하다.

| API | 책임 |
|---|---|
| GET `/api/v1/fleet/device-pages` | ID 순서 keyset 장비 조회 |
| GET `/api/v1/fleet/command-pages` | 생성 시각·ID 역순 장비 이력 |
| GET `/api/v1/fleet/audit-pages` | 생성 시각·ID 역순 감사 이력, admin |
| GET `/api/v1/fleet/operational-summary` | 온라인/대기/unknown/원장 지연, admin |
| GET/POST `/api/v1/fleet/rollouts` | cursor 목록/새 target snapshot |
| GET `/api/v1/fleet/rollouts/{id}` | 원장과 장비별 결과 |
| POST `/api/v1/fleet/rollouts/{id}/actions` | `{action,revision}` CAS |

rollout 입력은 name, operation, targets[{deviceId,generation,targetId?}], canary
1–10, batchSize 1–100, observeSeconds 30–3600, timeoutSeconds 60–86400,
idempotencyKey다. inventory.refresh와 관리 컨테이너 start/stop/restart,
추가 opt-in인 compose.apply/os.update를 지원한다. 배포의 targetId는 root가
등록한 source/target descriptor의 SHA-256이며 원격 URL/이미지명/셸을 받지 않는다.
웹은 단일 장비도 같은 배포 계획에서 선택할 수 있다.

관리 control에는 `DOTGER_FLEET_DEPLOYMENTS_ENABLED=1`과 fleet-db를,
별도 device listener에는 `--control-db /data/system/db/control.db`를 지정한다.
listener는 읽기 전용으로 현재 사용자의 owner/admin 역할을 다시 확인한 뒤
CA키로 command/device/generation/artifact/request/actor/5분 만료를 서명한다.
장비는 별도로 `--allow-compose-deployments`, `--allow-os-updates`를 켜야 하며,
각 local catalog·manager 공개 인증서 pin·사용자 mapping이 필요하다. Compose
service는 `DOTGER_FLEET_DEPLOYMENT_CATALOG`으로 root가 제공한 비밀 없는
등록 파일을 읽는다. OS는 고정 root opt-in/catalog을 사용한다.

agent는 delegating intent를 먼저 저장한 뒤 한 번만 local service에 위임한다.
ACK가 사라지거나 재부팅해도 같은 전체 fingerprint로 조회만 한다. 진행 중
명령은 state=leased를 유지하고 in_progress 결과로 10분씩 연장하되 접수 후
24시간을 넘기지 않는다. 만료·unknown은 자동 재실행하지 않는다. OS 성공은
실제 다른 bootID의 BLESSED 증거, 복귀는 ROLLED_BACK 증거를 요구한다.
Compose 성공은 현재 revision/source CAS·고정 definition·모든 서비스의
명시적 healthy 상태를 요구한다. healthcheck 없는 서비스는 성공시키지 않는다.

첫 advance는 canary만 원자적으로 enqueue한다. 다음 advance는 결과와 새
inventory의 엔진/컨테이너 상태를 확인한 뒤 관찰 기간을 시작한다. 관찰 기간이
지난 후 명시적으로 다음 batch를 승인한다. 매번 generation/online/certificate/
busy/권한/유지보수를 재검사한다. 보고된 inventory는 원격 attestation이 아니다.
배포는 별도 `/fleet/v1/commands/{id}/observations`로 현재 command에 결속된
증거를 갱신한다. terminal 결과는 불변이다. 실패/unknown 관측은 즉시 이전
good 증거를 무효화하고 같은 옛 proof의 재전송으로 되살리지 못한다. 모든
기존 canary가 관찰 종료 이후의 새 proof와 inventory를 보고해야 진행한다.
agent는 최근 24시간의 단독 배포 최대100개와, manager가 현재 identity에 지정한
진행·일시중지 rollout의 성공 명령을 15초 간격으로 읽기 전용 관측한다. active
watch는 기간이 지나도 유지되며 1,000개를 넘으면 진행을 거절한다. watch endpoint는
명령 ID만 보내며 실행 권한을 추가하지 않는다. 로컬 원장이 유실·불일치하면
기존 good 증거를 무효화하며 Start를 호출하지 않는다. 서비스와 agent는 영속
관측 원장을 유지한다.
실패/unknown은 pause하며 재실행하지 않는다. pause 중 queue handoff를 막는다.
abort는 queued를 실패, 전달된 명령을 needs_attention으로 보존한다.

## 복원 후 fleet 신원 격리

원본 CA와 agent 원장은 보존한다. control/fleet를 중지한 Linux root에서 복구
증거 SHA를 지정해 다음을 실행한다. 다른 control/fleet 프로세스가 보이거나
검사하지 못하면 거절한다.

```text
dotger-fleet --db RESTORED_LOCAL_DB --quarantine-restored-state ARCHIVE_EVIDENCE_SHA256
```

모든 복원된 장비를 폐기하고 generation을 올리며 pairing을 제거하고 queued를
실패, 전달된 명령을 unknown, rollout을 abort한다. 장비 소유자의 새 등록 전에는
명령을 보내지 않는다. 오프라인 복구 명령은 HTTP에 노출하지 않는다.

## 배포와 롤백

fleet의 additive `0002_rollouts.sql`, `0003_delegated_commands.sql`,
`0004_deployment_observations.sql`은 버전별 transaction으로 적용된다. 먼저 DB
일관 백업을 확보하고 새 바이너리를 배포한다. 롤백 시 모든 새 작업과 listener를
중지하고 검토한 DB 백업과 이전 바이너리를 함께 복구한다. 원장을 삭제하거나
이전 인증서를 자동 복구하지 않는다. 외부 장비·WAN·HA·장기 운용은 별도 인수다.
manager와 update 대상 agent를 같은 OS에 두고 자기 자신을 업데이트하는 운영은
지원하지 않는다. manager의 leased 원장이 남아 있는 경우 drain이 막혀 안전하게
중단한다. 관리 서버는 별도 장비에서 실행한다.
