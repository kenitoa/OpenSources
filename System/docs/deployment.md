# Linux 서비스 배포

관리 API와 워커는 비특권 계정으로 실행한다. Docker를 제어하는 호스트 브로커만 엔진 소켓에 접근한다. 관리 콘솔을 네트워크에서 사용하려면 인증서, 허용 호스트 및 HTTPS Origin을 구성한다.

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

작업 시간이 만료돼도 이미 시작된 컨테이너는 계속 실행될 수 있다. 결과 불명 작업을 자동으로 반복하지 않고, Docker의 실제 상태와 작업 원장을 대조한다.

## 운영 배포 전 확인 사항

- 실제 관리 URL·신뢰 가능한 TLS 인증서·관리망 방화벽 정책 확정.
- 장치별 일회성 owner 등록 절차와 복구 경로 검증.
- Cloud image와 tool checksum을 대체할 release signing·artifact provenance 검증.
- Debian 패키지 snapshot, 커널·Docker 조합, CVE 대응과 서명 키 회전 정책 확정.
- 서명된 A/B 업데이트, 부팅 횟수 제한, 롤백, 독립 복구 이미지의 동작 확인.
- 관리 DB와 애플리케이션 데이터의 백업 범위 및 일관성 확인.
- 장비별 UEFI·NIC·저장 장치 호환성 및 전원 차단 후 복구 절차 확인.

Docker가 게시한 포트는 호스트의 INPUT 방화벽 정책만으로 차단되지 않을 수 있다. Docker의 포워딩 경로와 DOCKER-USER 정책을 함께 확인한다. [Docker의 Debian 방화벽 안내](https://docs.docker.com/engine/install/debian/#firewall-limitations)를 참고한다.
