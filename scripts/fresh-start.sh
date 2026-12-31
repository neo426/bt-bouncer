#!/usr/bin/env bash
# BT Bouncer — Fresh Party Start Script
# Resets the jukebox search/library cache, locks onto your USB DAC (iFi GO bar / GO blu),
# wakes Bluetooth cleanly for fresh phone connections, restarts BT Bouncer, and prints phone URLs.

set -euo pipefail

APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PORT="${PORT:-8765}"
HUB_NAME="${HUB_NAME:-Living Room Hi-Fi}"

echo "==> 1. Refreshing Bluetooth for fresh phone connections..."
sudo rfkill unblock bluetooth 2>/dev/null || true
sudo systemctl restart bluetooth 2>/dev/null || true
sleep 1
bluetoothctl power on >/dev/null 2>&1 || true
bluetoothctl system-alias "${HUB_NAME}" >/dev/null 2>&1 || true
bluetoothctl pairable on >/dev/null 2>&1 || true
bluetoothctl discoverable on >/dev/null 2>&1 || true

echo "==> 2. Detecting & locking iFi USB DAC (GO bar / GO blu)..."
GO_SINK="$(pactl list short sinks 2>/dev/null | awk 'tolower($2) ~ /ifi|go_bar|go_blu|alsa_output\.usb/ && $2 != "bt_bouncer_eq_sink" {print $2; exit}')"
if [[ -n "${GO_SINK}" ]]; then
  pactl set-default-sink "${GO_SINK}" || true
  pactl set-sink-mute "${GO_SINK}" 0 || true
  pactl set-sink-volume "${GO_SINK}" 100% || true
  PYTHONPATH="${APP_DIR}" python3 -c "from bouncer.config import ConfigStore; ConfigStore().update_settings({'preferred_sink': '${GO_SINK}'})"
  echo "  [ok] Locked USB DAC: ${GO_SINK}"
else
  echo "  [note] No USB DAC detected right now (using current default audio output)."
fi

echo "==> 3. Clearing stale jukebox search index so ~/Music scans completely fresh..."
rm -f "${HOME}/.config/bt-bouncer/jukebox-library.db"

echo "==> 4. Opening LAN port ${PORT} (if UFW is active) and restarting BT Bouncer..."
sudo ufw allow "${PORT}/tcp" >/dev/null 2>&1 || true
if systemctl --user list-unit-files bt-bouncer.service 2>/dev/null | grep -q bt-bouncer; then
  systemctl --user restart bt-bouncer.service
else
  pkill -f "bt-bouncer/run.py" 2>/dev/null || true
  sleep 0.4
  nohup python3 "${APP_DIR}/run.py" --host 0.0.0.0 --port "${PORT}" >/tmp/bt-bouncer.log 2>&1 &
fi

echo "==> 5. Waiting for fresh ~/Music scan..."
sleep 3
curl -s "http://127.0.0.1:${PORT}/api/jukebox/state" | python3 -c '
import json, sys
try:
    d = json.load(sys.stdin)
    lib = d.get("library", {})
    print(f"  [ok] Indexed {lib.get(\"total_tracks\", 0)} tracks ({lib.get(\"artists\", 0)} artists, {lib.get(\"hires_tracks\", 0)} Hi-Res) from {lib.get(\"music_dir\", \"~/Music\")}")
except Exception as exc:
    print(f"  [warn] Server still warming up ({exc})")
'

LAN_IP="$(hostname -I 2>/dev/null | awk '{print $1}')"
HOST_LOCAL="$(hostname 2>/dev/null || echo localhost).local"
echo ""
echo "=========================================================="
echo "  READY! Connect your phone on Wi-Fi or Bluetooth:"
echo "  Bluetooth Name          : ${HUB_NAME}"
echo "  Host Console (PIN 2187) : http://${LAN_IP}:${PORT}"
echo "  Guest TouchTunes Kiosk  : http://${LAN_IP}:${PORT}/jukebox"
echo "  mDNS Shortcut           : http://${HOST_LOCAL}:${PORT}/jukebox"
echo "=========================================================="

if command -v firefox >/dev/null 2>&1; then
  firefox --new-tab "http://127.0.0.1:${PORT}/jukebox" >/dev/null 2>&1 &
elif command -v xdg-open >/dev/null 2>&1; then
  xdg-open "http://127.0.0.1:${PORT}/jukebox" >/dev/null 2>&1 &
fi
