#!/usr/bin/env bash
# AI CA Office - install (Linux / macOS)
set -euo pipefail
cd "$(dirname "$0")/.."

PY="${PYTHON:-python3}"
if ! command -v "$PY" >/dev/null 2>&1; then
  echo "[X] python3 nahi mila. Python 3.11+ install karein." >&2
  exit 1
fi
"$PY" -c 'import sys; sys.exit(0 if sys.version_info >= (3,10) else 1)' || {
  echo "[X] Python 3.11 ya naya chahiye." >&2; exit 1; }

echo "[1/3] .venv..."
[ -x .venv/bin/python ] || "$PY" -m venv .venv

echo "[2/3] pip install..."
.venv/bin/python -m pip install --upgrade pip
.venv/bin/python -m pip install -r requirements.txt

echo "[3/3] config.yaml..."
if [ ! -f config.yaml ]; then
  cp config.example.yaml config.yaml
  echo "    config.yaml bana diya - ise edit karein (PIN, keys, numbers)."
else
  echo "    config.yaml pehle se hai."
fi
mkdir -p data logs

echo "[OK] Install ho gaya. Ab: scripts/start.sh   (demo: scripts/start.sh --demo)"
if [ -t 1 ] && [ -n "${EDITOR:-}" ]; then "$EDITOR" config.yaml || true; fi
