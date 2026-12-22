#!/usr/bin/env bash
# TAC 실행: ./run.sh (웹 콘솔) · ./run.sh tui (터미널 화면)
set -euo pipefail
cd "$(dirname "$0")"
PY=${TAC_PYTHON:-.venv/bin/python}
[ -x "$PY" ] || PY=python3
exec "$PY" run.py "$@"
