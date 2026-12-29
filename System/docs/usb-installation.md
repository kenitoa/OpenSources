# Dotger OS USB 설치 안내

[GitHub 릴리스에서 설치 파일 받기](https://github.com/kenitoa/OpenSources/releases/tag/dotger-os-20261229-public1)

릴리스 `dotger-usb-preview-20261229-r3`의 설치 파일은 `dotger-os-preview-amd64.iso`다. 소스 코드 압축 파일은 부팅용 이미지로 사용할 수 없다.

**USB를 만들면 선택한 USB가 초기화된다. 설치를 승인하면 Windows와 OEM 복구 영역을 포함해 선택한 SSD의 모든 파티션과 데이터가 삭제된다.** 필요한 파일을 다른 장치에 백업하고 복원할 수 있는지 확인한다. 이 개발판은 듀얼 부팅과 기존 데이터 보존 재설치를 지원하지 않는다.

## 준비할 장비

| 항목 | 요구 사항 |
| --- | --- |
| 부팅 환경 | UEFI x86_64, Secure Boot 꺼짐 |
| 설치 매체 | 4GB 이상 USB |
| 설치 대상 | 실제 용량 64GiB~1TiB의 전용 내장 SATA 또는 NVMe SSD |
| 메모리 | 설치기 시작 시 가용 메모리 3GiB 이상 |
| 관리 네트워크 | 유선 LAN과 DHCP 또는 고정 IPv4, 같은 관리망의 다른 PC |

시판 64GB SSD의 실제 용량은 64GiB보다 작다. 설치기에 표시되는 용량과 장치의 전체 식별자를 모두 확인한다. 가용 메모리는 장착된 RAM 총량과 다르다.

## 파일 확인과 USB 작성

1. 같은 릴리스에서 `dotger-os-preview-amd64.iso`와 `SHA256SUMS`를 받는다.
2. 두 파일을 저장한 폴더에서 PowerShell로 아래 명령을 실행한다. 첫 번째 명령의 해시가 두 번째 명령에 표시된 ISO 항목의 해시와 일치해야 한다. 값이 다르거나 항목이 없으면 USB를 만들지 않는다.

```powershell
Get-FileHash -Algorithm SHA256 -LiteralPath '.\dotger-os-preview-amd64.iso'
Select-String -LiteralPath '.\SHA256SUMS' -Pattern 'dotger-os-preview-amd64[.]iso$'
```

3. Rufus에서 대상 USB의 모델과 용량을 다시 확인하고 ISO를 선택한다. 기록 방식 선택 창에서 **DD 이미지 모드**를 사용한다. ISO 파일을 USB 폴더에 복사하거나 내용을 풀어 넣으면 부팅 구조가 보존되지 않는다.

해시 비교는 전송 중 변경이나 손상을 확인한다. 배포자의 신원과 서명은 별도로 확인해야 한다.

## SSD 설치

1. PC의 UEFI 부팅 메뉴에서 USB를 선택한다. 대상 PC에 기존 OS가 없어도 된다.
2. 설치 메뉴에서 `Fresh install`을 선택한다. 전용 SSD의 모델, 용량, 전체 식별자와 예상 DATA 크기를 대조한다. 장치를 확실히 구분할 수 없으면 취소한다.
3. 관리에 사용할 유선 네트워크 장치와 IPv4 설정을 선택하고 이미지 준비를 기다린다. 설치에 필요한 OS 파일은 ISO에 포함되어 있다.
4. 대상과 삭제 범위를 확인한 뒤 계속할 경우에만 화면에 표시된 `ERASE` 문구 전체를 입력한다. 삭제 승인 전 취소하려면 입력란을 비우고 Enter를 누른다. **승인 뒤에는 취소할 수 없다.**
5. 전체 기록과 재읽기가 끝나고 `written_readback_verified` 완료 상태가 표시될 때까지 전원과 USB를 유지한다. `submitted`는 접수 상태다. 진행이 멈추거나 결과가 불명확하면 삭제 명령을 반복하지 않는다.
6. 완료 후 정상 종료 안내에 따라 `POWER OFF`를 입력한다. **전원이 완전히 꺼진 뒤** USB를 제거하고 SSD로 부팅한다.

자세한 진행 단계는 [설치 세션 안내](installer-session-controls.md)를 참고한다.

## 첫 부팅과 관리 화면

Docker와 관리 서비스가 준비되면 [장비 콘솔](local-console.md)에 표시되는 HTTPS 관리 주소와 인증서 지문을 확인한다. 같은 관리망의 다른 PC에서 해당 주소를 열고 지문을 대조한다. 일회용 등록 코드, 사용자 이름, 12자 이상의 비밀번호를 입력해 첫 소유자 계정을 만든다. 등록 전에 15분이 지나 코드가 만료되면 장비 콘솔에서 `R`을 눌러 재발급한다.

새 앱의 이미지를 내려받을 때는 네트워크가 필요할 수 있다. [관리 콘솔 사용 안내](user-guide.md)와 [복구 및 데이터 보호](recovery.md)를 함께 참고한다.
