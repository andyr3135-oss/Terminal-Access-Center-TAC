# TAC 작업 규칙

- 이 디렉터리만 수정한다. 시스템 명령은 tac/core에서 argv로만 실행하고 라우트에서 직접 호출하지 않는다.
- 비밀번호·키 내용·계정·사설 주소·로그 원문을 커밋하지 않는다. 화면 촬영은 임시 홈과 시험 대상에서 한다.
- 시험은 임시 데이터 폴더와 격리 VM을 사용한다. 운영 서버와 기존 계정을 변경하지 않는다.
- UI 변경 후 `python -m unittest discover -v`, `python -m tests.check_browser`를 실행하고 4개 해상도·두 테마 시각 검토를 VERIFICATION.md에 기록한다.
