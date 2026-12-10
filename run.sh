#!/usr/bin/env bash
# Night Watch runner (bash: Linux, macOS, Git Bash on Windows).
#
#   ./run.sh                  install deps if needed, then start the server on port 8000
#   ./run.sh serve 9000       start on another port
#   NO_LLM=1 ./run.sh         start without Gemini (offline rule parser only)
#   ./run.sh test             run the offline test suite
#   ./run.sh replay [port]    replay Night 0 against a running server
#   ./run.sh setup            install dependencies and create .env
set -euo pipefail
cd "$(dirname "$0")"

CMD="${1:-serve}"
PORT="${2:-${PORT:-8000}}"

if command -v python3 >/dev/null 2>&1 && python3 -c "import sys; sys.exit(sys.version_info < (3, 12))" 2>/dev/null; then
  SYS_PY=python3
elif command -v python >/dev/null 2>&1; then
  SYS_PY=python
else
  echo "Python 3.12+ not found on PATH." >&2
  exit 1
fi

# Everything runs inside the project's virtual environment (.venv), created on first use.
# Linux/macOS venvs use bin/python; a venv made by Windows Python (Git Bash) uses Scripts/python.exe.
venv_python() {
  if [ -x .venv/bin/python ]; then echo .venv/bin/python
  elif [ -x .venv/Scripts/python.exe ]; then echo .venv/Scripts/python.exe
  fi
}
if [ -z "$(venv_python)" ]; then
  echo "Creating virtual environment in .venv ..."
  "$SYS_PY" -m venv .venv
  "$(venv_python)" -m pip install --upgrade pip
fi
PY="$(venv_python)"

install_deps() {
  if ! "$PY" -c "import fastapi, uvicorn, httpx, dotenv, pytest, pytest_asyncio" 2>/dev/null; then
    echo "Installing dependencies..."
    "$PY" -m pip install -r requirements.txt
  fi
}

make_env() {
  if [ ! -f .env ]; then
    cp .env.example .env
    echo "Created .env from .env.example. Put your key in LLM_API_KEY (optional: the offline parser works without it)."
  fi
}

case "$CMD" in
  setup)
    install_deps
    make_env
    echo "Setup done."
    ;;
  test)
    install_deps
    "$PY" -m pytest -q
    ;;
  replay)
    install_deps
    "$PY" scripts/replay_night0.py --base-url "http://127.0.0.1:${PORT}"
    ;;
  serve)
    install_deps
    make_env
    if [ "${NO_LLM:-0}" = "1" ]; then
      export LLM_API_KEY=""
      echo "LLM disabled: rules compile with the offline parser only."
    fi
    echo "Night Watch on http://127.0.0.1:${PORT}  (health: /health, Ctrl+C to stop)"
    exec "$PY" -m uvicorn app.main:app --host 127.0.0.1 --port "$PORT" --workers 1
    ;;
  *)
    echo "Usage: ./run.sh [serve [port] | test | replay [port] | setup]" >&2
    exit 2
    ;;
esac
