<p align="center">
  <img src="docs/screenshots/hero.png" alt="TAC 대표 화면: 접속 대상 상세, 전송 검증 완료 화면, 터미널 화면">
</p>

TAC · Terminal Access Center
============================

**SSH 원격 접속과 SFTP 파일 전송의 성공 · 중단 · 복구를 한 화면에서 확인하는 로컬 콘솔**

서버에 접속이 안 될 때 “왜 안 되는지”를 사람이 읽을 수 있는 말로 알려 주고, 큰 파일을 보내다 끊겨도 받은 부분부터 이어 보낸 뒤 양쪽 파일이 같은지 SHA-256으로 확인합니다. 화면의 모든 작업은 실제로 실행한 OpenSSH 명령과 함께 기록되어, 터미널에서 같은 일을 어떻게 하는지도 배울 수 있습니다.

![stage](https://img.shields.io/badge/stage-첫%20실행%20가능%20개발판-f59e0b)
![Python](https://img.shields.io/badge/Python-3.10+-3776ab)
![Flask](https://img.shields.io/badge/Flask-웹%20콘솔-0b6f86)
![Textual](https://img.shields.io/badge/Textual-터미널%20화면-5b21b6)
![OpenSSH](https://img.shields.io/badge/OpenSSH-ssh%20%C2%B7%20sftp%20%C2%B7%20ssh--keyscan-334155)
![theme](https://img.shields.io/badge/Light%20%2F%20Dark-4%20해상도%20검증-475569)

[처음 쓰는 순서](#처음-쓰는-순서) · [주요 기능](#주요-기능) · [아키텍처](#아키텍처) · [화면 갤러리](#화면-갤러리) · [보안 원칙](#보안-원칙) · [검증 기록](#검증-기록) · [로드맵](#로드맵) · [빠른 시작](#빠른-시작)

> [!NOTE]
> 인프라 학습 과정의 두 번째 제품입니다(① LAC → **② TAC** → ③ Data Studio → ④ ITOC). LAC의 원칙인 “화면 작업 ↔ 실제 명령 대조”, “미리보기 → 확인 → 실행 → 검증”, “감사 기록”을 원격 접속으로 넓혔습니다.

> [!IMPORTANT]
> 격리 Ubuntu VM 한 대를 대상으로 검증했습니다. 실제 회선 단절(케이블·Wi-Fi 끊김), 다른 운영체제의 SSH 서버, 비밀번호 인증 대화 흐름은 아직 확인하지 않았습니다.

처음 쓰는 순서
-------------

```mermaid
flowchart LR
    A["① 대상 등록<br/>호스트 · 포트 · 사용자 · 키 경로"] --> B["② 호스트 키 확인<br/>지문을 보고 직접 신뢰"]
    B --> C["③ 접속 점검<br/>성공 또는 실패 원인"]
    C --> D["④ 터미널 접속<br/>이 PC의 터미널에서 ssh"]
    C --> E["④ SFTP 전송<br/>업로드 · 다운로드"]
    E -->|끊김 · 중단| F["이어 보내기<br/>받은 부분부터"]
    F --> G["SHA-256 검증<br/>양쪽 값 비교"]
    E --> G
```

| 단계 | 화면에서 하는 일 | 같은 일을 터미널에서 |
| --- | --- | --- |
| ① 대상 등록 | 이름·호스트·포트·사용자, 선택으로 개인 키 경로 | `~/.ssh/config` 항목 작성 |
| ② 호스트 키 확인 | 서버가 보낸 지문을 관리자에게 받은 값과 대조하고 확인란 선택 | `ssh-keyscan` + `ssh-keygen -lf` |
| ③ 접속 점검 | 접속·인증 후 `true`만 실행, 결과를 9가지로 분류 | `ssh … true` |
| ④ 터미널 | 명령 복사 또는 터미널 창 열기 | `ssh -p PORT -l USER HOST` |
| ④ SFTP | 방향 선택 → 파일 → 전송 시작, 중단·이어 보내기·검증 | `sftp` 의 `put -a` / `get -a`, `sha256sum` |

<table>
  <tr><th>호스트 키 지문 확인</th><th>접속 점검 성공</th></tr>
  <tr>
    <td><img src="docs/screenshots/hostkey.png" alt="서버가 보낸 ED25519·ECDSA·RSA 지문과 확인란"></td>
    <td><img src="docs/screenshots/host.png" alt="4단계 진행 표시, 등록된 키, 점검 결과, 터미널 명령, SFTP 전송 양식"></td>
  </tr>
</table>

주요 기능
--------

| 영역 | 기능 | 엔진 | 상태 |
| --- | --- | --- | --- |
| 접속 대상 | 호스트·포트·사용자·키 경로 등록, 입력 검증(옵션 주입 차단), 메모 | SQLite | 구현 |
| 호스트 키 | 서버 키 조회 → SHA-256 지문 표시 → 확인 후 TAC 전용 known_hosts에 등록, 삭제, 변경 감지 | ssh-keyscan · ssh-keygen | VM 검증 |
| 접속 점검 | 성공, 키 미등록, 키 변경, 인증 실패, 연결 거부, 시간 초과, 이름 확인 실패, 경로 없음, 연결 끊김 분류와 대처 안내 | ssh | VM 검증 |
| 터미널 접속 | 복사 가능한 명령, 그래픽 터미널 창 열기, TUI에서 `t` 로 바로 접속 | ssh · Textual | 구현 |
| SFTP 전송 | 업로드·다운로드, 진행률, 중단, 받은 부분부터 이어 보내기, 대역폭 제한, 덮어쓰기 확인 | sftp `put -a`/`get -a` | VM 검증 |
| 무결성 검증 | 완료 후 로컬·원격 SHA-256 비교, 다시 검증 | sha256sum | VM 검증 |
| 감사 기록 | 모든 작업의 실제 명령·결과·소요 시간 | SQLite | 구현 |

아키텍처
--------

```mermaid
flowchart LR
    U["사용자"] --> W["웹 콘솔<br/>Flask · 실행 토큰 · CSRF"]
    U --> T["터미널 화면<br/>Textual"]
    W --> C["tac/core<br/>검증 · argv 구성 · 결과 분류"]
    T --> C
    C -->|argv| O["OpenSSH<br/>ssh · sftp · ssh-keyscan"]
    O --> R["원격 서버<br/>sshd"]
    C --> K[("TAC 전용<br/>known_hosts")]
    C --> D[("SQLite<br/>대상 · 점검 · 전송 · 감사")]
```

화면 갤러리
----------

### SFTP 전송: 중단 → 이어 보내기 → 검증

<table>
  <tr><th>전송 중</th><th>중단됨 (받은 부분 보존)</th></tr>
  <tr>
    <td><img src="docs/screenshots/transfer-running.png" alt="진행률과 전송 중 상태"></td>
    <td><img src="docs/screenshots/transfer-interrupted.png" alt="중단된 지점의 크기와 이어 보내기 버튼"></td>
  </tr>
  <tr><th>이어 보낸 뒤 SHA-256 일치</th><th>터미널 화면 (TUI)</th></tr>
  <tr>
    <td><img src="docs/screenshots/transfer-verified.png" alt="시도 2회, 로컬과 원격 SHA-256이 같음"></td>
    <td><img src="docs/screenshots/tui.png" alt="Textual 대상 목록과 점검 결과"></td>
  </tr>
</table>

### 대상 관리와 기록

<table>
  <tr><th>접속 대상</th><th>대상 등록</th></tr>
  <tr>
    <td><img src="docs/screenshots/index.png" alt="등록 대상, 최근 점검, 최근 전송과 감사 기록 요약"></td>
    <td><img src="docs/screenshots/new.png" alt="4단계 진행 표시와 등록 양식"></td>
  </tr>
  <tr><th>감사 기록</th><th>다크 테마</th></tr>
  <tr>
    <td><img src="docs/screenshots/audit.png" alt="실행한 OpenSSH 명령과 결과"></td>
    <td><img src="docs/screenshots/index-dark.png" alt="다크 테마 접속 대상 화면"></td>
  </tr>
</table>

화면은 `python -m tests.check_browser`가 격리 VM을 대상으로 임시 홈·임시 데이터 폴더에서 촬영했습니다. 지문은 시험 VM의 공개 호스트 키입니다.

보안 원칙
--------

- **셸을 쓰지 않습니다.** 모든 명령은 argv 목록으로 실행하고, 원격에서 실행할 단어는 하나씩 따옴표 처리합니다. 호스트·사용자·포트는 `-` 로 시작하는 옵션 주입을 막도록 검증합니다.
- **호스트 키를 자동으로 믿지 않습니다.** 항상 `StrictHostKeyChecking=yes`이며 TAC 전용 known_hosts만 씁니다. 처음 등록할 때는 화면에 보여 준 지문만 저장합니다(다시 조회하지 않음).
- **비밀을 저장하지 않습니다.** 비밀번호를 받지 않고, 개인 키는 내용이 아닌 경로만 저장합니다(홈 안의 600 권한 파일만 허용). 에이전트·X11 전달과 사용자 ssh_config를 끕니다.
- **로컬에서만 엽니다.** 127.0.0.1에만 바인딩하고, 실행할 때 터미널에 출력되는 일회용 토큰 주소로 세션을 엽니다. 모든 POST에 CSRF 토큰, 엄격한 CSP를 적용합니다. 데이터 폴더는 700, DB와 known_hosts는 600입니다.
- **보낼 파일을 제한합니다.** 업로드는 홈 안의 일반 파일만, 심볼릭 링크로 홈 밖을 가리키는 파일과 TAC 데이터 폴더는 거부합니다.

검증 기록
--------

| 날짜 | 범위 | 결과 |
| --- | --- | --- |
| 2026-12-22 | 격리 VM: 키 미등록 → 지문 조회 → 등록 → 성공, 인증 실패, 연결 거부, 이름 확인 실패, 키 변경 | 6가지 분류 일치. 조회 지문이 VM 생성 때 기록한 ED25519 지문과 일치 |
| 2026-12-22 | 격리 VM: 40 MiB 업로드를 22.4 MiB에서 중단 → 이어 보내기, 다운로드를 18.0 MiB에서 중단 → 이어받기 | 두 방향 모두 2회 시도 후 SHA-256 일치 |
| 2026-12-22 | 브라우저: 토큰 잠김, 확인란 없이 신뢰 거부, 점검, 업로드 중단·재개·검증, 4개 해상도 × 두 테마 × 5개 화면 | Playwright 통과, 가로 넘침 없음, 콘솔 오류 없음 |
| 2026-12-22 | 단위·웹 시험 18건: 입력 검증, argv, 9가지 분류, known_hosts 교체, CSRF, 이스케이프, 경로 제한 | 통과 |

[전체 검증 기록](VERIFICATION.md) · [개발일지](DEVELOPMENT_LOG.md) · [요구사항](docs/REQUIREMENTS.md)

로드맵
------

| 단계 | 내용 | 상태 |
| --- | --- | --- |
| 1 | 대상·호스트 키·접속 점검·터미널·SFTP 이어받기·검증·감사 | 격리 VM 검증 |
| 2 | 실제 회선 단절 시험(VM 네트워크 차단), 자동 재시도 간격, 여러 파일·폴더 전송 | 계획 |
| 3 | 점프 호스트(ProxyJump), 접속 대상 그룹, 키 생성·배포 도우미 | 계획 |
| 남은 검증 | 다른 SSH 서버(macOS·Windows OpenSSH), 비밀번호 인증 대화, 대용량(GB 단위) 전송 | 진행 예정 |

빠른 시작
--------

```bash
git clone https://github.com/andyr3135-oss/Terminal-Access-Center-TAC.git tac && cd tac
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
./run.sh            # 웹 콘솔: 터미널에 표시되는 http://127.0.0.1:8780/enter/… 주소를 엽니다
./run.sh tui        # 터미널 화면
```

필요한 것: Python 3.10+, OpenSSH 클라이언트(`ssh`, `sftp`, `ssh-keyscan`, `ssh-keygen`). 원격 서버는 `stat`과 `sha256sum`이 있는 Linux를 가정합니다.

| 환경 변수 | 뜻 |
| --- | --- |
| `TAC_PORT` | 웹 콘솔 포트 (기본 8780) |
| `TAC_DATA_DIR` | 데이터 폴더 (기본 `~/.local/state/tac`) |
| `TAC_SFTP_LIMIT_KBIT` | SFTP 대역폭 제한, Kbit/s (기본 없음) |

```bash
python -m unittest discover -v     # 단위·웹 시험 (네트워크 없음)
python -m tests.check_browser      # 실제 SSH 대상과 Chromium 필요
```
