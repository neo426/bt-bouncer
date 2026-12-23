#!/usr/bin/env python3
"""One-command safe read-only Qualcomm GAIA BLE prober for iFi GO blu (`LE-GO blu`).

Run directly on a Linux PC with Bluetooth (e.g. `The-Construct` or `HP Thomas`):
    python3 scripts/probe-ifi-gaia.py
    python3 scripts/probe-ifi-gaia.py --address 5C:FE:2C:AE:0F:DE --out ifi-gaia-report.json
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from bouncer.gaia import DEFAULT_KNOWN_BLE_MAC, is_bleak_available, run_linux_ble_probe


def main() -> int:
    parser = argparse.ArgumentParser(description="Safe read-only Qualcomm GAIA BLE prober for iFi GO blu")
    parser.add_argument(
        "--address",
        default="",
        help="Optional BLE MAC address (default: auto-detect already-connected LE-GO blu or scan by GAIA service/name)",
    )
    parser.add_argument("--timeout", type=float, default=8.0, help="BLE scan timeout in seconds (default: 8.0)")
    parser.add_argument("--out", default="ifi-gaia-report.json", help="Output JSON report path")
    parser.add_argument("--demo", action="store_true", help="Run with synthetic demo response data")
    args = parser.parse_args()

    if not args.demo and not is_bleak_available():
        print("ERROR: Python `bleak` is required for Linux BLE probing.", file=sys.stderr)
        print("Install it with:  python3 -m pip install --user bleak", file=sys.stderr)
        return 2

    print(f"Looking for iFi GO blu BLE GAIA service ({args.address or 'connected BlueZ or live scan'})...")
    try:
        report = run_linux_ble_probe(address=args.address, scan_timeout=args.timeout, demo=args.demo)
    except Exception as exc:
        print(f"PROBE FAILED: {str(exc) or repr(exc)}", file=sys.stderr)
        return 1

    out_path = Path(args.out).resolve()
    out_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")

    s = report["summary"]
    print("\n=== iFi GO blu BLE GAIA Summary ===")
    print(f"Device:           {report['device_name']} ({report['device_address']})")
    print(f"Protocol:         {s.get('api_version') or s.get('protocol_detected') or 'Unknown'}")
    print(f"Firmware:         {s.get('firmware_version') or s.get('variant') or 'Not exposed'}")
    if s.get("battery_mv") is not None:
        print(f"Battery:          {s['battery_percent']}% ({s['battery_volts']:.3f} V / {s['battery_mv']} mV)")
    else:
        print("Battery:          Not exposed")
    print(f"Replies / OK:     {s.get('responded_count', 0)} / {s.get('supported_count', 0)}")

    if s.get("capabilities"):
        print("\nUnlocked Hardware Controls:")
        for key, cap in s["capabilities"].items():
            print(f"  - {cap['label']} ({key}): {cap['current']}  [setter: {cap.get('setter_hex')}]")

    print("\nDetailed Probe Replies:")
    for item in report["probes"]:
        r = item.get("reply") or {}
        print(
            f"  {item['label']:<28} TX={item['tx_hex']:<14} "
            f"STATUS={str(r.get('status', '—')):<16} DECODED={r.get('decoded') or ''}"
        )

    print(f"\nSaved full JSON report to: {out_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
