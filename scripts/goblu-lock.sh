#!/usr/bin/env bash
# BT Bouncer — iFi GO blu / GO bar Clean Lock-In Script
# 1. Sweeps duplicate / BLE ghost "GO blu" entries out of BlueZ so Mint's Connections list stays clean.
# 2. Disables the fragile virtual PipeWire EQ sink in direct-DAC mode (default) so audio routes straight to hardware.
# 3. Locks onto the single real iFi DAC (USB analog-stereo if plugged in, else Bluetooth A2DP — never quiet mono HFP).
# 4. Unmutes & sets 100% unity gain across PipeWire sink, all active streams (mpv/Firefox), and ALSA hardware mixer.

set -euo pipefail

APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
FORCE_DIRECT=1
QUIET=0

for arg in "$@"; do
  case "$arg" in
    --keep-eq-pref) FORCE_DIRECT=0 ;;
    --direct)       FORCE_DIRECT=1 ;;
    --quiet)        QUIET=1 ;;
  esac
done

log() {
  if [[ "$QUIET" -eq 0 ]]; then
    echo "$@"
  fi
}

PYTHON_BIN="${APP_DIR}/.venv/bin/python"
[[ -x "${PYTHON_BIN}" ]] || PYTHON_BIN="python3"

# 1. Clean duplicate / BLE ghost GO blu entries from BlueZ
REAL_BT_MAC=""
REMOVED_COUNT=0
if command -v bluetoothctl >/dev/null 2>&1; then
  bluetoothctl power on >/dev/null 2>&1 || true
  bluetoothctl scan off >/dev/null 2>&1 || true
  mapfile -t IFI_MACS < <(
    bluetoothctl devices 2>/dev/null \
      | awk 'tolower($0) ~ /go[[:space:]_-]*blu|ifi/ {print $2}' \
      | awk '!seen[$0]++'
  )

  # First pass: pick the single real Classic Audio (A2DP Audio Sink 0000110b) paired GO blu
  for mac in "${IFI_MACS[@]}"; do
    info="$(bluetoothctl info "$mac" 2>/dev/null || true)"
    has_a2dp=0
    is_paired=0
    echo "$info" | grep -qiE "0000110b|Audio Sink" && has_a2dp=1
    echo "$info" | grep -qi "Paired: yes" && is_paired=1
    if [[ "$has_a2dp" -eq 1 && "$is_paired" -eq 1 ]]; then
      REAL_BT_MAC="$mac"
      break
    fi
  done

  # Fallback: if none showed A2DP while powered off, keep known/first paired device
  if [[ -z "$REAL_BT_MAC" ]]; then
    for mac in "${IFI_MACS[@]}"; do
      info="$(bluetoothctl info "$mac" 2>/dev/null || true)"
      if echo "$info" | grep -qi "Paired: yes"; then
        REAL_BT_MAC="$mac"
        break
      fi
    done
  fi

  # Remove every duplicate / BLE beacon / unpaired ghost GO blu entry
  for mac in "${IFI_MACS[@]}"; do
    if [[ "$mac" != "$REAL_BT_MAC" ]]; then
      bluetoothctl remove "$mac" >/dev/null 2>&1 || true
      REMOVED_COUNT=$((REMOVED_COUNT + 1))
    fi
  done

  if [[ "$REMOVED_COUNT" -gt 0 ]]; then
    log "  [clean] Removed ${REMOVED_COUNT} duplicate/BLE GO blu Bluetooth entries."
  fi
  if [[ -n "$REAL_BT_MAC" ]]; then
    log "  [bt]    Kept real Classic Audio GO blu: ${REAL_BT_MAC}"
  fi
fi

# 2. Direct-DAC mode: kill virtual bt_bouncer_eq_sink unless EQ is explicitly wanted
if [[ "$FORCE_DIRECT" -eq 1 ]]; then
  PYTHONPATH="${APP_DIR}" "${PYTHON_BIN}" -c '
from bouncer.config import ConfigStore
cfg = ConfigStore()
eq = dict(cfg.get("eq") or {})
eq["enabled"] = False
cfg.set_eq(eq)
' 2>/dev/null || true
  pkill -f "eq-filter-chain.conf" 2>/dev/null || true
  sleep 0.2
else
  EQ_ON="$(PYTHONPATH="${APP_DIR}" "${PYTHON_BIN}" -c 'from bouncer.config import ConfigStore; print("1" if (ConfigStore().get("eq") or {}).get("enabled", False) else "0")' 2>/dev/null || echo "0")"
  if [[ "$EQ_ON" == "0" ]]; then
    pkill -f "eq-filter-chain.conf" 2>/dev/null || true
  fi
fi

# 3. Detect & lock onto the ONE real iFi output (USB DAC first, else BT A2DP)
TARGET_SINK=""
TARGET_MODE=""

if command -v pactl >/dev/null 2>&1; then
  # Check USB iFi DAC first (GO blu USB or GO bar)
  USB_CARD="$(pactl list short cards 2>/dev/null | awk 'tolower($2) ~ /alsa_card\.usb.*(ifi|go_blu|go_bar)/ {print $2; exit}')"
  if [[ -n "$USB_CARD" ]]; then
    # Disconnect laptop's BT link to GO blu so QCC5100 switches cleanly to USB DAC input
    if [[ -n "$REAL_BT_MAC" ]] && command -v bluetoothctl >/dev/null 2>&1; then
      bluetoothctl disconnect "$REAL_BT_MAC" >/dev/null 2>&1 || true
    fi
    # Prefer standard analog-stereo profile (avoid IEC958/Pro Audio profile confusion)
    pactl set-card-profile "$USB_CARD" "output:analog-stereo" >/dev/null 2>&1 || true
    sleep 0.2
    TARGET_SINK="$(pactl list short sinks 2>/dev/null | awk 'tolower($2) ~ /alsa_output\.usb.*(ifi|go_blu|go_bar)/ && $2 != "bt_bouncer_eq_sink" {print $2; exit}')"
    TARGET_MODE="USB DAC"
  fi

  # Else try any USB audio DAC if plugged in (excluding webcam/mic composite devices)
  if [[ -z "$TARGET_SINK" ]]; then
    TARGET_SINK="$(pactl list short sinks 2>/dev/null | awk 'tolower($2) ~ /alsa_output\.usb/ && tolower($2) !~ /jieli|webcam|camera|mic/ && $2 != "bt_bouncer_eq_sink" {print $2; exit}')"
    [[ -n "$TARGET_SINK" ]] && TARGET_MODE="USB Audio DAC"
  fi

  # Else lock onto Bluetooth Classic A2DP GO blu
  if [[ -z "$TARGET_SINK" && -n "$REAL_BT_MAC" ]]; then
    MAC_UNDER="${REAL_BT_MAC//:/_}"
    if command -v bluetoothctl >/dev/null 2>&1; then
      if ! bluetoothctl info "$REAL_BT_MAC" 2>/dev/null | grep -qi "Connected: yes"; then
        log "  [bt]    Connecting to iFi GO blu (${REAL_BT_MAC})..."
        bluetoothctl trust "$REAL_BT_MAC" >/dev/null 2>&1 || true
        bluetoothctl connect "$REAL_BT_MAC" >/dev/null 2>&1 || true
      fi
    fi

    BT_CARD=""
    for _ in $(seq 1 16); do
      BT_CARD="$(pactl list short cards 2>/dev/null | awk -v m="${MAC_UNDER,,}" 'tolower($2) ~ ("bluez_card\\." m) {print $2; exit}')"
      [[ -n "$BT_CARD" ]] && break
      sleep 0.25
    done

    if [[ -n "$BT_CARD" ]]; then
      # Force Hi-Fi stereo A2DP profile — NEVER headset/HFP quiet mono!
      for prof in a2dp-sink-ldac a2dp-sink-aptx_hd a2dp-sink-aptx a2dp-sink-aac a2dp-sink-sbc_xq a2dp-sink; do
        if pactl set-card-profile "$BT_CARD" "$prof" >/dev/null 2>&1; then
          TARGET_MODE="Bluetooth A2DP (${prof})"
          break
        fi
      done
      for _ in $(seq 1 12); do
        TARGET_SINK="$(pactl list short sinks 2>/dev/null | awk -v m="${MAC_UNDER,,}" 'tolower($2) ~ ("bluez_output\\." m) {print $2; exit}')"
        [[ -n "$TARGET_SINK" ]] && break
        sleep 0.2
      done
    fi
  fi

  # 4. Lock default sink, move all active streams, and unmute / set 100% unity gain
  if [[ -n "$TARGET_SINK" ]]; then
    pactl set-default-sink "$TARGET_SINK" >/dev/null 2>&1 || true
    pactl set-sink-mute "$TARGET_SINK" 0 >/dev/null 2>&1 || true
    pactl set-sink-volume "$TARGET_SINK" 100% >/dev/null 2>&1 || true

    for inp in $(pactl list short sink-inputs 2>/dev/null | awk '{print $1}'); do
      pactl move-sink-input "$inp" "$TARGET_SINK" >/dev/null 2>&1 || true
      pactl set-sink-input-mute "$inp" 0 >/dev/null 2>&1 || true
      pactl set-sink-input-volume "$inp" 100% >/dev/null 2>&1 || true
    done

    # Also max out raw ALSA hardware mixer on USB iFi card if present
    GO_CARD="$(awk '/Go Blu|Go Bar|iFi/ {gsub(/[^0-9]/,"",$1); print $1; exit}' /proc/asound/cards 2>/dev/null || true)"
    if [[ -n "$GO_CARD" ]] && command -v amixer >/dev/null 2>&1; then
      amixer -c "$GO_CARD" scontrols 2>/dev/null | sed -n "s/.*'\([^']*\)'.*/\1/p" | while read -r ctl; do
        amixer -c "$GO_CARD" sset "$ctl" 100% unmute >/dev/null 2>&1 || true
      done
    fi

    PYTHONPATH="${APP_DIR}" "${PYTHON_BIN}" -c "from bouncer.config import ConfigStore; ConfigStore().update_settings({'preferred_sink': '${TARGET_SINK}'})" 2>/dev/null || true
    log "  [ok]    Audio locked -> ${TARGET_MODE}: ${TARGET_SINK} (100% unity, unmuted)"
  else
    log "  [warn]  iFi GO blu not detected over USB or Bluetooth right now (turn GO blu ON or plug in USB-C)."
  fi
fi
