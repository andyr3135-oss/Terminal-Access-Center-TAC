#!/usr/bin/env bash
# TAC 실행
#   ./run.sh            웹 콘솔 (브라우저가 자동으로 열립니다)
#   ./run.sh tui        터미널 화면
#   ./run.sh install    프로그램 메뉴에 TAC 바로가기 추가
# 처음 실행하면 .venv 를 만들고 필요한 패키지를 설치합니다.
set -euo pipefail
cd "$(dirname "$0")"
PY=${TAC_PYTHON:-.venv/bin/python}
if [ ! -x "$PY" ]; then
  echo "처음 실행 준비 중 · 가상환경을 만들고 패키지를 설치합니다 (1~2분)"
  command -v ssh >/dev/null || { echo "OpenSSH 클라이언트가 필요합니다: sudo apt install openssh-client"; exit 1; }
  python3 -m venv .venv || { echo "python3-venv 가 필요합니다: sudo apt install python3-venv"; exit 1; }
  .venv/bin/pip install -q -r requirements.txt
  PY=.venv/bin/python
fi
exec "$PY" run.py "$@"
