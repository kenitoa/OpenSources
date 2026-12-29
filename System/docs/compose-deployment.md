# 웹 Compose 배포 구현과 운영

관리 웹의 `#compose` 메뉴에서 프로젝트별 구성을 검사하고 배포와 중지 결과를 조회한다. `dotger-hostd` 자체의 실행 옵션은 기본 비활성이며, 제품 설치 스크립트는 `40-product-compose.conf`로 Compose를 활성화한다. 배포 장비의 실제 설정과 앱 카탈로그의 연결 상태를 확인한다. YAML과 포트 진단 기능은 새 관리 웹, control, hostd를 함께 설치해 사용한다.

## 첫 배포와 변경 검토

1. 프로젝트를 고르고 **파일 열기**로 UTF-8 `.yaml`, `.yml`, `.json` 문서를 가져오거나 편집기에 입력한다. 파일을 열 때는 서버에 구성을 전송하지 않는다. 자동 감지는 중괄호나 대괄호로 시작하는 텍스트를 JSON으로 분류한다. YAML 흐름 형식이면 **입력 형식**을 YAML로 지정한다.
2. **구성 검사**를 누르면 원본 텍스트를 보안 연결로 control에 보낸다. 브라우저에서 JSON을 변환하면 중복 키가 사라지므로 먼저 원본을 검사한다. 이 단계에서는 구성을 저장하거나 작업을 접수하지 않고 Docker 리소스를 변경하지 않는다.
3. 마지막 성공 배포와 비교해 서비스별 변경, 제거될 수 있는 서비스와 구성에서 제외되는 볼륨을 확인한다. 명령과 환경 변수만 바뀌어도 변경으로 표시하되 검토 결과에 원문을 복사하지 않는다. 이미지, CPU·메모리 합계, 서비스별 한도와 포트·볼륨·의존 관계를 확인한다. 포트가 있는 구성만 현재 Docker 컨테이너의 포트 점유를 조회한다. 레지스트리 허용 목록, 실행기와 현재 여유 자원은 여기서 검증하지 않는다.
4. 변경을 검토한 뒤 체크하고 **검토한 구성 배포**를 누른다. 웹은 검사 결과의 구성 해시와 검사 시점의 최신 접수 번호를 제출한다. 편집하거나 다른 작업이 먼저 접수되면 검토를 다시 진행한다.
5. **구성 이력**에서 결과를 확인한다. 목록은 20건씩 표시하고 이전 페이지는 열 때만 조회한다. 최신 작업이 진행 중이면 4초, 이외에는 20초 간격으로 목록을 갱신한다. 중지 요청은 대상 구성과 프로젝트 이름을 확인한 뒤 별도로 승인한다.

**마지막 성공 구성**은 실패·취소·중지를 제외한 최근 성공 배포를 편집기로 가져온다. 예를 들어 #7이 성공했고 #8이 실패했다면 #7을 기준으로 서비스 변경을 비교하되 최신 접수 번호 #8에 대해 충돌을 검사한다. 성공 배포가 없으면 개별 원문을 선택할 수 있다. 구성을 불러오는 것만으로 서비스가 바뀌지 않는다.

### 앱 카탈로그로 시작하는 경우

**앱 카탈로그**에서 내장 템플릿 또는 로컬 이미지를 선택하면 새 프로젝트 전용 편집기가 열린다. 프로젝트가 없어도 구성 검사가 가능하다. 검토 화면에서 새 이름을 입력하고 확인란에 동의한 후 배포 버튼을 누르면 프로젝트를 생성한다. 이미 사용 중인 이름은 거부한다. 기존 프로젝트를 이름으로 찾아 배포하지 않는다.

생성과 배포는 별개의 요청이다. 생성된 ID로만 첫 배포를 제출하며 `expectedSequence=0`을 확인한다. 새 프로젝트를 만든 뒤 통신이 끊기면 빈 프로젝트가 남거나 배포가 이미 접수되었을 수 있다. **Compose 배포**에서 해당 이름의 프로젝트와 이력을 먼저 확인한다. 편집기에서 같은 요청을 재시도하면 기존 접수 키를 재사용한다. 새로고침하면 저장하지 않은 초안은 사라진다.

## 실행 경로

`HTTPS 세션/CSRF → Compose 정책 검증 → 암호화 구성·작업 원자 저장 → worker → Unix peer UID hostd → host 정책 재검증 → 소유권 확인 → 로컬 Docker Compose`

웹은 Docker 소켓, 임의 서버 URL, 호스트 경로 또는 CLI 인자를 받지 않는다. 소유자와 관리자만 배포·중지·구성 원문 열람을 수행한다. 프로젝트 목록과 이력에는 기존 프로젝트 소유권 규칙을 적용한다. 전역 운영자는 프로젝트 메타데이터를 만들 수 있지만 Compose 배포 권한은 없다.

## 운영자가 활성화할 설정

Compose가 비활성인 Linux 호스트에서는 `dotger-hostd` 시작 인자에 `--compose --docker-binary /usr/bin/docker`를 추가한다. 기존 `--docker-socket`, `--data-dir`, `--allowed-registries`를 그대로 사용한다. 서비스 변경 후 재시작은 해당 장비의 운영 절차에서 수행한다.

12월 두 번째 개발판의 부팅 스크립트는 설치 때 고정한 관리망 주소가 RFC 1918 범위에 속하는 경우에만 해당 주소를 두 서비스에 전달한다. DHCP 임대 주소는 재부팅 후 바뀔 수 있어 전달하지 않는다. 주소를 전달해도 명시적으로 지정한 포트만 해당 주소에 열린다.

포트의 기본 호스트 주소는 `127.0.0.1`이다. 다른 장비에서 접근해야 할 때만 control과 Linux의 로컬 Unix 소켓을 사용하는 hostd 양쪽에 같은 장비 주소를 `--publish-ip` 또는 `DOTGER_PUBLISH_IP`로 지정한다. 예를 들어 등록한 사설 IPv4가 `192.168.1.20`이면 YAML의 `"192.168.1.20:18080:8080"` 또는 긴 형식의 `host_ip: 192.168.1.20`으로 개별 포트를 공개한다. 주소가 생략된 포트는 그대로 루프백에 바인딩된다. 전체 인터페이스, 공인 주소, 다른 사설 주소는 허용하지 않는다. 검토 화면에서 실제 바인딩과 공개 경고를 확인한다. **그 주소로 연결할 수 있는 다른 클라이언트가 서비스에 접근할 수 있으므로 방화벽과 서비스 인증을 먼저 설정한다.** 관리 웹의 로그인은 배포한 앱의 인증을 대신하지 않는다.

### 포트 충돌 처리

검토 단계에서 hostd에 최대 4초 동안 Docker 연결 상태와 컨테이너 목록을 요청한다. 다른 프로젝트 또는 일반 컨테이너가 같은 IPv4 주소나 전체 IPv4 인터페이스에서 같은 호스트 포트와 프로토콜을 사용 중이면 검토 화면이 컨테이너 이름을 표시하고 배포를 차단한다. 호스트 포트를 변경한 후 다시 검사한다. 현재 프로젝트 소유로 확인된 컨테이너만 제외한다. 카탈로그는 신규 프로젝트이므로 제외 대상이 없다. 충돌 해소를 위해 다른 컨테이너를 중지하거나 삭제하지 않는다.

공개할 포트가 있는 구성에서 `portsChecked=false`는 엔진 미연결이나 조회 실패를 뜻한다. 배포 전에 사용 여부를 직접 확인한다. `portsChecked=true`이면 검토 시점에 확인한 점유 내역을 `portConflicts`로 제공한다. 실제 적용 전 hostd가 다시 검사하며 점유된 경우 Compose 실행 전에 `RESOURCE_CONFLICT`로 종료한다. 중지 요청에는 이 검사를 적용하지 않는다. 이 검사는 호스트의 다른 프로그램, IPv6 전용 바인딩, 최종 확인과 실제 실행 사이의 경합을 포괄하지 않는다.

Docker CLI와 Compose 플러그인은 이미지 제작 단계에서 버전과 배포 파일 SHA-256을 고정해야 한다. 구현은 지정된 절대 Docker 경로만 실행하고, 매 작업에서 Compose `config --quiet --no-interpolate --no-env-resolution`의 성공을 요구한다. 지원하지 않는 플러그인은 배포 전 실패한다. 이 사전 검사는 바이너리의 공급망 신뢰를 증명하지 않으므로 설치 이미지의 도구 명세와 함께 검증한다.

실행기는 프로젝트별 임시 작업 디렉터리와 빈 Docker 설정 디렉터리를 만들고 다음 고정 인자와 표준 입력 문서를 사용한다.

```text
docker --host unix://<trusted-socket> compose --ansi never
  --project-name dotger-<project-id> --project-directory <private-temp>
  --env-file /dev/null -f - config --quiet --no-interpolate --no-env-resolution

동일한 고정 전역 인자 + up --detach --no-build --pull missing
  --remove-orphans --wait --wait-timeout 120

동일한 고정 전역 인자 + stop --timeout 10
```

명령은 셸을 거치지 않는다. 실행 환경은 허용된 PATH, private HOME/DOCKER_CONFIG 및 고정 Compose 옵션으로 새로 구성한다. 레지스트리 로그인 파일을 상속하지 않으며 이번 프로필은 공개 이미지만 지원한다. stdout/stderr를 사용자 응답이나 로그에 복사하지 않는다. 컨텍스트 종료 시 Linux 프로세스 그룹을 종료하지만, Docker daemon이 이미 수락한 변경은 계속될 수 있어 결과를 `needs_attention`으로 취급한다.

## 지원하는 구성

웹과 control은 아래 범위의 **Compose YAML 한 문서** 또는 **기존 Dotger JSON 한 문서**를 받는다. YAML은 control에서만 해석한다. 표준화한 JSON을 동일한 정책으로 검증하고 암호화해 보관한다. 이력에서 편집기로 불러오는 구성도 이 JSON이다. 주석, 들여쓰기, 필드 순서와 원래 단축 표기는 저장하지 않으므로 원본 YAML 파일은 별도로 관리한다.

### YAML 예제

```yaml
services:
  app:
    image: alpine:3.23
    command: ["sleep", "3600"]
    environment:
      - APP_MODE=production
    mem_limit: 128m
    cpus: "0.5"
    read_only: true
    ports: ["18080:8080"]
    volumes: ["app-data:/app/data"]
volumes:
  app-data:
```

| YAML 입력 | 변환·검증 규칙 |
|---|---|
| `mem_limit` | 바이트 또는 B·K·KB·M·MB·G·GB 정수 단위. 1024 배수 단위로 환산해 정수 MiB만 허용한다. `x-dotger-memory-mib`와 중복 선언할 수 없다. |
| `cpus` | 0.5처럼 십진수 또는 십진수 문자열을 사용한다. |
| `environment` | 문자열·숫자·불리언 맵 또는 `KEY=value` 배열. 숫자와 불리언은 문자열로 변환한다. 값 생략, 중복 이름, 호스트 환경 상속은 거부한다. |
| `ports` | `"[주소:]호스트포트:대상포트[/tcp 또는 /udp]"` 또는 `target`, `published`, 선택적 `protocol`과 `host_ip` 맵. 기본은 TCP이다. |
| `volumes` | `"볼륨명:/절대경로[:ro 또는 :rw]"` 또는 `source`, `target`, 선택적 `type: volume`과 `read_only` 맵. 최상위 빈 볼륨 선언을 지원한다. |
| `restart` | 호스트에서 강제하는 `unless-stopped`만 명시할 수 있다. |

일반 [Compose 서비스 설정](https://docs.docker.com/reference/compose-file/services/) 중 위 표와 아래 정책에 있는 항목만 사용한다. 여러 문서, 앵커·별칭·병합·사용자 태그, 중복 키와 지원하지 않는 필드는 거부한다. YAML 중첩은 12단계, 한 배열이나 맵은 최대 64개 항목까지 허용한다. YAML에서 외부 설정·비밀 파일과 `DB_PASSWORD`·`API_TOKEN` 같은 민감한 이름의 환경 변수, 일부 자격 증명 URL·비밀키 패턴을 차단한다. 이 검사가 모든 종류의 비밀을 찾아내지는 못한다. JSON은 기존 환경 변수와의 호환성을 유지한다. **두 형식 모두 평문 자격 증명을 넣지 않는다.**

### 같은 구성의 JSON 예제

```json
{
  "services": {
    "app": {
      "image": "alpine:3.23",
      "command": ["sleep", "3600"],
      "environment": { "APP_MODE": "production" },
      "x-dotger-memory-mib": 128,
      "cpus": 0.5,
      "read_only": true,
      "ports": [{ "target": 8080, "published": 18080, "protocol": "tcp" }],
      "volumes": [{ "source": "app-data", "target": "/app/data" }]
    }
  },
  "volumes": { "app-data": {} }
}
```

`alpine` 예제는 구성 형식과 장기 실행 컨테이너를 설명하기 위한 것으로 HTTP 서버를 제공하지 않는다. 필요한 애플리케이션 이미지와 명령으로 바꾼 후 배포한다. 같은 이미지를 재현하려면 `image@sha256:<digest>`를 사용한다. 태그는 레지스트리에서 바뀔 수 있으므로 과거 구성의 재배포만으로 같은 이미지 실행이 보장되지 않는다.

| 항목 | 현재 정책 |
|---|---|
| 문서 | UTF-8 원본과 정규화된 JSON 각각 최대 48 KiB, 요청 전체 최대 64 KiB, 서비스 1~16개, named volume 최대 16개 |
| 서비스 | `image`, 문자열 배열 `command`, 문자열 map `environment`, long 형식 `ports`/`volumes`, 배열 `depends_on`, `x-dotger-memory-mib`, `cpus`, `read_only` |
| 자원 | 서비스 메모리 최소 16 MiB, CPU 최소 0.1. 프로젝트 합계 hostd 정책 기본 16 GiB/16 CPU 이내 |
| 포트 | TCP/UDP, published 1024~65535, target 1~65535, 기본 127.0.0.1. 명시적 `host_ip`는 루프백 또는 양쪽 서비스에 등록된 단일 사설 IPv4만 허용한다. |
| 볼륨 | 프로젝트 소유 local named volume만 허용. external/name/driver/driver_opts/host bind 불허 |
| 의존성 | 존재하는 서비스 이름 배열만 허용. 중복·자기 참조·순환을 거부한다. `depends_on`만으로 업무 준비가 완료되지는 않는다. |
| 보안 | 모든 서비스 cap_drop=ALL, no-new-privileges, 제한된 local log, unless-stopped |
| 거부 | privileged, devices, host network/PID/IPC, cap_add, build, env_file, secret/config 파일, include/extends, lifecycle hook, 임의 labels 및 `$` 보간. 중복 키·필드 대소문자 변형·명시적 null·제어 문자·동일 서비스 내 중복 마운트 경로도 거부한다. |

이름은 프로젝트의 무작위 32자리 hex ID에서 `dotger-<id>`로 계산한다. 사전 조회로 프로젝트 namespace의 기존 컨테이너, 예상 볼륨과 기본 네트워크에 `io.dotger.managed=true` 및 정확한 프로젝트 라벨이 있는지 확인한다. 외부 리소스를 자동 채택하지 않는다. 운영자가 root/Docker 관리자 권한으로 직접 라벨을 위조하거나 동시에 namespace를 변경하는 행위까지 격리하는 경계는 아니다.

같은 관리 API를 통한 namespace 선점 경합을 차단하기 위해 일반 container/volume/network 생성은 대소문자를 구분하지 않는 `^dotger-[a-f0-9]{32}([_-]|$)` 이름을 control과 hostd 양쪽에서 거부한다. 이 영역은 typed Compose operation만 생성한다. 정책 강화 이전에 완료된 root 원장 작업은 fingerprint와 fence가 맞으면 저장된 결과만 반환하며 새 변이를 수행하지 않는다. 기존의 비예약 이름은 계속 허용한다.

## 저장과 API

추가 마이그레이션은 `db/migrations/0002_compose.sql`이다. 기존 마이그레이션을 수정하지 않는다. `compose_revisions`는 project, sequence, job, 원문 AES-GCM 암호문, 구성 SHA-256, operation과 생성 시각을 기록한다. job에는 동일한 구성을 별도 job ID AAD로 암호화한다. 구성의 AAD는 `compose:<revision-id>`이다. 평문 환경값은 이력 목록·감사 로그·hostd 원장에 포함하지 않는다. 원문은 관리자 권한 GET에서만 복호화한다. 소유 키를 잃으면 구성과 작업을 복호화할 수 없으므로 백업의 identity 키 복원 계약과 함께 운영해야 한다.

| API | 계약 |
|---|---|
| GET `/api/v1/projects/{id}/compose/revisions?limit=100&offset=0` | 메타데이터와 실제 연결된 job 상태. 암호화 원문은 읽지 않음 |
| GET `/api/v1/projects/{id}/compose/revisions/{revision}` | 관리자만 구성 원문과 revision 조회 |
| GET `/api/v1/projects/{id}/compose/revisions/last-applied` | 관리자만 성공한 최근 apply 원문과 revision 조회. 해당 이력이 없으면 404 |
| POST `/api/v1/compose/preview` | 관리자·CSRF 필수. 프로젝트 없이 신규 초안을 검사한다. 두 sequence는 0이며 프로젝트와 작업을 생성하지 않는다. |
| POST `/api/v1/projects/{id}/compose/preview` | 관리자·CSRF 필수. `expectedSequence`, `appliedSequence`, `definitionHash`, 서비스 요약과 변경 사항을 반환한다. |
| POST `/api/v1/projects/{id}/compose/deployments` | 관리자·CSRF·`Idempotency-Key` 필수. `{definition, expectedSequence, action, reviewedHash}`를 받는다. 해시 불일치 시 409를 반환한다. |

요청의 Content-Type은 `application/json`이다. 검토 본문 전체 또는 배포의 `definition`에 JSON은 객체로, YAML은 문서 전체를 JSON 문자열로 인코딩해 보낸다. YAML과 사설 주소 공개 요청은 검토 결과의 `definitionHash`를 `reviewedHash`에 넣어야 한다. 기존 루프백 JSON API 클라이언트는 해시를 생략할 수 있다. 검토 해시는 승인 토큰의 역할을 하지 않으며 제출 시 역할·입력 정책·작업 상태를 다시 검사한다. 작업을 등록하는 트랜잭션에서 사용자의 현재 관리자 역할을 재확인한다. 저장한 구성은 복호화한 뒤 해시가 일치할 때만 반환한다.

최초 sequence는 0을 비교하고 접수된 구성은 1부터 증가한다. 중복 키·같은 요청은 기존 job을 반환하고, 다른 요청으로 키를 재사용하면 409다. sequence CAS와 프로젝트의 queued/running/needs_attention 검사를 작업·revision INSERT와 같은 SQLite 트랜잭션에서 수행한다. 배포 이력이 있는 프로젝트는 삭제를 거부해 원장을 보존한다.

## 실패와 복구

Compose `up`은 다중 서비스 트랜잭션이 아니다. 일부 서비스의 재생성 뒤 pull/시작/healthy 대기가 실패할 수 있다. 변이가 시작된 후 오류와 타임아웃은 보수적으로 `needs_attention`으로 기록하고 같은 프로젝트의 새 작업을 차단한다. 큐 취소는 실행 전 queued job에만 적용한다. 중지 작업은 최신 접수 구성의 해시와 일치해야 하며 볼륨을 삭제하지 않는다.

지원되는 과거 구성의 복원은 이력에서 원문을 편집기에 불러와 **새 sequence로 명시적으로 재배포**하는 절차다. 자동 rollback이나 볼륨/DB 데이터 복원을 수행하지 않는다. `--remove-orphans`는 새 구성에서 빠진 기존 서비스 컨테이너를 제거할 수 있으므로 웹에서 변경 확인을 받는다. named volume은 보존한다.

현재 unknown 결과를 웹에서 즉시 해제하는 버튼은 제공하지 않는다. 호스트 관리자가 journal, 실제 컨테이너·볼륨·이미지와 제어 DB를 보존하고 원인을 조사해야 한다. hostd/control 양쪽 원장을 함께 조정하는 전용 복구 도구와 실제 장애 리허설은 후속 검증 항목이다. 원장을 삭제하거나 동일 작업을 새 ID로 반복해 성공을 추정해서는 안 된다.

Compose 프로젝트 컨테이너는 기존 단일 컨테이너 화면과 fleet의 개별 container 변경 경로에서 읽기 전용으로 처리한다. 프로젝트 fence를 우회하는 start/stop/restart/remove를 허용하지 않는다. [다중 장비 Compose 배포](fleet-compose-deployments.md)는 별도 설정과 서명된 아티팩트 검증 절차를 따른다. 로컬 편집기의 YAML과 사설 주소 등록은 원격 장비에 전파되지 않는다.

## 검증 범위

Windows에서 `System` 기준 `node tests/browser/phase2.mjs`는 별도 임시 서버·SQLite 계정으로 데스크톱과 390px 화면을 검사한다. 기본 빌드 또는 `DOTGER_RELEASE_DIR` 아래의 `bin/windows-amd64`, `web`을 사용한다. 기본값은 보고서·화면 저장 없음이다. `DOTGER_BROWSER_EVIDENCE=1`을 설정한 경우에만 `artifacts/evidence/phase2-browser-<임의 식별자>`에 새 결과를 보관한다. 시험 서버 종료 후 전용 임시 데이터는 정리한다.

이 시험은 JSON·YAML 가져오기, 비밀 필드와 중복 키 거부, 루프백 검토, 편집 후 동의 초기화, 암호화 이력에서 정규화된 JSON 불러오기, 카탈로그 검토의 무변경과 동명 프로젝트 충돌 방지까지 검사한다. Windows 시험용 호스트의 Compose 실행기는 꺼져 있으므로 접수 후 실패가 이력에 남는지 확인한다.

새 테스트는 허용 모델 렌더링, host escape/중복키/보간/불허 레지스트리, 합계 자원과 의존성 DAG, SQLite CAS·원자 저장·idempotency·unknown 격리·이력 보존, HTTPS/CSRF와 암호화 job 전달, hostd ownership·재생 방지·unknown quarantine 및 UI 응답 파서를 검증한다. 가짜 Docker/Compose adapter를 사용하는 테스트는 실제 CLI 플러그인의 동작이나 Docker daemon의 자원 격리를 증명하지 않는다.

제품 인수 시에는 대상 Linux Docker와 Compose 조합에서 config/up/stop, 2서비스 통신, named volume 보존, 외부 namespace 거부, pull 오류·healthy timeout·프로세스 중단·hostd 재시작과 원장 복구, 재부팅 후 restart 정책, 방화벽과 사설 주소 접근을 별도로 확인한다.

근거: [Docker Compose 모델](https://docs.docker.com/compose/intro/compose-application-model/), [config](https://docs.docker.com/reference/cli/docker/compose/config/), [up](https://docs.docker.com/reference/cli/docker/compose/up/). 2026-10-18 공식 문서 확인. 위 제한과 데이터 계약은 Dotger의 구현 결정이다.
