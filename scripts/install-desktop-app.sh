#!/usr/bin/env bash
# Installs "iFi GO blu Studio" into your Linux desktop application menu.

set -euo pipefail

APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DESKTOP_DIR="${HOME}/.local/share/applications"
ICON_PATH="${APP_DIR}/web/icon.svg"
DESKTOP_FILE="${DESKTOP_DIR}/ifi-go-blu-studio.desktop"

mkdir -p "$DESKTOP_DIR"
chmod +x "${APP_DIR}/launch-app.sh" "${APP_DIR}/run.py"

cat > "$DESKTOP_FILE" <<EOF
[Desktop Entry]
Type=Application
Name=iFi GO blu Studio
GenericName=Hi-Fi DSP, Parametric EQ, Fake FLAC Analyzer & BT Bouncer
Comment=Standalone companion app for iFi GO blu with PipeWire DSP, Parametric EQ, Master Quality Analyzer, and Bluetooth Bouncer
Exec=${APP_DIR}/launch-app.sh
Icon=${ICON_PATH}
Terminal=false
Categories=AudioVideo;Audio;Mixer;
StartupWMClass=iFi-GO-blu-Studio
EOF

if command -v update-desktop-database >/dev/null 2>&1; then
  update-desktop-database "$DESKTOP_DIR" >/dev/null 2>&1 || true
fi

echo "Installed desktop app launcher: ${DESKTOP_FILE}"
echo "You can now launch 'iFi GO blu Studio' from your Linux application menu!"
