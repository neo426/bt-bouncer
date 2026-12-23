#!/usr/bin/env bash
# BT Bouncer — Linux Audio Hub Setup Script
# Configures a Linux PC to act as a Bluetooth A2DP audio receiver feeding your
# iFi GO blu DAC (USB-C or Bluetooth) and installs an autostart systemd user service.

set -euo pipefail

APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
HUB_NAME="${HUB_NAME:-Living Room Hi-Fi}"
PORT="${PORT:-8765}"
INSTALL_SERVICE=false
CONFIGURE_BLUEZ=false

for arg in "$@"; do
  case "$arg" in
    --service) INSTALL_SERVICE=true ;;
    --configure-bluez) CONFIGURE_BLUEZ=true ;;
    --name=*) HUB_NAME="${arg#*=}" ;;
    --port=*) PORT="${arg#*=}" ;;
    --help|-h)
      cat <<EOF
Usage: $0 [OPTIONS]

Options:
  --configure-bluez   Configure /etc/bluetooth/main.conf as an A2DP Hi-Fi Audio Sink (requires sudo)
  --service           Install & enable systemd --user service for BT Bouncer
  --name="My Hi-Fi"   Set Bluetooth speaker broadcast name (default: "Living Room Hi-Fi")
  --port=8765         HTTP port for the Wi-Fi web remote (default: 8765)
EOF
      exit 0
      ;;
  esac
done

echo "==> Checking Linux audio & Bluetooth dependencies..."
MISSING=()
for bin in python3 bluetoothctl pactl; do
  if ! command -v "$bin" >/dev/null 2>&1; then
    MISSING+=("$bin")
  fi
done

if ! command -v playerctl >/dev/null 2>&1; then
  echo "  [optional] playerctl not found — install it for Play/Pause/Next transport controls."
fi

if [[ ${#MISSING[@]} -gt 0 ]]; then
  echo "Missing required tools: ${MISSING[*]}"
  echo "Install them with your distro package manager, e.g.:"
  echo "  Ubuntu/Debian/Mint : sudo apt install python3 bluez pipewire-pulse wireplumber playerctl"
  echo "  Fedora             : sudo dnf install python3 bluez pipewire-pulseaudio wireplumber playerctl"
  echo "  Arch/Manjaro       : sudo pacman -S python bluez bluez-utils pipewire-pulse wireplumber playerctl"
  exit 1
fi

echo "  [ok] python3, bluetoothctl, and pactl found."

if [[ "$CONFIGURE_BLUEZ" == true ]]; then
  echo "==> Configuring BlueZ as a Hi-Fi Audio Receiver (Class=0x200414)..."
  BT_CONF="/etc/bluetooth/main.conf"
  if [[ -f "$BT_CONF" ]]; then
    sudo cp "$BT_CONF" "${BT_CONF}.bak.$(date +%s)"
  fi
  sudo python3 - "$BT_CONF" "$HUB_NAME" <<'PY'
import pathlib, re, sys

conf_path = pathlib.Path(sys.argv[1])
hub_name = sys.argv[2]
text = conf_path.read_text(encoding="utf-8") if conf_path.exists() else "[General]\n"

def set_kv(content: str, section: str, key: str, value: str) -> str:
    sec_re = re.compile(rf"(?ms)^\[{re.escape(section)}\]\n(.*?)(?=^\[|\Z)")
    m = sec_re.search(content)
    if not m:
        return content.rstrip() + f"\n\n[{section}]\n{key} = {value}\n"
    body = m.group(1)
    key_re = re.compile(rf"(?m)^#?\s*{re.escape(key)}\s*=.*$")
    if key_re.search(body):
        new_body = key_re.sub(f"{key} = {value}", body, count=1)
    else:
        new_body = body.rstrip() + f"\n{key} = {value}\n"
    return content[:m.start(1)] + new_body + content[m.end(1):]

text = set_kv(text, "General", "Name", hub_name)
text = set_kv(text, "General", "Class", "0x200414")
text = set_kv(text, "General", "FastConnectable", "true")
text = set_kv(text, "Policy", "AutoEnable", "true")
conf_path.write_text(text, encoding="utf-8")
PY
  sudo systemctl restart bluetooth
  bluetoothctl system-alias "$HUB_NAME" >/dev/null 2>&1 || true
  echo "  [ok] BlueZ configured and restarted as \"$HUB_NAME\"."
fi

if [[ "$INSTALL_SERVICE" == true ]]; then
  echo "==> Installing systemd --user service..."
  SERVICE_DIR="${HOME}/.config/systemd/user"
  mkdir -p "$SERVICE_DIR"
  cat > "${SERVICE_DIR}/bt-bouncer.service" <<EOF
[Unit]
Description=BT Bouncer — Local Wi-Fi Bluetooth & DAC Takeover Hub
After=network-online.target sound.target bluetooth.target

[Service]
Type=simple
WorkingDirectory=${APP_DIR}
ExecStart=/usr/bin/python3 ${APP_DIR}/run.py --host 0.0.0.0 --port ${PORT}
Restart=on-failure
RestartSec=3

[Install]
WantedBy=default.target
EOF
  systemctl --user daemon-reload
  systemctl --user enable --now bt-bouncer.service
  echo "  [ok] bt-bouncer.service enabled and started."
  echo "  View your generated Host PIN with: journalctl --user -u bt-bouncer -n 30"
fi

if command -v ufw >/dev/null 2>&1 && sudo -n ufw status 2>/dev/null | grep -q "Status: active"; then
  echo "  [note] UFW firewall is active. Allow LAN access on port ${PORT} with:"
  echo "         sudo ufw allow ${PORT}/tcp"
fi

LAN_IP="$(hostname -I 2>/dev/null | awk '{print $1}')"
echo ""
echo "Setup complete!"
echo "  Start manually : python3 ${APP_DIR}/run.py --port ${PORT}"
echo "  Wi-Fi remote   : http://${LAN_IP:-<linux-pc-ip>}:${PORT}"
echo ""
