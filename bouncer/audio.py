"""Linux audio sink (PipeWire / PulseAudio via pactl) and media transport (playerctl) controller."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import threading
from dataclasses import asdict, dataclass
from typing import Any

from .config import ConfigStore

VOLUME_PCT_RE = re.compile(r"(\d+)%")


@dataclass
class AudioSink:
    name: str
    description: str
    volume: int
    muted: bool
    is_default: bool
    transport: str  # "usb" | "bluetooth" | "analog" | "other"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def detect_transport(name: str, description: str) -> str:
    combined = f"{name} {description}".lower()
    if "bluez" in combined or "bluetooth" in combined:
        return "bluetooth"
    if "usb" in combined or "ifi" in combined or "hiby" in combined or "dac" in combined:
        return "usb"
    if "analog" in combined or "pci" in combined or "hdmi" in combined:
        return "analog"
    return "other"


class BaseAudioController:
    mode: str = "linux"

    def __init__(self, config: ConfigStore) -> None:
        self.config = config

    def status(self) -> dict[str, Any]:
        raise NotImplementedError

    def set_default_sink(self, sink_name: str) -> bool:
        raise NotImplementedError

    def set_volume(self, percent: int) -> int:
        raise NotImplementedError

    def set_mute(self, muted: bool) -> bool:
        raise NotImplementedError

    def media_control(self, action: str) -> dict[str, Any]:
        raise NotImplementedError


class PulseAudioController(BaseAudioController):
    """Works on both PipeWire (pipewire-pulse) and PulseAudio via pactl + playerctl."""

    mode = "linux"

    def __init__(self, config: ConfigStore) -> None:
        super().__init__(config)
        self.pactl = shutil.which("pactl") or "pactl"
        self.playerctl = shutil.which("playerctl")

    def _run(self, cmd: list[str], timeout: float = 5.0) -> tuple[int, str]:
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, check=False)
            return proc.returncode, (proc.stdout or "").strip()
        except (OSError, subprocess.TimeoutExpired) as exc:
            return 1, str(exc)

    def _get_default_sink_name(self) -> str:
        rc, out = self._run([self.pactl, "get-default-sink"])
        if rc == 0 and out:
            return out.strip()
        rc, info = self._run([self.pactl, "info"])
        if rc == 0:
            m = re.search(r"Default Sink:\s*(.+)", info)
            if m:
                return m.group(1).strip()
        return ""

    def _list_sinks(self) -> list[AudioSink]:
        default_name = self._get_default_sink_name()
        rc, out = self._run([self.pactl, "-f", "json", "list", "sinks"])
        if rc == 0 and out.startswith("["):
            try:
                raw_sinks = json.loads(out)
                sinks: list[AudioSink] = []
                for item in raw_sinks:
                    name = item.get("name", "")
                    desc = item.get("description") or name
                    vol_pct = 50
                    vol_obj = item.get("volume", {})
                    if isinstance(vol_obj, dict) and vol_obj:
                        first_chan = next(iter(vol_obj.values()))
                        pct_str = str(first_chan.get("value_percent", "50%"))
                        m = VOLUME_PCT_RE.search(pct_str)
                        if m:
                            vol_pct = int(m.group(1))
                    sinks.append(
                        AudioSink(
                            name=name,
                            description=desc,
                            volume=min(100, max(0, vol_pct)),
                            muted=bool(item.get("mute", False)),
                            is_default=(name == default_name),
                            transport=detect_transport(name, desc),
                        )
                    )
                return sinks
            except json.JSONDecodeError:
                pass

        # Fallback text parser for older pactl versions
        rc, text = self._run([self.pactl, "list", "sinks"])
        if rc != 0:
            return []
        sinks = []
        blocks = re.split(r"(?=^Sink #\d+)", text, flags=re.MULTILINE)
        for block in blocks:
            if not block.strip().startswith("Sink #"):
                continue
            name_m = re.search(r"^\s*Name:\s*(.+)$", block, re.MULTILINE)
            desc_m = re.search(r"^\s*Description:\s*(.+)$", block, re.MULTILINE)
            mute_m = re.search(r"^\s*Mute:\s*(\w+)", block, re.MULTILINE)
            vol_m = re.search(r"^\s*Volume:.*?(\d+)%", block, re.MULTILINE)
            if not name_m:
                continue
            name = name_m.group(1).strip()
            desc = desc_m.group(1).strip() if desc_m else name
            sinks.append(
                AudioSink(
                    name=name,
                    description=desc,
                    volume=min(100, int(vol_m.group(1))) if vol_m else 50,
                    muted=(mute_m.group(1).lower() == "yes") if mute_m else False,
                    is_default=(name == default_name),
                    transport=detect_transport(name, desc),
                )
            )
        return sinks

    def _now_playing(self) -> dict[str, Any]:
        if not self.playerctl:
            return {"available": False, "status": "Stopped", "title": "", "artist": "", "player": ""}
        rc, status = self._run([self.playerctl, "status"])
        if rc != 0 or not status:
            return {"available": True, "status": "Stopped", "title": "", "artist": "", "player": ""}
        _, meta = self._run(
            [self.playerctl, "metadata", "--format", "{{playerName}}|||{{title}}|||{{artist}}"]
        )
        parts = meta.split("|||") if "|||" in meta else ["", "", ""]
        return {
            "available": True,
            "status": status.strip(),
            "player": parts[0].strip() if len(parts) > 0 else "",
            "title": parts[1].strip() if len(parts) > 1 else "",
            "artist": parts[2].strip() if len(parts) > 2 else "",
        }

    def status(self) -> dict[str, Any]:
        sinks = self._list_sinks()
        active = next((s for s in sinks if s.is_default), sinks[0] if sinks else None)
        return {
            "available": bool(sinks),
            "sinks": [s.to_dict() for s in sinks],
            "active_sink": active.name if active else "",
            "volume": active.volume if active else 0,
            "muted": active.muted if active else False,
            "now_playing": self._now_playing(),
        }

    def set_default_sink(self, sink_name: str) -> bool:
        rc, _ = self._run([self.pactl, "set-default-sink", sink_name])
        if rc != 0:
            return False
        # Move any currently playing audio streams to the new sink immediately
        rc_in, inputs = self._run([self.pactl, "list", "short", "sink-inputs"])
        if rc_in == 0 and inputs:
            for line in inputs.splitlines():
                cols = line.split()
                if cols and cols[0].isdigit():
                    self._run([self.pactl, "move-sink-input", cols[0], sink_name])
        return True

    def set_volume(self, percent: int) -> int:
        cap = int(self.config.get("max_volume", 100))
        clamped = max(0, min(cap, int(percent)))
        self._run([self.pactl, "set-sink-volume", "@DEFAULT_SINK@", f"{clamped}%"])
        return clamped

    def set_mute(self, muted: bool) -> bool:
        val = "1" if muted else "0"
        rc, _ = self._run([self.pactl, "set-sink-mute", "@DEFAULT_SINK@", val])
        return rc == 0

    def media_control(self, action: str) -> dict[str, Any]:
        allowed = {"play", "pause", "play-pause", "next", "previous"}
        if not self.playerctl or action not in allowed:
            return {"ok": False, "now_playing": self._now_playing()}
        rc, _ = self._run([self.playerctl, action])
        return {"ok": rc == 0, "now_playing": self._now_playing()}


class DemoAudioController(BaseAudioController):
    """Simulated PipeWire/DAC controller pre-populated with the user's iFi GO blu + HiBy R4 rig."""

    mode = "demo"

    def __init__(self, config: ConfigStore) -> None:
        super().__init__(config)
        self._lock = threading.RLock()
        self._sinks: list[AudioSink] = [
            AudioSink(
                name="alsa_output.usb-iFi_GO_blu-00.analog-stereo",
                description="iFi GO blu USB-C DAC (4.4mm Balanced → KRK 10s + PreSonus Eris)",
                volume=62,
                muted=False,
                is_default=True,
                transport="usb",
            ),
            AudioSink(
                name="bluez_output.00_1B_66_AE_44_01.a2dp-sink",
                description="iFi GO blu (Bluetooth LDAC)",
                volume=60,
                muted=False,
                is_default=False,
                transport="bluetooth",
            ),
            AudioSink(
                name="alsa_output.usb-HiBy_R4_DAC-00.analog-stereo",
                description="HiBy R4 USB DAC Mode",
                volume=55,
                muted=False,
                is_default=False,
                transport="usb",
            ),
        ]
        self._tracks = [
            ("Midnight City (24-bit/96kHz)", "M83", "Tidal / Linux PC"),
            ("Teardrop (Remastered)", "Massive Attack", "Local FLAC"),
            ("Nude", "Radiohead", "HiBy R4 / FLAC"),
            ("Giorgio by Moroder", "Daft Punk", "Tidal / Linux PC"),
        ]
        self._track_idx = 0
        self._play_status = "Paused"
        if not self.config.get("preferred_sink"):
            self.config.update_settings({"preferred_sink": self._sinks[0].name})

    def _active(self) -> AudioSink:
        return next((s for s in self._sinks if s.is_default), self._sinks[0])

    def status(self) -> dict[str, Any]:
        with self._lock:
            active = self._active()
            title, artist, player = self._tracks[self._track_idx]
            return {
                "available": True,
                "sinks": [s.to_dict() for s in self._sinks],
                "active_sink": active.name,
                "volume": active.volume,
                "muted": active.muted,
                "now_playing": {
                    "available": True,
                    "status": self._play_status,
                    "title": title,
                    "artist": artist,
                    "player": player,
                },
            }

    def set_default_sink(self, sink_name: str) -> bool:
        with self._lock:
            if not any(s.name == sink_name for s in self._sinks):
                return False
            for s in self._sinks:
                s.is_default = s.name == sink_name
            return True

    def set_volume(self, percent: int) -> int:
        with self._lock:
            cap = int(self.config.get("max_volume", 100))
            clamped = max(0, min(cap, int(percent)))
            self._active().volume = clamped
            return clamped

    def set_mute(self, muted: bool) -> bool:
        with self._lock:
            self._active().muted = bool(muted)
            return True

    def media_control(self, action: str) -> dict[str, Any]:
        with self._lock:
            if action == "play":
                self._play_status = "Playing"
            elif action == "pause":
                self._play_status = "Paused"
            elif action == "play-pause":
                self._play_status = "Paused" if self._play_status == "Playing" else "Playing"
            elif action == "next":
                self._track_idx = (self._track_idx + 1) % len(self._tracks)
                self._play_status = "Playing"
            elif action == "previous":
                self._track_idx = (self._track_idx - 1) % len(self._tracks)
                self._play_status = "Playing"
            else:
                return {"ok": False, "now_playing": self.status()["now_playing"]}
            return {"ok": True, "now_playing": self.status()["now_playing"]}


def create_audio_controller(config: ConfigStore, demo: bool = False) -> BaseAudioController:
    if demo:
        return DemoAudioController(config)
    if shutil.which("pactl"):
        ctrl = PulseAudioController(config)
        # Verify PipeWire/PulseAudio daemon is actually reachable before claiming live mode
        if ctrl.status()["available"]:
            return ctrl
    import sys
    if sys.platform == "win32":
        from .windows_support import WindowsAudioController
        return WindowsAudioController(config)
    return DemoAudioController(config)
