<p align="center">
  <img src="docs/screenshots/hero.png" alt="PTAC 대표 화면: 대상 트리와 분할 터미널, 두 창 SFTP">
</p>

PTAC · Terminal Access Center
====================================

**여러 서버의 SSH 터미널을 탭과 분할 창으로 띄우고, 두 창 SFTP로 파일을 옮기는 로컬 콘솔**

<a href="docs/presentation/PTAC.pdf"><img src="https://raw.githubusercontent.com/andyr3135-oss/Portfolio-Data/main/docs/presentation/web/ptac/01.webp" alt="PTAC 소개 PPT 표지, 누르면 PDF 열기" width="480"></a>

**소개 PPT 8장** · **[바로 보기 (PDF)](docs/presentation/PTAC.pdf)** · [PPT 내려받기](docs/presentation/PTAC.pptx?raw=true) (시연 영상 포함, 편집하려면 [Pretendard](https://github.com/orioncactus/pretendard) 글꼴 필요) · [PPT 6개 모아 보기](https://github.com/andyr3135-oss/Portfolio-Data#ppt-모아-보기)

`사용자@주소`만 넣으면 서버의 호스트 키 지문을 먼저 보여 주고, 확인하면 브라우저 안에서 바로 SSH 터미널이 열립니다. 작업 공간에서는 한 탭을 원하는 만큼 나눠 여러 서버를 나란히 보고, 파일은 왼쪽의 이 PC와 오른쪽의 서버 사이에서 끌어 옮깁니다. 전송이 끊기면 받은 부분부터 이어 보내고 양쪽 파일이 같은지 SHA-256으로 확인합니다. 화면의 모든 작업은 실제로 실행한 OpenSSH 명령과 함께 기록됩니다.

![stage](https://img.shields.io/badge/stage-네%20번째%20개발판-f59e0b)
![Python](https://img.shields.io/badge/Python-3.10+-3776ab)
![Flask](https://img.shields.io/badge/Flask-웹%20콘솔-0b6f86)
![xterm.js](https://img.shields.io/badge/xterm.js-브라우저%20터미널-0f172a)
![Textual](https://img.shields.io/badge/Textual-터미널%20화면-5b21b6)
![OpenSSH](https://img.shields.io/badge/OpenSSH-ssh%20%C2%B7%20sftp%20%C2%B7%20ssh--copy--id-334155)
![theme](https://img.shields.io/badge/Light%20%2F%20Dark-4%20해상도%20검증-475569)

[30초 시작](#30초-시작) · [처음 쓰는 순서](#처음-쓰는-순서) · [주요 기능](#주요-기능) · [화면 갤러리](#화면-갤러리) · [아키텍처](#아키텍처) · [보안 원칙](#보안-원칙) · [검증 기록](#검증-기록) · [로드맵](#로드맵)

**네 제품이 이어지는 흐름** · PLAC 감지 → PIOC 접수 → PTAC 처리 → PDAS 보고서

<p align="center"><img src="https://raw.githubusercontent.com/andyr3135-oss/Portfolio-Data/main/docs/screenshots/four-products-demo.gif" alt="PLAC가 멈춘 웹 서비스를 찾아 PIOC에 접수하고, 담당자가 PTAC로 고친 뒤 PDAS 월간 보고서에 집계되는 시연"></p>

격리한 시험 서버와 가상 데이터로 촬영했고 기다리는 시간은 줄였습니다.

> [!NOTE]
> 인프라 학습 과정의 두 번째 제품입니다(① PLAC → **② PTAC** → ③ PDAS → ④ PIOC). PLAC의 원칙인 “화면 작업 ↔ 실제 명령 대조”, “확인 → 실행 → 검증”, “감사 기록”을 원격 접속과 파일 전송으로 넓혔습니다.

> [!IMPORTANT]
> 격리 Ubuntu VM 한 대를 대상으로 검증했습니다. 키 접속·비밀번호 접속·키 설치, 전송 중 실제 패킷 차단과 복구까지 확인했습니다. macOS·Windows의 SSH 서버와 GB 단위 전송은 아직 확인하지 않았습니다.

30초 시작
--------

```bash
git clone https://github.com/andyr3135-oss/Terminal-Access-Center-TAC.git tac && cd tac
./run.sh
```

처음 실행하면 가상환경과 패키지를 알아서 준비하고 브라우저가 열립니다. 위쪽 빠른 연결 칸에 `ubuntu@192.168.0.10`처럼 주소를 넣고 Enter를 누르면 됩니다.

| 명령 | 하는 일 |
| --- | --- |
| `./run.sh` | 웹 콘솔 실행 + 브라우저 자동 열기 (포트가 쓰이고 있으면 다음 빈 포트) |
| `./run.sh tui` | 터미널 화면(Textual)으로 실행 |
| `./run.sh install` | 프로그램 메뉴에 PTAC 바로가기 추가 |
| `./run.sh --no-browser` | 브라우저를 열지 않고 입장 주소만 표시 |

필요한 것: Python 3.10+와 OpenSSH 클라이언트(Ubuntu 기본 설치). 원격 서버는 `stat`, `sha256sum`, GNU `find`가 있는 Linux를 가정합니다.

처음 쓰는 순서
-------------

```mermaid
flowchart LR
    A["주소 한 줄<br/>user@host:port"] --> B["호스트 키 확인<br/>지문을 보고 직접 신뢰"]
    B --> C["브라우저 터미널<br/>키 또는 비밀번호"]
    C -->|비밀번호 서버| K["키 만들기 → 서버에 키 설치<br/>다음부터 비밀번호 없이"]
    B --> F["두 창 파일 탐색기<br/>이 PC ↔ 서버 끌어 옮기기"]
    K --> F
    F -->|끊김 · 중단| R["이어 보내기<br/>받은 부분부터"]
    R --> V["SHA-256 검증<br/>양쪽 값 비교"]
    F --> V
```

| 단계 | 화면에서 하는 일 | 같은 일을 터미널에서 |
| --- | --- | --- |
| 주소 입력 | `사용자@주소:포트` 한 줄, 또는 `~/.ssh/config`에서 가져오기 | `ssh -p PORT USER@HOST` |
| 호스트 키 확인 | 지문 대조. 이 PC가 예전에 저장한 키와 같은지·다른지도 함께 표시 | `ssh-keyscan` + `ssh-keygen -lf` |
| 터미널 | 브라우저 안에서 바로 셸. 비밀번호 서버도 그 자리에서 입력 | `ssh -t …` |
| 키 설치 | **새 키 만들기** → **서버에 키 설치**(비밀번호 한 번) | `ssh-keygen -t ed25519` + `ssh-copy-id` |
| 파일 | 원격 폴더 탐색, 여러 파일·폴더 올리기·받기, 진행률·속도·남은 시간 | `sftp` 의 `put -a` / `get -a`, `sha256sum` |
| 내부망 서버 | 등록된 점프 호스트를 골라 그 너머의 서버에 접속 | `ssh -o ProxyCommand="ssh … -W 내부주소:22 점프"` |

<table>
  <tr><th>주소 한 줄로 시작</th><th>브라우저 SSH 터미널</th></tr>
  <tr>
    <td><img src="docs/screenshots/quick.png" alt="그룹별 접속 대상 표, 키·경유 선택, 행마다 터미널·파일 버튼"></td>
    <td><img src="docs/screenshots/terminal.png" alt="브라우저 안의 xterm 터미널에서 명령을 실행한 결과"></td>
  </tr>
  <tr><th>SFTP 파일 탐색기</th><th>올리는 중 · 속도와 진행률</th></tr>
  <tr>
    <td><img src="docs/screenshots/files.png" alt="이 PC와 서버 폴더를 나란히 둔 파일 탐색기, 크기·시각·권한 열"></td>
    <td><img src="docs/screenshots/files-uploading.png" alt="업로드 진행률 막대와 초당 전송량"></td>
  </tr>
</table>

주요 기능
--------

| 영역 | 기능 | 엔진 | 상태 |
| --- | --- | --- | --- |
| 빠른 접속 | `user@host:port`, `ssh -p 2222 user@host` 형식 인식, 같은 대상 재사용, 바로 지문 조회 | — | VM 검증 |
| 대상 가져오기 | `~/.ssh/config`(HostName·User·Port·IdentityFile·ProxyJump)와 Xshell 세션(`.xsh`, 폴더는 그룹으로), 고르기 전 미리보기, 이미 있는 주소는 건너뛰기·갱신. 저장된 비밀번호는 읽지 않음 | — | 시험 |
| 점프 호스트 | 빠른 접속·등록·대상 화면에서 경유 호스트 선택, 경유 구간도 PTAC known_hosts로 엄격 확인, 경유 대상의 호스트 키는 경로별로 따로 저장, 터미널·파일·키 설치 모두 같은 경로 | ssh `-W` · ProxyCommand | VM 검증 |
| 호스트 키 | 지문 표시 → 확인 후 PTAC 전용 known_hosts에 등록, 이 PC의 기존 `~/.ssh/known_hosts`와 일치·불일치 표시, 변경 감지 | ssh-keyscan · ssh-keygen | VM 검증 |
| 작업 공간 | 탭과 좌우·상하 분할(창마다 따로 접속), 크기 조절, 탭 이름·순서·복제, 끊긴 창은 내용을 남기고 Enter로 다시 접속, 새로고침·재실행 뒤 배치 복원, 접속 16개까지 | ssh · pty | VM 검증 |
| 접속 대상 관리 | 그룹, 즐겨찾기, 최근 사용, 이름·주소·그룹 즉시 찾기, 오른쪽 클릭 메뉴, 복제·편집, OpenSSH config로 내보내기 | SQLite | 브라우저 시험 |
| 브라우저 터미널 | xterm.js 터미널, 비밀번호·키 암호 입력, 찾기, 글꼴·크기·색(PTAC·Black·Dracula), 여러 줄·제어 문자 붙여넣기 확인, 끊긴 이유 분류 | ssh · pty | VM 검증 |
| 로그인 키 | `~/.ssh` 키 목록에서 고르기(권한 문제 표시), ed25519 키 만들기, 비밀번호 한 번으로 서버에 키 설치 | ssh-keygen · ssh-copy-id | VM 검증 |
| 두 창 파일 탐색기 | 이 PC와 서버를 나란히, 양쪽 끌어 옮기기, 여러 개 선택, 새 폴더·이름 바꾸기·삭제(이 PC는 휴지통으로), 터미널이 있는 폴더에서 바로 열기, 바탕 화면에서 끌어 올리기 | ssh · sftp | VM 검증 |
| 안전한 덮어쓰기 | 같은 이름이면 덮어쓰기·새 이름·건너뛰기 선택. 임시 이름으로 받아 SHA-256이 맞은 뒤에만 바꾸므로 중간에 끊겨도 원래 파일이 남음 | sftp · mv | VM 검증 |
| 폴더 전송 | 폴더 선택·끌어 놓기로 통째 올리기, 원격 폴더 받기(브라우저에는 zip), 중단 후 파일마다 새로·이어서·그대로 판단, 파일별 SHA-256 목록 비교, 다른 파일 이름 표시 | sftp · find · sha256sum | VM 검증 |
| 전송 관리 | 동시 2개 + 대기열, 진행률·속도·남은 시간, 중단·이어 보내기, PTAC 재시작 시 중단 상태로 복구 | sftp `put -a`/`get -a` | VM 검증 |
| 무결성 검증 | 완료 후 로컬·원격 SHA-256 비교, 검증이 끝난 업로드 임시본 자동 삭제 | sha256sum | VM 검증 |
| 접속 점검 | 키 인증으로 `true`만 실행해 성공·키 미등록·키 변경·인증 실패·연결 거부·시간 초과 등으로 분류 | ssh | VM 검증 |
| PIOC 요청 연결 | PIOC 요청의 **PTAC로 접속**을 누르면 그 서버의 터미널이 열림. 처음 한 번 서버를 고르면 기억. ‘상태 명령 넣기’는 서비스·디스크·메모리 장애에 맞는 확인 명령을 넣기만 함. 접속 시각·시간·종료 이유와 직접 적은 처리 결과를 요청에 남기고, PIOC가 꺼져 있으면 접속 기록은 보관 후 전송 | PIOC | VM 검증 |
| 감사 기록 | 모든 작업의 실제 명령·결과·소요 시간 (터미널 입력 내용과 비밀번호는 저장하지 않음) | SQLite | 구현 |

### 작업 공간 단축키

| 키 | 동작 | 키 | 동작 |
| --- | --- | --- | --- |
| `Alt+Shift+T` · `W` | 새 탭 · 창이나 탭 닫기 | `Ctrl+Shift+E` · `O` | 오른쪽 · 아래로 나누기 |
| `Alt+1`~`9`, `Alt+Shift+←/→` | 탭 이동 | `Ctrl+Shift+D` · `R` | 탭 복제 · 다시 접속 |
| `Ctrl+Shift+S` | 터미널이 있는 폴더를 파일 창으로 | `Ctrl+Shift+F` · `B` | 찾기 · 대상 목록 접기 |
| `Ctrl+Shift+C` · `V` | 복사 · 붙여넣기 | `Ctrl`+휠 | 글자 크기 |

브라우저가 먼저 쓰는 `Ctrl+Shift+T`·`N`·`W`와 `Ctrl+Tab`은 일반 탭에서 가로챌 수 없어 `Alt+Shift` 조합을 함께 둡니다. `Ctrl+C`는 늘 원격 명령 중단입니다.

화면 갤러리
----------

### 작업 공간

<table>
  <tr><th>탭과 분할 창</th><th>이 PC ↔ 서버 두 창 파일 탐색기</th></tr>
  <tr>
    <td><img src="docs/screenshots/workspace.png" alt="한 탭을 세 창으로 나눠 서버 여러 대에 접속한 작업 공간"></td>
    <td><img src="docs/screenshots/workspace-files.png" alt="작업 공간의 파일 탭: 왼쪽 이 PC, 오른쪽 서버, 아래 전송 목록"></td>
  </tr>
  <tr><th>새 탭: 찾아서 바로 접속</th><th>같은 이름이 있을 때</th></tr>
  <tr>
    <td><img src="docs/screenshots/workspace-start.png" alt="최근에 쓴 대상 목록과 검색 칸"></td>
    <td><img src="docs/screenshots/workspace-conflict.png" alt="덮어쓰기, 새 이름으로, 건너뛰기 선택 창"></td>
  </tr>
</table>

### 처음 접속하는 서버

<table>
  <tr><th>호스트 키 지문 확인</th><th>대상 화면: 키 인증 점검 · 로그인 키 · 터미널</th></tr>
  <tr>
    <td><img src="docs/screenshots/hostkey.png" alt="처음 보는 서버 안내, ED25519·ECDSA·RSA 지문, 확인란"></td>
    <td><img src="docs/screenshots/host.png" alt="4단계 진행 표시, 등록된 키, 점검 성공, 로그인 키 만들기와 서버에 키 설치"></td>
  </tr>
  <tr><th>접속 목록 가져오기 미리보기</th><th>감사 기록</th></tr>
  <tr>
    <td><img src="docs/screenshots/new.png" alt="config에서 찾은 대상 미리보기와 Xshell 파일·폴더 선택"></td>
    <td><img src="docs/screenshots/audit.png" alt="실행한 OpenSSH 명령과 결과"></td>
  </tr>
</table>

### 전송: 중단 → 이어 보내기 → 검증 → 저장

<table>
  <tr><th>중단됨 (받은 부분 보존)</th><th>이어 보낸 뒤 SHA-256 일치</th></tr>
  <tr>
    <td><img src="docs/screenshots/transfer-interrupted.png" alt="중단된 지점의 크기와 이어 보내기 버튼"></td>
    <td><img src="docs/screenshots/transfer-verified.png" alt="시도 2회, 로컬과 원격 SHA-256이 같음"></td>
  </tr>
  <tr><th>받은 파일이 이 PC 폴더에 도착</th><th>다크 테마 터미널</th></tr>
  <tr>
    <td><img src="docs/screenshots/files-done.png" alt="왼쪽 이 PC 폴더에 나타난 받은 파일과 검증 완료 표시"></td>
    <td><img src="docs/screenshots/terminal-dark.png" alt="다크 테마 브라우저 터미널"></td>
  </tr>
  <tr><th>점프 호스트를 거친 내부 서버</th><th>폴더 전송: 파일 11개 SHA-256 일치</th></tr>
  <tr>
    <td><img src="docs/screenshots/jump.png" alt="경유 호스트 표시, 경유로 받은 호스트 키, 점검 성공, 접속 경로 선택"></td>
    <td><img src="docs/screenshots/transfer-folder.png" alt="폴더 업로드 완료, 로컬·원격 목록 SHA-256이 같음"></td>
  </tr>
  <tr><th>폴더 통째로 받기</th><th>다크 테마 폴더 전송</th></tr>
  <tr>
    <td><img src="docs/screenshots/files-folder.png" alt="서버 폴더를 이 PC로 받아 검증을 마친 화면"></td>
    <td><img src="docs/screenshots/transfer-folder-dark.png" alt="다크 테마의 폴더 전송 상세"></td>
  </tr>
  <tr><th>모바일 (390px)</th><th>터미널 화면 (TUI)</th></tr>
  <tr>
    <td><img src="docs/screenshots/mobile.png" alt="좁은 화면에서 파일 탐색기"></td>
    <td><img src="docs/screenshots/tui.png" alt="Textual 대상 목록과 점검 결과"></td>
  </tr>
</table>

화면은 `python -m tests.check_browser`가 격리 VM을 대상으로 임시 홈·임시 데이터 폴더에서 촬영했습니다. 지문은 시험 VM의 공개 호스트 키입니다.

아키텍처
--------

```mermaid
flowchart LR
    U["사용자"] --> W["웹 콘솔<br/>Flask · 실행 토큰 · CSRF"]
    U --> X["브라우저 터미널<br/>xterm.js"]
    U --> T["터미널 화면<br/>Textual"]
    X -->|HTTP 롱폴링| P["tac/core/terminal<br/>pty 세션"]
    W --> C["tac/core<br/>검증 · argv · 분류 · 전송 대기열"]
    T --> C
    P -->|argv| O["OpenSSH<br/>ssh · sftp · ssh-copy-id"]
    C -->|argv| O
    O --> R["원격 서버<br/>sshd"]
    C --> K[("PTAC 전용<br/>known_hosts")]
    C --> D[("SQLite<br/>대상 · 점검 · 전송 · 감사")]
```

브라우저 터미널은 WebSocket 없이 HTTP로 동작합니다. 열린 창이 몇 개든 요청 하나로 함께 기다리므로 브라우저의 연결 수 제한에 걸리지 않습니다. 출력은 바이트 위치를 기준으로 롱폴링하므로 새로고침하거나 잠시 끊겨도 이어서 보이고, 입력은 순서대로 묶어 보냅니다. 추가 서버 패키지가 필요 없습니다. 목록·크기 조회 같은 짧은 명령은 서버마다 연결 하나를 60초 동안 함께 써서 매번 다시 로그인하지 않습니다.

보안 원칙
--------

- **이 PC의 셸을 웹에 열지 않습니다.** 브라우저 터미널은 등록하고 호스트 키를 확인한 대상에게 `ssh`(또는 키 설치용 `ssh-copy-id`) 하나만 실행합니다. 모든 명령은 argv 목록이고, 원격 폴더 목록은 고정 스크립트에 경로를 인자(`"$1"`)로만 넘깁니다.
- **호스트 키를 자동으로 믿지 않습니다.** 항상 `StrictHostKeyChecking=yes`이며 PTAC 전용 known_hosts만 씁니다. 처음 등록할 때는 화면에 보여 준 지문만 저장하고, 이 PC의 기존 기록과 다르면 경고합니다.
- **비밀을 저장하지 않습니다.** 비밀번호는 터미널에 직접 입력되어 ssh로만 전달되고, 화면 내용·입력·비밀번호는 기록하지 않습니다(감사 기록에는 시작·종료·소요 시간·분류만). 개인 키는 경로만 저장하고 홈 안의 600 권한 파일만 허용합니다. 에이전트·X11 전달과 사용자 ssh_config를 끕니다.
- **점프 호스트도 같은 기준으로 확인합니다.** OpenSSH의 `-J`는 경유 구간에 `-o` 옵션과 `-i` 키를 넘기지 않아 경유 서버를 `~/.ssh/known_hosts`로 확인합니다. PTAC는 같은 엄격 옵션을 담은 `ProxyCommand ssh … -W`를 써서 경유 구간도 PTAC known_hosts로 확인합니다. 경유 뒤 서버의 키는 `HostKeyAlias`로 경로마다 따로 저장해, 서로 다른 내부망의 같은 사설 주소(예: 10.0.0.5)가 섞이지 않게 합니다. 경유는 한 단계만, 경유 서버는 키 로그인만 허용합니다.
- **붙여넣기와 클립보드를 지킵니다.** 여러 줄이나 보이지 않는 제어 문자가 든 붙여넣기는 내용을 먼저 보여 줍니다. 원격 서버가 이 PC의 클립보드를 바꾸는 신호(OSC 52)는 받지 않습니다. 터미널의 현재 폴더는 셸이 스스로 알린 값만 쓰고 명령을 몰래 입력하지 않습니다.
- **PIOC 연결은 접속 권한을 넘기지 않습니다.** PIOC가 만든 10분짜리 일회용 번호는 어떤 요청인지만 알려 주며, PTAC 입장 주소로 먼저 들어온 브라우저에서만 쓸 수 있습니다. 두 제품은 이 PC 안에서 연결 키로 서로 서명을 확인합니다. 터미널에 입력하거나 나온 내용은 보내지 않습니다.
- **PLAC가 읽는 서버 목록.** 데이터 폴더의 `servers.json`(소유자만 읽기)에 등록한 대상의 이름·주소·계정·키 파일 경로를 둡니다. 키 내용과 비밀번호는 없습니다. PLAC는 사용자가 고른 서버만 이 목록과 등록된 호스트 키로 확인합니다.
- **로컬에서만 엽니다.** 127.0.0.1에만 바인딩하고 실행 때 만든 일회용 토큰 주소로 세션을 엽니다. 모든 변경 요청에 CSRF 토큰, 터미널 세션은 연 브라우저 세션만 접근할 수 있습니다. 스크립트 CSP는 `'self'`만 허용합니다(xterm.js가 글자 크기를 `<style>`로 쓰므로 터미널 화면만 인라인 스타일 허용). 데이터 폴더는 700, DB와 known_hosts는 600입니다.
- **전송 경로를 제한합니다.** 이 PC 쪽은 홈 안만 열고 `~/.ssh`와 데이터 폴더는 목록에도 나오지 않습니다. 받을 폴더 안에 링크가 있으면 그 링크를 따라 쓰지 않습니다. 경로 입력 업로드는 홈 안의 일반 파일만, 브라우저 업로드(폴더 포함)는 PTAC 임시 폴더에 받아 검증이 끝나면 지웁니다. 폴더의 심볼릭 링크와 특수 파일은 따라가지 않고 건너뛴 개수를 보여 주며, 브라우저가 보낸 상대 경로의 `..`는 거부합니다. 받은 파일은 검증이 끝난 것만 브라우저로 내려 줍니다. sftp 배치에서 표현할 수 없는 이름(따옴표·역슬래시·`* ? [ ]`)은 거부합니다.

검증 기록
--------

| 날짜 | 범위 | 결과 |
| --- | --- | --- |
| 2026-12-23 | 네 번째 개발판: 작업 공간(분할·복원·재접속·붙여넣기 확인), 두 창 탐색기, 안전한 덮어쓰기. 격리 VM의 기존 실측 5종도 다시 실행 | 단위·웹 시험 98건, 브라우저 시험 3종, 격리 VM 실측 통과. 네 해상도와 두 테마 |
| 2026-12-23 | 격리 VM 재시작: 업로드 중 PTAC를 강제 종료(KILL·TERM)하고 다시 실행 | 화면에 끊김과 마지막 확인 시각 표시, 남은 sftp 0개, 이어 보내기로 SHA-256 일치 |
| 2026-12-23 | PTAC 서버 끊김: 정지, 복구, 응답 없음, 원격 크기 조회 실패, 재시작 뒤 끝난 로그인 | 네 해상도와 두 테마 통과. 단위·웹 시험 75건 |
| 2026-12-22 | 격리 VM 점프 호스트: VM의 SSH 포트를 점프 호스트로, VM 안의 22번 포트를 내부 서버로 등록 | 경유로 받은 지문이 같은 sshd의 ed25519 지문과 일치, 점검·터미널·키 설치 경로 확인, 경유 뒤 닫힌 포트는 ‘연결 거부’ |
| 2026-12-22 | 격리 VM 폴더 전송(경유): 22개 파일·6.3 MiB, 한글·공백 이름, 빈 폴더, 링크 포함 → 업로드 중단 → 이어 보내기 → 원격 파일 하나 변조 → 다시 보내기 → 다운로드 중단 → 이어받기 → zip | 매번 파일별 SHA-256 일치, 변조 파일 이름을 짚어 ‘해시 불일치’, 빈 폴더 생성·링크 제외·폴더 중첩 없음, zip 내용 일치 |
| 2026-12-22 | 격리 VM 회선 차단: 40 MiB 업로드와 브라우저 터미널을 연 상태에서 VM 방화벽으로 SSH 패킷을 45초 버림 | 28초 만에 전송은 ‘중단됨’, 터미널은 ‘시간 초과’로 분류. 진행량 보존, 복구 후 이어 보내기로 SHA-256 일치 |
| 2026-12-22 | 격리 VM 비밀번호 계정: 키 점검 실패 → 브라우저 터미널에서 비밀번호 로그인 → 키 생성 → 서버에 키 설치 → 키 점검 성공 → 파일 탐색 | 전 과정 성공. DB와 감사 기록에 비밀번호 없음 |
| 2026-12-22 | 브라우저: 빠른 접속, 확인란 없이 신뢰 거부, 터미널 입력·출력·종료, 파일 선택 업로드·진행률·중단·이어 보내기·검증, 다운로드 후 브라우저 저장(바이트 일치), 점프 호스트 경유 등록·지문·점검, 폴더 선택 업로드·검증, 폴더 받기 zip(바이트 일치), 9개 화면 × 4개 해상도 × 두 테마 | Playwright 통과, 가로 넘침·터미널 잘림·콘솔 오류 없음 |
| 2026-12-22 | 단위·웹 시험 65건: 빠른 접속 형식, config 가져오기(ProxyJump), 키 목록·생성, 기존 known_hosts 대조, 원격 목록 해석, pty 세션, 대기열·복구·속도, 터미널 소유자·CSRF·CSP, 업로드 거부, 경유 명령 구성·한 단계 제한·경로별 키 이름, 이전 DB 이전, 폴더 계획·검증·zip, 폴더 경로 탈출 거부 | 통과 |
| 2026-12-22 | 첫 개발판: 실패 분류 6가지 실측, 업로드·다운로드 중단 후 이어받기 | 두 방향 모두 SHA-256 일치 |

[전체 검증 기록](VERIFICATION.md) · [개발일지](DEVELOPMENT_LOG.md) · [요구사항](docs/REQUIREMENTS.md)

로드맵
------

| 단계 | 내용 | 상태 |
| --- | --- | --- |
| 1 | 대상·호스트 키·접속 점검·SFTP 이어받기·검증·감사 | 격리 VM 검증 |
| 2 | 빠른 접속, 브라우저 터미널, 키 만들기·설치, 파일 탐색기, 전송 대기열, 실제 회선 차단 시험 | 격리 VM 검증 |
| 3 | 점프 호스트(한 단계), 폴더 통째로 올리기·받기와 파일별 검증 | 격리 VM 검증 |
| 4 | 탭·분할 작업 공간, 그룹·즐겨찾기, 두 창 SFTP, 안전한 덮어쓰기, Xshell 가져오기, 터미널 설정 | 격리 VM 검증 |
| 5 | PIOC 요청에서 바로 접속하고 처리 결과 돌려보내기 | 격리 VM 검증 |
| 6 | 여러 단계 경유 | 계획 |
| 남은 검증 | macOS·Windows OpenSSH 서버, GB 단위 전송, 실제 Wi-Fi·케이블 단절 | 진행 예정 |

개발자용
--------

| 환경 변수 | 뜻 |
| --- | --- |
| `TAC_PORT` | 웹 콘솔 시작 포트 (기본 8780, 쓰이고 있으면 다음 포트) |
| `TAC_DATA_DIR` | 데이터 폴더 (기본 `~/.local/state/tac`) |
| `TAC_SFTP_LIMIT_KBIT` | SFTP 대역폭 제한, Kbit/s (기본 없음) |

```bash
python -m unittest discover -v     # 단위·웹 시험 (네트워크 없음)
python -m tests.check_workspace    # 작업 공간과 두 창 탐색기. Chromium만 필요
python -m tests.check_browser      # 실제 SSH 대상과 Chromium 필요
python -m tests.check_disconnect   # Chromium만 필요
python -m scripts.live_restart     # 격리 VM 필요
```

브라우저 터미널은 [xterm.js](https://github.com/xtermjs/xterm.js) 6.0과 찾기 애드온(MIT, `tac/web/static/vendor/`)을 포함합니다.
