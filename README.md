# Dotger OS

Debian 13을 전용 SSD에 설치하고, 같은 네트워크의 다른 PC에서 Docker와 Compose 프로젝트를 관리하는 헤드리스 OS입니다. 설치 후에는 USB 없이 SSD로 부팅하며 로컬 콘솔에서 관리 주소와 인증서 지문을 확인할 수 있습니다.

[설치 ISO와 체크섬 받기](https://github.com/kenitoa/OpenSources/releases/tag/dotger-os-20261229-public1) · [USB 설치 안내](System/docs/usb-installation.md) · [관리 콘솔 사용법](System/docs/user-guide.md)

## 전용 PC에 설치하기

**개발 미리보기입니다. USB를 만들면 선택한 USB 전체가 초기화되며, 설치를 승인하면 선택한 SSD의 파티션과 데이터가 모두 삭제됩니다.** 별도 장치에 백업하고 복원 가능한지 먼저 확인하세요.

1. UEFI x86_64, Secure Boot 꺼짐, 유선 LAN과 4GB 이상 USB를 준비합니다. 설치 대상은 실제 용량 64GiB~1TiB인 내장 SATA 또는 NVMe SSD입니다. 설치기 시작 시 가용 메모리 3GiB 이상이 필요합니다.
2. 릴리스에서 `dotger-os-preview-amd64.iso`와 `SHA256SUMS`를 받아 SHA-256을 대조합니다. Rufus의 DD 이미지 모드로 USB를 기록합니다.
3. USB의 UEFI 항목으로 부팅하고 전용 SSD와 관리 네트워크를 선택합니다. 전체 식별자와 용량이 일치하는 경우에만 삭제를 승인합니다.
4. 기록과 재읽기 검증이 끝나면 안내에 따라 종료합니다. 전원이 완전히 꺼진 뒤 USB를 제거하고 SSD로 부팅합니다.
5. [장비 콘솔](System/docs/local-console.md)에서 관리 주소와 인증서 지문을 확인한 후 일회용 등록 코드로 첫 소유자를 등록합니다. 등록 코드와 개인 키는 공유하지 마세요.

실물 장비 호환성과 운영용 Secure Boot는 검증이 남아 있습니다. 듀얼 부팅, 데이터 보존 재설치와 ARM 부팅은 지원하지 않습니다.

## 소스에서 관리 서비스 실행하기

Node.js 22.13 이상, npm, Go 1.27 계열을 사용합니다. Windows에서는 Python 3을 준비한 뒤 `System`에서 `npm.cmd run bootstrap:go`를 실행해 프로젝트의 고정 Go 도구를 설치할 수도 있습니다.

```sh
git clone --single-branch --branch OS-DockerOS https://github.com/kenitoa/OpenSources.git
cd OpenSources/System
npm ci
npm run lint
npm run typecheck
npm run build
npm start
```

[로컬 관리 화면](https://127.0.0.1:8443)을 열고 시작 안내에 나온 등록 코드 파일을 확인합니다. Windows에서는 빌드 후 저장소 최상위의 [start.cmd](start.cmd)로도 실행할 수 있습니다. 기본 로컬 상태는 `System/.runtime/local`에 저장합니다. 실제 컨테이너 관리는 Docker Engine과 호스트 브로커가 구성된 Linux 장비에서 사용하세요.

`npm run build`는 관리 서비스 실행 파일과 웹 자산을 만듭니다. ISO 조립에는 별도 Debian 빌더와 고정된 부팅 입력, 게시자 소유의 서명 키가 필요합니다. [배포 구성](System/docs/deployment.md)과 [EFI 소스 및 라이선스](System/os/secureboot/NOTICE.md)를 참고하세요. 릴리스에 포함된 `dotger-efi-source.tar.gz`에서 수정 EFI 소스와 재현 안내를 볼 수 있습니다.

## 운영 문서

| 작업 | 안내 |
| --- | --- |
| Docker와 Compose 관리 | [콘솔](System/docs/user-guide.md) · [Compose 배포](System/docs/compose-deployment.md) |
| 백업 및 복원 | [백업](System/docs/backup.md) · [애플리케이션 복구](System/docs/backup-application-recovery.md) · [장비 복구](System/docs/recovery.md) |
| 관리 서버와 장비 연결 | [장비 관리](System/docs/fleet.md) · [다중 장비 배포](System/docs/fleet-compose-deployments.md) |
| 구현과 권한 확인 | [구조](System/docs/architecture.md) · [보안](System/docs/security.md) · [API](System/docs/api.md) |
