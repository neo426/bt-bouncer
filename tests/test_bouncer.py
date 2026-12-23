"""Automated unit and HTTP integration tests for BT Bouncer."""

from __future__ import annotations

import json
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

from bouncer.bluetooth import DemoBluetoothController, classify_device_role
from bouncer.config import ConfigStore
from bouncer.server import create_server


class TestConfigAndRoles(unittest.TestCase):
    def test_pin_hashing_and_verification(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = ConfigStore(Path(tmp) / "config.json")
            generated = cfg.ensure_pin()
            self.assertIsNotNone(generated)
            self.assertTrue(cfg.check_pin(generated or ""))
            self.assertFalse(cfg.check_pin("000000"))

            cfg.set_pin("9876")
            self.assertTrue(cfg.check_pin("9876"))
            self.assertFalse(cfg.check_pin(generated or ""))

            # Reload from disk and verify persistence
            cfg2 = ConfigStore(Path(tmp) / "config.json")
            self.assertTrue(cfg2.check_pin("9876"))

    def test_role_classification_protects_ifi_and_vip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = ConfigStore(Path(tmp) / "config.json")
            cfg.set_vip("78:2B:CB:11:8A:04", True)

            # iFi GO blu (audio sink) must automatically be classified as output
            self.assertEqual(
                classify_device_role("00:1B:66:AE:44:01", "iFi GO blu", "audio-card", False, True, cfg),
                "output",
            )
            # HiBy R4 marked as VIP
            self.assertEqual(
                classify_device_role("78:2B:CB:11:8A:04", "HiBy R4 DAP", "multimedia-player", True, False, cfg),
                "vip",
            )
            # Random guest phone
            self.assertEqual(
                classify_device_role("AA:BB:CC:DD:EE:FF", "Guest iPhone", "phone", True, False, cfg),
                "guest",
            )


class TestBouncerHTTPAPI(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.cfg_path = Path(self._tmp.name) / "config.json"
        self.httpd, self.app, self.pin = create_server(
            host="127.0.0.1",
            port=0,
            config_path=self.cfg_path,
            explicit_pin="2468",
            demo=True,
        )
        self.port = self.httpd.server_address[1]
        self.base_url = f"http://127.0.0.1:{self.port}"
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self) -> None:
        self.app.bt.stop_watchdog()
        self.httpd.shutdown()
        self.httpd.server_close()
        self._tmp.cleanup()

    def _req(
        self,
        path: str,
        method: str = "GET",
        body: dict | None = None,
        token: str | None = None,
    ) -> tuple[int, dict]:
        headers = {"Content-Type": "application/json"}
        if token:
            headers["X-Bouncer-Token"] = token
        data = json.dumps(body).encode("utf-8") if body is not None else None
        req = urllib.request.Request(f"{self.base_url}{path}", data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as err:
            return err.code, json.loads(err.read().decode("utf-8"))

    def _login(self, pin: str = "2468") -> str:
        status, data = self._req("/api/auth/login", "POST", {"pin": pin})
        self.assertEqual(status, 200)
        return data["token"]

    def test_auth_blocks_unauthenticated_guests(self) -> None:
        status, _ = self._req("/api/state")
        self.assertEqual(status, 401)

        status, _ = self._req("/api/takeover", "POST", {})
        self.assertEqual(status, 401)

        status, _ = self._req("/api/auth/login", "POST", {"pin": "9999"})
        self.assertEqual(status, 401)

    def test_host_takeover_bumps_guest_and_protects_dac(self) -> None:
        token = self._login()

        # Before takeover: Jake's iPhone (guest) and iFi GO blu (output) are connected
        status, state = self._req("/api/state", token=token)
        self.assertEqual(status, 200)
        by_mac = {d["mac"]: d for d in state["devices"]}
        self.assertTrue(by_mac["A4:C1:38:91:0F:22"]["connected"])
        self.assertEqual(by_mac["00:1B:66:AE:44:01"]["role"], "output")
        self.assertTrue(by_mac["00:1B:66:AE:44:01"]["connected"])

        # Execute Host Takeover
        status, res = self._req("/api/takeover", "POST", {"engage_lock": True}, token=token)
        self.assertEqual(status, 200)
        self.assertEqual(len(res["result"]["kicked"]), 1)
        self.assertEqual(res["result"]["kicked"][0]["mac"], "A4:C1:38:91:0F:22")
        self.assertTrue(res["result"]["host_lock"])
        self.assertTrue(res["result"]["vip_connected"])
        self.assertTrue(res["result"]["media_resumed"])

        # Verify guest is disconnected, iFi GO blu stays connected, VIP host phone connected
        after = {d["mac"]: d for d in res["state"]["devices"]}
        self.assertFalse(after["A4:C1:38:91:0F:22"]["connected"])
        self.assertTrue(after["00:1B:66:AE:44:01"]["connected"])
        self.assertTrue(after["F0:99:B6:72:3C:18"]["connected"])

        # Simulate another guest trying to hijack while Host Lock is ON -> auto-bounced!
        self.assertIsInstance(self.app.bt, DemoBluetoothController)
        status, sim = self._req("/api/demo/simulate-guest", "POST", {"mac": "DC:56:E7:44:2B:90"}, token=token)
        self.assertEqual(status, 200)
        after_sim = {d["mac"]: d for d in sim["state"]["devices"]}
        self.assertFalse(after_sim["DC:56:E7:44:2B:90"]["connected"])

    def test_block_unblock_and_volume_safety_cap(self) -> None:
        token = self._login()

        # Block guest
        status, res = self._req(
            "/api/device/block",
            "POST",
            {"mac": "A4:C1:38:91:0F:22", "blocked": True},
            token=token,
        )
        self.assertEqual(status, 200)
        dev = next(d for d in res["state"]["devices"] if d["mac"] == "A4:C1:38:91:0F:22")
        self.assertTrue(dev["blocked"])
        self.assertFalse(dev["connected"])

        # Set max volume safety cap to 75% and attempt 95%
        self._req("/api/settings", "POST", {"max_volume": 75}, token=token)
        status, vol_res = self._req("/api/audio/volume", "POST", {"volume": 95}, token=token)
        self.assertEqual(status, 200)
        self.assertEqual(vol_res["volume"], 75)


if __name__ == "__main__":
    unittest.main()
