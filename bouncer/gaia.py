"""Qualcomm/CSR GAIA BLE protocol codec & safe read-only auto-prober for iFi GO blu.

Captured from user's iFi GO blu (`LE-GO blu`, BLE MAC `5C:FE:2C:AE:0F:DE`):
- Service UUID:        00001100-d102-11e1-9b23-00025b00a5a5
- Command (WRITE):     00001101-d102-11e1-9b23-00025b00a5a5
- Response (NOTIFY):   00001102-d102-11e1-9b23-00025b00a5a5
- Data Endpoint:       00001103-d102-11e1-9b23-00025b00a5a5  (NEVER written to — OTA/RWCP)

This module is pure Python stdlib for packet framing/decoding, with an optional
`bleak` runner when installed on the Linux host for server-side BLE probing.
"""

from __future__ import annotations

import asyncio
import importlib.util
import re
import subprocess
import time
from dataclasses import dataclass
from typing import Any

GAIA_SERVICE_UUID = "00001100-d102-11e1-9b23-00025b00a5a5"
GAIA_COMMAND_UUID = "00001101-d102-11e1-9b23-00025b00a5a5"
GAIA_RESPONSE_UUID = "00001102-d102-11e1-9b23-00025b00a5a5"
GAIA_DATA_UUID = "00001103-d102-11e1-9b23-00025b00a5a5"

DEFAULT_BLE_NAME_HINTS = ("le-go blu", "go blu", "ifi")
DEFAULT_KNOWN_BLE_MAC = "5C:FE:2C:AE:0F:DE"

VENDOR_CSR_GAIA_V2 = 0x000A
VENDOR_QUALCOMM_GAIA_V3 = 0x001D

GAIA_V2_STATUS_NAMES: dict[int, str] = {
    0x00: "SUCCESS",
    0x01: "NOT_SUPPORTED",
    0x02: "NOT_AUTHENTICATED",
    0x03: "INSUFFICIENT_RESOURCES",
    0x04: "AUTHENTICATING",
    0x05: "INVALID_PARAMETER",
    0x06: "INCORRECT_STATE",
    0x07: "IN_PROGRESS",
}

GAIA_V3_ERROR_NAMES: dict[int, str] = {
    0x00: "FEATURE_NOT_SUPPORTED",
    0x01: "COMMAND_NOT_SUPPORTED",
    0x02: "NOT_AUTHENTICATED",
    0x03: "INSUFFICIENT_RESOURCES",
    0x04: "AUTHENTICATING",
    0x05: "INVALID_PARAMETER",
    0x06: "INCORRECT_STATE",
    0x07: "IN_PROGRESS",
}

GAIA_V3_FEATURES: dict[int, str] = {
    0x00: "Core",
    0x01: "Earbud",
    0x02: "ANC (Legacy)",
    0x03: "Voice UI",
    0x04: "Music Processing (EQ)",
    0x05: "Upgrade (OTA)",
    0x06: "Debug",
    0x07: "Audio Curation (ANC/Ambient)",
    0x08: "Earbud Fit",
    0x09: "Handset Service",
    0x0A: "Statistics",
    0x0B: "Battery",
}


@dataclass(frozen=True)
class GaiaProbeSpec:
    """Definition of a single safe, read-only GAIA probe command."""

    key: str
    label: str
    protocol: str  # "v2" or "v3"
    vendor_id: int
    command_id: int
    payload: bytes = b""
    setter_command_id: int | None = None


# Strictly read-only GET commands — never sends OTA, factory reset, or destructive writes.
SAFE_READ_ONLY_PROBES: tuple[GaiaProbeSpec, ...] = (
    # GAIA v2 (CSR / Qualcomm Vendor 0x000A)
    GaiaProbeSpec("v2_api_version", "GAIA v2 API Version", "v2", VENDOR_CSR_GAIA_V2, 0x0300),
    GaiaProbeSpec("v2_battery_mv", "Battery Voltage", "v2", VENDOR_CSR_GAIA_V2, 0x0302),
    GaiaProbeSpec("v2_app_version", "Firmware Version", "v2", VENDOR_CSR_GAIA_V2, 0x0304),
    GaiaProbeSpec("v2_rssi", "BLE/BT Signal RSSI", "v2", VENDOR_CSR_GAIA_V2, 0x0301),
    GaiaProbeSpec("v2_module_id", "Qualcomm Module ID", "v2", VENDOR_CSR_GAIA_V2, 0x0303),
    GaiaProbeSpec("v2_led_control", "Hardware LED Control", "v2", VENDOR_CSR_GAIA_V2, 0x0280, setter_command_id=0x0200),
    GaiaProbeSpec("v2_tone_control", "Voice / Tone Prompts", "v2", VENDOR_CSR_GAIA_V2, 0x0282, setter_command_id=0x0202),
    GaiaProbeSpec("v2_default_volume", "Default Volume Levels", "v2", VENDOR_CSR_GAIA_V2, 0x0284),
    GaiaProbeSpec("v2_bass_boost", "Onboard Bass Boost", "v2", VENDOR_CSR_GAIA_V2, 0x0290, setter_command_id=0x0210),
    GaiaProbeSpec("v2_3d_enhance", "Onboard 3D / XSpace", "v2", VENDOR_CSR_GAIA_V2, 0x0291, setter_command_id=0x0211),
    GaiaProbeSpec("v2_eq_preset", "Onboard EQ Preset", "v2", VENDOR_CSR_GAIA_V2, 0x0292, setter_command_id=0x0212),
    GaiaProbeSpec("v2_user_eq", "Onboard User EQ Switch", "v2", VENDOR_CSR_GAIA_V2, 0x0293, setter_command_id=0x0213),
    GaiaProbeSpec("v2_user_eq_param", "Onboard User PEQ Bank", "v2", VENDOR_CSR_GAIA_V2, 0x029A, payload=b"\x01\x00"),
    GaiaProbeSpec("v2_audio_source", "Active Audio Source", "v2", VENDOR_CSR_GAIA_V2, 0x029F),
    # GAIA v3 (Qualcomm Vendor 0x001D) — feature<<9 | pdu_type(0)<<7 | specific_id
    GaiaProbeSpec("v3_api_version", "GAIA v3 API Version", "v3", VENDOR_QUALCOMM_GAIA_V3, 0x0000),
    GaiaProbeSpec("v3_features", "GAIA v3 Supported Features", "v3", VENDOR_QUALCOMM_GAIA_V3, 0x0001),
    GaiaProbeSpec("v3_variant", "Hardware Variant Name", "v3", VENDOR_QUALCOMM_GAIA_V3, 0x0004),
    GaiaProbeSpec("v3_app_version", "GAIA v3 Firmware Version", "v3", VENDOR_QUALCOMM_GAIA_V3, 0x0005),
    GaiaProbeSpec("v3_eq_state", "GAIA v3 EQ State", "v3", VENDOR_QUALCOMM_GAIA_V3, 0x0800),
    GaiaProbeSpec("v3_eq_presets", "GAIA v3 EQ Presets", "v3", VENDOR_QUALCOMM_GAIA_V3, 0x0801),
    GaiaProbeSpec("v3_eq_bands", "GAIA v3 User EQ Bands", "v3", VENDOR_QUALCOMM_GAIA_V3, 0x0804),
    GaiaProbeSpec("v3_batteries", "GAIA v3 Battery List", "v3", VENDOR_QUALCOMM_GAIA_V3, 0x1600),
)


def encode_gaia_packet(vendor_id: int, command_id: int, payload: bytes = b"") -> bytes:
    """Encode a BLE GATT GAIA packet (4-byte big-endian header + payload)."""
    return (
        int(vendor_id & 0xFFFF).to_bytes(2, "big")
        + int(command_id & 0xFFFF).to_bytes(2, "big")
        + bytes(payload)
    )


def battery_mv_to_percent(mv: int) -> int:
    """Estimate single-cell Li-Po percentage from millivolts (3300 mV -> 4200 mV)."""
    curve = (
        (3300, 0),
        (3550, 5),
        (3650, 15),
        (3740, 30),
        (3820, 50),
        (3920, 70),
        (4030, 85),
        (4130, 96),
        (4180, 100),
    )
    if mv <= curve[0][0]:
        return 0
    if mv >= curve[-1][0]:
        return 100
    for (v0, p0), (v1, p1) in zip(curve, curve[1:]):
        if v0 <= mv <= v1:
            frac = (mv - v0) / max(1, v1 - v0)
            return int(round(p0 + frac * (p1 - p0)))
    return 50


def decode_gaia_packet(raw: bytes | bytearray | memoryview, protocol_hint: str = "auto") -> dict[str, Any]:
    """Decode an incoming BLE GATT GAIA notification packet into structured data."""
    data = bytes(raw)
    hex_str = data.hex().upper()
    if len(data) < 4:
        return {
            "valid": False,
            "raw_hex": hex_str,
            "error": "Packet shorter than 4-byte GAIA header",
        }

    vendor_id = int.from_bytes(data[0:2], "big")
    command_id = int.from_bytes(data[2:4], "big")
    payload = data[4:]

    is_v3 = protocol_hint == "v3" or (protocol_hint == "auto" and vendor_id == VENDOR_QUALCOMM_GAIA_V3)

    if is_v3:
        feature_id = (command_id >> 9) & 0x7F
        pdu_type = (command_id >> 7) & 0x03  # 0=cmd, 1=notif, 2=resp, 3=err
        specific_id = command_id & 0x7F
        is_error = pdu_type == 3
        status_code = payload[0] if is_error and payload else 0
        status_name = GAIA_V3_ERROR_NAMES.get(status_code, f"ERROR_0x{status_code:02X}") if is_error else "SUCCESS"
        body = payload[1:] if is_error else payload
        return {
            "valid": True,
            "protocol": "v3",
            "vendor_id": vendor_id,
            "vendor_hex": f"0x{vendor_id:04X}",
            "command_id": command_id,
            "command_hex": f"0x{command_id:04X}",
            "feature_id": feature_id,
            "feature_name": GAIA_V3_FEATURES.get(feature_id, f"Feature 0x{feature_id:02X}"),
            "pdu_type": pdu_type,
            "specific_id": specific_id,
            "ok": not is_error and pdu_type == 2,
            "status_code": status_code,
            "status": status_name,
            "payload_hex": body.hex().upper(),
            "raw_hex": hex_str,
            "decoded": _interpret_v3_payload(feature_id, specific_id, body) if not is_error else {},
        }

    # GAIA v2
    is_ack = bool(command_id & 0x8000)
    base_cmd = command_id & 0x7FFF
    status_code = payload[0] if is_ack and payload else None
    status_name = (
        GAIA_V2_STATUS_NAMES.get(status_code, f"STATUS_0x{status_code:02X}")
        if status_code is not None
        else "NO_STATUS"
    )
    body = payload[1:] if is_ack and payload else payload
    ok = bool(is_ack and status_code == 0x00)
    return {
        "valid": True,
        "protocol": "v2",
        "vendor_id": vendor_id,
        "vendor_hex": f"0x{vendor_id:04X}",
        "command_id": command_id,
        "base_command_id": base_cmd,
        "command_hex": f"0x{base_cmd:04X}",
        "is_ack": is_ack,
        "ok": ok,
        "status_code": status_code,
        "status": status_name,
        "payload_hex": body.hex().upper(),
        "raw_hex": hex_str,
        "decoded": _interpret_v2_payload(base_cmd, body) if ok else {},
    }


def _clean_ascii(data: bytes) -> str:
    return data.rstrip(b"\x00").decode("utf-8", errors="replace").strip()


def _interpret_v2_payload(base_cmd: int, body: bytes) -> dict[str, Any]:
    """Interpret well-known GAIA v2 ACK payloads into human-readable telemetry."""
    if base_cmd == 0x0300 and len(body) >= 3:
        return {
            "api_version": f"{body[0]}.{body[1]}.{body[2]}",
            "protocol_version": body[0],
            "major": body[1],
            "minor": body[2],
        }
    if base_cmd == 0x0301 and len(body) >= 1:
        rssi = int.from_bytes(body[0:1], "big", signed=True)
        return {"rssi_dbm": rssi}
    if base_cmd == 0x0302 and len(body) >= 2:
        mv = int.from_bytes(body[0:2], "big")
        return {
            "battery_mv": mv,
            "battery_volts": round(mv / 1000.0, 3),
            "battery_percent": battery_mv_to_percent(mv),
        }
    if base_cmd == 0x0303 and len(body) >= 4:
        mod_id = int.from_bytes(body[0:4], "big")
        design_id = int.from_bytes(body[4:6], "big") if len(body) >= 6 else 0
        return {"module_id": f"0x{mod_id:08X}", "design_id": f"0x{design_id:04X}"}
    if base_cmd == 0x0304:
        return {"firmware_version": _clean_ascii(body)}
    if base_cmd in (0x0280, 0x0282, 0x0290, 0x0291, 0x0293) and len(body) >= 1:
        return {"enabled": bool(body[0]), "value": body[0]}
    if base_cmd == 0x0292 and len(body) >= 1:
        return {"eq_preset": body[0]}
    if base_cmd == 0x0284 and len(body) >= 3:
        return {"tones_vol": body[0], "audio_vol": body[1], "voice_vol": body[2]}
    if base_cmd == 0x029F and len(body) >= 1:
        return {"audio_source_id": body[0]}
    if body:
        return {"bytes": list(body), "text": _clean_ascii(body)}
    return {}


def _interpret_v3_payload(feature_id: int, specific_id: int, body: bytes) -> dict[str, Any]:
    """Interpret well-known GAIA v3 response payloads."""
    if feature_id == 0x00 and specific_id == 0x00 and len(body) >= 2:
        return {"api_version": f"{body[0]}.{body[1]}"}
    if feature_id == 0x00 and specific_id == 0x01 and len(body) >= 1:
        features = []
        # Byte 0 is continuation flag, remaining pairs are (feature_id, version)
        idx = 1 if len(body) % 2 == 1 else 0
        while idx + 1 < len(body):
            fid, fver = body[idx], body[idx + 1]
            features.append({"id": fid, "version": fver, "name": GAIA_V3_FEATURES.get(fid, f"0x{fid:02X}")})
            idx += 2
        return {"supported_features": features}
    if feature_id == 0x00 and specific_id in (0x03, 0x04, 0x05):
        return {"text": _clean_ascii(body)}
    if feature_id == 0x04 and specific_id == 0x00 and len(body) >= 1:
        return {"eq_present": bool(body[0])}
    if feature_id == 0x04 and specific_id == 0x04 and len(body) >= 1:
        return {"user_eq_bands": body[0]}
    if body:
        return {"bytes": list(body)}
    return {}


def summarize_probe_results(
    device_name: str,
    device_address: str,
    results: list[dict[str, Any]],
    source: str = "bleak",
) -> dict[str, Any]:
    """Aggregate raw probe replies into clean telemetry and unlocked hardware capabilities."""
    summary: dict[str, Any] = {
        "firmware_version": None,
        "api_version": None,
        "protocol_detected": None,
        "battery_mv": None,
        "battery_volts": None,
        "battery_percent": None,
        "rssi_dbm": None,
        "module_id": None,
        "variant": None,
        "supported_v3_features": [],
        "capabilities": {},
        "responded_count": 0,
        "supported_count": 0,
    }

    for item in results:
        reply = item.get("reply")
        if not reply or not reply.get("valid"):
            continue
        summary["responded_count"] += 1
        if reply.get("ok"):
            summary["supported_count"] += 1
            if not summary["protocol_detected"]:
                summary["protocol_detected"] = f"GAIA {reply.get('protocol', 'v2')}"

        key = item.get("key", "")
        dec = reply.get("decoded") or {}
        if not reply.get("ok"):
            continue

        if key == "v2_api_version" and dec.get("api_version"):
            summary["api_version"] = f"v2 ({dec['api_version']})"
        elif key == "v3_api_version" and dec.get("api_version"):
            summary["api_version"] = f"v3 ({dec['api_version']})"
        elif key == "v2_app_version" and dec.get("firmware_version"):
            summary["firmware_version"] = dec["firmware_version"]
        elif key == "v3_app_version" and dec.get("text") and not summary["firmware_version"]:
            summary["firmware_version"] = dec["text"]
        elif key == "v3_variant" and dec.get("text"):
            summary["variant"] = dec["text"]
        elif key == "v2_battery_mv" and dec.get("battery_mv") is not None:
            summary["battery_mv"] = dec["battery_mv"]
            summary["battery_volts"] = dec["battery_volts"]
            summary["battery_percent"] = dec["battery_percent"]
        elif key == "v2_rssi" and dec.get("rssi_dbm") is not None:
            summary["rssi_dbm"] = dec["rssi_dbm"]
        elif key == "v2_module_id" and dec.get("module_id"):
            summary["module_id"] = dec["module_id"]
        elif key == "v3_features" and dec.get("supported_features"):
            summary["supported_v3_features"] = dec["supported_features"]
        elif key in ("v2_bass_boost", "v2_3d_enhance", "v2_eq_preset", "v2_user_eq", "v2_led_control", "v2_tone_control"):
            summary["capabilities"][key] = {
                "label": item.get("label", key),
                "setter_hex": f"0x{item['setter_command_id']:04X}" if item.get("setter_command_id") else None,
                "current": dec,
            }

    return {
        "device_name": device_name,
        "device_address": device_address,
        "source": source,
        "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "service_uuid": GAIA_SERVICE_UUID,
        "summary": summary,
        "probes": results,
    }


def is_bleak_available() -> bool:
    """Return True if the optional `bleak` BLE library is installed."""
    return importlib.util.find_spec("bleak") is not None


def _find_connected_bluez_le_device() -> tuple[str, str] | None:
    """Return (mac, name) if `LE-GO blu` is already connected in BlueZ.

    A connected BLE peripheral stops advertising, so BleakScanner won't see it—
    connecting directly to its active BlueZ MAC works immediately.
    """
    try:
        proc = subprocess.run(
            ["bluetoothctl", "devices", "Connected"],
            capture_output=True,
            text=True,
            timeout=3.0,
            check=False,
        )
        if proc.returncode != 0:
            return None
        for line in proc.stdout.splitlines():
            m = re.match(r"Device\s+([0-9A-Fa-f:]{17})\s+(.+)", line.strip())
            if not m:
                continue
            mac, name = m.group(1).upper(), m.group(2).strip()
            name_l = name.lower()
            # Prefer LE-GO blu specifically (Classic "GO blu" does not expose GATT GAIA)
            if "le-go" in name_l or ("le" in name_l and "go blu" in name_l):
                return mac, name
    except (OSError, subprocess.TimeoutExpired):
        return None
    return None


async def _run_bleak_probe_async(
    address: str | None = None,
    scan_timeout: float = 8.0,
    reply_timeout: float = 1.2,
) -> dict[str, Any]:
    """Connect to LE-GO blu using bleak and execute the safe read-only GAIA sweep."""
    from bleak import BleakClient, BleakScanner  # type: ignore[import-not-found]

    target_ref: Any = None
    device_name = "LE-GO blu"
    device_addr = (address or "").strip()

    # 1. Check already-connected BlueZ BLE devices FIRST (connected BLE stops advertising)
    connected = _find_connected_bluez_le_device()
    if connected:
        device_addr, device_name = connected
        target_ref = device_addr

    # 2. If not already connected, scan by name / GAIA service UUID (handles rotating RPA MACs)
    if target_ref is None:
        discovered = await BleakScanner.discover(timeout=scan_timeout, return_adv=True)
        for dev, adv in discovered.values():
            name_l = (dev.name or adv.local_name or "").lower()
            uuids = [u.lower() for u in (adv.service_uuids or [])]
            if (
                GAIA_SERVICE_UUID in uuids
                or any(h in name_l for h in DEFAULT_BLE_NAME_HINTS)
                or (device_addr and dev.address.upper() == device_addr.upper())
            ):
                target_ref = dev
                device_name = dev.name or adv.local_name or "LE-GO blu"
                device_addr = dev.address
                break

    if target_ref is None:
        raise RuntimeError(
            "Could not find 'LE-GO blu' over BLE (neither already connected in BlueZ nor advertising). "
            "Make sure the iFi GO blu is powered on, nearby, and not locked by another phone's BLE link."
        )

    results: list[dict[str, Any]] = []
    pending_queue: asyncio.Queue[bytes] = asyncio.Queue()

    def _on_notify(_sender: Any, data: bytearray) -> None:
        pending_queue.put_nowait(bytes(data))

    async with BleakClient(target_ref, timeout=12.0) as client:
        # Verify GAIA service is exposed
        try:
            await client.start_notify(GAIA_RESPONSE_UUID, _on_notify)
        except Exception as exc:
            detail = str(exc) or repr(exc)
            if "14" in detail or "unlikely" in detail.lower():
                raise RuntimeError(
                    f"iFi GO blu rejected BLE GAIA notifications ({detail}). "
                    "The original GO blu locks its BLE GAIA port for iFi's OTA firmware updater—use PipeWire DSP EQ & Classic BT/USB-C telemetry instead."
                ) from exc
            raise RuntimeError(f"Failed to subscribe to GAIA responses ({detail})") from exc
        try:
            for spec in SAFE_READ_ONLY_PROBES:
                # Drain any stale notifications
                while not pending_queue.empty():
                    try:
                        pending_queue.get_nowait()
                    except asyncio.QueueEmpty:
                        break

                pkt = encode_gaia_packet(spec.vendor_id, spec.command_id, spec.payload)
                entry: dict[str, Any] = {
                    "key": spec.key,
                    "label": spec.label,
                    "protocol": spec.protocol,
                    "tx_hex": pkt.hex().upper(),
                    "setter_command_id": spec.setter_command_id,
                    "reply": None,
                }
                try:
                    await client.write_gatt_char(GAIA_COMMAND_UUID, pkt, response=True)
                    raw_reply = await asyncio.wait_for(pending_queue.get(), timeout=reply_timeout)
                    entry["reply"] = decode_gaia_packet(raw_reply, protocol_hint=spec.protocol)
                except asyncio.TimeoutError:
                    entry["reply"] = {"valid": False, "status": "TIMEOUT", "ok": False}
                except Exception as exc:
                    entry["reply"] = {"valid": False, "status": f"ERROR: {exc}", "ok": False}
                results.append(entry)
                await asyncio.sleep(0.06)
        finally:
            try:
                await client.stop_notify(GAIA_RESPONSE_UUID)
            except Exception:
                pass

    return summarize_probe_results(
        device_name=device_name,
        device_address=device_addr,
        results=results,
        source="linux-bleak",
    )


def run_linux_ble_probe(
    address: str | None = None,
    scan_timeout: float = 8.0,
    demo: bool = False,
) -> dict[str, Any]:
    """Run a safe read-only BLE GAIA probe on Linux (or return a realistic demo report)."""
    if demo:
        demo_results = [
            {
                "key": "v2_api_version",
                "label": "GAIA v2 API Version",
                "protocol": "v2",
                "tx_hex": "000A0300",
                "setter_command_id": None,
                "reply": decode_gaia_packet(bytes.fromhex("000A830000010200"), protocol_hint="v2"),
            },
            {
                "key": "v2_battery_mv",
                "label": "Battery Voltage",
                "protocol": "v2",
                "tx_hex": "000A0302",
                "setter_command_id": None,
                "reply": decode_gaia_packet(bytes.fromhex("000A8302000F64"), protocol_hint="v2"),
            },
            {
                "key": "v2_app_version",
                "label": "Firmware Version",
                "protocol": "v2",
                "tx_hex": "000A0304",
                "setter_command_id": None,
                "reply": decode_gaia_packet(
                    bytes.fromhex("000A830400") + b"iFi GO blu v3.05 (Demo)",
                    protocol_hint="v2",
                ),
            },
            {
                "key": "v2_bass_boost",
                "label": "Onboard Bass Boost",
                "protocol": "v2",
                "tx_hex": "000A0290",
                "setter_command_id": 0x0210,
                "reply": decode_gaia_packet(bytes.fromhex("000A829001"), protocol_hint="v2"),
            },
            {
                "key": "v2_user_eq",
                "label": "Onboard User EQ Switch",
                "protocol": "v2",
                "tx_hex": "000A0293",
                "setter_command_id": 0x0213,
                "reply": decode_gaia_packet(bytes.fromhex("000A829301"), protocol_hint="v2"),
            },
        ]
        return summarize_probe_results(
            device_name="LE-GO blu (Demo)",
            device_address=DEFAULT_KNOWN_BLE_MAC,
            results=demo_results,
            source="demo",
        )

    if not is_bleak_available():
        raise RuntimeError(
            "Python `bleak` is not installed on this Linux host. "
            "Use the one-click Web Bluetooth button in Chrome/Chromium, or install bleak with: pip install bleak"
        )

    return asyncio.run(_run_bleak_probe_async(address=address, scan_timeout=scan_timeout))
