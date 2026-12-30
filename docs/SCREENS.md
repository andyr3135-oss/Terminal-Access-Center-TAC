# PTAC 화면 모음

[첫 화면으로 돌아가기](../README.md)

첫 화면을 빨리 열기 위해 화면 사진을 이 문서에 모았습니다.

### 작업 공간

<table>
  <tr><th>탭과 분할 창</th><th>이 PC ↔ 서버 두 창 파일 탐색기</th></tr>
  <tr>
    <td><img src="screenshots/workspace.png" alt="한 탭을 세 창으로 나눠 서버 여러 대에 접속한 작업 공간"></td>
    <td><img src="screenshots/workspace-files.png" alt="작업 공간의 파일 탭: 왼쪽 이 PC, 오른쪽 서버, 아래 전송 목록"></td>
  </tr>
  <tr><th>새 탭: 찾아서 바로 접속</th><th>같은 이름이 있을 때</th></tr>
  <tr>
    <td><img src="screenshots/workspace-start.png" alt="최근에 쓴 대상 목록과 검색 칸"></td>
    <td><img src="screenshots/workspace-conflict.png" alt="덮어쓰기, 새 이름으로, 건너뛰기 선택 창"></td>
  </tr>
</table>

### 처음 접속하는 서버

<table>
  <tr><th>호스트 키 지문 확인</th><th>대상 화면: 키 인증 점검 · 로그인 키 · 터미널</th></tr>
  <tr>
    <td><img src="screenshots/hostkey.png" alt="처음 보는 서버 안내, ED25519·ECDSA·RSA 지문, 확인란"></td>
    <td><img src="screenshots/host.png" alt="4단계 진행 표시, 등록된 키, 점검 성공, 로그인 키 만들기와 서버에 키 설치"></td>
  </tr>
  <tr><th>접속 목록 가져오기 미리보기</th><th>감사 기록</th></tr>
  <tr>
    <td><img src="screenshots/new.png" alt="config에서 찾은 대상 미리보기와 Xshell 파일·폴더 선택"></td>
    <td><img src="screenshots/audit.png" alt="실행한 OpenSSH 명령과 결과"></td>
  </tr>
</table>

### 전송: 중단 → 이어 보내기 → 검증 → 저장

<table>
  <tr><th>중단됨 (받은 부분 보존)</th><th>이어 보낸 뒤 SHA-256 일치</th></tr>
  <tr>
    <td><img src="screenshots/transfer-interrupted.png" alt="중단된 지점의 크기와 이어 보내기 버튼"></td>
    <td><img src="screenshots/transfer-verified.png" alt="시도 2회, 로컬과 원격 SHA-256이 같음"></td>
  </tr>
  <tr><th>받은 파일이 이 PC 폴더에 도착</th><th>다크 테마 터미널</th></tr>
  <tr>
    <td><img src="screenshots/files-done.png" alt="왼쪽 이 PC 폴더에 나타난 받은 파일과 검증 완료 표시"></td>
    <td><img src="screenshots/terminal-dark.png" alt="다크 테마 브라우저 터미널"></td>
  </tr>
  <tr><th>점프 호스트를 거친 내부 서버</th><th>폴더 전송: 파일 11개 SHA-256 일치</th></tr>
  <tr>
    <td><img src="screenshots/jump.png" alt="경유 호스트 표시, 경유로 받은 호스트 키, 점검 성공, 접속 경로 선택"></td>
    <td><img src="screenshots/transfer-folder.png" alt="폴더 업로드 완료, 로컬·원격 목록 SHA-256이 같음"></td>
  </tr>
  <tr><th>폴더 통째로 받기</th><th>다크 테마 폴더 전송</th></tr>
  <tr>
    <td><img src="screenshots/files-folder.png" alt="서버 폴더를 이 PC로 받아 검증을 마친 화면"></td>
    <td><img src="screenshots/transfer-folder-dark.png" alt="다크 테마의 폴더 전송 상세"></td>
  </tr>
  <tr><th>모바일 (390px)</th><th>터미널 화면 (TUI)</th></tr>
  <tr>
    <td><img src="screenshots/mobile.png" alt="좁은 화면에서 파일 탐색기"></td>
    <td><img src="screenshots/tui.png" alt="Textual 대상 목록과 점검 결과"></td>
  </tr>
</table>

화면은 `python -m tests.check_browser`가 격리 VM을 대상으로 임시 홈·임시 데이터 폴더에서 촬영했습니다. 지문은 시험 VM의 공개 호스트 키입니다.
