# 개발 배포와 운영 전환

현재 지원하는 실행 경로는 Windows workspace의 Debian 13 UEFI VM이다. [OS 준비](os-build.md)를 마친 뒤 Linux binary와 웹 bundle을 `scripts/vm/install-payload.py`로 전송한다. 이것은 개발 배포이며 stable 제품 설치 또는 물리 장비 운영 승인에 해당하지 않는다.

## 런타임 경계

| 구성요소 | UID / 경로 | 접근 경계 |
|---|---|---|
| Host broker | root, `/data/privileged/hostd` | root Docker socket, 제한된 operation, Unix peer UID 검증 |
| Control API | system user `dotger-control`, `/data/system` | `/run/dotger/hostd.sock`, HTTPS, 관리 DB·TLS identity |
| Worker | 같은 `dotger-control` UID, `/data/system` | 같은 DB의 작업 lease, broker Unix socket |
| Docker | root, `/data/runtime/docker` | Linux namespace/cgroup/seccomp/AppArmor와 표준 Engine API |
| containerd | root, `/data/runtime/containerd` | Docker의 runtime backend |
| 웹 | 정적 bundle `/usr/share/dotger/web` | 같은 origin의 인증된 API |

서비스는 Docker 컨테이너 안에만 배치하지 않는다. Engine 장애 시에도 OS와 관리 계층의 상태를 확인해야 하기 때문이다. `dotger-control`은 Docker 그룹과 raw socket 권한이 없다. Host broker의 파일 socket은 root:dotger-control 0660, 상위 `/run/dotger`는 0750이다. 서비스 정의는 [os/overlay/etc/systemd/system](../os/overlay/etc/systemd/system/)에서 관리한다.

세 관리 서비스의 pre-start DATA guard는 `+` 실행 접두어로 실제 host mount namespace에서 검사한다. API·worker 본체에는 `PrivateDevices=yes`, 빈 capability 집합과 비특권 UID를 유지한다. PrivateDevices가 만드는 cgroup 장치 정책은 `+`로 해제되지 않으므로 설치된 DATA UUID 장치 하나에 한해 read-only DeviceAllow drop-in을 생성한다. 이는 root pre-start의 `blkid`를 위한 것이며 본체의 private `/dev`에 DATA block node를 노출하지 않는다. 다른 디스크나 쓰기 권한은 허용하지 않는다.

QEMU TCG 개발 profile의 broker에는 `--operation-timeout 120s`를 설정한다. 작업 timeout 뒤에는 Docker의 실제 상태를 조회해 결과를 확인해야 한다. 요청이 만료돼도 이미 시작된 컨테이너는 계속 실행될 수 있으므로 결과 불명 작업을 자동 재시도하지 않는다. 시험 중 동시 Buildx/Compose 부하에서 확인된 결과 불명 이력은 보존하고, 명시적으로 식별한 시험 컨테이너만 상태 확인 후 정리한다. 실기기 성능 기준과 운영 deadline은 지원 profile의 별도 시험으로 확정한다.

## 배포 순서

1. lint, typecheck, unit/integration tests, production build를 통과시킨다.
2. 배포 대상 VM build ID, payload SHA256 inventory, 현재 DB schema와 backup 상태를 확인한다.
3. 관리 서비스만 정지한 후 로컬 build payload를 SSH로 설치한다. Docker workload 데이터는 삭제하지 않는다.
4. systemd daemon reload 후 broker, API, worker를 시작한다.
5. 프로세스 상태, HTTPS readiness, 인증, 권한 거부, 실제 Docker operation과 DB 재시작 복구를 확인한다.
6. 확인한 payload inventory와 검증 결과를 함께 보존한다.

API·worker가 migration을 공유할 때는 제품 migration lock과 호환성 검사를 적용한다. payload를 이전 버전으로 되돌리는 것만으로 관리 DB schema나 사용자 volume이 이전 상태로 복구되지는 않는다. 이전 binary가 현재 DB를 읽을 수 있는지 확인되지 않았다면 rollback 대신 복구 환경에서 backup을 검증하고 복원한다.

## 외부 공개 전 필요한 작업

- 실제 관리 URL·신뢰 가능한 TLS 인증서·관리망 방화벽 정책 확정.
- 장치별 일회성 owner 등록 절차와 복구 경로 검증.
- Cloud image와 tool checksum을 대체할 release signing·artifact provenance 검증.
- Debian 패키지 snapshot, 커널·Docker 조합, CVE 대응과 서명 키 회전 정책 확정.
- signed A/B update, boot counting, rollback, 독립 복구 image 구현·시험.
- DB와 workload의 application consistency를 구분한 backup/restore 시험.
- 지원 하드웨어별 UEFI·NIC·I/O·전원 차단·복구 evidence 확보.

Docker가 publish한 컨테이너 포트는 host INPUT 방화벽만으로 차단됐다고 가정할 수 없다. 개발 VM은 QEMU loopback forward만 허용하지만 실제 장비에서는 Docker forwarding 경로와 DOCKER-USER 정책까지 시험해야 한다. 근거: [Docker Debian firewall 안내](https://docs.docker.com/engine/install/debian/#firewall-limitations).
