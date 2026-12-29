# OpenSources

발표 리허설을 돌아보는 카메라 도구, 전용 PC에서 컨테이너를 운영하는 OS, 문서에서 작업 폴더를 만드는 자동화, 알고리즘 학습 노트를 한곳에서 살펴보세요. 각 브랜치에서 프로젝트의 코드와 사용 안내를 확인할 수 있습니다.

| 프로젝트 | 추천 대상 | 핵심 기능 |
| --- | --- | --- |
| [Motion Camera](https://github.com/kenitoa/OpenSources/tree/Motion-Camera) | 발표·면접을 혼자 연습하는 사람 | 카메라·마이크를 활용한 30초 리허설과 이전 회차 비교 |
| [Dotger OS](https://github.com/kenitoa/OpenSources/tree/OS-DockerOS) | 전용 PC에서 Docker 서비스를 운영하려는 사람 | Debian 기반 헤드리스 환경, Compose 배포, 백업과 복구 |
| [Study Files](https://github.com/kenitoa/OpenSources/tree/Study-files) | 알고리즘을 복습하거나 문제 풀이를 시작하는 사람 | 주제별 Markdown 노트와 Python 실습 예제 |
| [Folder Structure Automation](https://github.com/kenitoa/OpenSources/tree/auto-folder) | 문서를 바탕으로 작업 공간을 자주 만드는 사람 | 폴더 트리와 문서 제목을 읽어 Windows 폴더 구조 자동 생성 |

## Motion Camera · 30초씩 연습하고 직전 회차와 비교하기

![Motion Camera의 카메라 활성화 전 미리보기, 리허설 타이머와 측정 그래프](https://raw.githubusercontent.com/kenitoa/OpenSources/b2c06a17d3eaaae6663adc8cf2705071f34b2236/docs/screenshots/rehearsal.webp)

*실제 웹 앱의 리허설 시작 화면. 카메라와 마이크를 끈 상태에서 캡처했습니다.*

짧은 발표를 반복할 때 입 움직임, 고개 방향, 마이크 음량을 함께 살펴볼 수 있는 Windows·웹 리허설 도구입니다. 카메라와 마이크를 켜고 한 문장을 말하면, 연습이 끝난 뒤 요약과 직전 회차의 결과를 비교할 수 있습니다.

- **세 가지 신호를 함께 살펴보기.** 입 벌림, 고개 좌우 움직임, 마이크 음량을 그래프에 표시합니다. 결과의 슬라이더로 특정 시점의 수치를 다시 확인할 수 있습니다.
- **목적에 맞게 화면 바꾸기.** 카메라 원본, 움직임 영역, 전신 자세, 사물 감지 화면을 선택할 수 있습니다. 자세와 사물 감지에는 별도 모델이 필요합니다.
- **필요한 결과만 저장하기.** 녹음을 별도로 켜서 원본과 보정본을 WAV로 저장하거나, 리허설 수치를 JSON으로 내보낼 수 있습니다. 개발자용 JSONL에는 영상과 음성 원본이 포함되지 않습니다.

**시작하기.** Windows 11 x64에서는 WebView2와 .NET Framework가 준비된 환경에서 브랜치의 데스크톱 실행 안내를 따릅니다. 웹 버전은 Node.js 22 이상에서 `npm start`로 로컬 서버를 실행한 뒤 Chrome이나 Edge에서 엽니다.

[실행과 첫 리허설 안내](https://github.com/kenitoa/OpenSources/blob/Motion-Camera/README.md)

## Dotger OS · 전용 PC를 Docker 관리 장비로

전용 SSD에 Debian 13 기반 운영체제를 설치하고, 같은 네트워크의 다른 PC에서 Docker와 Compose 프로젝트를 관리하는 개발 미리보기입니다. 장비에 화면을 계속 연결하지 않아도 웹 관리 콘솔로 운영할 수 있습니다.

- **서비스 구성을 한곳에서 관리.** 관리 콘솔과 Compose 배포 기능으로 컨테이너 기반 서비스를 구성하고, 운영 문서에서 배포와 관리 절차를 확인할 수 있습니다.
- **장애에 대비한 백업과 복구.** 애플리케이션과 볼륨 백업, 장비 복구 경로가 문서화되어 있습니다. 여러 장비를 연결하고 Compose 프로젝트를 배포하는 안내도 제공됩니다.
- **설치 전에 소스로 살펴보기.** `System`에서 관리 서비스를 빌드해 로컬 화면을 살펴볼 수 있습니다. 실제 컨테이너 운영에는 Docker Engine과 호스트 브로커가 준비된 Linux 장비가 필요합니다.

**시작하기.** 전용 장비에 설치하려면 브랜치 안내에서 ISO와 체크섬, 지원 장비를 확인하세요. 설치 대상으로 선택한 SSD의 데이터는 삭제됩니다. 실물 장비 호환성과 운영용 Secure Boot는 검증이 남아 있습니다.

[개발 미리보기와 소스 실행 안내](https://github.com/kenitoa/OpenSources/blob/OS-DockerOS/README.md) · [관리 콘솔 사용법](https://github.com/kenitoa/OpenSources/blob/OS-DockerOS/System/docs/user-guide.md)

## Study Files · 알고리즘을 주제별로 익히기

문제의 구조를 파악하고 접근법을 고르는 연습을 위한 알고리즘 노트와 실습 모음입니다. 관심 있는 주제부터 골라 읽거나, 자료를 비교하면서 비슷한 문제에 어떤 기법을 적용할지 정리할 수 있습니다.

- **탐색과 정렬.** 선형 탐색, 이진 탐색, 해시 탐색과 퀵·병합·힙 정렬을 비교해 보세요.
- **그래프.** BFS와 DFS에서 시작해 다익스트라, 벨만–포드, 플로이드–워셜로 최단 경로 문제를 살펴보고, Prim과 Kruskal로 최소 신장 트리를 공부할 수 있습니다.
- **동적 계획법과 그리디.** 배낭 문제, 최장 공통 부분 수열, 편집 거리와 활동 선택, 작업 스케줄링, 허프만 코딩을 다룹니다.
- **문자열.** KMP, Rabin–Karp, Trie, 정규식처럼 문자열 탐색과 처리에 쓰이는 기법을 한곳에서 찾아볼 수 있습니다.

[주제별 Markdown 노트](https://github.com/kenitoa/OpenSources/tree/Study-files/Markdown) · [Python 예제 폴더](https://github.com/kenitoa/OpenSources/tree/Study-files/python)

## Folder Structure Automation · 문서를 작업 폴더로 바꾸기

기획서나 보고서에 적힌 구조를 Windows 바탕화면의 폴더로 옮기는 PowerShell 도구입니다. 작업을 시작할 때마다 폴더와 하위 폴더를 수동으로 만드는 시간을 줄일 수 있습니다.

- **네 가지 문서 형식 지원.** `.md`, `.txt`, `.docx`, `.hwpx`를 `Input` 폴더에 넣으면 각 문서 이름에 맞는 결과 폴더를 생성합니다.
- **폴더 트리와 보고서형 문서 처리.** 명시적인 폴더 트리가 있으면 그 계층을 따릅니다. 트리가 없으면 문서 제목과 번호 제목, Word 제목 스타일을 바탕으로 계층을 구성합니다.
- **생성 결과에서 원문 다시 확인.** 결과 폴더에 입력 문서가 확장자를 유지한 `directory` 파일로 함께 저장됩니다.

**시작하기.** Windows에서 문서를 `Input`에 넣고 `run_folder_builder.cmd`를 실행합니다. 이 실행기는 생성에 성공하면 `Input`의 지원 파일을 삭제하므로 원본을 보관하려면 복사본을 넣으세요.

[실행 방법과 입출력 예시](https://github.com/kenitoa/OpenSources/blob/auto-folder/README.md)
