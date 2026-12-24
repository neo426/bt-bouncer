"""Persistent configuration and PIN authentication utilities for BT Bouncer."""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import threading
from pathlib import Path
from typing import Any

DEFAULT_CONFIG_DIR = Path.home() / ".config" / "bt-bouncer"
DEFAULT_CONFIG_PATH = DEFAULT_CONFIG_DIR / "config.json"

PBKDF2_ITERATIONS = 120_000


def hash_pin(pin: str, salt_hex: str | None = None) -> tuple[str, str]:
    """Hash a numeric/alphanumeric PIN using PBKDF2-HMAC-SHA256."""
    salt = bytes.fromhex(salt_hex) if salt_hex else secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac(
        "sha256",
        pin.encode("utf-8"),
        salt,
        PBKDF2_ITERATIONS,
    )
    return salt.hex(), digest.hex()


def verify_pin(pin: str, salt_hex: str, expected_hash_hex: str) -> bool:
    """Verify a PIN against its stored salt and PBKDF2 hash in constant time."""
    if not salt_hex or not expected_hash_hex:
        return False
    _, computed = hash_pin(pin, salt_hex)
    return hmac.compare_digest(computed, expected_hash_hex)


def generate_random_pin(length: int = 6) -> str:
    """Generate a cryptographically random numeric PIN."""
    return "".join(str(secrets.randbelow(10)) for _ in range(length))


class ConfigStore:
    """Thread-safe JSON configuration store for BT Bouncer."""

    def __init__(self, path: Path | str | None = None) -> None:
        self.path = Path(path) if path else DEFAULT_CONFIG_PATH
        self._lock = threading.RLock()
        self._data: dict[str, Any] = self._default_data()
        self.load()

    @staticmethod
    def _default_data() -> dict[str, Any]:
        return {
            "hub_name": "Living Room Hi-Fi",
            "pin_salt": "",
            "pin_hash": "",
            "vip_macs": [],
            "output_macs": [],
            "preferred_vip_mac": "",
            "preferred_sink": "",
            "host_lock": False,
            "block_on_takeover": False,
            "resume_local_on_takeover": True,
            "max_volume": 100,
        }

    def load(self) -> None:
        with self._lock:
            if not self.path.exists():
                self._data = self._default_data()
                return
            try:
                raw = json.loads(self.path.read_text(encoding="utf-8"))
                merged = self._default_data()
                if isinstance(raw, dict):
                    merged.update(raw)
                # Normalize MAC addresses to uppercase
                merged["vip_macs"] = sorted({m.upper() for m in merged.get("vip_macs", []) if m})
                merged["output_macs"] = sorted({m.upper() for m in merged.get("output_macs", []) if m})
                if merged.get("preferred_vip_mac"):
                    merged["preferred_vip_mac"] = merged["preferred_vip_mac"].upper()
                self._data = merged
            except (OSError, json.JSONDecodeError):
                self._data = self._default_data()

    def save(self) -> None:
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp_path = self.path.with_suffix(".tmp")
            tmp_path.write_text(json.dumps(self._data, indent=2) + "\n", encoding="utf-8")
            os.chmod(tmp_path, 0o600)
            tmp_path.replace(self.path)

    def ensure_pin(self, explicit_pin: str | None = None) -> str | None:
        """Ensure a Host PIN exists. Returns the plaintext PIN only if newly set."""
        with self._lock:
            if explicit_pin:
                self.set_pin(explicit_pin)
                return explicit_pin
            if not self._data.get("pin_hash"):
                generated = generate_random_pin(6)
                self.set_pin(generated)
                return generated
            return None

    def set_pin(self, pin: str) -> None:
        pin = pin.strip()
        if len(pin) < 4 or len(pin) > 32:
            raise ValueError("PIN must be between 4 and 32 characters.")
        with self._lock:
            salt_hex, hash_hex = hash_pin(pin)
            self._data["pin_salt"] = salt_hex
            self._data["pin_hash"] = hash_hex
            self.save()

    def check_pin(self, pin: str) -> bool:
        with self._lock:
            return verify_pin(pin.strip(), self._data.get("pin_salt", ""), self._data.get("pin_hash", ""))

    def get(self, key: str, default: Any = None) -> Any:
        with self._lock:
            return self._data.get(key, default)

    def public_settings(self) -> dict[str, Any]:
        """Return safe settings without sensitive PIN hash/salt."""
        with self._lock:
            return {
                "hub_name": self._data["hub_name"],
                "vip_macs": list(self._data["vip_macs"]),
                "output_macs": list(self._data["output_macs"]),
                "preferred_vip_mac": self._data["preferred_vip_mac"],
                "preferred_sink": self._data["preferred_sink"],
                "host_lock": bool(self._data["host_lock"]),
                "block_on_takeover": bool(self._data["block_on_takeover"]),
                "resume_local_on_takeover": bool(self._data["resume_local_on_takeover"]),
                "max_volume": int(self._data["max_volume"]),
            }

    def update_settings(self, updates: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            allowed_bools = ("host_lock", "block_on_takeover", "resume_local_on_takeover")
            for key in allowed_bools:
                if key in updates:
                    self._data[key] = bool(updates[key])

            if "hub_name" in updates and isinstance(updates["hub_name"], str):
                name = updates["hub_name"].strip()[:60]
                if name:
                    self._data["hub_name"] = name

            if "preferred_vip_mac" in updates and isinstance(updates["preferred_vip_mac"], str):
                self._data["preferred_vip_mac"] = updates["preferred_vip_mac"].strip().upper()

            if "preferred_sink" in updates and isinstance(updates["preferred_sink"], str):
                self._data["preferred_sink"] = updates["preferred_sink"].strip()

            if "max_volume" in updates:
                vol = int(updates["max_volume"])
                self._data["max_volume"] = max(20, min(100, vol))

            self.save()
            return self.public_settings()

    def set_vip(self, mac: str, is_vip: bool) -> list[str]:
        mac = mac.strip().upper()
        with self._lock:
            vips = set(self._data["vip_macs"])
            if is_vip:
                vips.add(mac)
            else:
                vips.discard(mac)
                if self._data["preferred_vip_mac"] == mac:
                    self._data["preferred_vip_mac"] = ""
            self._data["vip_macs"] = sorted(vips)
            self.save()
            return list(self._data["vip_macs"])

    def set_output_device(self, mac: str, is_output: bool) -> list[str]:
        mac = mac.strip().upper()
        with self._lock:
            outputs = set(self._data["output_macs"])
            if is_output:
                outputs.add(mac)
            else:
                outputs.discard(mac)
            self._data["output_macs"] = sorted(outputs)
            self.save()
            return list(self._data["output_macs"])

    def set_eq(self, eq_data: dict[str, Any]) -> None:
        with self._lock:
            self._data["eq"] = eq_data
            self.save()

    def set_jukebox(self, jb_data: dict[str, Any]) -> None:
        with self._lock:
            self._data["jukebox"] = jb_data
            self.save()
