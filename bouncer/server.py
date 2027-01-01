"""HTTP API & static web server for BT Bouncer (Python standard library only)."""

from __future__ import annotations

import json
import mimetypes
import secrets
import shutil
import socket
import tempfile
import threading
import time
from collections import defaultdict
from http import HTTPStatus
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse

from .analyzer import analyze_audio_file, generate_demo_analysis, scan_library_folder
from .audio import BaseAudioController, create_audio_controller
from .bluetooth import BaseBluetoothController, DemoBluetoothController, create_bluetooth_controller
from .config import ConfigStore
from .eq import EQ_SINK_NODE_NAME, EqualizerEngine
from .gaia import is_bleak_available, run_linux_ble_probe
from .ifi import get_ifi_status
from .jukebox import JukeboxManager

SESSION_COOKIE = "bt_bouncer_session"
SESSION_TTL_SEC = 60 * 60 * 24 * 7  # 7 days
MAX_LOGIN_ATTEMPTS = 5
LOGIN_WINDOW_SEC = 60.0


def get_lan_ip() -> str:
    """Best-effort detection of the host's local Wi-Fi/LAN IP address."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("192.0.2.1", 80))
            return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"


class BouncerApp:
    """Application container holding state, controllers, and auth sessions."""

    def __init__(
        self,
        config: ConfigStore,
        bt: BaseBluetoothController,
        audio: BaseAudioController,
        eq: EqualizerEngine,
        jukebox: JukeboxManager,
        web_dir: Path,
        port: int = 8765,
        demo: bool = False,
    ) -> None:
        self.config = config
        self.bt = bt
        self.audio = audio
        self.eq = eq
        self.jukebox = jukebox
        self.web_dir = web_dir
        self.port = port
        self.demo = demo
        self.gaia_report: dict[str, Any] | None = None
        self._sessions: dict[str, float] = {}
        self._failed_logins: dict[str, list[float]] = defaultdict(list)
        self._auth_lock = threading.Lock()

    def create_session(self) -> str:
        token = secrets.token_urlsafe(32)
        with self._auth_lock:
            self._sessions[token] = time.time() + SESSION_TTL_SEC
        return token

    def validate_session(self, token: str | None) -> bool:
        if not token:
            return False
        now = time.time()
        with self._auth_lock:
            exp = self._sessions.get(token)
            if not exp:
                return False
            if now > exp:
                self._sessions.pop(token, None)
                return False
            return True

    def revoke_session(self, token: str | None) -> None:
        if not token:
            return
        with self._auth_lock:
            self._sessions.pop(token, None)

    def check_rate_limit(self, client_ip: str) -> bool:
        """Return True if login attempt is allowed, False if rate-limited."""
        now = time.time()
        with self._auth_lock:
            recent = [t for t in self._failed_logins[client_ip] if now - t < LOGIN_WINDOW_SEC]
            self._failed_logins[client_ip] = recent
            return len(recent) < MAX_LOGIN_ATTEMPTS

    def record_failed_login(self, client_ip: str) -> None:
        with self._auth_lock:
            self._failed_logins[client_ip].append(time.time())

    def clear_failed_logins(self, client_ip: str) -> None:
        with self._auth_lock:
            self._failed_logins.pop(client_ip, None)

    def host_takeover(
        self,
        engage_lock: bool = True,
        block_guests: bool | None = None,
        connect_vip: bool = True,
        resume_local: bool | None = None,
    ) -> dict[str, Any]:
        """Execute full Host Takeover sequence."""
        settings = self.config.public_settings()
        should_block = settings["block_on_takeover"] if block_guests is None else bool(block_guests)
        should_resume = settings["resume_local_on_takeover"] if resume_local is None else bool(resume_local)

        # 1. Close guest pairing window immediately
        self.bt.set_discoverable(False)

        # 2. Bump (and optionally block) all connected guests
        kicked = self.bt.bump_all_guests(block=should_block)

        # 3. Engage Host Lock watchdog so guests cannot auto-reconnect
        if engage_lock:
            self.config.update_settings({"host_lock": True})

        # 4. Route audio back to preferred DAC (e.g. iFi GO blu) and unmute
        preferred_sink = settings.get("preferred_sink")
        if preferred_sink:
            self.audio.set_default_sink(preferred_sink)
        self.audio.set_mute(False)

        # 5. Reconnect preferred VIP Bluetooth device if configured
        vip_connected = False
        vip_mac = settings.get("preferred_vip_mac")
        if connect_vip and vip_mac:
            vip_connected = self.bt.connect(vip_mac)

        # 6. Resume local Linux host media player if enabled
        media_resumed = False
        if should_resume:
            res = self.audio.media_control("play")
            media_resumed = bool(res.get("ok"))

        self.bt.log_event(
            "takeover",
            f"HOST TAKEOVER complete — bumped {len(kicked)} guest(s)"
            + (", Host Lock ON" if engage_lock else "")
            + (", playback resumed." if media_resumed else "."),
            level="success",
        )
        return {
            "kicked": kicked,
            "host_lock": bool(self.config.get("host_lock")),
            "vip_connected": vip_connected,
            "media_resumed": media_resumed,
        }

    def kiosk_url(self) -> str:
        return f"http://{get_lan_ip()}:{self.port}/jukebox"

    def full_state(self) -> dict[str, Any]:
        ifi_info = get_ifi_status(self.bt, demo=self.demo)
        ifi_info["bleak_available"] = is_bleak_available()
        ifi_info["gaia_report"] = self.gaia_report
        return {
            "mode": {
                "demo": self.demo,
                "bluetooth": self.bt.mode,
                "audio": self.audio.mode,
                "eq": self.eq.backend_mode,
            },
            "adapter": self.bt.adapter_status(),
            "devices": [d.to_dict() for d in self.bt.list_devices()],
            "audio": self.audio.status(),
            "eq": self.eq.get_state(),
            "ifi": ifi_info,
            "jukebox": self.jukebox.state(kiosk_url=self.kiosk_url()),
            "analyzer": {
                "ffmpeg_available": bool(shutil.which("ffmpeg")),
                "default_folder": str(Path.home() / "Music"),
            },
            "settings": self.config.public_settings(),
            "events": self.bt.get_events(),
            "lan_ip": get_lan_ip(),
        }


def make_handler(app: BouncerApp) -> type[BaseHTTPRequestHandler]:
    class BouncerHandler(BaseHTTPRequestHandler):
        server_version = "BTBouncer/1.0"

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            # Keep terminal clean unless debugging
            pass

        def _extract_token(self) -> str | None:
            header_tok = self.headers.get("X-Bouncer-Token")
            if header_tok:
                return header_tok.strip()
            cookie_hdr = self.headers.get("Cookie")
            if cookie_hdr:
                cookie = SimpleCookie()
                cookie.load(cookie_hdr)
                if SESSION_COOKIE in cookie:
                    return cookie[SESSION_COOKIE].value
            return None

        def _is_authenticated(self) -> bool:
            return app.validate_session(self._extract_token())

        def _send_json(
            self,
            payload: dict[str, Any],
            status: int = HTTPStatus.OK,
            extra_headers: dict[str, str] | None = None,
        ) -> None:
            body = json.dumps(payload).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            if extra_headers:
                for k, v in extra_headers.items():
                    self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def _read_json(self) -> dict[str, Any]:
            length = int(self.headers.get("Content-Length", "0") or 0)
            if length <= 0:
                return {}
            if length > 65536:
                raise ValueError("Payload too large")
            raw = self.rfile.read(length).decode("utf-8")
            data = json.loads(raw) if raw.strip() else {}
            if not isinstance(data, dict):
                raise ValueError("JSON body must be an object")
            return data

        def _serve_static(self, req_path: str) -> None:
            clean = req_path.lstrip("/") or "index.html"
            target = (app.web_dir / clean).resolve()
            web_root = app.web_dir.resolve()
            if not str(target).startswith(str(web_root)) or not target.is_file():
                target = web_root / "index.html"
            if not target.is_file():
                self._send_json({"error": "Not found"}, HTTPStatus.NOT_FOUND)
                return
            mime, _ = mimetypes.guess_type(str(target))
            data = target.read_bytes()
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", f"{mime or 'application/octet-stream'}; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Referrer-Policy", "strict-origin-when-cross-origin")
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            path = parsed.path
            qs = parse_qs(parsed.query)

            if path == "/jukebox" or path == "/jukebox/":
                self._serve_static("jukebox.html")
                return

            if path == "/api/jukebox/state":
                self._send_json(app.jukebox.state(kiosk_url=app.kiosk_url()))
                return

            if path == "/api/jukebox/library":
                q = (qs.get("q") or [""])[0]
                artist = (qs.get("artist") or [""])[0]
                album = (qs.get("album") or [""])[0]
                hide_live_raw = (qs.get("hide_live") or ["1"])[0].strip().lower()
                hide_live = hide_live_raw not in ("0", "false", "no", "off")
                raw_limit = int((qs.get("limit") or ["0"])[0])
                limit = 0 if raw_limit <= 0 else min(10000, raw_limit)
                self._send_json(
                    app.jukebox.search(query=q, artist=artist, album=album, limit=limit, hide_live=hide_live)
                )
                return

            if path == "/api/jukebox/youtube-search":
                q = (qs.get("q") or [""])[0].strip()
                hide_live_raw = (qs.get("hide_live") or ["1"])[0].strip().lower()
                hide_live = hide_live_raw not in ("0", "false", "no", "off")
                limit = max(1, min(12, int((qs.get("limit") or ["6"])[0])))
                results = app.jukebox.search_youtube(q, limit=limit, hide_live=hide_live)
                self._send_json({"ok": True, "query": q, "tracks": results})
                return

            if path == "/api/jukebox/lyrics":
                refresh_raw = (qs.get("refresh") or ["0"])[0].strip().lower()
                force_refresh = refresh_raw in ("1", "true", "yes", "on")
                self._send_json(app.jukebox.get_now_playing_lyrics(force_refresh=force_refresh))
                return

            if path.startswith("/api/jukebox/art/"):
                tid = path.rsplit("/", 1)[-1]
                art = app.jukebox.get_cover_art(tid)
                if not art:
                    self.send_response(HTTPStatus.NOT_FOUND)
                    self.end_headers()
                    return
                img, mime = art
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", mime)
                self.send_header("Content-Length", str(len(img)))
                self.send_header("Cache-Control", "public, max-age=3600")
                self.end_headers()
                self.wfile.write(img)
                return

            if path == "/api/auth/status":
                self._send_json(
                    {
                        "authenticated": self._is_authenticated(),
                        "demo": app.demo,
                        "hub_name": app.config.get("hub_name", "Living Room Hi-Fi"),
                    }
                )
                return

            if path == "/api/state":
                if not self._is_authenticated():
                    self._send_json({"error": "Authentication required"}, HTTPStatus.UNAUTHORIZED)
                    return
                self._send_json(app.full_state())
                return

            if path == "/api/ifi/gaia/report":
                if not self._is_authenticated():
                    self._send_json({"error": "Authentication required"}, HTTPStatus.UNAUTHORIZED)
                    return
                self._send_json({"ok": True, "report": app.gaia_report, "bleak_available": is_bleak_available()})
                return

            if path.startswith("/api/"):
                self._send_json({"error": "Not found"}, HTTPStatus.NOT_FOUND)
                return

            self._serve_static(path)

        def do_POST(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            path = parsed.path
            client_ip = self.client_address[0] if self.client_address else "unknown"

            # Binary upload endpoint for Master Quality / Fake FLAC Analyzer (up to 120 MiB)
            if path == "/api/analyzer/upload":
                if not self._is_authenticated():
                    self._send_json({"error": "Authentication required"}, HTTPStatus.UNAUTHORIZED)
                    return
                length = int(self.headers.get("Content-Length", "0") or 0)
                if length <= 0 or length > 120 * 1024 * 1024:
                    self._send_json({"error": "Upload must be between 1 byte and 120 MiB."}, HTTPStatus.BAD_REQUEST)
                    return
                raw_name = unquote(self.headers.get("X-Filename", "uploaded.flac")).strip()
                safe_name = Path(raw_name).name or "uploaded.flac"
                suffix = Path(safe_name).suffix.lower() or ".flac"
                tmp_path: Path | None = None
                try:
                    with tempfile.NamedTemporaryFile(prefix="bouncer-analyze-", suffix=suffix, delete=False) as tf:
                        tmp_path = Path(tf.name)
                        remaining = length
                        while remaining > 0:
                            chunk = self.rfile.read(min(remaining, 1024 * 1024))
                            if not chunk:
                                break
                            tf.write(chunk)
                            remaining -= len(chunk)
                    result = analyze_audio_file(tmp_path, display_name=safe_name)
                    app.bt.log_event(
                        "analyzer",
                        f"Analyzed {safe_name}: {result['badge']} (cutoff {result['metrics']['cutoff_hz'] / 1000:.1f} kHz).",
                        level="warn" if "FAKE" in result["verdict"] or result["verdict"] == "UPSAMPLED_CD" else "success",
                    )
                    self._send_json({"ok": True, "analysis": result})
                except Exception as exc:
                    self._send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
                finally:
                    if tmp_path and tmp_path.exists():
                        tmp_path.unlink(missing_ok=True)
                return

            try:
                body = self._read_json()
            except (ValueError, json.JSONDecodeError) as exc:
                self._send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
                return

            if path == "/api/auth/login":
                if not app.check_rate_limit(client_ip):
                    self._send_json(
                        {"error": "Too many PIN attempts. Wait 60 seconds."},
                        HTTPStatus.TOO_MANY_REQUESTS,
                    )
                    return
                pin = str(body.get("pin", ""))
                if not app.config.check_pin(pin):
                    app.record_failed_login(client_ip)
                    self._send_json({"error": "Incorrect Host PIN"}, HTTPStatus.UNAUTHORIZED)
                    return
                app.clear_failed_logins(client_ip)
                token = app.create_session()
                cookie = (
                    f"{SESSION_COOKIE}={token}; Path=/; HttpOnly; SameSite=Strict; "
                    f"Max-Age={SESSION_TTL_SEC}"
                )
                self._send_json(
                    {"ok": True, "token": token},
                    extra_headers={"Set-Cookie": cookie},
                )
                return

            if path == "/api/auth/logout":
                app.revoke_session(self._extract_token())
                cookie = f"{SESSION_COOKIE}=; Path=/; HttpOnly; SameSite=Strict; Max-Age=0"
                self._send_json({"ok": True}, extra_headers={"Set-Cookie": cookie})
                return

            # Sandboxed Guest TouchTunes Jukebox endpoints (no Host PIN required)
            if path == "/api/jukebox/queue":
                track_id = str(body.get("track_id", "")).strip()
                requester = str(body.get("requester", "Guest")).strip()
                is_host = self._is_authenticated()
                priority = bool(body.get("priority", False)) and is_host
                try:
                    item = app.jukebox.enqueue(track_id, requester=requester, is_host=is_host, priority=priority)
                except ValueError as exc:
                    self._send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
                    return
                self._send_json({"ok": True, "item": item.to_dict(), "jukebox": app.jukebox.state(kiosk_url=app.kiosk_url())})
                return

            if path == "/api/jukebox/queue-youtube":
                url = str(body.get("url", "") or body.get("video_id", "")).strip()
                requester = str(body.get("requester", "Guest")).strip()
                title = str(body.get("title", "")).strip()
                artist = str(body.get("artist", "")).strip()
                request_id = str(body.get("request_id", "")).strip()
                raw_alts = body.get("alt_video_ids")
                alt_ids = [str(x) for x in raw_alts] if isinstance(raw_alts, list) else []
                try:
                    duration_sec = float(body.get("duration_sec") or 0.0)
                except (TypeError, ValueError):
                    duration_sec = 0.0
                is_host = self._is_authenticated()
                priority = bool(body.get("priority", False)) and is_host
                try:
                    item = app.jukebox.enqueue_youtube(
                        url,
                        requester=requester,
                        title=title,
                        artist=artist,
                        is_host=is_host,
                        priority=priority,
                        request_id=request_id if is_host else "",
                        alt_video_ids=alt_ids,
                        duration_sec=duration_sec,
                    )
                except ValueError as exc:
                    self._send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
                    return
                self._send_json({"ok": True, "item": item.to_dict(), "jukebox": app.jukebox.state(kiosk_url=app.kiosk_url())})
                return

            if path == "/api/jukebox/youtube-ended":
                # Allow localhost audio host browser or authenticated Host to advance when YT embed ends
                is_local = client_ip in ("127.0.0.1", "::1", "::ffff:127.0.0.1")
                if not (is_local or self._is_authenticated()):
                    self._send_json({"error": "Only the host audio player can advance YouTube tracks"}, HTTPStatus.FORBIDDEN)
                    return
                advanced = app.jukebox.mark_youtube_ended(str(body.get("queue_id", "")).strip())
                self._send_json({"ok": True, "advanced": advanced, "jukebox": app.jukebox.state(kiosk_url=app.kiosk_url())})
                return

            if path == "/api/jukebox/youtube-fallback-firefox":
                # Automatic hands-free fallback when record labels block iframe embedding on all matches
                is_local = client_ip in ("127.0.0.1", "::1", "::ffff:127.0.0.1")
                if not (is_local or self._is_authenticated()):
                    self._send_json({"error": "Only the host audio player can trigger Firefox fallback"}, HTTPStatus.FORBIDDEN)
                    return
                qid = str(body.get("queue_id", "")).strip()
                st = app.jukebox.state(kiosk_url=app.kiosk_url())
                np = st.get("now_playing") or {}
                tr = np.get("track") or {}
                if not np or (qid and np.get("queue_id") != qid) or not tr.get("youtube_id"):
                    self._send_json({"ok": False, "error": "No matching active YouTube track"}, HTTPStatus.BAD_REQUEST)
                    return
                try:
                    res = app.jukebox.open_youtube_in_firefox(
                        url=str(tr.get("youtube_url") or tr.get("youtube_id")),
                        one_and_done_queue_id=str(np.get("queue_id") or ""),
                        track_title=str(tr.get("title") or ""),
                        track_artist=str(tr.get("artist") or ""),
                        duration_sec=float(tr.get("duration_sec") or 0.0),
                    )
                except ValueError as exc:
                    self._send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
                    return
                self._send_json({**res, "jukebox": app.jukebox.state(kiosk_url=app.kiosk_url())})
                return

            if path == "/api/jukebox/request-missing":
                requester = str(body.get("requester", "Guest")).strip()
                query = str(body.get("query", "")).strip()
                artist = str(body.get("artist", "")).strip()
                title = str(body.get("title", "")).strip()
                try:
                    req = app.jukebox.submit_missing_request(requester, query, artist=artist, title=title)
                except ValueError as exc:
                    self._send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
                    return
                self._send_json({"ok": True, "request": req.to_dict(), "jukebox": app.jukebox.state(kiosk_url=app.kiosk_url())})
                return

            # All other POST endpoints require Host PIN authentication
            if not self._is_authenticated():
                self._send_json({"error": "Authentication required"}, HTTPStatus.UNAUTHORIZED)
                return

            if path == "/api/auth/change-pin":
                current_pin = str(body.get("current_pin", ""))
                new_pin = str(body.get("new_pin", ""))
                if not app.config.check_pin(current_pin):
                    self._send_json({"error": "Current PIN is incorrect"}, HTTPStatus.BAD_REQUEST)
                    return
                try:
                    app.config.set_pin(new_pin)
                except ValueError as exc:
                    self._send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
                    return
                app.bt.log_event("security", "Host PIN updated.")
                self._send_json({"ok": True})
                return

            if path == "/api/takeover":
                result = app.host_takeover(
                    engage_lock=bool(body.get("engage_lock", True)),
                    block_guests=body.get("block_guests"),
                    connect_vip=bool(body.get("connect_vip", True)),
                    resume_local=body.get("resume_local"),
                )
                self._send_json({"ok": True, "result": result, "state": app.full_state()})
                return

            if path == "/api/bump-all":
                block = bool(body.get("block", False))
                kicked = app.bt.bump_all_guests(block=block)
                self._send_json({"ok": True, "kicked": kicked, "state": app.full_state()})
                return

            if path == "/api/device/disconnect":
                mac = str(body.get("mac", "")).strip()
                ok = app.bt.disconnect(mac)
                self._send_json({"ok": ok, "state": app.full_state()})
                return

            if path == "/api/device/connect":
                mac = str(body.get("mac", "")).strip()
                ok = app.bt.connect(mac)
                self._send_json({"ok": ok, "state": app.full_state()})
                return

            if path == "/api/device/block":
                mac = str(body.get("mac", "")).strip()
                blocked = bool(body.get("blocked", True))
                ok = app.bt.block(mac) if blocked else app.bt.unblock(mac)
                self._send_json({"ok": ok, "state": app.full_state()})
                return

            if path == "/api/device/role":
                mac = str(body.get("mac", "")).strip()
                role = str(body.get("role", "guest")).strip().lower()
                if role == "vip":
                    app.config.set_output_device(mac, False)
                    app.config.set_vip(mac, True)
                elif role == "output":
                    app.config.set_vip(mac, False)
                    app.config.set_output_device(mac, True)
                else:
                    app.config.set_vip(mac, False)
                    app.config.set_output_device(mac, False)
                app.bt.log_event("role", f"Marked {mac.upper()} as {role.upper()}.")
                self._send_json({"ok": True, "state": app.full_state()})
                return

            if path == "/api/pairing":
                enabled = bool(body.get("enabled", True))
                timeout_sec = int(body.get("timeout_sec", 60))
                ok = app.bt.set_discoverable(enabled, timeout_sec=timeout_sec)
                self._send_json({"ok": ok, "state": app.full_state()})
                return

            if path == "/api/settings":
                updated = app.config.update_settings(body)
                if "host_lock" in body:
                    status_lbl = "ENGAGED — guests will be auto-bounced" if updated["host_lock"] else "OFF — guests can connect"
                    app.bt.log_event("host_lock", f"Host Lock {status_lbl}.")
                    if updated["host_lock"]:
                        app.bt.enforce_host_lock()
                self._send_json({"ok": True, "settings": updated, "state": app.full_state()})
                return

            if path == "/api/audio/sink":
                sink = str(body.get("sink", "")).strip()
                ok = app.audio.set_default_sink(sink)
                if ok and body.get("save_preferred", True) and sink != EQ_SINK_NODE_NAME:
                    app.config.update_settings({"preferred_sink": sink})
                    app.bt.log_event("audio", f"Switched audio output to {sink}.")
                    if app.eq.is_dsp_running() and not app.demo:
                        app.eq.start_dsp(target_sink=sink)
                self._send_json({"ok": ok, "state": app.full_state()})
                return

            if path == "/api/audio/volume":
                vol = app.audio.set_volume(int(body.get("volume", 50)))
                self._send_json({"ok": True, "volume": vol, "state": app.full_state()})
                return

            if path == "/api/audio/mute":
                muted = bool(body.get("muted", False))
                ok = app.audio.set_mute(muted)
                self._send_json({"ok": ok, "state": app.full_state()})
                return

            if path == "/api/audio/media":
                action = str(body.get("action", "play-pause")).strip()
                res = app.audio.media_control(action)
                self._send_json({"ok": res["ok"], "state": app.full_state()})
                return

            if path == "/api/eq":
                try:
                    eq_state = app.eq.update(body, target_sink=str(app.config.get("preferred_sink") or ""))
                except (ValueError, TypeError) as exc:
                    self._send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
                    return
                if "enabled" in body:
                    lbl = "ON" if eq_state["enabled"] else "BYPASSED"
                    app.bt.log_event("eq", f"DSP Equalizer {lbl}.")
                elif "mode" in body:
                    app.bt.log_event("eq", f"Switched EQ to {eq_state['mode'].upper()} mode.")
                self._send_json({"ok": True, "eq": eq_state, "state": app.full_state()})
                return

            if path == "/api/eq/preset":
                preset_id = str(body.get("preset_id", "")).strip()
                try:
                    eq_state = app.eq.apply_preset(preset_id, target_sink=str(app.config.get("preferred_sink") or ""))
                except ValueError as exc:
                    self._send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
                    return
                app.bt.log_event("eq", f"Applied EQ preset: {preset_id}.")
                self._send_json({"ok": True, "eq": eq_state, "state": app.full_state()})
                return

            if path == "/api/eq/preset/save":
                name = str(body.get("name", "")).strip()
                try:
                    eq_state = app.eq.save_custom_preset(name)
                except ValueError as exc:
                    self._send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
                    return
                app.bt.log_event("eq", f"Saved custom EQ preset: {name}.")
                self._send_json({"ok": True, "eq": eq_state, "state": app.full_state()})
                return

            if path == "/api/eq/preset/delete":
                preset_id = str(body.get("preset_id", "")).strip()
                eq_state = app.eq.delete_custom_preset(preset_id)
                app.bt.log_event("eq", f"Deleted custom EQ preset: {preset_id}.")
                self._send_json({"ok": True, "eq": eq_state, "state": app.full_state()})
                return

            if path == "/api/eq/import-apo":
                apo_text = str(body.get("apo_text", ""))
                try:
                    eq_state = app.eq.import_apo(apo_text, target_sink=str(app.config.get("preferred_sink") or ""))
                except ValueError as exc:
                    self._send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
                    return
                app.bt.log_event("eq", "Imported AutoEQ / Equalizer APO parametric profile.", level="success")
                self._send_json({"ok": True, "eq": eq_state, "state": app.full_state()})
                return

            if path == "/api/analyzer/file":
                fpath = str(body.get("path", "")).strip()
                if not fpath:
                    self._send_json({"error": "File path is required."}, HTTPStatus.BAD_REQUEST)
                    return
                try:
                    result = analyze_audio_file(fpath)
                except Exception as exc:
                    self._send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
                    return
                app.bt.log_event(
                    "analyzer",
                    f"Analyzed {result['filename']}: {result['badge']} ({result['metrics']['cutoff_hz'] / 1000:.1f} kHz).",
                )
                self._send_json({"ok": True, "analysis": result})
                return

            if path == "/api/analyzer/scan":
                folder = str(body.get("folder", "")).strip()
                limit = int(body.get("limit", 40))
                if not folder:
                    self._send_json({"error": "Folder path is required."}, HTTPStatus.BAD_REQUEST)
                    return
                try:
                    scan_res = scan_library_folder(folder, limit=limit)
                except Exception as exc:
                    self._send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
                    return
                app.bt.log_event(
                    "analyzer",
                    f"Scanned {scan_res['total_scanned']} track(s) in {scan_res['folder']} — "
                    f"{scan_res['counts']['fake']} fake/upsampled found.",
                    level="warn" if scan_res["counts"]["fake"] > 0 else "success",
                )
                self._send_json({"ok": True, "scan": scan_res})
                return

            if path == "/api/analyzer/demo":
                sample_kind = str(body.get("sample", "fake_320k")).strip()
                result = generate_demo_analysis(sample_kind)
                self._send_json({"ok": True, "analysis": result})
                return

            if path == "/api/ifi/gaia/probe":
                address = str(body.get("address", "")).strip() or None
                try:
                    report = run_linux_ble_probe(address=address, demo=app.demo)
                except Exception as exc:
                    self._send_json({"error": str(exc) or repr(exc)}, HTTPStatus.BAD_REQUEST)
                    return
                app.gaia_report = report
                s = report.get("summary") or {}
                app.bt.log_event(
                    "gaia",
                    f"BLE GAIA probe on {report.get('device_name', 'LE-GO blu')}: "
                    f"{s.get('supported_count', 0)} supported / {s.get('responded_count', 0)} replies.",
                    level="success" if s.get("supported_count", 0) > 0 else "info",
                )
                self._send_json({"ok": True, "report": report, "state": app.full_state()})
                return

            if path == "/api/ifi/gaia/report":
                report = body.get("report")
                if not isinstance(report, dict):
                    self._send_json({"error": "Missing report object."}, HTTPStatus.BAD_REQUEST)
                    return
                app.gaia_report = report
                s = report.get("summary") or {}
                app.bt.log_event(
                    "gaia",
                    f"Saved Web Bluetooth GAIA report for {report.get('device_name', 'LE-GO blu')} "
                    f"({s.get('supported_count', 0)} supported command(s)).",
                    level="success" if s.get("supported_count", 0) > 0 else "info",
                )
                self._send_json({"ok": True, "report": report, "state": app.full_state()})
                return

            if path == "/api/jukebox/host/party-mode":
                # Latverian Party Mode: lock guests off Bluetooth + open TouchTunes Wi-Fi Jukebox!
                takeover = app.host_takeover(engage_lock=True, connect_vip=False, resume_local=False)
                app.jukebox.update_settings({"guest_queue_frozen": False})
                app.bt.log_event(
                    "jukebox",
                    "LATVERIAN PARTY MODE engaged — Bluetooth locked for guests, TouchTunes Jukebox OPEN!",
                    level="success",
                )
                self._send_json({"ok": True, "takeover": takeover, "state": app.full_state()})
                return

            if path == "/api/jukebox/host/pause":
                paused = app.jukebox.toggle_pause()
                self._send_json({"ok": True, "paused": paused, "state": app.full_state()})
                return

            if path == "/api/jukebox/host/skip":
                app.jukebox.skip()
                self._send_json({"ok": True, "state": app.full_state()})
                return

            if path == "/api/jukebox/host/veto":
                ok = app.jukebox.veto(str(body.get("queue_id", "")).strip())
                self._send_json({"ok": ok, "state": app.full_state()})
                return

            if path == "/api/jukebox/host/promote":
                ok = app.jukebox.promote(str(body.get("queue_id", "")).strip())
                self._send_json({"ok": ok, "state": app.full_state()})
                return

            if path == "/api/jukebox/host/clear-guests":
                removed = app.jukebox.clear_guests()
                self._send_json({"ok": True, "removed": removed, "state": app.full_state()})
                return

            if path == "/api/jukebox/host/rescan":
                scan = app.jukebox.scan_library()
                self._send_json({"ok": True, "scan": scan, "state": app.full_state()})
                return

            if path == "/api/jukebox/host/settings":
                updated = app.jukebox.update_settings(body)
                self._send_json({"ok": True, "settings": updated, "state": app.full_state()})
                return

            if path == "/api/jukebox/host/dismiss-request":
                ok = app.jukebox.dismiss_missing_request(str(body.get("request_id", "")).strip())
                self._send_json({"ok": ok, "state": app.full_state()})
                return

            if path == "/api/jukebox/host/open-firefox":
                url = str(body.get("url", "")).strip()
                query = str(body.get("query", "")).strip()
                st = app.jukebox.state(kiosk_url=app.kiosk_url())
                np = st.get("now_playing") or {}
                tr = np.get("track") or {}
                active_vid = str(tr.get("youtube_id") or "")
                is_active_yt = bool(active_vid and url and active_vid in url)
                try:
                    res = app.jukebox.open_youtube_in_firefox(
                        url=url,
                        query=query,
                        one_and_done_queue_id=str(np.get("queue_id") or "") if is_active_yt else "",
                        track_title=str(tr.get("title") or "") if is_active_yt else "",
                        track_artist=str(tr.get("artist") or "") if is_active_yt else "",
                        duration_sec=float(tr.get("duration_sec") or 0.0) if is_active_yt else 0.0,
                    )
                except ValueError as exc:
                    self._send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
                    return
                self._send_json({**res, "state": app.full_state()})
                return

            if path == "/api/jukebox/host/demo-drop" and app.demo:
                tr = app.jukebox.demo_drop_track(str(body.get("artist", "Artist")), str(body.get("title", "Track")))
                self._send_json({"ok": True, "track": tr.to_dict(), "state": app.full_state()})
                return

            if path == "/api/demo/simulate-guest" and isinstance(app.bt, DemoBluetoothController):
                mac = str(body.get("mac", "DC:56:E7:44:2B:90"))
                ok = app.bt.simulate_guest_hijack(mac)
                if ok and app.config.get("host_lock", False):
                    app.bt.enforce_host_lock()
                self._send_json({"ok": ok, "state": app.full_state()})
                return

            self._send_json({"error": "Not found"}, HTTPStatus.NOT_FOUND)

    return BouncerHandler


def create_server(
    host: str = "0.0.0.0",
    port: int = 8765,
    config_path: Path | str | None = None,
    explicit_pin: str | None = None,
    demo: bool = False,
) -> tuple[ThreadingHTTPServer, BouncerApp, str | None]:
    config = ConfigStore(config_path)
    initial_pin = config.ensure_pin("1234" if (demo and not explicit_pin and not config.get("pin_hash")) else explicit_pin)
    bt = create_bluetooth_controller(config, demo=demo)
    audio = create_audio_controller(config, demo=demo)
    eq = EqualizerEngine(config, demo=demo)
    if eq.backend_mode == "pipewire" and eq.get_state().get("enabled"):
        eq.start_dsp(target_sink=str(config.get("preferred_sink") or ""))
    jukebox = JukeboxManager(
        config=config,
        demo=demo,
        use_eq_sink_fn=lambda: eq.backend_mode == "pipewire" and eq.is_dsp_running(),
        log_fn=bt.log_event,
    )
    web_dir = Path(__file__).resolve().parent.parent / "web"
    httpd = ThreadingHTTPServer((host, port), make_handler(app := BouncerApp(
        config=config, bt=bt, audio=audio, eq=eq, jukebox=jukebox, web_dir=web_dir, port=port, demo=demo,
    )))
    app.port = httpd.server_address[1]
    bt.start_watchdog()
    jukebox.start()
    httpd.daemon_threads = True
    return httpd, app, initial_pin
