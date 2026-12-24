"""Bluetooth controller backend (BlueZ bluetoothctl + Demo mode) with Host Lock watchdog."""

from __future__ import annotations

import re
import shutil
import subprocess
import threading
import time
from collections import deque
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from typing import Any

from .config import ConfigStore

ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[a-zA-Z]")
DEVICE_LINE_RE = re.compile(r"Device\s+([0-9A-Fa-f]{2}(?::[0-9A-Fa-f]{2}){5})\s+(.+)")
BATTERY_RE = re.compile(r"\((\d+)\)")

# Standard Bluetooth Audio Sink UUID (speakers, headphones, DAC receivers like iFi GO blu)
AUDIO_SINK_UUID = "0000110b"
# Standard Bluetooth Audio Source UUID (phones, DAPs, laptops sending audio into the hub)
AUDIO_SOURCE_UUID = "0000110a"

OUTPUT_ICONS = {"audio-card", "audio-headphones", "audio-headset", "audio-speakers"}
OUTPUT_NAME_HINTS = ("go blu", "ifi", "speaker", "soundbar", "dac", "amp", "airpods", "wh-1000", "bose")


def strip_ansi(text: str) -> str:
    return ANSI_RE.sub("", text)


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass
class BluetoothDevice:
    mac: str
    name: str
    connected: bool = False
    paired: bool = True
    trusted: bool = False
    blocked: bool = False
    icon: str = "phone"
    battery: int | None = None
    is_audio_source: bool = False
    is_audio_sink: bool = False
    role: str = "guest"  # "guest" | "vip" | "output"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def classify_device_role(
    mac: str,
    name: str,
    icon: str,
    is_audio_source: bool,
    is_audio_sink: bool,
    config: ConfigStore,
) -> str:
    """Classify a Bluetooth device as output (DAC/speaker), vip (host), or guest.

    Output devices (like an iFi GO blu paired over BT) and VIP devices (host's phone,
    HiBy R4, HP laptop) are protected from "Bump All Guests" and Host Lock.
    """
    mac_u = mac.upper()
    if mac_u in config.get("output_macs", []):
        return "output"
    if mac_u in config.get("vip_macs", []):
        return "vip"

    # Auto-detect Bluetooth speakers / DAC receivers so we never kick the user's own DAC
    name_l = name.lower()
    if is_audio_sink and not is_audio_source:
        return "output"
    if icon in OUTPUT_ICONS and not is_audio_source:
        return "output"
    if any(hint in name_l for hint in OUTPUT_NAME_HINTS) and not is_audio_source:
        return "output"

    return "guest"


class BaseBluetoothController:
    """Common interface + activity log + Host Lock watchdog for BT controllers."""

    mode: str = "linux"

    def __init__(self, config: ConfigStore) -> None:
        self.config = config
        self._events: deque[dict[str, Any]] = deque(maxlen=40)
        self._events_lock = threading.Lock()
        self._discoverable_until: float = 0.0
        self._stop_event = threading.Event()
        self._watchdog_thread: threading.Thread | None = None

    def log_event(self, action: str, message: str, level: str = "info") -> dict[str, Any]:
        entry = {
            "ts": utc_now_iso(),
            "action": action,
            "message": message,
            "level": level,
        }
        with self._events_lock:
            self._events.appendleft(entry)
        return entry

    def get_events(self) -> list[dict[str, Any]]:
        with self._events_lock:
            return list(self._events)

    def start_watchdog(self, interval_sec: float = 2.0) -> None:
        if self._watchdog_thread and self._watchdog_thread.is_alive():
            return
        self._stop_event.clear()
        self._watchdog_thread = threading.Thread(
            target=self._watchdog_loop,
            args=(interval_sec,),
            name="bt-bouncer-watchdog",
            daemon=True,
        )
        self._watchdog_thread.start()

    def stop_watchdog(self) -> None:
        self._stop_event.set()
        if self._watchdog_thread and self._watchdog_thread.is_alive():
            self._watchdog_thread.join(timeout=3.0)

    def _watchdog_loop(self, interval_sec: float) -> None:
        while not self._stop_event.wait(interval_sec):
            try:
                if self._discoverable_until and time.time() >= self._discoverable_until:
                    self._discoverable_until = 0.0
                    self.set_discoverable(False)
                    self.log_event("pairing", "Guest pairing window closed automatically.")

                if self.config.get("host_lock", False):
                    self.enforce_host_lock()
            except Exception:
                # Never crash the background watchdog
                continue

    def enforce_host_lock(self) -> list[str]:
        """Disconnect any currently connected guest devices while Host Lock is active."""
        bounced: list[str] = []
        for dev in self.list_devices():
            if dev.connected and dev.role == "guest":
                if self.disconnect(dev.mac):
                    bounced.append(dev.name)
                    self.log_event(
                        "auto_bounce",
                        f"Auto-bounced {dev.name} ({dev.mac}) — Host Lock active.",
                        level="warn",
                    )
        return bounced

    def bump_all_guests(self, block: bool = False) -> list[dict[str, str]]:
        """Disconnect (and optionally block) all connected guest devices."""
        kicked: list[dict[str, str]] = []
        for dev in self.list_devices():
            if dev.connected and dev.role == "guest":
                ok = self.block(dev.mac) if block else self.disconnect(dev.mac)
                if ok:
                    kicked.append({"mac": dev.mac, "name": dev.name})
        if kicked:
            names = ", ".join(item["name"] for item in kicked)
            verb = "Bumped & blocked" if block else "Bumped"
            self.log_event("bump_all", f"{verb}: {names}.", level="warn")
        else:
            self.log_event("bump_all", "No connected guest devices to bump.")
        return kicked

    def pairing_remaining_seconds(self) -> int:
        if not self._discoverable_until:
            return 0
        rem = int(round(self._discoverable_until - time.time()))
        return max(0, rem)

    # Methods implemented by concrete backends
    def adapter_status(self) -> dict[str, Any]:
        raise NotImplementedError

    def list_devices(self) -> list[BluetoothDevice]:
        raise NotImplementedError

    def disconnect(self, mac: str) -> bool:
        raise NotImplementedError

    def connect(self, mac: str) -> bool:
        raise NotImplementedError

    def block(self, mac: str) -> bool:
        raise NotImplementedError

    def unblock(self, mac: str) -> bool:
        raise NotImplementedError

    def set_discoverable(self, enabled: bool, timeout_sec: int = 60) -> bool:
        raise NotImplementedError


class BlueZController(BaseBluetoothController):
    """Real Linux BlueZ backend using bluetoothctl."""

    mode = "linux"

    def __init__(self, config: ConfigStore, btctl_bin: str | None = None) -> None:
        super().__init__(config)
        self.btctl_bin = btctl_bin or shutil.which("bluetoothctl") or "bluetoothctl"

    def _run(self, *args: str, timeout: float = 8.0) -> tuple[int, str]:
        try:
            proc = subprocess.run(
                [self.btctl_bin, *args],
                capture_output=True,
                text=True,
                timeout=timeout,
                check=False,
            )
            output = strip_ansi((proc.stdout or "") + "\n" + (proc.stderr or ""))
            return proc.returncode, output.strip()
        except (OSError, subprocess.TimeoutExpired) as exc:
            return 1, str(exc)

    def adapter_status(self) -> dict[str, Any]:
        rc, out = self._run("show")
        if rc != 0:
            return {
                "available": False,
                "powered": False,
                "discoverable": False,
                "pairable": False,
                "alias": self.config.get("hub_name", "Living Room Hi-Fi"),
                "pairing_remaining": self.pairing_remaining_seconds(),
                "error": out or "Bluetooth adapter unavailable",
            }

        powered = "Powered: yes" in out
        discoverable = "Discoverable: yes" in out
        pairable = "Pairable: yes" in out
        alias_match = re.search(r"Alias:\s*(.+)", out)
        addr_match = re.search(r"Controller\s+([0-9A-Fa-f:]{17})", out)
        return {
            "available": True,
            "powered": powered,
            "discoverable": discoverable,
            "pairable": pairable,
            "alias": alias_match.group(1).strip() if alias_match else self.config.get("hub_name"),
            "address": addr_match.group(1).upper() if addr_match else "",
            "pairing_remaining": self.pairing_remaining_seconds(),
        }

    def _parse_device_info(self, mac: str, fallback_name: str, info_text: str) -> BluetoothDevice:
        alias_m = re.search(r"^\s*Alias:\s*(.+)$", info_text, re.MULTILINE)
        name_m = re.search(r"^\s*Name:\s*(.+)$", info_text, re.MULTILINE)
        icon_m = re.search(r"^\s*Icon:\s*(.+)$", info_text, re.MULTILINE)
        batt_m = re.search(r"^\s*Battery Percentage:\s*(.+)$", info_text, re.MULTILINE)

        name = (alias_m.group(1).strip() if alias_m else None) or (name_m.group(1).strip() if name_m else fallback_name)
        icon = icon_m.group(1).strip() if icon_m else "phone"
        battery: int | None = None
        if batt_m:
            pct = BATTERY_RE.search(batt_m.group(1))
            if pct:
                battery = int(pct.group(1))

        lower_info = info_text.lower()
        is_audio_source = AUDIO_SOURCE_UUID in lower_info or "audio source" in lower_info
        is_audio_sink = AUDIO_SINK_UUID in lower_info or "audio sink" in lower_info

        role = classify_device_role(mac, name, icon, is_audio_source, is_audio_sink, self.config)
        return BluetoothDevice(
            mac=mac.upper(),
            name=name,
            connected="Connected: yes" in info_text,
            paired="Paired: yes" in info_text,
            trusted="Trusted: yes" in info_text,
            blocked="Blocked: yes" in info_text,
            icon=icon,
            battery=battery,
            is_audio_source=is_audio_source,
            is_audio_sink=is_audio_sink,
            role=role,
        )

    def list_devices(self) -> list[BluetoothDevice]:
        rc, out = self._run("devices")
        if rc != 0:
            return []

        devices: list[BluetoothDevice] = []
        seen: set[str] = set()
        for line in out.splitlines():
            match = DEVICE_LINE_RE.search(line)
            if not match:
                continue
            mac = match.group(1).upper()
            if mac in seen:
                continue
            seen.add(mac)
            fallback_name = match.group(2).strip()
            _, info_out = self._run("info", mac)
            devices.append(self._parse_device_info(mac, fallback_name, info_out))

        # Sort: connected guests first, then connected VIP/output, then offline
        role_order = {"guest": 0, "vip": 1, "output": 2}
        devices.sort(key=lambda d: (not d.connected, role_order.get(d.role, 3), d.name.lower()))
        return devices

    def disconnect(self, mac: str) -> bool:
        mac = mac.upper()
        rc, out = self._run("disconnect", mac)
        ok = rc == 0 or "Successful disconnected" in out
        if ok:
            self.log_event("disconnect", f"Disconnected {mac}.")
        return ok

    def connect(self, mac: str) -> bool:
        mac = mac.upper()
        rc, out = self._run("connect", mac, timeout=12.0)
        ok = rc == 0 or "Connection successful" in out
        if ok:
            self.log_event("connect", f"Connected {mac}.")
        else:
            self.log_event("connect_failed", f"Could not connect {mac}: {out}", level="error")
        return ok

    def block(self, mac: str) -> bool:
        mac = mac.upper()
        self._run("disconnect", mac)
        rc, out = self._run("block", mac)
        ok = rc == 0 or "Changing" in out
        if ok:
            self.log_event("block", f"Blocked {mac} from reconnecting.", level="warn")
        return ok

    def unblock(self, mac: str) -> bool:
        mac = mac.upper()
        rc, out = self._run("unblock", mac)
        ok = rc == 0 or "Changing" in out
        if ok:
            self.log_event("unblock", f"Unblocked {mac}.")
        return ok

    def set_discoverable(self, enabled: bool, timeout_sec: int = 60) -> bool:
        if enabled:
            timeout_sec = max(15, min(300, int(timeout_sec)))
            self._run("discoverable-timeout", str(timeout_sec))
            rc1, _ = self._run("pairable", "on")
            rc2, _ = self._run("discoverable", "on")
            if rc1 == 0 or rc2 == 0:
                self._discoverable_until = time.time() + timeout_sec
                self.log_event("pairing", f"Guest pairing window opened for {timeout_sec}s.")
                return True
            return False
        else:
            self._discoverable_until = 0.0
            self._run("discoverable", "off")
            self._run("pairable", "off")
            return True


class DemoBluetoothController(BaseBluetoothController):
    """Simulated Bluetooth hub backend for previewing and automated testing."""

    mode = "demo"

    def __init__(self, config: ConfigStore) -> None:
        super().__init__(config)
        self._lock = threading.RLock()
        self._discoverable = False
        self._devices: dict[str, dict[str, Any]] = {
            "A4:C1:38:91:0F:22": {
                "mac": "A4:C1:38:91:0F:22",
                "name": "Jake's iPhone 16 Pro",
                "connected": True,
                "paired": True,
                "trusted": True,
                "blocked": False,
                "icon": "phone",
                "battery": 64,
                "is_audio_source": True,
                "is_audio_sink": False,
            },
            "DC:56:E7:44:2B:90": {
                "mac": "DC:56:E7:44:2B:90",
                "name": "Maya's Pixel 10",
                "connected": False,
                "paired": True,
                "trusted": True,
                "blocked": False,
                "icon": "phone",
                "battery": 81,
                "is_audio_source": True,
                "is_audio_sink": False,
            },
            "78:2B:CB:11:8A:04": {
                "mac": "78:2B:CB:11:8A:04",
                "name": "HiBy R4 DAP",
                "connected": False,
                "paired": True,
                "trusted": True,
                "blocked": False,
                "icon": "multimedia-player",
                "battery": 92,
                "is_audio_source": True,
                "is_audio_sink": False,
            },
            "F0:99:B6:72:3C:18": {
                "mac": "F0:99:B6:72:3C:18",
                "name": "My Phone (Host)",
                "connected": False,
                "paired": True,
                "trusted": True,
                "blocked": False,
                "icon": "phone",
                "battery": 88,
                "is_audio_source": True,
                "is_audio_sink": False,
            },
            "00:1B:66:AE:44:01": {
                "mac": "00:1B:66:AE:44:01",
                "name": "iFi GO blu",
                "connected": True,
                "paired": True,
                "trusted": True,
                "blocked": False,
                "icon": "audio-card",
                "battery": 100,
                "is_audio_source": False,
                "is_audio_sink": True,
            },
        }
        # Pre-register host VIP devices in demo if none configured
        if not self.config.get("vip_macs"):
            self.config.set_vip("78:2B:CB:11:8A:04", True)
            self.config.set_vip("F0:99:B6:72:3C:18", True)
            self.config.update_settings({"preferred_vip_mac": "F0:99:B6:72:3C:18"})
        self.log_event("boot", "Demo hub ready — Jake's iPhone 16 Pro is currently streaming.")

    def adapter_status(self) -> dict[str, Any]:
        return {
            "available": True,
            "powered": True,
            "discoverable": self._discoverable,
            "pairable": self._discoverable,
            "alias": self.config.get("hub_name", "Living Room Hi-Fi"),
            "address": "B8:27:EB:44:91:C0",
            "pairing_remaining": self.pairing_remaining_seconds(),
        }

    def list_devices(self) -> list[BluetoothDevice]:
        with self._lock:
            result: list[BluetoothDevice] = []
            for raw in self._devices.values():
                role = classify_device_role(
                    raw["mac"],
                    raw["name"],
                    raw["icon"],
                    raw["is_audio_source"],
                    raw["is_audio_sink"],
                    self.config,
                )
                result.append(BluetoothDevice(**raw, role=role))
            role_order = {"guest": 0, "vip": 1, "output": 2}
            result.sort(key=lambda d: (not d.connected, role_order.get(d.role, 3), d.name.lower()))
            return result

    def disconnect(self, mac: str) -> bool:
        mac = mac.upper()
        with self._lock:
            dev = self._devices.get(mac)
            if not dev:
                return False
            dev["connected"] = False
            self.log_event("disconnect", f"Disconnected {dev['name']}.")
            return True

    def connect(self, mac: str) -> bool:
        mac = mac.upper()
        with self._lock:
            dev = self._devices.get(mac)
            if not dev or dev["blocked"]:
                return False
            dev["connected"] = True
            self.log_event("connect", f"Connected {dev['name']}.")
            return True

    def block(self, mac: str) -> bool:
        mac = mac.upper()
        with self._lock:
            dev = self._devices.get(mac)
            if not dev:
                return False
            dev["connected"] = False
            dev["blocked"] = True
            self.log_event("block", f"Blocked {dev['name']} from reconnecting.", level="warn")
            return True

    def unblock(self, mac: str) -> bool:
        mac = mac.upper()
        with self._lock:
            dev = self._devices.get(mac)
            if not dev:
                return False
            dev["blocked"] = False
            self.log_event("unblock", f"Unblocked {dev['name']}.")
            return True

    def set_discoverable(self, enabled: bool, timeout_sec: int = 60) -> bool:
        with self._lock:
            self._discoverable = bool(enabled)
            if enabled:
                self._discoverable_until = time.time() + max(15, min(300, int(timeout_sec)))
                self.log_event("pairing", f"Guest pairing window opened for {timeout_sec}s.")
            else:
                self._discoverable_until = 0.0
            return True

    def simulate_guest_hijack(self, mac: str = "DC:56:E7:44:2B:90") -> bool:
        """Demo helper: simulate a guest trying to reconnect to the hub."""
        mac = mac.upper()
        with self._lock:
            dev = self._devices.get(mac)
            if not dev or dev["blocked"]:
                return False
            dev["connected"] = True
            self.log_event("connect", f"{dev['name']} connected to hub.", level="warn")
            return True


def create_bluetooth_controller(config: ConfigStore, demo: bool = False) -> BaseBluetoothController:
    if demo:
        return DemoBluetoothController(config)
    if shutil.which("bluetoothctl"):
        return BlueZController(config)
    import sys
    if sys.platform == "win32":
        from .windows_support import WindowsBluetoothController
        return WindowsBluetoothController(config)
    return DemoBluetoothController(config)
