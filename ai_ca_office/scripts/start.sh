#!/usr/bin/env bash
# AI CA Office - start (Linux / macOS). Extra flags pass ho jate hain: scripts/start.sh --demo --port 8080
set -euo pipefail
cd "$(dirname "$0")/.."

if [ ! -x .venv/bin/python ]; then
  echo "[X] Pehle scripts/install.sh chalayein." >&2
  exit 1
fi
[ -f config.yaml ] || cp config.example.yaml config.yaml

PORT=8000
prev=""
for a in "$@"; do
  if [ "$prev" = "--port" ]; then PORT="$a"; fi
  case "$a" in --port=*) PORT="${a#--port=}";; esac
  prev="$a"
done
URL="http://localhost:${PORT}"

( sleep 5
  if command -v xdg-open >/dev/null 2>&1; then xdg-open "$URL" >/dev/null 2>&1 || true
  elif command -v open >/dev/null 2>&1; then open "$URL" || true
  fi ) &

echo "AI CA Office: $URL   (band karne ke liye Ctrl+C)"
# shellcheck disable=SC1091
. .venv/bin/activate
exec python main.py "$@"
