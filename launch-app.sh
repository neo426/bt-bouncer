#!/usr/bin/env bash
# iFi GO blu Studio — Standalone Linux Desktop App Launcher
# Starts the local DSP & Bluetooth Bouncer backend (if not already running)
# and opens the UI in a clean standalone app window (no browser tabs/chrome).

set -euo pipefail

APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PORT="${PORT:-8765}"
URL="http://127.0.0.1:${PORT}"
PYTHON_BIN="${APP_DIR}/.venv/bin/python"
if [ ! -x "${PYTHON_BIN}" ]; then
  PYTHON_BIN="python3"
fi

# Start backend if port isn't already listening
if ! "${PYTHON_BIN}" -c "import socket; s=socket.socket(); s.settimeout(0.5); s.connect(('127.0.0.1', ${PORT}))" 2>/dev/null; then
  nohup "${PYTHON_BIN}" "${APP_DIR}/run.py" --host 0.0.0.0 --port "${PORT}" >/tmp/ifi-go-blu-studio.log 2>&1 &
  for _ in $(seq 1 25); do
    if "${PYTHON_BIN}" -c "import socket; s=socket.socket(); s.settimeout(0.3); s.connect(('127.0.0.1', ${PORT}))" 2>/dev/null; then
      break
    fi
    sleep 0.2
  done
fi

# Prefer Firefox so Jukebox & YouTube Music share your signed-in Firefox session
if command -v firefox >/dev/null 2>&1; then
  exec firefox --new-tab "${URL}/jukebox" "${URL}" >/dev/null 2>&1 &
  exit 0
fi

# Fallback to Chromium-family standalone window or default desktop opener
for browser in chromium chromium-browser google-chrome google-chrome-stable brave-browser microsoft-edge; do
  if command -v "$browser" >/dev/null 2>&1; then
    exec "$browser" --app="${URL}" --class="iFi-GO-blu-Studio" --window-size=1080,820 >/dev/null 2>&1 &
    exit 0
  fi
done

if command -v xdg-open >/dev/null 2>&1; then
  exec xdg-open "${URL}" >/dev/null 2>&1 &
else
  echo "iFi GO blu Studio is running at: ${URL}"
fi
