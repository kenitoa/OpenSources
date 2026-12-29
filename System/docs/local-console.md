# 로컬 소유자 등록 콘솔

## 2026-12-29 dev1 이후 소스의 운영 상태 조회

새 빌드의 장비 콘솔에서 `D`를 누르면 부팅·메모리·파일시스템·핵심 서비스 요약과 네트워크 진단이 나온다. `N`과 `P`로 페이지를 이동한다. 등록 코드가 지워지고, `B`를 눌러 돌아갈 때까지 DB와 등록 파일을 조회하지 않는다. 기존 운영자용 Linux root 터미널에서는 아래 명령으로 같은 정보를 한 번만 조회할 수 있다. 새 셸이나 로그인 경로는 제공하지 않는다. 기존 12월 dev1 ISO와 R2에는 이 옵션이 없다.

```sh
/usr/local/libexec/dotger-console --status
/usr/local/libexec/dotger-console --status --json
```

JSON은 `format=dotger-local-status-v1`, `schemaVersion=1`인 한 줄이다. `result=observed`이면 종료 코드 0, `attention` 또는 `incomplete`이면 2다. 주의 사항과 관측 실패가 함께 있으면 `incomplete`로 표시하고 `warnings`에 확인된 문제를 남긴다. 잘못된 인자, 권한 부족, 실행 실패는 종료 코드 1이다. 스크립트에서는 코드 2일 때도 JSON을 확인한다.

| 항목 | 확인할 내용 |
| --- | --- |
| `boot` | initrd의 A·B·R 슬롯, 부팅 후 경과 초, [systemd 실행 상태](https://man7.org/linux/man-pages/man1/systemctl.1.html). `starting`은 부팅 중이고 `degraded`는 실패한 unit 확인이 필요하다. |
| `memory` | 커널의 MemAvailable과 MemTotal을 바이트 단위로 표시한다. |
| `filesystems` | root·OS_STATE·DATA의 가용/전체 바이트, 가용/전체 inode, 현재 마운트 네임스페이스의 읽기 전용 여부를 표시한다. 열린 디렉터리와 예상 장치 번호가 일치할 때만 용량을 제공한다. tty1 서비스는 자체 읽기 전용 보호 때문에 화면에서 읽기 전용 여부를 생략한다. |
| `coreServices` | data.mount, dotger-mount-state, containerd, docker, dotger-hostd, dotger-worker의 활성 상태를 표시한다. |
| `network` | 관리 NIC 구분, 링크와 IPv4, 기본 경로, networkd·resolved·dotger-control 상태를 표시한다. 기본 경로가 없어도 같은 서브넷에서 통신할 수 있다. |
| `unavailable`, `warnings` | 확인하지 못한 필드와 대응 안내다. DATA가 확인되지 않아도 다른 항목은 계속 조회한다. 디스크 이상이 의심되면 삭제·재설치 전에 [Recovery 안내](recovery.md)를 확인한다. |

관측에는 고정된 `ip` 두 명령과 `systemctl` 세 명령을 사용한다. 명령별 제한은 3초와 64KiB이며 파이프로만 수집한다. 외부 접속, DNS 질의, Docker 소켓 호출, 등록 상태 조회, 서비스 재시작을 수행하지 않는다. JSON에는 로컬 인터페이스 이름과 주소가 들어가므로 외부 공유 전에 검토한다. MAC, SSID, 인증서, 등록 코드, 장치 UUID, 원시 오류 내용은 출력하지 않는다.

이 요약은 현재 관측 결과다. 부팅 승인이나 무결성 검사, 앱 응답, 다른 PC에서의 접속 가능성, 백업 복원 시험은 별도로 확인한다.

## 2026-12-29 관리망·DATA·Recovery 진단

새 소스에서 장비 콘솔의 `D`를 누르면 등록 코드를 지운 다음 네트워크와 DATA 상태를 표시한다. 내용이 길면 `N`과 `P`로 페이지를 이동한다. `D`로 10초 간격으로 다시 조회할 수 있다. `B`를 누르면 소유자와 코드 상태를 새로 읽는다. 진단 페이지를 보는 동안에는 등록 DB, 인증서, 코드 파일을 반복 조회하지 않고 `R`도 처리하지 않는다. 코드 노출 시한은 동시 기록 64건으로 제한한다. 만료된 기록을 정리할 때 이전 만료 시각을 유지하고 한도를 넘으면 추적되지 않은 코드를 숨긴다.

- 관리 NIC는 부팅 중 생성된 고정 networkd 설정과 각 NIC의 MAC을 대조해 식별한다. 하드웨어 주소 자체는 출력하지 않는다. IPv4가 아직 없는 인터페이스도 포함하며 링크 비활성, 주소 부재, 기본 경로가 다른 NIC를 쓰는 경우, 관리·이름 해석 서비스 실패를 구분한다. 관측 실패 시에는 해당 항목을 확인할 수 없다고 표시한다.
- Docker 브리지의 주소를 관리 주소로 사용하지 않는다. 브라우저에서는 소유자 등록 화면의 `.local` 관리 URL을 사용하고 TLS 인증서 지문을 비교한다. 장비에서 확인한 주소와 서비스 상태만으로 다른 PC의 실제 접속 가능 여부를 판정하지 않는다.
- 열린 `/data` 디렉터리의 장치 번호와 initrd가 고른 `DATA-device`의 장치 번호가 일치할 때만 가용 GiB, 총 GiB, 가용 inode 수를 표시한다. 부족하면 독립 백업을 먼저 보존한다. 장치가 다르거나 조회할 수 없으면 용량을 표시하지 않는다. 콘솔 서비스의 읽기 전용 마운트와 네트워크 권한 제한을 유지한다.

Recovery 메뉴의 `1`은 읽기 전용 진단이다. 슬롯·verity·루트 검사를 거쳐 OS_STATE와 DATA가 다른 장치인지 확인한다. OS_STATE만 `ro,noload,nodev,nosuid,noexec`로 연결하고 실제 장치 번호와 읽기 전용 여부를 다시 확인한다. DATA는 마운트하지 않는다. 직접 읽은 UUID와 ext4 여부, 현재 마운트 네임스페이스의 장치 번호별 마운트 상태를 구분해 표시한다. 장치 별칭이나 bind 마운트가 있어도 같은 장치 번호를 확인한다. UUID가 다르거나 예상 밖의 마운트·파일시스템이 보이면 장치와 백업을 보존하고, UUID 변경·재설치·강제 실행을 진행하지 않는다. 일치하더라도 파일시스템 무결성이나 백업 복원이 검증된 것은 아니다.

Windows의 모의 자료로 화면 전환, 주소와 링크 구분, 장치 일치, 마운트 별칭, 오류 처리를 확인했다. 이전 R2 ISO에는 포함되지 않았다. 실제 Linux systemd 권한 아래의 조회와 장비별 tty1, Recovery 부팅·마운트 검증이 남아 있다.

## 2026-10-25 후속 소스: 연결 진단

장비 콘솔에서 `D`를 누르면 NIC link 상태·할당 IPv4·기본 경로와 networkd/resolved/control 서비스 상태를 표시한다. `B`는 소유자 등록 화면으로 돌아가며 현재 DB/토큰 상태를 다시 관측한다. 조회 전에 화면과 scrollback의 등록 코드를 지우고, 진단 화면에서 `R`은 실행하지 않는다. 자동 진단/재시작은 없고 수동 조회는 10초 간격으로 제한한다. 이 기능은 **기존 R2 ISO에 포함되지 않았다**.

고정된 `ip` 조회 두 개와 `systemctl is-active`만 사용한다. 명령마다 3초 제한, 결과 64KiB 제한, 구조/주소/터미널 문자 검증을 적용하며 원시 오류·환경·SSID·암호·토큰은 출력하지 않는다. 화면은 최대 16개 NIC/경로와 NIC당 8개 주소를 표시하며 생략 사실을 안내한다. 로컬 IP 존재는 다른 PC의 접속·DNS·mDNS·TLS 성공을 증명하지 않는다. 기본 경로가 없어도 같은 서브넷 통신은 가능하므로 이를 LAN 전체 실패로 판정하지 않는다.

콘솔 unit은 조회용 AF_NETLINK를 허용하고 AF_INET/AF_INET6는 허용하지 않는다. CAP_NET_ADMIN/CAP_NET_RAW를 제외해 해당 프로세스의 네트워크 설정/원시 패킷 권한을 줄인다. 기존 read-only DATA·OS_STATE, 로컬 TTY·코드 검증은 유지한다. 주소 패밀리 허용 목록의 동작은 [systemd 공식 문서](https://www.freedesktop.org/software/systemd/man/latest/systemd.exec.html#RestrictAddressFamilies=)를 확인했다(2026-10-25). 실제 systemd sandbox에서 조회·재발급이 함께 동작하는지는 새 Linux 이미지 인수가 필요하다.

추가 portable 테스트는 고정 명령·출력 크기·시간 제한·입력 손상/터미널 주입·코드 숨김·재조회 제한을 모의 검증한다. 기존 Linux 파일·SQLite·PTY 검사는 유지하며 Windows에서는 해당 실제 경계 검사를 통과로 세지 않는다. 새 이미지 준비 시 `dotger_network_diagnostics.py`를 console과 같은 `/usr/local/libexec`에 설치한다. 롤백은 이전 검증 이미지로 전환하는 방식이며 계정·DATA를 초기화하지 않는다.

`os/installer/dotger-console`은 immutable OS의 첫 소유자 등록 코드를 현장 사용자에게 전달한다. 기본 장치는 `/dev/tty1`이며 관리 URL, TLS **인증서 DER SHA-256** 공개 지문, 유효한 일회용 pairing token을 표시한다. 계정·암호·shell을 제공하지 않는다. Python 표준 라이브러리만 사용한다.

화면의 URL을 다른 장비 브라우저에서 열고 TLS 인증서 지문을 대조한 뒤, 표시된 토큰으로 첫 소유자 계정을 만든다. 등록 완료 시 기존 관리 서비스가 토큰 파일을 지운다. 콘솔은 토큰 파일이 사라지거나 DB에 사용자가 생기면 다음 관측에서 코드와 이전 화면·scrollback을 지운다. 관측 간격은 100ms이며 실제 파일/SQLite I/O와 scheduler 지연이 추가될 수 있다. 즉시성을 하드웨어 실시간 보장으로 표현하지 않는다.

## 유효성 검사

기존 `dotger-control`이 발행하는 43자 base64url 토큰과 마지막 LF만 허용한다. 파일 존재나 수정 시각만으로 유효하다고 판정하지 않는다. `/data/system/db/control.db`를 SQLite `mode=ro`, `query_only=ON`, `trusted_schema=OFF`로 열고 `users` 존재, `pairing.id=1`의 해시와 만료 시각을 한 read transaction으로 관측한다. 파일의 토큰 SHA-256과 DB 해시가 같고 아직 만료되지 않았으며 등록자가 없을 때만 표시한다. 토큰·원본 해시는 로그나 증거 파일에 복사하지 않는다.

기존 live DB와 `-wal`, `-shm`이 모두 있어야 한다. `immutable=1`로 WAL을 무시하거나 DB를 checkpoint·수정·복구하지 않는다. SQL authorizer는 정해진 두 테이블의 읽기와 transaction만 허용하고 view·function·다른 테이블 접근을 거부한다. 데이터베이스나 WAL이 바뀌는 정상적인 동시 동작으로 불확실해지면 코드를 숨기고 다음 관측에서 재시도한다. [SQLite read-only WAL](https://www.sqlite.org/wal.html), [query_only](https://www.sqlite.org/pragma.html#pragma_query_only).

경로는 고정되어 있다. 각 부모를 `openat`의 `O_DIRECTORY|O_NOFOLLOW`로 순회하며, root 또는 고정 control UID 991 소유만 허용하고 group/other 쓰기를 거부한다. 파일은 일반 파일·단일 hard link만 허용한다. 토큰·DB·WAL·SHM은 0600이어야 한다. 최대 크기는 token 44 byte, URL 256 byte, 인증서 16KiB, DB 512MiB, WAL 128MiB, SHM 16MiB이다. 링크, 소유자·권한·inode 변경, 비정상 형식, 제어문자, SQLite busy·오류는 토큰을 숨긴다. 토큰의 최대 남은 수명도 15분 범위로 제한하고 같은 토큰의 표시 수명을 monotonic clock으로 연장하지 않는다.

## 화면과 재발급

stdin과 stdout 모두 실제 TTY여야 하며 `ttyname`, character-device의 inode·장치 번호가 선택 장치와 정확히 일치해야 한다. 파이프·journal·파일·임의 PTY에는 아무 출력도 하지 않고 실패한다. stderr도 출력하지 않으며 서비스 설정은 `StandardError=null`이다. 토큰 출력의 고정 ASCII prefix는 `Pairing token: `다. 키보드 echo와 XON/XOFF를 끄고 화면 교체마다 ANSI 화면·scrollback 지우기를 보낸다. unit의 `TTYVTDisallocate=yes`는 종료 시 VT screen/scrollback 지우기도 요청한다. [systemd TTY 설정](https://www.freedesktop.org/software/systemd/man/257/systemd.exec.html).

토큰이 만료돼도 자동으로 관리 서비스를 재시작하지 않는다. 현장 사용자가 `R` 또는 `r` 한 키를 입력하고 안전하게 관측된 DB에 아직 소유자가 없을 때만 고정 명령을 실행한다.

```text
/usr/bin/systemctl --no-ask-password --no-block restart dotger-control.service
```

화면의 이전 코드를 먼저 지우고, 새 토큰이 기존 토큰과 달라질 때까지 숨긴다. 재발급 요청 간격은 최소 30초이며 subprocess의 stdin/stdout/stderr는 `/dev/null`이다. shell, 사용자 입력 인수, 새 원격 endpoint, DB 직접 변경은 사용하지 않는다. 등록 완료 후에는 `R`을 무시한다. 재시작은 관리 UI의 연결을 잠시 중단할 수 있다.

## root 이미지 연결

다음 변경은 installer의 root 준비 경로에 포함한다.

- 콘솔을 `/usr/local/libexec/dotger-console`에 root:root 0755로, unit을 `/etc/systemd/system/dotger-console.service`에 root:root 0644로 설치한다.
- `multi-user.target`에서 enable하고 `getty@tty1.service`를 mask해 tty1을 전용으로 사용한다.
- `dotger-mount-state`가 서비스별 DATA `DeviceAllow=<DATA device> r` dropin을 만들 때 `dotger-console`도 포함한다.

unit은 DATA/mount-state를 Requires+After로, control을 Wants+After로 연결한다. control을 Requires로 묶으면 콘솔에서 control 재시작 시 콘솔 자체도 함께 중지될 수 있으므로 Wants를 사용한다. 같은 `dotger-bootcheck --policy ...`와 `dotger-data-guard --read-only`를 pre-start에서 검사한다. `DevicePolicy=closed`는 `ExecStartPre=+`에도 적용되므로 위 DATA 읽기 허용이 필요하다. control/data 준비가 실패하면 유효 코드를 표시하지 않는다.

## 명시적 직렬 콘솔 실험

CLI 선택은 `--tty /dev/tty1` 또는 `--tty /dev/ttyS0` 두 값만 허용하며 자동 fallback은 없다. 운영 기본 unit은 tty1로 유지한다. root가 소유한 별도 DEV 이미지의 dropin에서만 다음처럼 직렬 장치를 선택할 수 있다.

```ini
[Unit]
Conflicts=serial-getty@ttyS0.service
ConditionPathExists=
ConditionPathExists=/dev/ttyS0

[Service]
ExecStart=
ExecStart=/usr/local/libexec/dotger-console --tty /dev/ttyS0
TTYPath=/dev/ttyS0
DeviceAllow=/dev/ttyS0 rw
```

이 dropin은 기본 배포 이미지에 포함하지 않는다. 직렬 수신기는 인증 토큰을 볼 수 있으므로 물리 접근과 동일하게 보호해야 한다. QEMU 시험에서 serial을 loopback TCP로 받을 경우 토큰은 host harness 메모리에서 bootstrap 요청에만 사용하고, 파일·tool 출력·stdout·journal에는 원본 토큰 대신 `[REDACTED]`를 남긴다. guest의 TTY 검사는 host가 직렬 출력을 기록하는 것까지 방지할 수 없다. 운영 serial logging을 켜지 않는다.

## 검증과 롤백

Linux에서 `python3 -m unittest discover -s scripts/console -p 'test_*.py'`를 실행한다. 파일/SQLite 경계 검사와 실제 PTY 화면 검사를 분리한다. PTY에서는 삭제·만료·등록 완료 시 화면 제거, 명시 `R` 입력, 임의 TTY path 거부를 확인한다. PTY의 재발급 callback은 격리 fixture이며 실제 관리 service 재시작으로 집계하지 않는다. DB/WAL byte hash 전후 보존도 검사한다. fixture 코드는 메모리에만 관측하고 테스트 보고서에는 복사하지 않는다.

2026-10-18 격리된 Debian 13에서 `python3 -W error::ResourceWarning -m unittest discover -s scripts/console -p 'test_*.py'`가 **33/33 통과**했다. 이 중 실제 PTY 검사는 5개이며 나머지 28개는 파일·SQLite·TTY 선택·고정 명령 경계를 검사한다. live WAL을 둔 채 새 mount namespace의 read-only bind view에서도 유효 코드를 읽을 수 있음을 확인했다. 원본 DB/WAL byte hash 보존 검사와 stderr/pipe 무출력 검사도 통과했다. Windows에서는 세 Python 소스의 `py_compile` 문법 검사를 통과했으며 TTY 실행 검증으로 집계하지 않는다. 공개 결과는 `scripts/console/validation.json`에 보존한다.

롤백은 새 root 이미지에서 console unit enable과 tty1 mask를 제거해 이전 이미지로 전환하는 방식이다. 소유자 DB·토큰·DATA를 초기화하거나 암호 계정을 만들지 않는다. 실제 제품 tty1/serial, 실제 소유자 등록과 재발급, 브라우저/TLS 연결은 상위 전체 부팅 실험에서 별도로 검증해야 한다. Secure Boot 고정 소스·빌드·OVMF 증거는 이 변경에 포함하지 않는다.
