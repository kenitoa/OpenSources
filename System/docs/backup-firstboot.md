# 첫 부팅의 로컬 관리 백업 준비

`os/installer/dotger-backup-init`과 대응 unit은 설치별 **management-only** 로컬 저장소를 준비한다. 기존 Go 백업 구현을 바꾸지 않고 표준 Python으로 경로·소유자·재개 상태를 검증한 뒤, 기존 `dotger-backup keygen`과 `init`만 고정 인수로 실행한다. 원본 관리 DB·기존 키·백업 원장을 변경하거나 snapshot을 자동 생성하지 않는다. 원격 전송이나 볼륨 백업은 이 초기화 범위가 아니다.

| 경로 | 용도와 권한 |
| --- | --- |
| `/data/system` | 고정 관리 데이터 source, UID991·0700; 초기화 unit 안에서는 읽기 전용 |
| `/data/backup-keys` | 설치별 키와 registry/config, UID/GID991·0700 |
| `/data/backup-keys/recovery.key` | Go CLI가 새로 생성한 원시 32 byte 키, UID/GID991·0600 |
| `/data/backup-keys/config.json` | 기존 CLI의 단일 저장소 config, UID/GID991·0600 |
| `/data/backup-keys/registry.json` | 웹/worker의 저장소 allowlist, UID/GID991·0600 |
| `/data/backups` | 암호화된 로컬 관리 snapshot, UID/GID991·0700 |
| `/data/restores` | 별도 검토할 detached restore 대상, UID/GID991·0700 |
| `/os-state/backup-init.json` | root 소유 bootstrap 단계 기록, 0600 |

registry ID는 `system-local`, 이름은 `System local snapshots`다. config 기본값은 `keep=7`, `intervalSeconds=3600`, `maxDatabaseBytes=67108864`다. 이 값은 자동 정책 활성화를 의미하지 않는다. 정책 DB에 INSERT하지 않으며 사용자가 웹에서 저장소와 정책을 선택해야 한다. 관리 저장소의 실제 범위는 기존 Go 구현의 관리 DB와 job vault이며 전체 DATA나 Docker volume을 포함한다고 표시하지 않는다.

같은 DATA 디스크의 로컬 사본은 **디스크 고장·분실·랜섬웨어에 대한 독립 재해 복구를 보장하지 않는다.** 운영 사용자는 키의 독립 보관과 별도 장비·원격 저장소의 사본 및 복원 시험을 준비해야 한다. 이 helper가 운영 키를 외부로 출력하거나 자동 전송하지 않는다.

## 초기화와 중단 후 처리

unit과 helper 자체가 모두 먼저 고정 boot policy와 DATA guard를 검사한다. guard가 실패하면 source나 백업 경로를 관측·생성하지 않는다. root가 새 세 개의 DATA 디렉터리를 만들고 UID/GID991로 지정한 다음, CLI child를 UID/GID991·보조 그룹 없음·umask077로 실행한다. shell을 사용하지 않는다. 키 bytes는 인수·환경·stdin·stdout·stderr로 전달하지 않으며 child의 세 표준 스트림은 `/dev/null`이다. 예외 원문·실행 인자·경로·child 출력은 기록하지 않는다.

초기화 순서는 root journal의 `planned → key-creating → key-ready → repo-creating → repo-ready → config-creating → registry-creating → complete`다. 실행 전 단계를 먼저 fsync하고 새 key/marker/config의 전체 파일과 부모 디렉터리도 검증·fsync한다. journal은 private 임시 파일과 atomic replace로 갱신한다. 완료 후에는 journal·키·marker·registry를 바꾸지 않는다. repository의 기존 archive·원장·restore 내용도 수정하지 않는다.

기존 journal 없이 key/repo/restore 경로가 있으면 출처를 추측해 인수하지 않는다. 중단된 `key-creating`에서 완성된 32 byte 키가 발견되면 보존하고 진행하며, 키가 아직 생성되지 않았고 다른 artifact도 없으면 최초 keygen을 이어 간다. 이미 기록된 키가 누락되거나 바뀌면 다시 생성하지 않는다. repo 초기화도 기존의 완성된 marker를 검증해 이어 가며 marker가 없는 빈 준비 디렉터리만 최초 `init`을 수행한다.

malformed·partial key/marker/registry, 링크, 여러 hard link, 허용되지 않은 파일, 잘못된 소유자·권한, 단계와 digest 불일치는 원본을 그대로 남기고 `/os-state/backup-init-needs-attention.json`에 고정된 reason code를 기록한다. JSON 중복 key·비정상 숫자·부적합 타입도 거부한다. 키 파일 최대32 byte, marker 최대4KiB, journal 최대4KiB, config/registry 최대16KiB다. root 또는 control UID991 외의 소유자와 group/other 쓰기 경로는 허용하지 않는다.

`needs_attention`이 있으면 다음 시작에서도 자동 복구나 키 재생성을 하지 않는다. 운영자는 기존 자료와 독립 키 사본을 보존하고 원인·단계·권한을 검토해야 한다. 검토 없는 marker 삭제나 새 키 생성은 복구 절차가 아니다. 새로운 artifact 형식이나 수동 registry 변경에는 별도 migration/승인 절차가 필요하다.

실패 시 helper는 stderr에 `state=BACKUP_INIT_NEEDS_ATTENTION`과 허용된 `reason`만 포함한
고정 JSON 한 줄을 출력한다. unit은 `StandardOutput=null`, `StandardError=journal`로 연결한다.
성공 시 출력하지 않으며, stderr를 쓸 수 없더라도 원문 traceback 없이 exit 1을 유지한다.
OSError는 Python의 고정 errno 심볼에 따른 `OS_ERROR_EPERM`, `OS_ERROR_E2BIG` 등으로 구분하고
알 수 없는 번호는 `OS_ERROR_UNKNOWN`으로 제한한다. CLI 시간 초과는 `SUBPROCESS_TIMEOUT`,
다른 subprocess 예외는 `SUBPROCESS_ERROR`, CLI의 nonzero 종료는 `BACKUP_CLI_FAILED`다.
기존 정책 오류도 소스에 열거한 코드만 허용하며 임의 예외 문자열을 코드로 승격하지 않는다.
이유가 분류되면 새 needs-attention marker와 stderr가 같은 코드를 사용한다. 이미 존재하는
marker는 원래 bytes를 보존하고, 다음 실행은 `OPERATOR_REVIEW_REQUIRED`로 중단한다.
관측성 추가는 권한 제한이나 guard를 완화하지 않으며, 실패 원인 해결 또는 실제 제품 부팅 성공을
의미하지 않는다. 이전 frozen root와 해당 실패 증거는 수정하지 않는다.

root initializer의 capability bounding set은 `CHOWN`, `DAC_OVERRIDE`, `FOWNER`, `SETUID`,
`SETGID` 다섯 개로 제한하고 `AmbientCapabilities=CAP_SETUID`를 명시한다. systemd 257.13의
seccomp 적용 경로는 ambient에 명시하지 않은 SETUID를 effective/permitted set에서 제거할 수 있어,
Python이 고정 CLI child를 UID991로 낮추는 동작이 EPERM으로 실패했다. 다른 sandbox 설정을 유지한
독립 transient 시험에서 이 최소 설정으로 keygen/init이 성공했고, child의
permitted/effective/ambient capability는 0, NoNewPrivileges=1과 seccomp filter는 유지됐다.
이는 root initializer의 고정 권한 하향 동작을 허용하는 설정이며 UID991 CLI에 capability를 부여하지 않는다.
제품 immutable root에서의 실제 첫 부팅 성공은 별도 인수 시험으로 확인해야 한다.

## immutable root 연결

installer가 helper를 `/usr/local/libexec/dotger-backup-init`에 root:root 0755로, unit을 `/etc/systemd/system/dotger-backup-init.service`에 root:root 0644로 설치하고 enable한다. `dotger-mount-state`의 runtime DATA `DeviceAllow` dropin 대상에 `dotger-backup-init`도 포함한다. `ExecStartPre=+`도 cgroup 장치 제한은 우회하지 않기 때문이다.

control과 worker에는 다음 dropin을 적용한다. 초기화가 끝나기 전에 쓰기 경로가 없다는 이유로 sandbox namespace 설정이 실패하지 않도록 Requires/After를 함께 둔다.

```ini
[Unit]
Requires=dotger-backup-init.service
After=dotger-backup-init.service

[Service]
Environment=DOTGER_BACKUP_CONFIG=/data/backup-keys/registry.json
ReadWritePaths=/data/backups /data/restores
ReadOnlyPaths=/data/backup-keys
```

초기화 unit은 DATA/mount-state 뒤에서 실행하고 source/runtime/privileged 영역을 읽기 전용으로 둔다. 새 디렉터리를 만들기 위해 root initializer에는 `/data`와 `/os-state` 쓰기가 필요하지만, child CLI는 991로 내려간다. registry/키는 control/worker가 읽기만 하며 source DB 접근 정책과 기존 management DATA gate는 계속 적용한다. 이 문서의 unit 연결은 installer 담당 파일에서 수행한다. helper 자체에는 root 경로나 CLI executable을 바꾸는 사용자 CLI 옵션이 없다.

## 검증과 배포 경계

Linux root fixture에서 다음을 실행한다.

```text
python3 -W error::ResourceWarning -m unittest discover -s scripts/backup-init -p 'test_*.py'
```

기본 검사는 실제 운영 source/repo를 열지 않고 새 임시 경로만 쓴다. 실제 Go CLI 검사는 root가 새 `/opt/dotger-backup-init-lab-*` 아래에 검증한 바이너리를 복사하고 `DOTGER_BACKUP_TEST_CLI`에 그 **공개 실행 경로**를 지정할 때만 실행된다. 이 환경 변수에는 키 bytes가 들어가지 않으며 제품 서비스는 이를 사용하지 않는다. 시험은 `keygen/init`만 수행하고 snapshot·restore·서비스 활성화를 하지 않는다. fixture 키는 테스트의 private 디렉터리에만 생성되고 teardown에서 정리되며 보고서에는 복사하지 않는다.

2026-10-18(UTC) 격리 Linux에서 **28/28 검사**가 통과했다. 이 중 실제 Go CLI 시험 하나는 정상 초기화와 keygen 완료 직후 중단을 각각 새 경로에서 수행해, keygen/init 네 호출과 재개 시 재키 생성 없음, 기존 artifact byte 보존, fixture source 무변경을 확인했다. 나머지 27개는 권한·링크·부분 파일·고정 명령·단계 재개와 policy 비활성 경계다. 실제 제품 첫 부팅의 unit 시작·웹 저장소 표시·snapshot/verify/restore는 상위 제품 VM 시험의 별도 증거가 필요하다.

새 full-root-tree-v3에 helper와 dropin을 설치한 뒤 의도적으로 mask한 getty를 제외한 enabled unit 26개가 `systemd-analyze verify --root=... --generators=no --man=no`로 통과했다. native tmp/var mount, escaped OS_STATE mount, DATA 장치 허용 목록, control/worker의 초기화 dependency와 registry 환경 변수를 확인했다. 실제 root에 설치된 console/backup-init helper hash도 최종 소스와 일치했다. 이 **offline preflight**는 `scripts/backup-init/full-root-unit-preflight.json`에 별도 기록하며 실제 unit 시작이나 부팅 성공으로 집계하지 않는다.

공개 검사 결과는 `scripts/backup-init/validation.json`에 저장한다. 롤백은 이전 검증 root로 돌아가고 새 unit/dropin 적용을 보류하는 방식이다. 생성된 키·registry·repo·원장을 지우거나 이전 키로 덮어쓰지 않는다. DB migration은 없으며 추가 runtime 환경 변수는 control/worker의 `DOTGER_BACKUP_CONFIG`다. Secure Boot 고정 소스·서명·OVMF 증거는 변경하지 않는다.
