# 다중 장비 관리 실행 안내

2026-10-18 기준, 관리 웹과 별도 장비 HTTPS 서비스, 장비에서 바깥으로 접속하는 agent, SQLite 작업 원장까지 구현했다. 장비 목록·등록·장비별 권한·관리 대상 컨테이너 시작/중지/재시작·결과 확인·폐기·재등록을 제공한다. 실제 외부 장비, 방화벽/NAT, 장시간 단절, 실기 전원 차단은 아직 인수하지 않았다.

## 구성과 신뢰 경계

```text
기존 HTTPS 관리 웹 → 세션/Host/Origin/CSRF → fleet 관리 API → fleet.db
                                                               ↑
장비 agent → HTTPS 등록/상호 TLS → dotger-fleet 장비 API ─────────┘
     ↓ 로컬 UID/Unix 소켓·타입 제한
  기존 hostd → 관리 대상 컨테이너만 조작 → 로컬 Docker Engine
```

관리 서버는 장비의 Docker TCP 포트나 SSH/shell을 열지 않는다. 장비가 지정한 관리 서버 origin으로 접속한다. 장비 API에서 받은 호스트명·Unix 소켓 경로·Docker API 경로·명령어를 실행하는 기능은 없다. agent의 컨테이너 조작은 장비 로컬 `--allow-container-actions`로 별도 허용해야 한다. 기본은 inventory 수집이다.

관리 웹의 owner/admin은 모든 장비를 관리한다. operator/viewer는 명시적으로 부여한 장비 grant가 있어야 해당 장비를 볼 수 있다. operator grant와 전역 operator 이상 권한이 함께 있어야 작업할 수 있다. 전역 viewer에게 operator grant를 주어도 변경 권한은 생기지 않는다. 사용자·역할은 기존 검증된 세션에서 전달하며 HTTP 헤더를 신뢰하지 않는다.

## 빌드 및 활성화

`npm run build`는 기존 프로그램과 함께 `dotger-fleet`, `dotger-agent`의 Windows 개발용과 Linux amd64 실행 파일을 만든다. 별도 패키지 설치는 없다. 기존 `npm start`와 VM provisioning은 fleet 서비스나 agent를 자동 실행하지 않는다.

관리 서버에 선택 설정 `--fleet-db /data/system/fleet/fleet.db` 또는 `DOTGER_FLEET_DB`를 추가한다. 빈 값이면 관리 API는 `FLEET_DISABLED`를 반환한다. `dotger-control`과 `dotger-fleet`은 같은 로컬 SQLite 파일에 접근해야 한다. 현재 패키지는 기존 `dotger-control` 서비스 계정으로 함께 실행한다. 서비스별 UID/HSM 격리와 HA는 제공하지 않는다. DB와 WAL을 네트워크 공유에 두지 않는다.

장비 수신 서비스는 다음 인자로 실행한다. 운영 환경에 맞는 실제 경로, bind 주소, 인증서를 먼저 준비한다.

```text
dotger-fleet
  --listen 0.0.0.0:9443
  --db /data/system/fleet/fleet.db
  --authority-dir /data/system/fleet/authority
  --tls-cert /data/system/identity/tls.crt
  --tls-key /data/system/identity/tls.key
```

위 경로는 설치 프로파일 예시다. 기본 listen은 `127.0.0.1:9443`이며 실제 네트워크 공개는 명시적인 설정과 방화벽 작업이 필요하다. HTTPS 서버 인증서는 agent가 접속하는 DNS/IP SAN을 포함해야 한다. 기존 인증서를 재사용할 경우 그 SAN과 만료를 확인한다. TLS 1.3 이상을 사용한다. HTTPS 서버 인증서와 장비 client 인증서 발급 CA는 서로 다른 역할이다.

`os/overlay/etc/systemd/system/dotger-fleet.service`와 `dotger-agent.service`는 선택 설치 단위다. `/etc/dotger/fleet.env`, `/etc/dotger/agent.env`를 실제 환경에 맞게 준비하고 바이너리를 설치한 뒤 활성화한다. 시작 전 `/data/system/fleet`를 `dotger-control` 소유의 mode 0700으로 만들고, agent 디렉터리도 해당 계정의 prepare/enroll 절차로 준비한다. 기존 디렉터리가 공개 권한이거나 symlink/reparse 별칭이면 키를 덮어쓰거나 권한을 몰래 바꾸지 않고 시작을 거절한다. Windows는 POSIX mode 대신 실제 파일 ACL을 관리해야 한다. 이번 작업에서 기존 장비의 unit 설치·enable·start는 수행하지 않았다.

새 immutable **manager 이미지**는 위 일반 overlay와 구성이 다르다. 첫 부팅의 `dotger-fleet-init.service`가 boot/DATA gate와 유지보수 잠금을 확인한 후 전용 저장소와 root 전용 `/run/dotger-fleet/fleet.env`를 준비한다. manager drop-in은 이 runtime 파일을 사용하고 control에는 같은 fleet DB 경로를 전달한다. 장비 CA의 실제 생성과 DB 검증은 기존 Go 서비스가 수행한다. 이미지에는 장비별 CA private key를 넣지 않는다. 이 경로의 파일·실제 CLI fixture 시험과 완성 이미지의 첫 부팅 인수는 별도 증거다.

이 manager 프로필도 agent를 자동 등록하거나 활성화하지 않는다. immutable `/etc`를 현장에서 직접 고치는 방식의 등록 UI/API는 아직 제공하지 않으며, 아래 CLI는 관리자가 구성한 agent 환경에 적용한다. 제품의 영속 agent 설정·소유자 승인·등록·서비스 활성화를 연결하는 별도 onboarding 경로는 남아 있다.

## 첫 장비 등록

1. 장비에 `dotger-agent`를 설치하고 해당 서비스 계정으로 `--mode prepare --data-dir /data/system/fleet-agent`를 실행한다. P-256 private key와 CSR이 생성된다. 이미 존재하는 키는 교체하지 않는다. 화면에는 공개 SPKI SHA-256 지문만 표시한다.
2. 장비 소유자가 그 지문을 독립적인 경로로 관리 웹 owner/admin과 비교한다. 관리 웹의 다중 장비 화면에서 이름과 지문으로 등록 코드를 발급한다.
3. 웹은 device ID, 다음 generation, 10분 만료 시간, 256비트 임의 토큰을 한 번 반환한다. 서버에는 토큰 SHA-256만 저장한다. 실제 토큰을 로그·메일·명령행 인자·shell history에 남기지 말고 장비의 권한 제한 파일로 전달한다.
4. 관리 HTTPS 서버를 인증할 공개 CA PEM도 별도 검증하여 장비에 설치한다. 토큰을 가져온 네트워크에서 검증 없이 CA를 함께 받아 신뢰하지 않는다.
5. 장비에서 다음 형식으로 등록한다. `FLEET_ORIGIN`은 실제로 검증한 HTTPS origin을 넣는다.

```text
dotger-agent --mode enroll --data-dir /data/system/fleet-agent
  --server FLEET_ORIGIN --server-ca /etc/dotger/fleet-server-ca.pem
  --device-id DEVICE_ID --pairing-file /run/dotger/pairing-token
```

6. 서버는 CSR 서명, P-256 키, 등록 시 비교한 SPKI 지문, 장비 ID, 토큰과 만료를 검사한다. 토큰 소비와 인증서 활성화를 한 트랜잭션으로 기록한다. 공격자가 토큰만 가져가 다른 공개키로 등록할 수 없다.
7. 성공 후 소유자는 소비된 토큰 파일을 제거한다. 서버 응답이 유실되면 토큰을 자동 재사용하여 신원을 추측 복원하지 않는다. 웹에서 pending/active 상태를 확인하고, 필요하면 owner/admin이 해당 장비를 폐기한 뒤 새 코드를 발급한다.

등록된 장비는 다음 모드로 실행한다.

```text
dotger-agent --mode run --data-dir /data/system/fleet-agent
  --server FLEET_ORIGIN --server-ca /etc/dotger/fleet-server-ca.pem
  --broker-endpoint unix:///run/dotger/hostd.sock
```

실제 컨테이너 조작을 승인하는 장비에만 `--allow-container-actions`를 추가한다. hostd의 허용 UID에 agent 서비스 UID를 포함해야 한다. 제공 unit은 기존 `dotger-control` 계정을 재사용한다. agent에 Docker 소켓 자체나 root 권한을 부여하지 않는다. loopback HTTP broker는 기존 개발 옵션과 토큰 파일로만 사용할 수 있으며 운영 구성은 Unix peer credential 검증이다.

## 인증서 갱신·폐기·재등록

장비 인증서는 clientAuth 전용, 7일 유효, URI SAN은 `spiffe://dotger/fleet/device/DEVICE_ID/generation/N`이다. 매 요청에서 TLS 인증과 DB의 active 상태·generation·인증서 지문을 함께 검사한다. 연결을 유지한 장비도 폐기 후 다음 요청부터 차단한다. CA 키를 지우거나 인증서를 단순히 삭제하는 것을 폐기로 대신하지 않는다.

agent는 만료 48시간 전부터 같은 공개키의 CSR로 갱신한다. 현재 인증서만 바꾸며 private key는 보존한다. 이전 인증서는 15분만 겹쳐 허용한다. 갱신 응답이 유실되어 재요청하면 그동안 발급된 동일한 현재 인증서를 반환한다. 갱신 결과를 로컬에 저장하지 못한 상태로 겹침 시간이 지나거나 7일 넘게 오프라인이면 owner/admin 재등록이 필요하다. 자동 private key 교체는 구현하지 않았다.

키 교체·탈취 의심·장비 초기화 시 owner/admin이 먼저 장비를 폐기한다. 대기 작업은 실패, 이미 전달된 작업은 `needs_attention`으로 남긴다. 새 키를 준비하고 동일 device ID로 등록 코드를 발급하면 generation이 증가한다. 이전 인증서와 이전 generation의 작업 결과는 새 장비를 제어할 수 없다. 관리 서버/CA를 바꾸는 경우 기존 identity 디렉터리를 몰래 덮어쓰지 않고 별도의 신원 디렉터리에서 소유자 확인을 다시 진행한다.

CA 디렉터리의 기존 키/인증서 한쪽만 없거나 손상되면 새 CA를 자동 생성하지 않는다. 원본 쌍을 복구한다. active CA는 현재 private filesystem 키이며 HSM, 이중 승인, CA 자동 교체, CRL/OCSP 연동은 미구현이다. 장비 폐기는 DB 조회로 강제한다.

## 작업 및 장애 처리

기본 작업은 `inventory.refresh`, `container.start`, `container.stop`, `container.restart`다. 컨테이너는 이름/접두 ID가 아니라 64자리 전체 ID를 지정하고 기존 hostd의 `io.dotger.managed=true` 검증을 다시 통과해야 한다. 추가 opt-in인 `compose.apply`, `os.update`는 [운영 API](operations-api.md), [Compose 배포](fleet-compose-deployments.md), [OS 위임 실행](../os/update/live-executor.md)을 따른다. 각 장비에 등록한 source/target descriptor SHA와 manager 서명만 받으며 shell·원격 파일/URL·임의 이미지 빌드·백업 실행을 받지 않는다.

클라이언트 idempotency key는 사용자별로 유일하다. 같은 key·같은 장비·같은 입력은 기존 작업을 반환하고, 입력을 바꾸면 409를 반환한다. 장비별 grant 변경은 아직 전달하지 않은 해당 사용자의 작업을 취소한다. 이미 전달한 작업은 결과 불명으로 표시한다.

온라인은 최근 90초 내 heartbeat를 받은 active 장비다. 초기 heartbeat 주기는 15초다. offline 장비와 결과 불명이 남은 장비에는 새 작업을 넣지 않는다. 아직 전달하지 않은 작업은 2분 뒤 만료시켜 오래된 변경이 재연결 직후 갑자기 실행되지 않게 한다. 장비당 한 작업만 전달한다.

서버는 `POST /fleet/v1/commands/claims`를 처리하며 전달 원장을 먼저 commit한다. 응답 유실 시 같은 작업을 다시 전달하지 않는다. 그 대신 일부 작업이 아예 실행되지 않은 채 결과 불명이 될 수 있다. 이 설계는 exactly-once를 보장하지 않는다.

agent 역시 로컬 SQLite에 `started`를 commit한 뒤 broker를 호출한다. 작업 ID는 `fleet_COMMAND_ID`, fence는 generation이다. 결과를 먼저 저장한 다음 전송한다. 결과 전송 실패는 결과만 재전송한다. agent가 시작 도중 종료되면 재시작 시 `needs_attention`으로 바꾸고 해당 작업을 다시 실행하지 않는다. 원장은 프로세스 파일 잠금으로 중복 실행을 막는다.

server handoff 유효 시간은 5분, 로컬 broker 호출 상한은 4분이다. 남은 시간이 4분 미만이면 실행하지 않는다. 시스템 시간 동기화가 필요하다. handoff 만료, 장비 폐기, 통신 단절은 성공으로 간주하지 않는다. owner/admin은 실제 장비 원장·컨테이너 상태를 확인한 근거 16~512자를 남겨 결과를 조정할 수 있다. 이는 관리자의 수동 판단 기록이며 자동 성공 증명이나 재실행이 아니다.

## API

관리 API는 기존 세션·HTTPS·Host/Origin·CSRF 아래에 mount된다. `Management`를 인증 없이 독립 HTTP route에 연결하면 안 된다.

| 메서드·경로 | 역할·내용 |
|---|---|
| GET `/api/v1/fleet/devices` | 권한이 있는 장비와 제한된 inventory |
| POST `/api/v1/fleet/pairings` | owner/admin 등록 코드 발급 |
| GET/POST `/api/v1/fleet/grants` | owner/admin 장비별 viewer/operator 권한 |
| POST `/api/v1/fleet/devices/{id}/commands` | 장비 operator 이상, typed 작업 enqueue |
| GET `/api/v1/fleet/commands?deviceId=...` | 장비별 최근 200개 작업 |
| POST `/api/v1/fleet/devices/{id}/revoke` | owner/admin 신원 폐기 |
| POST `/api/v1/fleet/commands/{id}/resolution` | owner/admin 근거를 기록한 결과 조정 |
| GET `/api/v1/fleet/audit-events` | owner/admin 최근 200개 감사 이벤트 |

장비 API는 별도 listener에 있고 browser Origin과 CORS를 허용하지 않는다. 등록만 인증서 없이 단기 token+SPKI로 수행하며, heartbeat/claim/result/renew에는 검증된 client 인증서가 필요하다. 등록 endpoint는 IP당 분당 10회, 전체 동시 CSR 처리 4개로 제한한다.

## 저장·백업·운영 한계

`fleet.db`에는 장비 public 인증서·generation·grant·token 해시·명령 원장·감사가 저장된다. 새 `fleet_schema_migrations`가 별도 파일에 적용되며 기존 control DB를 수정하지 않는다. WAL+FULL, foreign keys, SQLite 3.53.4 이상을 검사한다. 원본 DB·WAL·CA·장비 private key를 운용 중 `cp` 한 번으로 백업했다고 판단하면 안 된다. 현재 자동 백업 기능이 fleet authority나 이 원장까지 일관된 시점으로 포함하는지는 별도 검증이 필요하다.

관리 서버를 과거 백업으로 복원하면 폐기된 인증서/소비한 token/완료한 작업이 되살아날 수 있다. 복구 전 장비 서비스와 관리 쓰기 경로를 차단하고 fleet 원장을 authoritative 시점으로 검증해야 한다. 검증 불가 시 모든 장비를 폐기하고 재등록하여 generation/새 신원을 확정한다. 기존 장비 원장은 보존하고, 유실된 작업을 재전송하지 않는다. 복원 프로그램이 자동으로 이 절차를 수행한다고 주장하지 않는다.

현재는 한 관리 서버·로컬 SQLite 구조다. 과거 array API는 기존 상한을 유지하고 새 keyset API로 장비·명령·감사·rollout의 전체 이력을 조회한다. canary→관찰→승인 batch 배포와 오프라인 복원 신원 격리를 추가했다. 로컬8개 실제 TLS client의96회 heartbeat 시험은 WAN·대규모 인수가 아니다. HA, 서버 간 합의, 원격 attestation, 자동 CA 교체와 실제 Compose/OS fleet 인수는 남아 있다. 인증서/heartbeat/inventory는 장비가 보고한 정보이며 실제 Secure Boot나 하드웨어 신뢰 증명이 아니다.

## 검증 범위

새 이미지의 통합 시험에는 `scripts/vm/fleet_product.py`를 사용한다. 관리 이미지와 독립 `phase3-b` guest를 명시적으로 시작하고 B에 최종 payload를 설치한 후에만 실행한다. 이 도구는 새 agent 신원과 관리 컨테이너를 만들고 실제 mTLS 등록, inventory, 원격 시작·중지, 폐기를 확인한다. 두 guest는 같은 Windows 호스트에 있으므로 WAN·물리 두 장비·군집 rollout 인수가 아니다. import와 단위 시험은 VM이나 agent를 시작하지 않으며, 실제 성공은 해당 실행의 이미지 SHA·바이너리 SHA·결과 보고서로 확인해야 한다.

`node scripts/run-go.mjs test ./internal/fleet/... ./internal/fleetagent/... ./apps/fleet ./apps/agent`와 동일 경로의 `vet`를 사용한다. 테스트는 임시 디렉터리·임시 CA·실제 로컬 TLS handshake·SQLite를 사용한다. 키 불일치, 만료·한 번 사용한 token, client 인증서 누락, 다른 CA, keepalive 폐기, 이전 generation, 장비 RBAC, 입력 변경 idempotency, 전달 만료, agent 중단, 결과 재전송, 인증서 갱신과 키 보존을 확인한다. 실제 장비 배포·Linux peer credential·전원 차단·서버 복원 후 공격 재현 인수는 이 결과에 포함하지 않는다.

상세 설계는 [다중 장비 설계](../ResearchData/OS_Research/planning/18_multi_device_management_specification.md)를 따른다.
