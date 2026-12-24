"""iFi GO blu hardware telemetry (ALSA USB-C DAC stream info + BlueZ BT codec/battery + guide)."""

from __future__ import annotations

import glob
import re
import subprocess
from pathlib import Path
from typing import Any

from .bluetooth import BaseBluetoothController

RATE_RE = re.compile(r"Momentary freq\s*=\s*(\d+)|Rates:\s*([0-9,\s]+)|Rate:\s*(\d+)")
FORMAT_RE = re.compile(r"Format:\s*([A-Z0-9_]+)")
CHANNELS_RE = re.compile(r"Channels:\s*(\d+)")
STATUS_RE = re.compile(r"Status:\s*(\w+)")

IFI_BUTTON_GUIDE = [
    {
        "control": "ChronoDial (Turn)",
        "action": "Smooth 100-step hardware volume (synced with USB/BT)",
    },
    {
        "control": "ChronoDial (1× / 2× / 3× Click)",
        "action": "Play-Pause / Next Track / Previous Track",
    },
    {
        "control": "Settings Button (Short Press)",
        "action": "Cycle Analog FX: XBass → XSpace → XBass+XSpace → Off",
    },
    {
        "control": "Settings Button (Long Press 3s)",
        "action": "Force Bluetooth Pairing Mode (LED blinks Blue/Red)",
    },
    {
        "control": "Power Switch (Double Press)",
        "action": "Voice announces active Bluetooth codec & sample rate",
    },
    {
        "control": "Settings + ChronoDial Click",
        "action": "Switch DAC digital filter (Standard vs Minimum Phase)",
    },
]

IFI_LED_GUIDE = [
    {"led": "Cyan", "meaning": "LDAC (up to 990 kbps / 96 kHz)"},
    {"led": "White", "meaning": "LHDC / HWA"},
    {"led": "Yellow", "meaning": "AAC (Apple / iOS)"},
    {"led": "Green", "meaning": "aptX Adaptive / aptX HD"},
    {"led": "Blue", "meaning": "aptX / SBC"},
    {"led": "Solid White (USB-C)", "meaning": "Wired USB-C DAC Mode (24-bit/96 kHz lossless)"},
]


def _parse_alsa_stream0(text: str) -> dict[str, Any]:
    """Parse Linux /proc/asound/cardX/stream0 playback section for USB DAC telemetry."""
    playback_section = text.split("Capture:")[0]
    status_m = STATUS_RE.search(playback_section)
    status = status_m.group(1) if status_m else "Stop"

    fmt_m = FORMAT_RE.search(playback_section)
    fmt = fmt_m.group(1) if fmt_m else "S24_3LE"
    bit_depth = 32 if "32" in fmt else 24 if "24" in fmt else 16

    ch_m = CHANNELS_RE.search(playback_section)
    channels = int(ch_m.group(1)) if ch_m else 2

    sample_rate = 0
    for m in RATE_RE.finditer(playback_section):
        if m.group(1):
            sample_rate = int(m.group(1))
            break
        if m.group(3):
            sample_rate = int(m.group(3))
            break
        if m.group(2):
            nums = [int(x.strip()) for x in m.group(2).split(",") if x.strip().isdigit()]
            if nums:
                sample_rate = max(nums)

    return {
        "streaming": status.lower() == "running",
        "status": status,
        "format": fmt,
        "bit_depth": bit_depth,
        "sample_rate": sample_rate,
        "channels": channels,
    }


def detect_usb_ifi_dac(asound_root: str = "/proc/asound") -> dict[str, Any] | None:
    """Inspect Linux ALSA /proc/asound cards to detect a USB-C connected iFi GO blu (or HiBy R4)."""
    root = Path(asound_root)
    if not root.exists():
        return None

    for card_dir in sorted(glob.glob(str(root / "card*"))):
        card_path = Path(card_dir)
        if not card_path.is_dir():
            continue
        id_file = card_path / "id"
        usbid_file = card_path / "usbid"
        stream_file = card_path / "stream0"
        if not stream_file.exists():
            continue
        try:
            stream_text = stream_file.read_text(encoding="utf-8", errors="ignore")
            card_id = id_file.read_text(encoding="utf-8", errors="ignore").strip() if id_file.exists() else card_path.name
            usbid = usbid_file.read_text(encoding="utf-8", errors="ignore").strip() if usbid_file.exists() else ""
        except OSError:
            continue

        combined = f"{card_id} {stream_text}".lower()
        if any(k in combined for k in ("ifi", "go blu", "amr", "hiby")):
            info = _parse_alsa_stream0(stream_text)
            device_label = "iFi GO blu" if ("ifi" in combined or "go blu" in combined or "amr" in combined) else "HiBy R4 USB DAC"
            return {
                "connected": True,
                "connection": "usb-c",
                "device_name": device_label,
                "card_id": card_id,
                "usb_id": usbid,
                "battery": None,
                "codec": "USB PCM (Lossless)",
                **info,
            }
    return None


def _detect_bt_codec_via_pactl(mac: str) -> str:
    """Best-effort lookup of active PipeWire/PulseAudio A2DP codec for a Bluetooth MAC."""
    card_hint = mac.replace(":", "_").lower()
    try:
        proc = subprocess.run(["pactl", "list", "cards"], capture_output=True, text=True, timeout=3.0, check=False)
        if proc.returncode != 0:
            return "Bluetooth A2DP"
        blocks = proc.stdout.split("Card #")
        for blk in blocks:
            if card_hint in blk.lower():
                m = re.search(r"Active Profile:.*?a2dp[-_]sink[-_]?([a-z0-9_]+)?", blk, re.IGNORECASE)
                if m and m.group(1):
                    return m.group(1).upper().replace("_", " ")
                return "Bluetooth A2DP"
    except (OSError, subprocess.TimeoutExpired):
        pass
    return "Bluetooth A2DP"


def get_ifi_status(bt: BaseBluetoothController, demo: bool = False) -> dict[str, Any]:
    """Return live iFi GO blu hardware telemetry + reference guides."""
    if demo:
        return {
            "connected": True,
            "connection": "usb-c",
            "device_name": "iFi GO blu (USB-C DAC Mode)",
            "card_id": "GOblu",
            "usb_id": "20b1:3008",
            "streaming": True,
            "status": "Running",
            "format": "S24_3LE",
            "bit_depth": 24,
            "sample_rate": 96000,
            "channels": 2,
            "codec": "USB PCM (Lossless 24-bit/96 kHz)",
            "battery": 100,
            "signal_chain": "Linux PC (PipeWire DSP) → USB-C → iFi GO blu → 4.4mm Balanced → KRK 10s → PreSonus Eris",
            "button_guide": IFI_BUTTON_GUIDE,
            "led_guide": IFI_LED_GUIDE,
        }

    usb_info = detect_usb_ifi_dac()
    if usb_info:
        usb_info["signal_chain"] = (
            f"Linux PC (PipeWire DSP) → USB-C → {usb_info['device_name']} → 4.4mm Balanced → KRK 10s → PreSonus Eris"
        )
        usb_info["button_guide"] = IFI_BUTTON_GUIDE
        usb_info["led_guide"] = IFI_LED_GUIDE
        return usb_info

    import sys
    if sys.platform == "win32":
        from .windows_support import detect_windows_ifi_dac
        win_ifi = detect_windows_ifi_dac()
        if win_ifi:
            win_ifi["signal_chain"] = (
                f"Windows PC (Equalizer APO DSP) → {win_ifi['connection'].upper()} → {win_ifi['device_name']} → 4.4mm Balanced → KRK 10s → PreSonus Eris"
            )
            win_ifi["button_guide"] = IFI_BUTTON_GUIDE
            win_ifi["led_guide"] = IFI_LED_GUIDE
            return win_ifi

    # Check if iFi GO blu is connected via Bluetooth
    for dev in bt.list_devices():
        if dev.connected and ("go blu" in dev.name.lower() or "ifi" in dev.name.lower() or dev.role == "output"):
            codec = _detect_bt_codec_via_pactl(dev.mac)
            return {
                "connected": True,
                "connection": "bluetooth",
                "device_name": dev.name,
                "card_id": dev.mac,
                "usb_id": "",
                "streaming": True,
                "status": "Connected",
                "format": "BT",
                "bit_depth": 24 if "LDAC" in codec or "HD" in codec else 16,
                "sample_rate": 96000 if "LDAC" in codec else 48000,
                "channels": 2,
                "codec": codec,
                "battery": dev.battery,
                "signal_chain": f"Linux PC (PipeWire DSP) → {codec} → {dev.name} → 4.4mm Balanced → KRK 10s → PreSonus Eris",
                "button_guide": IFI_BUTTON_GUIDE,
                "led_guide": IFI_LED_GUIDE,
            }

    return {
        "connected": False,
        "connection": "none",
        "device_name": "iFi GO blu (Not Detected)",
        "card_id": "",
        "usb_id": "",
        "streaming": False,
        "status": "Disconnected",
        "format": "",
        "bit_depth": 0,
        "sample_rate": 0,
        "channels": 2,
        "codec": "Plug in USB-C data cable or pair via Bluetooth",
        "battery": None,
        "signal_chain": "Waiting for iFi GO blu USB-C or Bluetooth link",
        "button_guide": IFI_BUTTON_GUIDE,
        "led_guide": IFI_LED_GUIDE,
    }
