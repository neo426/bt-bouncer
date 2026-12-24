#!/usr/bin/env python3
"""CLI entry point for BT Bouncer."""

from __future__ import annotations

import argparse
import signal
import sys
import threading
from pathlib import Path

from bouncer.server import create_server, get_lan_ip


def main() -> int:
    parser = argparse.ArgumentParser(
        description="BT Bouncer — Take back your home Bluetooth speaker & Hi-Fi rig over Wi-Fi."
    )
    parser.add_argument("--host", default="0.0.0.0", help="Bind address (default: 0.0.0.0 for home Wi-Fi)")
    parser.add_argument("--port", type=int, default=8765, help="HTTP port (default: 8765)")
    parser.add_argument("--pin", default=None, help="Set or reset the Host PIN on startup")
    parser.add_argument("--config", default=None, help="Custom path to config.json")
    parser.add_argument(
        "--demo",
        action="store_true",
        help="Run with simulated Bluetooth devices and iFi GO blu DAC for preview/testing",
    )
    args = parser.parse_args()

    httpd, app, new_pin = create_server(
        host=args.host,
        port=args.port,
        config_path=Path(args.config) if args.config else None,
        explicit_pin=args.pin,
        demo=args.demo,
    )

    lan_ip = get_lan_ip()
    mode_label = "DEMO SIMULATION" if args.demo else f"LIVE LINUX (BT: {app.bt.mode}, Audio: {app.audio.mode})"

    print("\n╔════════════════════════════════════════════════════════════╗")
    print("║                   BT BOUNCER — HI-FI HUB                  ║")
    print("╚════════════════════════════════════════════════════════════╝")
    print(f"  Mode       : {mode_label}")
    print(f"  EQ DSP     : {app.eq.backend_mode} ({app.eq.get_state()['mode']} mode)")
    print(f"  Local URL  : http://127.0.0.1:{args.port}")
    print(f"  Wi-Fi URL  : http://{lan_ip}:{args.port}   (Host PIN Console)")
    print(f"  Jukebox    : http://{lan_ip}:{args.port}/jukebox   (Guest TouchTunes Kiosk — no PIN)")
    print(f"  Config     : {app.config.path}")
    if new_pin:
        print(f"  Host PIN   : {new_pin}   (keep private from guests on your Wi-Fi!)")
    else:
        print("  Host PIN   : [already configured — use --pin XXXX to reset]")
    print("\n  Press Ctrl+C to stop.\n", flush=True)

    shutting_down = False

    def _handle_signal(_signum: int, _frame: object) -> None:
        nonlocal shutting_down
        if shutting_down:
            return
        shutting_down = True
        print("\nShutting down BT Bouncer...", flush=True)
        # httpd.shutdown() must be called from a separate thread so it doesn't
        # deadlock serve_forever() on the main thread.
        threading.Thread(target=httpd.shutdown, daemon=True).start()

    signal.signal(signal.SIGINT, _handle_signal)
    signal.signal(signal.SIGTERM, _handle_signal)

    try:
        httpd.serve_forever()
    finally:
        app.jukebox.stop()
        app.bt.stop_watchdog()
        app.eq.stop_dsp()
        httpd.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
