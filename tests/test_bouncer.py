"""Automated unit and HTTP integration tests for BT Bouncer."""

from __future__ import annotations

import json
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

import math
import struct
import wave

from bouncer.analyzer import analyze_audio_file, generate_demo_analysis, scan_library_folder
from bouncer.bluetooth import DemoBluetoothController, classify_device_role
from bouncer.config import ConfigStore
from bouncer.eq import (
    compute_recommended_preamp,
    default_eq_state,
    export_apo_text,
    generate_pipewire_filter_conf,
    parse_apo_text,
    stereo_matrix_gains,
)
from bouncer.ifi import _parse_alsa_stream0
from bouncer.server import create_server


class TestMasterAnalyzerAndIfi(unittest.TestCase):
    def test_fake_flac_and_genuine_hires_classification(self) -> None:
        hires = generate_demo_analysis("genuine_hires")
        self.assertEqual(hires["verdict"], "GENUINE_HIRES")
        self.assertGreater(hires["metrics"]["cutoff_hz"], 26000)
        self.assertFalse(hires["metadata"]["padded_24bit"])

        cd = generate_demo_analysis("genuine_cd")
        self.assertEqual(cd["verdict"], "GENUINE_LOSSLESS")
        self.assertGreater(cd["metrics"]["cutoff_hz"], 20800)

        fake320 = generate_demo_analysis("fake_320k")
        self.assertEqual(fake320["verdict"], "FAKE_FLAC_320K")
        self.assertLess(fake320["metrics"]["cutoff_hz"], 20700)

        fake128 = generate_demo_analysis("fake_128k")
        self.assertEqual(fake128["verdict"], "FAKE_FLAC_128K")
        self.assertLess(fake128["metrics"]["cutoff_hz"], 16800)

        upsampled = generate_demo_analysis("upsampled_hires")
        self.assertEqual(upsampled["verdict"], "UPSAMPLED_CD")
        self.assertTrue(upsampled["metadata"]["padded_24bit"])

    def test_real_wav_analysis_and_folder_scan(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            wav_path = Path(tmp) / "fake_128k_test.wav"
            sr = 44100
            n_frames = 4096 * 4
            # Broadband tones stopping strictly at 15.6 kHz (classic 128k MP3 brickwall)
            freqs = [200.0 + i * 500.0 for i in range(31)]  # 200 Hz .. 15200 Hz
            with wave.open(str(wav_path), "wb") as wf:
                wf.setnchannels(1)
                wf.setsampwidth(2)
                wf.setframerate(sr)
                frames = bytearray()
                for n in range(n_frames):
                    val = sum(math.sin(2.0 * math.pi * f * n / sr) for f in freqs) / len(freqs)
                    frames.extend(struct.pack("<h", int(max(-1.0, min(1.0, val * 0.8)) * 32767)))
                wf.writeframes(bytes(frames))

            res = analyze_audio_file(wav_path)
            self.assertEqual(res["verdict"], "FAKE_FLAC_128K")
            self.assertEqual(res["metadata"]["sample_rate"], 44100)

            scan = scan_library_folder(tmp)
            self.assertEqual(scan["total_scanned"], 1)
            self.assertEqual(scan["counts"]["fake"], 1)

    def test_ifi_alsa_stream0_parser_and_stereo_matrix(self) -> None:
        sample_stream0 = (
            "iFi (by AMR) GO blu at usb-0000:00:14.0-2, high speed : USB Audio\n\n"
            "Playback:\n"
            "  Status: Running\n"
            "    Interface = 1\n"
            "    Altset = 1\n"
            "    Momentary freq = 96000 Hz (0xc.0000)\n"
            "  Interface 1\n"
            "    Format: S24_3LE\n"
            "    Channels: 2\n"
        )
        parsed = _parse_alsa_stream0(sample_stream0)
        self.assertTrue(parsed["streaming"])
        self.assertEqual(parsed["sample_rate"], 96000)
        self.assertEqual(parsed["bit_depth"], 24)
        self.assertEqual(parsed["channels"], 2)

        # Stereo matrix neutral vs XSpace wide vs right balance
        self.assertEqual(stereo_matrix_gains({"xspace_enabled": False, "balance": 0}, True), (1.0, 0.0, 1.0, 0.0))
        l_l, l_r, r_r, r_l = stereo_matrix_gains({"xspace_enabled": True, "xspace_width": 1.4, "balance": 0}, True)
        self.assertLess(l_r, 0.0)
        self.assertEqual(l_l, r_r)
        bal = stereo_matrix_gains({"xspace_enabled": False, "balance": 50}, True)
        self.assertAlmostEqual(bal[0], 0.5, places=3)
        self.assertAlmostEqual(bal[2], 1.0, places=3)


class TestEqualizerDSP(unittest.TestCase):
    def test_auto_preamp_and_pipewire_conf_generation(self) -> None:
        eq = default_eq_state()
        eq["mode"] = "graphic"
        eq["graphic_gains"] = [6.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0]
        rec = compute_recommended_preamp(eq)
        self.assertLessEqual(rec, -6.0)
        self.assertGreaterEqual(rec, -6.5)

        conf = generate_pipewire_filter_conf(eq, target_sink="alsa_output.usb-iFi_GO_blu-00.analog-stereo")
        self.assertIn("libpipewire-module-filter-chain", conf)
        self.assertIn('node.name   = "bt_bouncer_eq_sink"', conf)
        self.assertIn('target.object = "alsa_output.usb-iFi_GO_blu-00.analog-stereo"', conf)
        self.assertIn("eq_band_10", conf)

        # When disabled (bypassed), gains must serialize to 0.00
        eq["enabled"] = False
        bypass_conf = generate_pipewire_filter_conf(eq)
        self.assertNotIn('"Gain" = 6.00', bypass_conf)

    def test_apo_parse_and_export_roundtrip(self) -> None:
        sample = (
            "Preamp: -4.2 dB\n"
            "Filter 1: ON LSC Fc 65 Hz Gain 4.0 dB Q 0.71\n"
            "Filter 2: ON PK Fc 135 Hz Gain -2.5 dB Q 2.1\n"
            "Filter 3: OFF HSC Fc 11000 Hz Gain 1.5 dB Q 0.71\n"
        )
        parsed = parse_apo_text(sample)
        self.assertEqual(parsed["preamp"], -4.2)
        self.assertEqual(len(parsed["parametric_bands"]), 10)
        self.assertEqual(parsed["parametric_bands"][0]["type"], "lowshelf")
        self.assertEqual(parsed["parametric_bands"][0]["freq"], 65.0)
        self.assertEqual(parsed["parametric_bands"][1]["gain"], -2.5)
        self.assertFalse(parsed["parametric_bands"][2]["enabled"])

        eq = default_eq_state()
        eq["mode"] = "parametric"
        eq["preamp"] = parsed["preamp"]
        eq["parametric_bands"] = parsed["parametric_bands"]
        exported = export_apo_text(eq)
        self.assertIn("Preamp: -4.2 dB", exported)
        self.assertIn("Filter 1: ON LSC Fc 65.0 Hz Gain 4.0 dB Q 0.71", exported)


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
        self.app.jukebox.stop()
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

    def test_eq_endpoints_graphic_parametric_presets_and_apo(self) -> None:
        # Unauthenticated EQ change must fail
        status, _ = self._req("/api/eq", "POST", {"enabled": False})
        self.assertEqual(status, 401)

        token = self._login()

        # Apply built-in iFi XBass+ preset
        status, res = self._req("/api/eq/preset", "POST", {"preset_id": "ifi-xbass"}, token=token)
        self.assertEqual(status, 200)
        self.assertEqual(res["eq"]["active_preset"], "ifi-xbass")
        self.assertEqual(res["eq"]["mode"], "parametric")
        self.assertEqual(res["eq"]["preamp"], -3.5)

        # Switch to Easy 10-band Graphic EQ and boost 31 Hz with auto-preamp
        status, res = self._req(
            "/api/eq",
            "POST",
            {
                "mode": "graphic",
                "graphic_gains": [4.5, 2.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 1.0, 1.5],
                "auto_preamp": True,
            },
            token=token,
        )
        self.assertEqual(status, 200)
        self.assertEqual(res["eq"]["mode"], "graphic")
        self.assertLessEqual(res["eq"]["preamp"], -4.5)

        # Save & delete a custom preset
        status, saved = self._req("/api/eq/preset/save", "POST", {"name": "KRK Night Jam"}, token=token)
        self.assertEqual(status, 200)
        self.assertEqual(saved["eq"]["active_preset"], "user-krk-night-jam")
        self.assertTrue(any(p["id"] == "user-krk-night-jam" for p in saved["eq"]["presets"]))

        status, deleted = self._req(
            "/api/eq/preset/delete", "POST", {"preset_id": "user-krk-night-jam"}, token=token
        )
        self.assertEqual(status, 200)
        self.assertFalse(any(p["id"] == "user-krk-night-jam" for p in deleted["eq"]["presets"]))

        # Import AutoEQ / APO text
        apo = "Preamp: -3.0 dB\nFilter 1: ON PK Fc 125 Hz Gain -3.2 dB Q 2.0\n"
        status, imp = self._req("/api/eq/import-apo", "POST", {"apo_text": apo}, token=token)
        self.assertEqual(status, 200)
        self.assertEqual(imp["eq"]["mode"], "parametric")
        self.assertEqual(imp["eq"]["parametric_bands"][0]["freq"], 125.0)
        self.assertEqual(imp["eq"]["parametric_bands"][0]["gain"], -3.2)

    def test_sound_enhancements_and_analyzer_http_endpoints(self) -> None:
        token = self._login()

        # Enable Digital XBass+, XSpace Width, and Loudness Contour
        status, res = self._req(
            "/api/eq",
            "POST",
            {
                "enhancements": {
                    "xbass_enabled": True,
                    "xbass_db": 4.5,
                    "xspace_enabled": True,
                    "xspace_width": 1.35,
                    "loudness_enabled": True,
                    "loudness_level": 50,
                    "balance": -10,
                }
            },
            token=token,
        )
        self.assertEqual(status, 200)
        enh = res["eq"]["enhancements"]
        self.assertTrue(enh["xbass_enabled"])
        self.assertEqual(enh["xbass_db"], 4.5)
        self.assertEqual(enh["xspace_width"], 1.35)
        self.assertEqual(enh["balance"], -10)
        self.assertTrue(res["state"]["ifi"]["connected"])

        # Run Master Quality Analyzer demo sample via API
        status, demo_res = self._req("/api/analyzer/demo", "POST", {"sample": "upsampled_hires"}, token=token)
        self.assertEqual(status, 200)
        self.assertEqual(demo_res["analysis"]["verdict"], "UPSAMPLED_CD")
        self.assertTrue(demo_res["analysis"]["metadata"]["padded_24bit"])

        # Test binary WAV upload via /api/analyzer/upload
        with tempfile.TemporaryDirectory() as tmp:
            wav_path = Path(tmp) / "upload_test.wav"
            with wave.open(str(wav_path), "wb") as wf:
                wf.setnchannels(1)
                wf.setsampwidth(2)
                wf.setframerate(44100)
                buf = bytearray()
                for n in range(4096):
                    s = 0.5 * math.sin(2.0 * math.pi * 1000.0 * n / 44100)
                    buf.extend(struct.pack("<h", int(s * 32767)))
                wf.writeframes(bytes(buf))
            raw_bytes = wav_path.read_bytes()

        req = urllib.request.Request(
            f"{self.base_url}/api/analyzer/upload",
            data=raw_bytes,
            headers={
                "Content-Type": "application/octet-stream",
                "X-Bouncer-Token": token,
                "X-Filename": "upload_test.wav",
            },
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=5) as resp:
            self.assertEqual(resp.status, 200)
            up_res = json.loads(resp.read().decode("utf-8"))
            self.assertTrue(up_res["ok"])
            self.assertEqual(up_res["analysis"]["filename"], "upload_test.wav")

    def test_gaia_ble_codec_and_endpoints(self) -> None:
        from bouncer.gaia import battery_mv_to_percent, decode_gaia_packet, encode_gaia_packet

        pkt = encode_gaia_packet(0x000A, 0x0302)
        self.assertEqual(pkt.hex().upper(), "000A0302")

        # Decode battery voltage reply (0x0F64 = 3940 mV -> ~73%)
        batt = decode_gaia_packet(bytes.fromhex("000A8302000F64"), protocol_hint="v2")
        self.assertTrue(batt["ok"])
        self.assertEqual(batt["decoded"]["battery_mv"], 3940)
        self.assertGreater(batt["decoded"]["battery_percent"], 65)
        self.assertEqual(battery_mv_to_percent(3300), 0)
        self.assertEqual(battery_mv_to_percent(4200), 100)

        # Decode firmware ASCII reply
        fw = decode_gaia_packet(bytes.fromhex("000A830400") + b"GOblu-3.05\x00", protocol_hint="v2")
        self.assertTrue(fw["ok"])
        self.assertEqual(fw["decoded"]["firmware_version"], "GOblu-3.05")

        # Decode NOT_SUPPORTED reply
        ns = decode_gaia_packet(bytes.fromhex("000A829001"), protocol_hint="v2")
        self.assertFalse(ns["ok"])
        self.assertEqual(ns["status"], "NOT_SUPPORTED")

        # Decode GAIA v3 response (Core feature 0x00, resp pdu_type=2 -> 0x0100, api 3.1)
        v3 = decode_gaia_packet(bytes.fromhex("001D01000301"), protocol_hint="v3")
        self.assertTrue(v3["ok"])
        self.assertEqual(v3["decoded"]["api_version"], "3.1")

        # HTTP endpoints in demo mode
        token = self._login()
        status, probe_res = self._req("/api/ifi/gaia/probe", "POST", {}, token=token)
        self.assertEqual(status, 200)
        self.assertTrue(probe_res["ok"])
        self.assertEqual(probe_res["report"]["summary"]["battery_mv"], 3940)
        self.assertIsNotNone(probe_res["state"]["ifi"]["gaia_report"])

        status, get_res = self._req("/api/ifi/gaia/report", "GET", token=token)
        self.assertEqual(status, 200)
        self.assertEqual(get_res["report"]["summary"]["battery_mv"], 3940)

    def test_windows_equalizer_apo_backend_sync(self) -> None:
        import os
        from bouncer.config import ConfigStore
        from bouncer.eq import EqualizerEngine

        with tempfile.TemporaryDirectory() as tmp:
            apo_dir = Path(tmp) / "apo"
            apo_dir.mkdir()
            cfg = ConfigStore(Path(tmp) / "config.json")
            prev_env = os.environ.get("BT_BOUNCER_APO_DIR")
            os.environ["BT_BOUNCER_APO_DIR"] = str(apo_dir)
            try:
                engine = EqualizerEngine(cfg, demo=False)
                # Force non-PipeWire path to verify Windows Equalizer APO writer on any OS
                engine._pw_bin = None
                engine._pw_cli = None
                self.assertEqual(engine.backend_mode, "equalizer-apo")
                engine.update(
                    {
                        "enabled": True,
                        "mode": "graphic",
                        "preamp": -3.0,
                        "graphic_gains": [3.0, 2.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 1.0, 1.5],
                        "enhancements": {"xbass_enabled": True, "xbass_db": 4.0, "xspace_enabled": True, "xspace_width": 1.3},
                    }
                )
                dsp_txt = (apo_dir / "bt-bouncer-dsp.txt").read_text(encoding="utf-8")
                self.assertIn("Preamp: -3.0 dB", dsp_txt)
                self.assertIn("Copy: L=", dsp_txt)
                self.assertIn("Fc 62.0 Hz Gain 4.00 dB", dsp_txt)
                conf_txt = (apo_dir / "config.txt").read_text(encoding="utf-8")
                self.assertIn("Include: bt-bouncer-dsp.txt", conf_txt)

                # Bypass should write flat bypass comment
                engine.update({"enabled": False})
                bypass_txt = (apo_dir / "bt-bouncer-dsp.txt").read_text(encoding="utf-8")
                self.assertIn("DSP Bypassed", bypass_txt)
            finally:
                if prev_env is None:
                    os.environ.pop("BT_BOUNCER_APO_DIR", None)
                else:
                    os.environ["BT_BOUNCER_APO_DIR"] = prev_env

    def test_latverian_jukebox_guest_kiosk_and_party_mode(self) -> None:
        # Guest can search library & queue songs WITHOUT Host PIN
        status, lib = self._req("/api/jukebox/library?limit=20")
        self.assertEqual(status, 200)
        tracks = lib["tracks"]
        self.assertGreaterEqual(len(tracks), 6)

        # Queue 3 for Rob, 2 for Sarah, 2 for Mike -> first plays immediately (Rob #1),
        # remaining upcoming must interleave: Rob #2 -> Sarah #1 -> Sarah #2 -> Mike #1 -> Mike #2 -> Rob #3
        for idx, user in [(0, "Rob"), (1, "Rob"), (2, "Rob"), (3, "Sarah"), (4, "Sarah"), (5, "Mike"), (6, "Mike")]:
            st, _ = self._req("/api/jukebox/queue", "POST", {"track_id": tracks[idx]["track_id"], "requester": user})
            self.assertEqual(st, 200)

        st, jb = self._req("/api/jukebox/state")
        self.assertEqual(st, 200)
        self.assertEqual(jb["now_playing"]["requester"], "Rob")
        upcoming_users = [i["requester"] for i in jb["queue"]]
        self.assertEqual(upcoming_users, ["Rob", "Sarah", "Sarah", "Mike", "Mike", "Rob"])

        # Guest cannot use Host skip or Party Mode (401 Unauthorized)
        st, _ = self._req("/api/jukebox/host/skip", "POST", {})
        self.assertEqual(st, 401)
        st, _ = self._req("/api/jukebox/host/party-mode", "POST", {})
        self.assertEqual(st, 401)

        # Guest submits missing track request
        st, req_res = self._req(
            "/api/jukebox/request-missing",
            "POST",
            {"requester": "Sarah", "query": "Black Sabbath - War Pigs"},
        )
        self.assertEqual(st, 200)
        self.assertEqual(req_res["request"]["status"], "pending")

        # Host unlocks and engages Latverian Party Mode + demo drops requested file
        token = self._login()
        st, pm = self._req("/api/jukebox/host/party-mode", "POST", {}, token=token)
        self.assertEqual(st, 200)
        self.assertTrue(pm["state"]["settings"]["host_lock"])
        self.assertFalse(pm["state"]["jukebox"]["settings"]["guest_queue_frozen"])

        st, drop = self._req(
            "/api/jukebox/host/demo-drop",
            "POST",
            {"artist": "Black Sabbath", "title": "War Pigs"},
            token=token,
        )
        self.assertEqual(st, 200)
        self.assertEqual(drop["state"]["jukebox"]["missing_requests"][0]["status"], "queued")

    def test_deep_nested_music_scan_and_youtube_stream_queue(self) -> None:
        from bouncer.config import ConfigStore
        from bouncer.jukebox import JukeboxManager, extract_youtube_video_id

        self.assertEqual(extract_youtube_video_id("https://music.youtube.com/watch?v=dQw4w9WgXcQ&list=RD123"), "dQw4w9WgXcQ")
        self.assertEqual(extract_youtube_video_id("https://youtu.be/abcDEF12345"), "abcDEF12345")
        self.assertIsNone(extract_youtube_video_id("not-a-youtube-url"))

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            music = root / "Music"
            deep = music / "Music" / "OldBackup" / "Music" / "Metallica" / "Master of Puppets"
            deep.mkdir(parents=True)
            (deep / "01 - Battery.mp3").write_bytes(b"fake-mp3-data")
            (deep / "02 - Orion.wma").write_bytes(b"fake-wma-data")

            ext_folder = root / "ExternalVault" / "Tool" / "Lateralus"
            ext_folder.mkdir(parents=True)
            (ext_folder / "01 - The Grudge.ape").write_bytes(b"fake-ape-data")
            (music / "LinkedVault").symlink_to(root / "ExternalVault")

            cfg = ConfigStore(root / "config.json")
            jb = JukeboxManager(cfg, demo=False)
            jb.update_settings({"music_dir": str(music)})
            res = jb.scan_library()
            self.assertEqual(res["total"], 3)
            stats = jb._library_stats()
            self.assertGreaterEqual(stats["max_depth"], 4)
            self.assertGreaterEqual(stats["folders_scanned"], 5)

            # Verify fallback skips generic "Music" folders and picks real artist/album
            s = jb.search(query="battery", limit=0)
            self.assertEqual(len(s["tracks"]), 1)
            self.assertEqual(s["tracks"][0]["artist"], "Metallica")
            self.assertEqual(s["tracks"][0]["album"], "Master of Puppets")

        # Test HTTP YouTube stream queueing + round-robin advance via /api/jukebox/youtube-ended
        st, yt_res = self._req(
            "/api/jukebox/queue-youtube",
            "POST",
            {"url": "https://music.youtube.com/watch?v=dQw4w9WgXcQ", "requester": "Rob", "title": "Test YT Track"},
        )
        self.assertEqual(st, 200)
        self.assertEqual(yt_res["item"]["track"]["youtube_id"], "dQw4w9WgXcQ")
        self.assertEqual(yt_res["jukebox"]["now_playing"]["track"]["quality_badge"], "YT STREAM")

        # Localhost YouTube IFrame ended callback advances cleanly
        qid = yt_res["jukebox"]["now_playing"]["queue_id"]
        st, end_res = self._req("/api/jukebox/youtube-ended", "POST", {"queue_id": qid})
        self.assertEqual(st, 200)
        self.assertTrue(end_res["advanced"])

        # Built-in YouTube Music search endpoint & HTML parser (zero-paste 1-tap flow)
        from bouncer.jukebox import parse_yt_initial_data

        sample_html = (
            '<script>var ytInitialData = {"contents":{"videoRenderer":'
            '{"videoId":"dQw4w9WgXcQ","title":{"runs":[{"text":"Comfortably Numb"}]},'
            '"ownerText":{"runs":[{"text":"Pink Floyd - Topic"}]},'
            '"lengthText":{"simpleText":"6:22"}}}};</script>'
        )
        parsed_yt = parse_yt_initial_data(sample_html)
        self.assertEqual(len(parsed_yt), 1)
        self.assertEqual(parsed_yt[0]["video_id"], "dQw4w9WgXcQ")
        self.assertEqual(parsed_yt[0]["duration_sec"], 382.0)

        st, yt_search = self._req("/api/jukebox/youtube-search?q=Comfortably+Numb")
        self.assertEqual(st, 200)
        self.assertTrue(yt_search["ok"])
        self.assertGreaterEqual(len(yt_search["tracks"]), 1)

        # Host Firefox YouTube Music launcher endpoint
        st, _ = self._req("/api/jukebox/host/open-firefox", "POST", {"query": "Tool Pneuma"})
        self.assertEqual(st, 401)
        token = self._login()
        st, ff_res = self._req("/api/jukebox/host/open-firefox", "POST", {"query": "Tool Pneuma"}, token=token)
        self.assertEqual(st, 200)
        self.assertEqual(ff_res["browser"], "firefox")
        self.assertIn("music.youtube.com/search?q=Tool%20Pneuma", ff_res["url"])

    def test_karaoke_lyrics_lrc_parser_and_endpoint(self) -> None:
        from bouncer.lyrics import LyricsResolver, clean_track_meta, parse_lrc

        # Multi-timestamp & millisecond LRC parsing
        lines = parse_lrc("[00:05.50] First line\n[00:12.250][01:02.00] Chorus line\n")
        self.assertEqual(len(lines), 3)
        self.assertEqual(lines[0], {"time": 5.5, "text": "First line"})
        self.assertEqual(lines[1], {"time": 12.25, "text": "Chorus line"})
        self.assertEqual(lines[2], {"time": 62.0, "text": "Chorus line"})

        # Noisy YouTube & local filename cleanup
        t, a, al = clean_track_meta("01 - LL Cool J - I'm Bad (Official Audio) [HD]", "johnniewalker23", "YouTube Music Stream")
        self.assertEqual(t, "I'm Bad")
        self.assertEqual(a, "LL Cool J")
        self.assertEqual(al, "")

        # Sidecar .lrc file resolution
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            mp3 = root / "01 - Track.mp3"
            lrc = root / "01 - Track.lrc"
            mp3.write_bytes(b"fake-audio")
            lrc.write_text("[00:02.00] Local sidecar line\n[00:08.50] Second line\n", encoding="utf-8")
            resolver = LyricsResolver(root / "lyrics.db", demo=False)
            res = resolver.resolve(track_id="t1", path=str(mp3), title="Track", artist="Artist")
            self.assertEqual(res["source"], "lrc_file")
            self.assertTrue(res["synced"])
            self.assertEqual(len(res["lines"]), 2)

        # HTTP endpoint /api/jukebox/lyrics on running server
        st, lyr = self._req("/api/jukebox/lyrics")
        self.assertEqual(st, 200)
        self.assertTrue(lyr["ok"])


if __name__ == "__main__":
    unittest.main()
