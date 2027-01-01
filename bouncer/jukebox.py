"""Integrated DoomBox TouchTunes Jukebox subsystem for BT Bouncer (Latverian Edition).

Provides:
- Auto-watching SQLite local lossless music library (`~/Music`, FLAC/ID3/WAV + cover art)
- Strict fair round-robin turn hierarchy (default 2 songs/turn per guest)
- Missing Song Request inbox with automatic matching & optional auto-queue when files land
- Local lossless audio playback (`mpv` IPC / `ffplay` / demo clock) routed through
  `bt_bouncer_eq_sink` PipeWire DSP -> iFi GO blu -> KRK 10s + PreSonus Eris
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import shutil
import socket
import sqlite3
import struct
import subprocess
import sys
import tempfile
import threading
import time
import wave
from collections import deque
from contextlib import closing
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Callable

import urllib.error
import urllib.parse
import urllib.request

from .config import ConfigStore
from .lyrics import LyricsResolver
from .eq import EQ_SINK_NODE_NAME

AUDIO_EXTENSIONS = {
    ".flac", ".wav", ".aiff", ".aif", ".alac", ".m4a", ".m4b", ".mp3", ".mp2",
    ".ogg", ".oga", ".opus", ".spx", ".wv", ".aac", ".wma", ".ape", ".mpc", ".dsf", ".dff",
}
LOSSLESS_EXTENSIONS = {".flac", ".wav", ".aiff", ".aif", ".alac", ".wv", ".ape", ".dsf", ".dff"}
TRACK_PREFIX_RE = re.compile(r"^\s*\d{1,3}[\s._-]+")
GENERIC_FOLDER_NAMES = {
    "", "music", "my music", "downloads", "audio", "songs", "tracks", "albums", "artists",
    "mp3", "flac", "wav", "m4a", "opus", "wma", "ape", "home", "desktop", "library",
    "downloaded music", "downloaded music and podcasts",
}
YOUTUBE_ID_RE = re.compile(
    r"(?:(?:youtube\.com|music\.youtube\.com)/(?:watch\?[^#\s]*v=|embed/|shorts/|live/)|youtu\.be/)([A-Za-z0-9_-]{11})"
)
RAW_YT_ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")


def extract_youtube_video_id(url_or_id: str) -> str | None:
    raw = (url_or_id or "").strip()
    if not raw:
        return None
    if RAW_YT_ID_RE.match(raw):
        return raw
    m = YOUTUBE_ID_RE.search(raw)
    return m.group(1) if m else None


def fetch_youtube_oembed(video_id: str) -> tuple[str, str]:
    """Fetch official title & channel name from YouTube's public oEmbed endpoint (no download)."""
    url = (
        "https://www.youtube.com/oembed?format=json&url="
        + urllib.parse.quote(f"https://www.youtube.com/watch?v={video_id}", safe="")
    )
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "BT-Bouncer-Jukebox/1.0"})
        with urllib.request.urlopen(req, timeout=4.0) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="ignore"))
        title = str(data.get("title") or "").strip()
        author = str(data.get("author_name") or "").strip()
        if author.endswith(" - Topic"):
            author = author[:-8].strip()
        return title, author
    except (OSError, ValueError, urllib.error.URLError, json.JSONDecodeError):
        return "", ""


def _parse_duration_text(text: str) -> float:
    parts = [p for p in re.findall(r"\d+", text or "")]
    if not parts:
        return 0.0
    vals = [int(p) for p in parts]
    if len(vals) == 2:
        return float(vals[0] * 60 + vals[1])
    if len(vals) == 3:
        return float(vals[0] * 3600 + vals[1] * 60 + vals[2])
    return 0.0


def _extract_yt_text(obj: Any) -> str:
    if isinstance(obj, str):
        return obj.strip()
    if isinstance(obj, dict):
        if obj.get("simpleText"):
            return str(obj["simpleText"]).strip()
        runs = obj.get("runs")
        if isinstance(runs, list):
            return "".join(str(r.get("text", "")) for r in runs if isinstance(r, dict)).strip()
    return ""


def parse_yt_initial_data(html: str) -> list[dict[str, Any]]:
    """Extract public videoRenderer search entries from YouTube search page JSON (no download)."""
    markers = ("var ytInitialData = ", 'window["ytInitialData"] = ', "ytInitialData = ")
    data = None
    dec = json.JSONDecoder()
    for marker in markers:
        idx = html.find(marker)
        if idx != -1:
            start = html.find("{", idx + len(marker) - 1)
            if start != -1:
                try:
                    data, _ = dec.raw_decode(html, start)
                    break
                except json.JSONDecodeError:
                    continue
    if not isinstance(data, dict):
        return []

    found: list[dict[str, Any]] = []
    seen: set[str] = set()

    def _walk(node: Any) -> None:
        if isinstance(node, dict):
            vr = node.get("videoRenderer")
            if isinstance(vr, dict):
                vid = str(vr.get("videoId") or "").strip()
                if vid and RAW_YT_ID_RE.match(vid) and vid not in seen:
                    title = _extract_yt_text(vr.get("title"))
                    channel = _extract_yt_text(vr.get("ownerText") or vr.get("longBylineText") or vr.get("shortBylineText"))
                    dur_text = _extract_yt_text(vr.get("lengthText"))
                    if title:
                        seen.add(vid)
                        found.append(
                            {
                                "video_id": vid,
                                "title": title,
                                "channel": channel,
                                "duration_sec": _parse_duration_text(dur_text),
                                "duration_text": dur_text,
                            }
                        )
            lv = node.get("lockupViewModel")
            if isinstance(lv, dict):
                vid = str(lv.get("contentId") or "").strip()
                if vid and RAW_YT_ID_RE.match(vid) and vid not in seen:
                    meta = ((lv.get("metadata") or {}).get("lockupMetadataViewModel")) or {}
                    title = str(((meta.get("title") or {}).get("content")) or "").strip()
                    channel = ""
                    rows = (((meta.get("metadata") or {}).get("contentMetadataViewModel")) or {}).get("metadataRows") or []
                    if rows and isinstance(rows[0], dict):
                        parts = rows[0].get("metadataParts") or []
                        if parts and isinstance(parts[0], dict):
                            channel = str(((parts[0].get("text") or {}).get("content")) or "").strip()
                    if title:
                        seen.add(vid)
                        found.append(
                            {
                                "video_id": vid,
                                "title": title,
                                "channel": channel,
                                "duration_sec": 0.0,
                                "duration_text": "",
                            }
                        )
            for v in node.values():
                if isinstance(v, (dict, list)):
                    _walk(v)
        elif isinstance(node, list):
            for item in node:
                if isinstance(item, (dict, list)):
                    _walk(item)

    _walk(data)
    return found


def search_youtube_videos(
    query: str,
    limit: int = 8,
    hide_live: bool = True,
    api_key: str = "",
) -> list[dict[str, Any]]:
    """Search YouTube for official music tracks (official Data API v3 or public search page fallback).

    Returns metadata + video_id only for official YouTube IFrame playback — never downloads audio.
    """
    clean_q = re.sub(r"[._/|\\]+", " ", (query or "")).strip()
    clean_q = re.sub(r"\s+", " ", clean_q)
    if len(clean_q) < 2:
        return []

    wants_live = any(tok in ("live", "unplugged", "concert", "bootleg") for tok in re.findall(r"[a-z0-9]+", clean_q.lower()))
    live_re = re.compile(
        r"(?:[\(\[\-–,]\s*(?:live|unplugged|in concert|concert|bootleg)\b|\blive\s+(?:at|from|in|on|@|\d{4})\b|\bin concert\b|\bunplugged\b)",
        re.IGNORECASE,
    )
    search_q = clean_q if wants_live else f"{clean_q} official audio"

    raw_items: list[dict[str, Any]] = []
    effective_key = (api_key or os.environ.get("YOUTUBE_API_KEY") or "").strip()

    if effective_key:
        try:
            api_url = (
                "https://www.googleapis.com/youtube/v3/search?part=snippet&type=video"
                f"&videoCategoryId=10&maxResults={min(15, max(8, limit * 2))}"
                f"&q={urllib.parse.quote(search_q)}&key={urllib.parse.quote(effective_key)}"
            )
            req = urllib.request.Request(api_url, headers={"User-Agent": "BT-Bouncer-Jukebox/1.0"})
            with urllib.request.urlopen(req, timeout=5.0) as resp:
                payload = json.loads(resp.read().decode("utf-8", errors="ignore"))
            for it in payload.get("items") or []:
                vid = str((it.get("id") or {}).get("videoId") or "").strip()
                sn = it.get("snippet") or {}
                if vid and RAW_YT_ID_RE.match(vid):
                    raw_items.append(
                        {
                            "video_id": vid,
                            "title": str(sn.get("title") or "").strip(),
                            "channel": str(sn.get("channelTitle") or "").strip(),
                            "duration_sec": 0.0,
                            "duration_text": "",
                        }
                    )
        except (OSError, ValueError, urllib.error.URLError, json.JSONDecodeError):
            raw_items = []

    def _fetch_public_yt(q_str: str) -> list[dict[str, Any]]:
        try:
            search_url = f"https://www.youtube.com/results?search_query={urllib.parse.quote(q_str)}"
            req = urllib.request.Request(
                search_url,
                headers={
                    "User-Agent": "Mozilla/5.0 (X11; Linux x86_64; rv:128.0) Gecko/20100101 Firefox/128.0",
                    "Accept-Language": "en-US,en;q=0.9",
                    "Cookie": "SOCS=CAI; CONSENT=YES+cb",
                },
            )
            with urllib.request.urlopen(req, timeout=6.0) as resp:
                html = resp.read().decode("utf-8", errors="ignore")
            return parse_yt_initial_data(html)
        except (OSError, ValueError, urllib.error.URLError):
            return []

    if not raw_items:
        raw_items = _fetch_public_yt(search_q)
        # If adding "official audio" was too strict for a loose/voice-typed query, broaden to plain query
        if len(raw_items) < 4 and search_q != clean_q:
            seen_vids = {r["video_id"] for r in raw_items}
            for extra in _fetch_public_yt(clean_q):
                if extra["video_id"] not in seen_vids:
                    seen_vids.add(extra["video_id"])
                    raw_items.append(extra)

    ranked: list[tuple[int, dict[str, Any]]] = []
    for item in raw_items:
        vid = item["video_id"]
        title = item["title"]
        raw_ch = item["channel"]
        is_topic = raw_ch.endswith(" - Topic")
        artist = raw_ch[:-8].strip() if is_topic else (raw_ch or "YouTube Music")
        dur_sec = float(item.get("duration_sec") or 0.0)
        # Skip livestreams (0s with no duration in HTML) or overly long mixes (>15 min)
        if dur_sec > 900:
            continue
        is_live = bool(live_re.search(title))
        if hide_live and not wants_live and is_live:
            continue

        score = 0
        t_low = title.lower()
        if is_topic:
            score -= 6  # Official YouTube Music studio track!
        if "official audio" in t_low or "audio" in t_low:
            score -= 3
        if "official video" in t_low or "official music video" in t_low:
            score -= 1
        if any(bad in t_low for bad in ("cover", "karaoke", "reaction", "tutorial", "lesson", "slowed", "reverb", "8d audio", "sped up")):
            score += 8
        if is_live and not wants_live:
            score += 12

        ranked.append(
            (
                score,
                {
                    "video_id": vid,
                    "track_id": f"yt_{vid}",
                    "title": title,
                    "artist": artist,
                    "album": "YouTube Music Stream",
                    "duration_sec": dur_sec,
                    "youtube_id": vid,
                    "youtube_url": f"https://music.youtube.com/watch?v={vid}",
                    "quality_badge": "YT MUSIC" if is_topic else "YT STREAM",
                    "source": "youtube",
                },
            )
        )

    ranked.sort(key=lambda pair: pair[0])
    candidates = [row[1] for row in ranked[: max(limit, 10)]]

    # Fast parallel oEmbed embeddability check: demote tracks whose owner disabled embedding (HTTP 401/403)
    if candidates:
        from concurrent.futures import ThreadPoolExecutor

        def _is_oembed_allowed(vid: str) -> bool:
            oe_url = (
                "https://www.youtube.com/oembed?format=json&url="
                + urllib.parse.quote(f"https://www.youtube.com/watch?v={vid}", safe="")
            )
            try:
                req = urllib.request.Request(oe_url, headers={"User-Agent": "BT-Bouncer-Jukebox/1.0"})
                with urllib.request.urlopen(req, timeout=2.0) as resp:
                    return resp.status == 200
            except urllib.error.HTTPError as exc:
                if exc.code in (401, 403, 404):
                    return False
                return True
            except (OSError, ValueError, urllib.error.URLError):
                return True

        embeddable: list[dict[str, Any]] = []
        blocked: list[dict[str, Any]] = []
        try:
            with ThreadPoolExecutor(max_workers=min(6, len(candidates))) as pool:
                flags = list(pool.map(lambda row: _is_oembed_allowed(row["video_id"]), candidates))
            for row, ok in zip(candidates, flags):
                if ok:
                    embeddable.append(row)
                else:
                    blocked.append(row)
            candidates = embeddable + blocked
        except OSError:
            pass

    return candidates[:limit]


def default_jukebox_settings() -> dict[str, Any]:
    return {
        "jukebox_name": "Latveria TouchTunes Jukebox",
        "host_name": "Host",
        "music_dir": str(Path.home() / "Music"),
        "songs_per_turn": 2,
        "max_track_minutes": 12,
        "block_duplicates": True,
        "guest_queue_frozen": False,
        "auto_queue_fulfilled": True,
        "allow_youtube_guests": True,
        "youtube_api_key": "",
        "volume": 90,
    }


def _norm_user(name: str) -> str:
    clean = re.sub(r"\s+", " ", (name or "").strip())[:28]
    return clean or "Guest"


def _match_tokens(text: str) -> set[str]:
    stop = {"the", "a", "an", "by", "of", "and", "or", "in", "on", "to", "feat", "ft"}
    words = re.findall(r"[a-z0-9]+", text.lower())
    return {w for w in words if len(w) >= 2 and w not in stop}


@dataclass
class Track:
    track_id: str
    path: str
    title: str
    artist: str
    album: str
    genre: str
    duration_sec: float
    sample_rate: int
    bit_depth: int
    fmt: str
    is_lossless: bool
    is_hires: bool
    has_art: bool
    mtime: float
    size: int

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["quality_badge"] = (
            f"HI-RES {self.bit_depth}/{self.sample_rate // 1000}k"
            if self.is_hires
            else ("LOSSLESS" if self.is_lossless else self.fmt.upper())
        )
        return d


@dataclass
class QueueItem:
    queue_id: str
    track: dict[str, Any]
    requester: str
    is_host: bool
    priority: bool
    added_at: float
    turn_slot: int = 1
    round_num: int = 1

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class MissingRequest:
    request_id: str
    requester: str
    query: str
    artist: str
    title: str
    status: str
    matched_track_id: str | None
    matched_label: str
    created_at: float

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _is_generic_folder(name: str) -> bool:
    low = name.strip().lower()
    return low in GENERIC_FOLDER_NAMES or low.startswith("music ")


def _parse_filename_fallback(path: Path) -> tuple[str, str, str]:
    stem = TRACK_PREFIX_RE.sub("", path.stem).strip()
    meaningful_parents = [
        p.name.strip()
        for p in path.parents
        if p.name and not _is_generic_folder(p.name) and p != Path.home() and p != Path("/")
    ]
    album = meaningful_parents[0] if meaningful_parents else "Single"
    if " - " in stem:
        parts = stem.split(" - ", 1)
        return parts[0].strip() or "Unknown Artist", parts[1].strip() or stem, album
    artist = meaningful_parents[1] if len(meaningful_parents) >= 2 else (meaningful_parents[0] if meaningful_parents else "Unknown Artist")
    return artist, stem or path.name, album


def _parse_flac_metadata(path: Path) -> dict[str, Any]:
    meta: dict[str, Any] = {}
    try:
        with path.open("rb") as f:
            if f.read(4) != b"fLaC":
                return meta
            while True:
                hdr = f.read(4)
                if len(hdr) < 4:
                    break
                is_last = bool(hdr[0] & 0x80)
                block_type = hdr[0] & 0x7F
                length = int.from_bytes(hdr[1:4], "big")
                if block_type == 0 and length >= 34:
                    data = f.read(length)
                    packed = int.from_bytes(data[10:18], "big")
                    sr = (packed >> 44) & 0xFFFFF
                    bps = ((packed >> 36) & 0x1F) + 1
                    total_samples = packed & 0xFFFFFFFFF
                    meta["sample_rate"] = sr
                    meta["bit_depth"] = bps
                    if sr > 0 and total_samples > 0:
                        meta["duration_sec"] = round(total_samples / float(sr), 2)
                elif block_type == 4 and length <= 2 * 1024 * 1024:
                    data = f.read(length)
                    pos = 0
                    if len(data) >= 4:
                        vlen = struct.unpack("<I", data[0:4])[0]
                        pos = 4 + vlen
                        if pos + 4 <= len(data):
                            count = struct.unpack("<I", data[pos : pos + 4])[0]
                            pos += 4
                            for _ in range(min(count, 256)):
                                if pos + 4 > len(data):
                                    break
                                clen = struct.unpack("<I", data[pos : pos + 4])[0]
                                pos += 4
                                comment = data[pos : pos + clen].decode("utf-8", errors="ignore")
                                pos += clen
                                if "=" in comment:
                                    k, v = comment.split("=", 1)
                                    kl = k.strip().lower().replace("_", "").replace(" ", "")
                                    if kl in ("title", "artist", "album", "genre", "albumartist") and v.strip():
                                        meta.setdefault(kl, v.strip())
                elif block_type == 6 and length <= 10 * 1024 * 1024:
                    meta["has_art"] = True
                    f.seek(length, os.SEEK_CUR)
                else:
                    f.seek(length, os.SEEK_CUR)
                if is_last:
                    break
    except OSError:
        pass
    return meta


def _parse_m4a_metadata(path: Path) -> dict[str, Any]:
    """Pure-Python MP4/M4A atom parser for title, artist, albumartist, album, genre, duration, art."""
    meta: dict[str, Any] = {}
    atom_map = {
        b"\xa9nam": "title",
        b"\xa9ART": "artist",
        b"aART": "albumartist",
        b"\xa9alb": "album",
        b"\xa9gen": "genre",
    }

    def _walk_atoms(buf: bytes, start: int, end: int, depth: int = 0) -> None:
        if depth > 6:
            return
        pos = start
        while pos + 8 <= end:
            size = int.from_bytes(buf[pos : pos + 4], "big")
            atype = buf[pos + 4 : pos + 8]
            hdr = 8
            if size == 1 and pos + 16 <= end:
                size = int.from_bytes(buf[pos + 8 : pos + 16], "big")
                hdr = 16
            elif size == 0:
                size = end - pos
            if size < hdr or pos + size > end:
                break
            body_start = pos + hdr
            body_end = pos + size

            if atype in (b"moov", b"udta", b"ilst"):
                _walk_atoms(buf, body_start, body_end, depth + 1)
            elif atype == b"meta" and body_start + 4 <= body_end:
                _walk_atoms(buf, body_start + 4, body_end, depth + 1)
            elif atype == b"mvhd" and body_start + 20 <= body_end:
                ver = buf[body_start]
                if ver == 0 and body_start + 20 <= body_end:
                    timescale = int.from_bytes(buf[body_start + 12 : body_start + 16], "big")
                    dur_units = int.from_bytes(buf[body_start + 16 : body_start + 20], "big")
                    if timescale > 0 and dur_units > 0:
                        meta["duration_sec"] = round(dur_units / float(timescale), 2)
                elif ver == 1 and body_start + 32 <= body_end:
                    timescale = int.from_bytes(buf[body_start + 20 : body_start + 24], "big")
                    dur_units = int.from_bytes(buf[body_start + 24 : body_start + 32], "big")
                    if timescale > 0 and dur_units > 0:
                        meta["duration_sec"] = round(dur_units / float(timescale), 2)
            elif atype == b"covr":
                meta["has_art"] = True
            elif atype in atom_map:
                # Find 'data' sub-atom inside ilst entry
                sub = body_start
                while sub + 8 <= body_end:
                    ssize = int.from_bytes(buf[sub : sub + 4], "big")
                    stype = buf[sub + 4 : sub + 8]
                    if ssize < 8 or sub + ssize > body_end:
                        break
                    if stype == b"data" and ssize > 16:
                        txt = buf[sub + 16 : sub + ssize].decode("utf-8", errors="ignore").replace("\x00", "").strip()
                        if txt:
                            meta.setdefault(atom_map[atype], txt)
                        break
                    sub += ssize
            pos += size

    try:
        file_size = path.stat().st_size
        with path.open("rb") as f:
            # Scan top-level boxes directly so we only read the 'moov' atom (even if at end of file)
            pos = 0
            while pos + 8 <= file_size:
                f.seek(pos)
                hdr = f.read(16)
                if len(hdr) < 8:
                    break
                size = int.from_bytes(hdr[0:4], "big")
                atype = hdr[4:8]
                hlen = 8
                if size == 1 and len(hdr) >= 16:
                    size = int.from_bytes(hdr[8:16], "big")
                    hlen = 16
                elif size == 0:
                    size = file_size - pos
                if size < hlen:
                    break
                if atype == b"moov" and size <= 8 * 1024 * 1024:
                    f.seek(pos + hlen)
                    moov_bytes = f.read(size - hlen)
                    _walk_atoms(moov_bytes, 0, len(moov_bytes), 0)
                    break
                pos += size
    except OSError:
        pass
    return meta


def _parse_ogg_opus_metadata(path: Path) -> dict[str, Any]:
    """Pure-Python OGG Vorbis / Opus header comment parser."""
    meta: dict[str, Any] = {}
    try:
        with path.open("rb") as f:
            raw = f.read(96 * 1024)
        idx = raw.find(b"OpusTags")
        offset = 8 if idx != -1 else 0
        if idx == -1:
            idx = raw.find(b"\x03vorbis")
            offset = 7 if idx != -1 else 0
        if idx == -1:
            return meta
        pos = idx + offset
        if pos + 4 > len(raw):
            return meta
        vlen = struct.unpack("<I", raw[pos : pos + 4])[0]
        pos += 4 + vlen
        if pos + 4 > len(raw):
            return meta
        count = struct.unpack("<I", raw[pos : pos + 4])[0]
        pos += 4
        for _ in range(min(count, 256)):
            if pos + 4 > len(raw):
                break
            clen = struct.unpack("<I", raw[pos : pos + 4])[0]
            pos += 4
            if clen <= 0 or clen > 65536 or pos + clen > len(raw):
                break
            comment = raw[pos : pos + clen].decode("utf-8", errors="ignore")
            pos += clen
            if "=" in comment:
                k, v = comment.split("=", 1)
                kl = k.strip().lower().replace("_", "").replace(" ", "")
                if kl in ("title", "artist", "album", "genre", "albumartist") and v.strip():
                    meta.setdefault(kl, v.strip())
    except OSError:
        pass
    return meta


def _extract_flac_art(path: Path) -> tuple[bytes, str] | None:
    try:
        with path.open("rb") as f:
            if f.read(4) != b"fLaC":
                return None
            while True:
                hdr = f.read(4)
                if len(hdr) < 4:
                    break
                is_last = bool(hdr[0] & 0x80)
                block_type = hdr[0] & 0x7F
                length = int.from_bytes(hdr[1:4], "big")
                if block_type == 6 and 32 <= length <= 8 * 1024 * 1024:
                    data = f.read(length)
                    pos = 4
                    mime_len = int.from_bytes(data[pos : pos + 4], "big")
                    pos += 4
                    mime = data[pos : pos + mime_len].decode("ascii", errors="ignore") or "image/jpeg"
                    pos += mime_len
                    desc_len = int.from_bytes(data[pos : pos + 4], "big")
                    pos += 4 + desc_len + 16
                    img_len = int.from_bytes(data[pos : pos + 4], "big")
                    pos += 4
                    img = data[pos : pos + img_len]
                    if img:
                        return img, mime
                else:
                    f.seek(length, os.SEEK_CUR)
                if is_last:
                    break
    except OSError:
        return None
    return None


def _parse_id3v2_metadata(path: Path) -> dict[str, Any]:
    meta: dict[str, Any] = {}
    try:
        with path.open("rb") as f:
            hdr = f.read(10)
            if len(hdr) < 10 or hdr[0:3] != b"ID3":
                return meta
            ver = hdr[3]
            tag_size = (
                ((hdr[6] & 0x7F) << 21) | ((hdr[7] & 0x7F) << 14) | ((hdr[8] & 0x7F) << 7) | (hdr[9] & 0x7F)
            )
            raw = f.read(min(tag_size, 512 * 1024))
        pos = 0
        frame_map = {"TIT2": "title", "TPE1": "artist", "TPE2": "albumartist", "TALB": "album", "TCON": "genre"}
        while pos + 10 <= len(raw):
            fid = raw[pos : pos + 4].decode("ascii", errors="ignore")
            if not fid or fid[0] == "\x00":
                break
            if ver == 4:
                fsize = (
                    ((raw[pos + 4] & 0x7F) << 21) | ((raw[pos + 5] & 0x7F) << 14) | ((raw[pos + 6] & 0x7F) << 7) | (raw[pos + 7] & 0x7F)
                )
            else:
                fsize = int.from_bytes(raw[pos + 4 : pos + 8], "big")
            pos += 10
            if fsize <= 0 or pos + fsize > len(raw):
                break
            body = raw[pos : pos + fsize]
            pos += fsize
            if fid in frame_map and body:
                enc = body[0]
                payload = body[1:]
                codec = "latin-1" if enc == 0 else "utf-16" if enc == 1 else "utf-16-be" if enc == 2 else "utf-8"
                txt = payload.decode(codec, errors="ignore").replace("\x00", "").strip()
                if txt:
                    meta[frame_map[fid]] = txt
    except OSError:
        pass
    return meta


def _probe_with_ffprobe(path: Path) -> dict[str, Any]:
    ffprobe = shutil.which("ffprobe")
    if not ffprobe:
        return {}
    try:
        proc = subprocess.run(
            [ffprobe, "-v", "quiet", "-print_format", "json", "-show_format", "-show_streams", str(path)],
            capture_output=True, text=True, timeout=4.0, check=False,
        )
        if proc.returncode != 0 or not proc.stdout:
            return {}
        data = json.loads(proc.stdout)
        fmt_info = data.get("format") or {}
        tags = {str(k).lower().replace("_", "").replace(" ", ""): str(v).strip() for k, v in (fmt_info.get("tags") or {}).items() if v}
        audio_stream = next((s for s in data.get("streams") or [] if s.get("codec_type") == "audio"), {})
        out: dict[str, Any] = {}
        for k in ("title", "artist", "albumartist", "album", "genre"):
            if tags.get(k):
                out[k] = tags[k]
        if fmt_info.get("duration"):
            out["duration_sec"] = round(float(fmt_info["duration"]), 2)
        if audio_stream.get("sample_rate"):
            out["sample_rate"] = int(audio_stream["sample_rate"])
        bits = audio_stream.get("bits_per_raw_sample") or audio_stream.get("bits_per_sample")
        if bits and str(bits).isdigit() and int(bits) > 0:
            out["bit_depth"] = int(bits)
        return out
    except (OSError, ValueError, json.JSONDecodeError, subprocess.TimeoutExpired):
        return {}


def inspect_track_file(path: Path, fast: bool = False) -> Track:
    st = path.stat()
    ext = path.suffix.lower()
    fallback_artist, fallback_title, fallback_album = _parse_filename_fallback(path)
    meta: dict[str, Any] = {}
    if ext == ".flac":
        meta.update(_parse_flac_metadata(path))
    elif ext in (".m4a", ".m4b", ".mp4", ".alac"):
        meta.update(_parse_m4a_metadata(path))
    elif ext in (".opus", ".ogg", ".oga"):
        meta.update(_parse_ogg_opus_metadata(path))
    elif ext == ".wav":
        try:
            with wave.open(str(path), "rb") as wf:
                sr = wf.getframerate()
                meta["sample_rate"] = sr
                meta["bit_depth"] = wf.getsampwidth() * 8
                meta["duration_sec"] = round(wf.getnframes() / float(max(1, sr)), 2)
        except (OSError, wave.Error):
            pass
    elif ext == ".mp3":
        meta.update(_parse_id3v2_metadata(path))

    if not fast and (not meta.get("duration_sec") or not meta.get("title")):
        for k, v in _probe_with_ffprobe(path).items():
            meta.setdefault(k, v)

    # Prefer ALBUMARTIST when present and not a generic compilation label so feature-heavy albums
    # (e.g. The Notorious B.I.G. - Duets, 2Pac - All Eyez On Me) stay grouped under ONE real artist!
    raw_artist = str(meta.get("artist") or "").strip()
    raw_albumartist = str(meta.get("albumartist") or "").strip()
    generic_comp = {"various artists", "various", "va", "soundtrack", "compilation", "unknown artist", "unknown"}
    if raw_albumartist and raw_albumartist.lower() not in generic_comp:
        chosen_artist = raw_albumartist
    elif raw_artist:
        chosen_artist = raw_artist
    else:
        chosen_artist = fallback_artist

    sr = int(meta.get("sample_rate") or 44100)
    bit_depth = int(meta.get("bit_depth") or (16 if ext in LOSSLESS_EXTENSIONS else 0))
    is_lossless = ext in LOSSLESS_EXTENSIONS
    tid = hashlib.sha1(str(path.resolve()).encode("utf-8")).hexdigest()[:16]
    return Track(
        track_id=tid,
        path=str(path.resolve()),
        title=str(meta.get("title") or fallback_title),
        artist=chosen_artist,
        album=str(meta.get("album") or fallback_album),
        genre=str(meta.get("genre") or ""),
        duration_sec=float(meta.get("duration_sec") or 0.0),
        sample_rate=sr,
        bit_depth=bit_depth,
        fmt=ext.lstrip(".") or "audio",
        is_lossless=is_lossless,
        is_hires=is_lossless and (sr >= 88200 or bit_depth >= 24),
        has_art=bool(meta.get("has_art", False)),
        mtime=float(st.st_mtime),
        size=int(st.st_size),
    )


def _demo_tracks() -> list[Track]:
    raw = [
        ("N.I.B.", "Black Sabbath", "Black Sabbath (Remastered)", "Rock", 367, 96000, 24, "flac"),
        ("Paranoid", "Black Sabbath", "Paranoid", "Rock", 172, 96000, 24, "flac"),
        ("Dreams", "Fleetwood Mac", "Rumours", "Classic Rock", 257, 96000, 24, "flac"),
        ("The Chain", "Fleetwood Mac", "Rumours", "Classic Rock", 270, 96000, 24, "flac"),
        ("Giorgio by Moroder", "Daft Punk", "Random Access Memories", "Electronic", 544, 88200, 24, "flac"),
        ("Midnight City", "M83", "Hurry Up, We're Dreaming", "Synthwave", 243, 44100, 16, "flac"),
        ("Teardrop", "Massive Attack", "Mezzanine", "Trip-Hop", 330, 96000, 24, "flac"),
        ("Time", "Pink Floyd", "The Dark Side of the Moon", "Prog Rock", 413, 96000, 24, "flac"),
        ("Pneuma", "Tool", "Fear Inoculum", "Metal", 713, 96000, 24, "flac"),
        ("Aja", "Steely Dan", "Aja", "Jazz Rock", 479, 192000, 24, "flac"),
        ("Nude", "Radiohead", "In Rainbows", "Alternative", 255, 44100, 16, "flac"),
        ("Rapp Snitch Knishes", "MF DOOM", "MM..FOOD", "Hip-Hop", 172, 44100, 16, "flac"),
    ]
    out: list[Track] = []
    for title, artist, album, genre, dur, sr, bits, fmt in raw:
        tid = hashlib.sha1(f"latveria-demo:{artist}:{title}".encode("utf-8")).hexdigest()[:16]
        out.append(
            Track(
                track_id=tid, path=f"demo://{tid}", title=title, artist=artist, album=album,
                genre=genre, duration_sec=float(dur), sample_rate=sr, bit_depth=bits, fmt=fmt,
                is_lossless=True, is_hires=(sr >= 88200 or bits >= 24), has_art=False, mtime=0.0, size=0,
            )
        )
    return out


class JukeboxManager:
    """Unified Latverian Jukebox controller wired into BT Bouncer's ConfigStore & PipeWire DSP."""

    def __init__(
        self,
        config: ConfigStore,
        demo: bool = False,
        use_eq_sink_fn: Callable[[], bool] | None = None,
        log_fn: Callable[[str, str, str], None] | None = None,
    ) -> None:
        self.config = config
        self.demo = demo
        self._use_eq_sink_fn = use_eq_sink_fn
        self._log_fn = log_fn
        self._lock = threading.RLock()
        self._scan_lock = threading.Lock()

        # Library state
        self._db_path = Path(config.path).parent / "jukebox-library.db"
        self._tracks: dict[str, Track] = {}
        self._last_scan_ts = 0.0
        self._folders_scanned = 0
        self._max_depth = 0
        self._yt_search_cache: dict[tuple[str, bool], tuple[float, list[dict[str, Any]]]] = {}

        # Fair round-robin scheduler state
        self._priority_queue: deque[QueueItem] = deque()
        self._turn_order: list[str] = []
        self._display_names: dict[str, str] = {}
        self._buckets: dict[str, deque[QueueItem]] = {}
        self._current_user_key: str | None = None
        self._current_turn_played: int = 0
        self._now_playing: QueueItem | None = None
        self._history: deque[dict[str, Any]] = deque(maxlen=40)
        self._missing_requests: list[MissingRequest] = []

        # Player state
        self._mpv_bin = None if demo else shutil.which("mpv")
        self._ffplay_bin = None if demo else shutil.which("ffplay")
        self._playerctl_bin = None if demo else shutil.which("playerctl")
        self._wmctrl_bin = None if demo else shutil.which("wmctrl")
        self._xdotool_bin = None if demo else shutil.which("xdotool")
        self._ff_handoff: dict[str, Any] | None = None
        self._proc: subprocess.Popen[Any] | None = None
        self._ipc_path = ""
        self._paused = False
        self._started_at = 0.0
        self._elapsed_accum = 0.0
        self._stop_event = threading.Event()
        self._watcher_thread: threading.Thread | None = None
        self._player_thread: threading.Thread | None = None

        self._ensure_settings()
        self._init_db()
        self._lyrics = LyricsResolver(self._db_path, demo=demo)
        if demo:
            for t in _demo_tracks():
                self._tracks[t.track_id] = t
            self._last_scan_ts = time.time()
        else:
            self._load_cached()

    def _emit_log(self, kind: str, msg: str, level: str = "info") -> None:
        if self._log_fn:
            try:
                self._log_fn(kind, msg, level)
            except Exception:
                pass

    def _ensure_settings(self) -> dict[str, Any]:
        raw = self.config.get("jukebox")
        merged = default_jukebox_settings()
        if isinstance(raw, dict):
            merged.update(raw)
        if not isinstance(raw, dict):
            self.config.set_jukebox(merged)
        return merged

    def get_settings(self) -> dict[str, Any]:
        with self._lock:
            merged = default_jukebox_settings()
            raw = self.config.get("jukebox")
            if isinstance(raw, dict):
                merged.update(raw)
            return merged

    def update_settings(self, patch: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            s = self.get_settings()
            prev_dir = s["music_dir"]
            if "jukebox_name" in patch and str(patch["jukebox_name"]).strip():
                s["jukebox_name"] = str(patch["jukebox_name"]).strip()[:60]
            if "host_name" in patch and str(patch["host_name"]).strip():
                s["host_name"] = str(patch["host_name"]).strip()[:32]
            if "music_dir" in patch and str(patch["music_dir"]).strip():
                parts = [str(Path(p.strip()).expanduser()) for p in re.split(r"[,;\n]+", str(patch["music_dir"])) if p.strip()]
                if parts:
                    s["music_dir"] = ", ".join(parts)
            if "songs_per_turn" in patch:
                s["songs_per_turn"] = max(1, min(5, int(patch["songs_per_turn"])))
            if "max_track_minutes" in patch:
                s["max_track_minutes"] = max(0, min(60, int(patch["max_track_minutes"])))
            if "block_duplicates" in patch:
                s["block_duplicates"] = bool(patch["block_duplicates"])
            if "guest_queue_frozen" in patch:
                s["guest_queue_frozen"] = bool(patch["guest_queue_frozen"])
            if "auto_queue_fulfilled" in patch:
                s["auto_queue_fulfilled"] = bool(patch["auto_queue_fulfilled"])
            if "allow_youtube_guests" in patch:
                s["allow_youtube_guests"] = bool(patch["allow_youtube_guests"])
            if "youtube_api_key" in patch and isinstance(patch["youtube_api_key"], str):
                s["youtube_api_key"] = patch["youtube_api_key"].strip()[:120]
            if "volume" in patch:
                s["volume"] = max(0, min(100, int(patch["volume"])))
                self._send_mpv_ipc(["set_property", "volume", s["volume"]])
            self.config.set_jukebox(s)
        if s["music_dir"] != prev_dir:
            self.scan_library()
        return s

    def _init_db(self) -> None:
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self._db_path)) as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS tracks (
                    track_id TEXT PRIMARY KEY, path TEXT UNIQUE NOT NULL, title TEXT NOT NULL,
                    artist TEXT NOT NULL, album TEXT NOT NULL, genre TEXT NOT NULL,
                    duration_sec REAL NOT NULL, sample_rate INTEGER NOT NULL, bit_depth INTEGER NOT NULL,
                    fmt TEXT NOT NULL, is_lossless INTEGER NOT NULL, is_hires INTEGER NOT NULL,
                    has_art INTEGER NOT NULL, mtime REAL NOT NULL, size INTEGER NOT NULL
                )
                """
            )
            conn.commit()

    def _load_cached(self) -> None:
        with self._lock, closing(sqlite3.connect(self._db_path)) as conn:
            rows = conn.execute(
                "SELECT track_id, path, title, artist, album, genre, duration_sec, sample_rate, "
                "bit_depth, fmt, is_lossless, is_hires, has_art, mtime, size FROM tracks"
            ).fetchall()
            self._tracks = {}
            for r in rows:
                t = Track(
                    track_id=r[0], path=r[1], title=r[2], artist=r[3], album=r[4], genre=r[5],
                    duration_sec=float(r[6]), sample_rate=int(r[7]), bit_depth=int(r[8]), fmt=r[9],
                    is_lossless=bool(r[10]), is_hires=bool(r[11]), has_art=bool(r[12]),
                    mtime=float(r[13]), size=int(r[14]),
                )
                if Path(t.path).is_file():
                    self._tracks[t.track_id] = t

    def scan_library(self) -> dict[str, int]:
        if self.demo:
            self._last_scan_ts = time.time()
            return {"total": len(self._tracks), "added": 0, "removed": 0}
        if not self._scan_lock.acquire(blocking=False):
            with self._lock:
                return {"total": len(self._tracks), "added": 0, "removed": 0}
        try:
            raw_dirs = str(self.get_settings()["music_dir"] or "").strip()
            roots: list[Path] = []
            for part in re.split(r"[,;\n]+", raw_dirs):
                cleaned = part.strip()
                if not cleaned:
                    continue
                p_root = Path(cleaned).expanduser()
                if p_root.exists():
                    roots.append(p_root)
            if not roots:
                self._last_scan_ts = time.time()
                return {"total": len(self._tracks), "added": 0, "removed": 0, "folders": 0, "max_depth": 0}

            discovered: dict[str, tuple[float, int]] = {}
            visited_dirs: set[tuple[int, int]] = set()
            folders_scanned = 0
            max_depth = 0

            for root_dir in roots:
                base_depth = len(root_dir.resolve().parts)
                for cur_root, dirs, files in os.walk(root_dir, followlinks=True):
                    cur_path = Path(cur_root)
                    try:
                        dst = cur_path.stat()
                        dir_key = (int(dst.st_dev), int(dst.st_ino))
                        if dir_key in visited_dirs:
                            dirs[:] = []
                            continue
                        visited_dirs.add(dir_key)
                    except OSError:
                        dirs[:] = []
                        continue

                    folders_scanned += 1
                    depth = max(0, len(cur_path.parts) - base_depth)
                    if depth > max_depth:
                        max_depth = depth

                    # Keep walking arbitrarily deep (including nested Music/Music/... folders);
                    # only skip hidden dot-directories and cycle targets.
                    safe_dirs: list[str] = []
                    for d in dirs:
                        if d.startswith("."):
                            continue
                        try:
                            sub_st = (cur_path / d).stat()
                            if (int(sub_st.st_dev), int(sub_st.st_ino)) in visited_dirs:
                                continue
                        except OSError:
                            continue
                        safe_dirs.append(d)
                    dirs[:] = safe_dirs

                    for fn in files:
                        if fn.startswith("."):
                            continue
                        p = cur_path / fn
                        if p.suffix.lower() not in AUDIO_EXTENSIONS:
                            continue
                        try:
                            st = p.stat()
                            discovered[str(p.resolve())] = (float(st.st_mtime), int(st.st_size))
                        except OSError:
                            continue

            self._folders_scanned = folders_scanned
            self._max_depth = max_depth

            with self._lock:
                existing_meta = {t.path: (t.track_id, t.mtime, t.size) for t in self._tracks.values()}

            to_inspect: list[tuple[str, bool]] = []
            for fpath, (mtime, size) in discovered.items():
                ex = existing_meta.get(fpath)
                if ex and abs(ex[1] - mtime) < 0.01 and ex[2] == size:
                    continue
                to_inspect.append((fpath, ex is None))

            # Use instant native header/ID3v2 parsing when scanning large libraries (>150 tracks)
            # so thousands of files index in seconds instead of spawning thousands of ffprobe calls.
            fast_mode = len(to_inspect) > 150
            new_tracks: list[Track] = []
            batch: list[tuple[Track, bool]] = []

            def _flush_batch(items: list[tuple[Track, bool]]) -> None:
                if not items:
                    return
                with self._lock:
                    for tr, _ in items:
                        self._tracks[tr.track_id] = tr
                with closing(sqlite3.connect(self._db_path)) as conn:
                    conn.executemany(
                        """
                        INSERT OR REPLACE INTO tracks (
                            track_id, path, title, artist, album, genre, duration_sec,
                            sample_rate, bit_depth, fmt, is_lossless, is_hires, has_art, mtime, size
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        [
                            (
                                t.track_id, t.path, t.title, t.artist, t.album, t.genre, t.duration_sec,
                                t.sample_rate, t.bit_depth, t.fmt, int(t.is_lossless), int(t.is_hires),
                                int(t.has_art), t.mtime, t.size,
                            )
                            for t, _ in items
                        ],
                    )
                    conn.commit()

            for fpath, is_new in to_inspect:
                try:
                    t = inspect_track_file(Path(fpath), fast=fast_mode)
                except OSError:
                    continue
                if is_new:
                    new_tracks.append(t)
                batch.append((t, is_new))
                if len(batch) >= 100:
                    _flush_batch(batch)
                    batch = []
            _flush_batch(batch)

            with self._lock:
                removed_ids = [tid for tid, t in self._tracks.items() if t.path not in discovered]
                for tid in removed_ids:
                    self._tracks.pop(tid, None)
                total = len(self._tracks)
                self._last_scan_ts = time.time()

            if removed_ids:
                with closing(sqlite3.connect(self._db_path)) as conn:
                    conn.executemany("DELETE FROM tracks WHERE track_id = ?", [(tid,) for tid in removed_ids])
                    conn.commit()

            if new_tracks:
                self._match_new_tracks(new_tracks)
            return {"total": total, "added": len(new_tracks), "removed": len(removed_ids)}
        finally:
            self._scan_lock.release()

    def start(self) -> None:
        self._stop_event.clear()
        if not self.demo and not (self._watcher_thread and self._watcher_thread.is_alive()):
            def _watch() -> None:
                self.scan_library()
                while not self._stop_event.wait(4.0):
                    try:
                        self.scan_library()
                    except Exception:
                        pass
            self._watcher_thread = threading.Thread(target=_watch, name="bouncer-jukebox-watch", daemon=True)
            self._watcher_thread.start()

        if not (self._player_thread and self._player_thread.is_alive()):
            def _play_loop() -> None:
                while not self._stop_event.wait(0.4):
                    try:
                        self._tick_player()
                    except Exception:
                        pass
            self._player_thread = threading.Thread(target=_play_loop, name="bouncer-jukebox-player", daemon=True)
            self._player_thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        self._kill_proc()
        self._reclaim_firefox_handoff("shutdown")
        for th in (self._watcher_thread, self._player_thread):
            if th and th.is_alive():
                th.join(timeout=1.5)

    def search(
        self,
        query: str = "",
        artist: str = "",
        album: str = "",
        limit: int = 0,
        hide_live: bool = True,
    ) -> dict[str, Any]:
        def _norm_search(text: str) -> str:
            t = text.lower().replace("’", "'").replace("`", "'")
            # Strip apostrophes inside words ("don't" -> "dont", "n'" -> "n")
            t = re.sub(r"['\"]+", "", t)
            # Turn punctuation/separators into spaces
            return re.sub(r"[^a-z0-9]+", " ", t).strip()

        def _compact_search(text: str) -> str:
            return re.sub(r"[^a-z0-9]+", "", text.lower())

        artist_aliases: list[tuple[tuple[str, ...], tuple[str, ...]]] = [
            (("biggie", "biggie smalls", "big poppa"), ("notorious b i g", "notorious big", "notoriousbig")),
            (("tupac", "tupac shakur", "makaveli"), ("2pac",)),
            (("2pac",), ("tupac",)),
            (("snoop", "snoop doggy dogg"), ("snoop dogg",)),
            (("diddy", "p diddy", "sean combs"), ("puff daddy", "p diddy", "diddy")),
            (("jay z", "jayz", "hov"), ("jay z", "jayz")),
            (("dre",), ("dr dre",)),
            (("wu tang", "wutang"), ("wu tang clan", "wu tang")),
            (("nwa",), ("n w a", "nwa")),
            (("acdc",), ("ac dc", "acdc")),
            (("eazy e", "eazye"), ("eazy e",)),
            (("outkast", "out cast"), ("outkast",)),
        ]

        q_norm = _norm_search(query)
        q_tokens = [tok for tok in q_norm.split() if tok]
        q_compact = _compact_search(query)

        # Build alternate normalized query forms for common artist nicknames (e.g. "Biggie" -> "notorious b i g")
        alt_query_variants: list[tuple[list[str], str]] = []
        if q_norm:
            for triggers, targets in artist_aliases:
                for trig in triggers:
                    if re.search(rf"(?:^|\s){re.escape(trig)}(?:\s|$)", q_norm):
                        for tgt in targets:
                            replaced = re.sub(rf"(?:^|\s){re.escape(trig)}(?:\s|$)", f" {tgt} ", q_norm).strip()
                            replaced = re.sub(r"\s+", " ", replaced)
                            toks = [x for x in replaced.split() if x]
                            comp = _compact_search(replaced)
                            if toks and (toks, comp) not in alt_query_variants:
                                alt_query_variants.append((toks, comp))

        artist_l = artist.strip().lower()
        album_l = album.strip().lower()
        wants_live = any(tok in ("live", "unplugged", "concert", "bootleg") for tok in q_tokens)
        filter_live = bool(hide_live and not wants_live)

        live_title_re = re.compile(
            r"(?:[\(\[\-–,]\s*(?:live|unplugged|in concert|mtv unplugged|acoustic live|live version|live recording|concert|bootleg)\b"
            r"|\blive\s+(?:at|from|in|on|@|version|recording|session|sessions|performance|album|cd|disc|vol|shit|\d{4})\b"
            r"|\b(?:unplugged|in concert|bootleg|on stage)\b)",
            re.IGNORECASE,
        )
        live_folder_re = re.compile(r"\b(?:live|unplugged|concert|bootleg)\b", re.IGNORECASE)

        def _is_live_track(t: Track) -> bool:
            p = Path(t.path)
            parent_text = " ".join(p.parts[-3:-1]) if len(p.parts) >= 3 else (p.parent.name if p.parent else "")
            return bool(
                live_title_re.search(t.title)
                or live_title_re.search(p.stem)
                or live_folder_re.search(t.album)
                or live_folder_re.search(parent_text)
            )

        with self._lock:
            items = list(self._tracks.values())

        scored: list[tuple[int, int, str, str, str, Track]] = []
        artist_counts: dict[str, int] = {}
        album_counts: dict[str, int] = {}
        hidden_live_count = 0

        for t in items:
            is_live = _is_live_track(t)
            if filter_live and is_live:
                hidden_live_count += 1
                continue
            artist_counts[t.artist] = artist_counts.get(t.artist, 0) + 1
            if artist_l and t.artist.lower() != artist_l:
                continue
            if q_tokens:
                raw_hay = f"{t.title} {t.artist} {t.album} {t.genre} {t.path}"
                hay_norm = _norm_search(raw_hay)
                hay_compact = _compact_search(raw_hay)
                matched = all(tok in hay_norm for tok in q_tokens) or (
                    len(q_compact) >= 3 and q_compact in hay_compact
                )
                if not matched and alt_query_variants:
                    for alt_toks, alt_comp in alt_query_variants:
                        if all(tok in hay_norm for tok in alt_toks) or (len(alt_comp) >= 3 and alt_comp in hay_compact):
                            matched = True
                            break
                if not matched:
                    continue
            album_label = t.album or "Single / Loose"
            album_counts[album_label] = album_counts.get(album_label, 0) + 1
            if album_l and album_label.lower() != album_l:
                continue

            lp = 12 if (is_live and not wants_live) else 0
            lossless_bonus = -1 if t.is_lossless else 0
            if q_tokens:
                title_n = _norm_search(t.title)
                artist_n = _norm_search(t.artist)
                album_n = _norm_search(album_label)
                match_score = (
                    (-6 if q_norm in title_n else 0)
                    + (-4 if title_n.startswith(q_tokens[0]) else 0)
                    + (-3 if q_norm in artist_n else 0)
                    + (-2 if artist_n.startswith(q_tokens[0]) else 0)
                    + (-2 if album_n.startswith(q_tokens[0]) else 0)
                )
            else:
                match_score = 0
            # Keep tracks within the same album together in filename/track order
            scored.append(
                (
                    lp + match_score,
                    lossless_bonus,
                    t.artist.lower(),
                    album_label.lower(),
                    Path(t.path).name.lower(),
                    t,
                )
            )

        scored.sort(key=lambda row: row[:5])
        artists = [
            {"artist": a, "count": c}
            for a, c in sorted(artist_counts.items(), key=lambda kv: (-kv[1], kv[0].lower()))
        ]
        # Rank real multi-track albums first; hide 1-track loose singles in unfiltered browse view
        raw_albums = sorted(album_counts.items(), key=lambda kv: (-kv[1], kv[0].lower()))
        if not artist_l and not q_tokens:
            multi = [kv for kv in raw_albums if kv[1] >= 2 and kv[0].lower() not in ("single", "single / loose", "unknown album")]
            if multi:
                raw_albums = multi
        albums = [{"album": al, "count": c} for al, c in raw_albums]
        result_rows = scored if limit <= 0 else scored[:limit]
        return {
            "tracks": [row[5].to_dict() for row in result_rows],
            "total_matches": len(scored),
            "hidden_live_count": hidden_live_count,
            "artists": artists[:200],
            "albums": albums[:200],
            "stats": self._library_stats(),
        }

    def get_cover_art(self, track_id: str) -> tuple[bytes, str] | None:
        with self._lock:
            t = self._tracks.get(track_id)
        if not t or self.demo or not t.has_art:
            return None
        p = Path(t.path)
        return _extract_flac_art(p) if p.suffix.lower() == ".flac" else None

    def _is_dup(self, track_id: str) -> bool:
        if self._now_playing and self._now_playing.track.get("track_id") == track_id:
            return True
        if any(i.track.get("track_id") == track_id for i in self._priority_queue):
            return True
        return any(i.track.get("track_id") == track_id for b in self._buckets.values() for i in b)

    def enqueue(self, track_id: str, requester: str, is_host: bool = False, priority: bool = False) -> QueueItem:
        s = self.get_settings()
        if not is_host and s["guest_queue_frozen"]:
            raise ValueError("Guest requests are currently paused by the Host.")
        with self._lock:
            track = self._tracks.get(track_id)
            if not track:
                raise ValueError("Track not found in library.")
            max_min = int(s["max_track_minutes"])
            if not is_host and max_min > 0 and track.duration_sec > max_min * 60:
                raise ValueError(f"Track exceeds the {max_min}-minute guest length limit.")
            if not is_host and s["block_duplicates"] and self._is_dup(track.track_id):
                raise ValueError(f"'{track.title}' is already playing or in the queue.")

            clean_name = _norm_user(requester)
            ukey = clean_name.lower()
            item = QueueItem(
                queue_id=secrets.token_hex(6),
                track=track.to_dict(),
                requester=clean_name,
                is_host=is_host,
                priority=bool(priority and is_host),
                added_at=time.time(),
            )
            if item.priority:
                self._priority_queue.append(item)
                self._emit_log("jukebox", f"Host Doom Priority: {track.artist} — {track.title}", "warn")
            else:
                if ukey not in self._buckets:
                    self._buckets[ukey] = deque()
                if ukey not in self._turn_order:
                    self._turn_order.append(ukey)
                self._display_names[ukey] = clean_name
                self._buckets[ukey].append(item)
                self._emit_log("jukebox", f"{clean_name} queued {track.artist} — {track.title}", "info")

        if self._now_playing is None:
            nxt = self._pop_next()
            if nxt:
                self._start_item(nxt)
        return item

    def _pop_next(self) -> QueueItem | None:
        with self._lock:
            if self._now_playing:
                self._history.appendleft(
                    {
                        "title": self._now_playing.track.get("title"),
                        "artist": self._now_playing.track.get("artist"),
                        "requester": self._now_playing.requester,
                        "played_at": time.strftime("%H:%M:%S"),
                    }
                )
            if self._priority_queue:
                nxt = self._priority_queue.popleft()
                nxt.turn_slot = 1
                self._now_playing = nxt
                return nxt

            spt = max(1, min(5, int(self.get_settings()["songs_per_turn"])))
            active = [u for u in self._turn_order if self._buckets.get(u)]
            if not active:
                self._now_playing = None
                self._current_user_key = None
                self._current_turn_played = 0
                return None

            if self._current_user_key in active and self._current_turn_played < spt:
                chosen = self._current_user_key
                self._current_turn_played += 1
            else:
                if self._current_user_key in self._turn_order:
                    idx = self._turn_order.index(self._current_user_key)
                    ordered = self._turn_order[idx + 1 :] + self._turn_order[: idx + 1]
                    chosen = next((u for u in ordered if self._buckets.get(u)), active[0])
                else:
                    chosen = active[0]
                self._current_user_key = chosen
                self._current_turn_played = 1

            nxt = self._buckets[chosen].popleft()
            nxt.turn_slot = self._current_turn_played
            self._now_playing = nxt
            return nxt

    def preview_queue(self) -> list[dict[str, Any]]:
        with self._lock:
            spt = max(1, min(5, int(self.get_settings()["songs_per_turn"])))
            out: list[dict[str, Any]] = []
            for item in self._priority_queue:
                d = item.to_dict()
                d["turn_slot"] = 0
                out.append(d)

            sim_buckets = {u: deque(q) for u, q in self._buckets.items() if q}
            if not sim_buckets:
                return out
            sim_order = [u for u in self._turn_order if u in sim_buckets]
            sim_cur = self._current_user_key
            sim_played = self._current_turn_played

            while any(sim_buckets.values()):
                if sim_cur in sim_buckets and sim_buckets[sim_cur] and sim_played < spt:
                    chosen = sim_cur
                    sim_played += 1
                else:
                    if sim_cur in self._turn_order:
                        idx = self._turn_order.index(sim_cur)
                        ordered = self._turn_order[idx + 1 :] + self._turn_order[: idx + 1]
                        chosen = next((u for u in ordered if sim_buckets.get(u)), None)
                    else:
                        chosen = next((u for u in sim_order if sim_buckets.get(u)), None)
                    if not chosen:
                        break
                    sim_cur = chosen
                    sim_played = 1
                item = sim_buckets[chosen].popleft()
                d = item.to_dict()
                d["turn_slot"] = sim_played
                out.append(d)
            return out

    def skip(self) -> QueueItem | None:
        self._kill_proc()
        self._reclaim_firefox_handoff("skipped by Host")
        nxt = self._pop_next()
        if nxt:
            self._start_item(nxt)
            self._emit_log("jukebox", f"Skipped to {nxt.track.get('artist')} — {nxt.track.get('title')}.", "info")
        return nxt

    def toggle_pause(self) -> bool:
        with self._lock:
            if self._now_playing is None:
                return False
            has_ff = bool(self._ff_handoff)
            if self._paused:
                self._paused = False
                self._started_at = time.time()
                self._send_mpv_ipc(["set_property", "pause", False])
                new_paused = False
            else:
                self._elapsed_accum += max(0.0, time.time() - self._started_at)
                self._paused = True
                self._send_mpv_ipc(["set_property", "pause", True])
                new_paused = True
        if has_ff:
            self._control_firefox_mpris("pause" if new_paused else "play")
        return new_paused

    def veto(self, queue_id: str) -> bool:
        with self._lock:
            for q in (self._priority_queue, *self._buckets.values()):
                for item in list(q):
                    if item.queue_id == queue_id:
                        q.remove(item)
                        self._emit_log("jukebox", f"Host vetoed '{item.track.get('title')}'.", "warn")
                        return True
            return False

    def promote(self, queue_id: str) -> bool:
        with self._lock:
            for q in self._buckets.values():
                for item in list(q):
                    if item.queue_id == queue_id:
                        q.remove(item)
                        item.priority = True
                        self._priority_queue.appendleft(item)
                        self._emit_log("jukebox", f"Promoted '{item.track.get('title')}' to Play Next.", "warn")
                        return True
            return False

    def clear_guests(self) -> int:
        removed = 0
        with self._lock:
            for u, q in list(self._buckets.items()):
                kept = deque([i for i in q if i.is_host])
                removed += len(q) - len(kept)
                self._buckets[u] = kept
        self._emit_log("jukebox", f"Cleared {removed} guest track(s) from jukebox queue.", "warn")
        return removed

    def submit_missing_request(self, requester: str, query: str, artist: str = "", title: str = "") -> MissingRequest:
        clean_req = _norm_user(requester)
        clean_q = query.strip()[:120]
        if not clean_q and not title.strip():
            raise ValueError("Please enter a song or artist name.")
        if not clean_q:
            clean_q = f"{artist.strip()} - {title.strip()}".strip(" -")
        req = MissingRequest(
            request_id=secrets.token_hex(5), requester=clean_req, query=clean_q,
            artist=artist.strip()[:80], title=title.strip()[:80], status="pending",
            matched_track_id=None, matched_label="", created_at=time.time(),
        )
        with self._lock:
            self._missing_requests.insert(0, req)
            self._missing_requests = self._missing_requests[:80]
        self._emit_log("jukebox", f"{clean_req} requested missing track: {clean_q}", "warn")
        return req

    def dismiss_missing_request(self, request_id: str) -> bool:
        with self._lock:
            for r in self._missing_requests:
                if r.request_id == request_id:
                    r.status = "dismissed"
                    return True
            return False

    def _match_new_tracks(self, new_tracks: list[Track]) -> None:
        auto_q = bool(self.get_settings().get("auto_queue_fulfilled", True))
        with self._lock:
            for req in [r for r in self._missing_requests if r.status == "pending"]:
                rtoks = _match_tokens(f"{req.artist} {req.title} {req.query}")
                if not rtoks:
                    continue
                for tr in new_tracks:
                    ttoks = _match_tokens(f"{tr.artist} {tr.title} {tr.album} {tr.path}")
                    ov = rtoks & ttoks
                    if len(ov) >= min(len(rtoks), 2) and (len(ov) / len(rtoks)) >= 0.65:
                        req.matched_track_id = tr.track_id
                        req.matched_label = f"{tr.artist} — {tr.title}"
                        req.status = "ready"
                        self._emit_log("jukebox", f"New file matched {req.requester}'s request: {req.matched_label}!", "success")
                        if auto_q:
                            try:
                                self.enqueue(tr.track_id, requester=req.requester, is_host=False)
                                req.status = "queued"
                            except ValueError:
                                pass
                        break

    def demo_drop_track(self, artist: str, title: str) -> Track:
        tid = hashlib.sha1(f"demo-drop:{artist}:{title}:{time.time()}".encode("utf-8")).hexdigest()[:16]
        t = Track(
            track_id=tid, path=f"demo://{tid}", title=title.strip() or "New Track",
            artist=artist.strip() or "Artist", album="Live Drop", genre="Added Live",
            duration_sec=240.0, sample_rate=96000, bit_depth=24, fmt="flac",
            is_lossless=True, is_hires=True, has_art=False, mtime=time.time(), size=40_000_000,
        )
        with self._lock:
            self._tracks[t.track_id] = t
        self._match_new_tracks([t])
        return t

    def search_youtube(self, query: str, limit: int = 8, hide_live: bool = True) -> list[dict[str, Any]]:
        clean_q = (query or "").strip()
        if len(clean_q) < 2:
            return []
        if self.demo:
            vid = hashlib.sha1(clean_q.lower().encode("utf-8")).hexdigest()[:11]
            return [
                {
                    "video_id": vid,
                    "track_id": f"yt_{vid}",
                    "title": f"{clean_q} (Official Audio)",
                    "artist": "YouTube Music",
                    "album": "YouTube Music Stream",
                    "duration_sec": 225.0,
                    "youtube_id": vid,
                    "youtube_url": f"https://music.youtube.com/watch?v={vid}",
                    "quality_badge": "YT MUSIC",
                    "source": "youtube",
                }
            ]
        cache_key = (clean_q.lower(), bool(hide_live))
        now = time.time()
        with self._lock:
            cached = self._yt_search_cache.get(cache_key)
            if cached and (now - cached[0]) < 300.0:
                return list(cached[1][:limit])
            api_key = str(self.get_settings().get("youtube_api_key") or "")

        results = search_youtube_videos(clean_q, limit=max(8, limit), hide_live=hide_live, api_key=api_key)
        with self._lock:
            if len(self._yt_search_cache) > 120:
                self._yt_search_cache.clear()
            self._yt_search_cache[cache_key] = (now, results)
        return list(results[:limit])

    def enqueue_youtube(
        self,
        url_or_id: str,
        requester: str,
        title: str = "",
        artist: str = "",
        is_host: bool = False,
        priority: bool = False,
        request_id: str = "",
        alt_video_ids: list[str] | None = None,
        duration_sec: float = 0.0,
    ) -> QueueItem:
        s = self.get_settings()
        if not is_host and s["guest_queue_frozen"]:
            raise ValueError("Guest requests are currently paused by the Host.")
        if not is_host and not s.get("allow_youtube_guests", True):
            raise ValueError("YouTube Music streaming is currently restricted to Host only.")
        video_id = extract_youtube_video_id(url_or_id)
        if not video_id:
            raise ValueError("Invalid YouTube track selection.")

        track_id = f"yt_{video_id}"
        clean_title = title.strip()[:120]
        clean_artist = artist.strip()[:80]
        if not clean_title and not self.demo:
            oe_title, oe_author = fetch_youtube_oembed(video_id)
            if oe_title:
                clean_title = oe_title[:120]
            if not clean_artist and oe_author:
                clean_artist = oe_author[:80]
        if not clean_title:
            clean_title = f"YouTube Track ({video_id})"
        if not clean_artist:
            clean_artist = "YouTube Music"

        clean_alts: list[str] = []
        for raw_alt in (alt_video_ids or []):
            av = extract_youtube_video_id(str(raw_alt))
            if av and av != video_id and av not in clean_alts:
                clean_alts.append(av)
            if len(clean_alts) >= 6:
                break

        yt_track = {
            "track_id": track_id,
            "path": f"youtube://{video_id}",
            "youtube_id": video_id,
            "alt_video_ids": clean_alts,
            "youtube_url": f"https://music.youtube.com/watch?v={video_id}",
            "title": clean_title,
            "artist": clean_artist,
            "album": "YouTube Music Stream",
            "genre": "Stream",
            "duration_sec": max(0.0, float(duration_sec or 0.0)),
            "sample_rate": 48000,
            "bit_depth": 16,
            "fmt": "youtube",
            "is_lossless": False,
            "is_hires": False,
            "has_art": False,
            "quality_badge": "YT STREAM",
        }

        with self._lock:
            if not is_host and s["block_duplicates"] and self._is_dup(track_id):
                raise ValueError(f"'{clean_title}' is already playing or in the queue.")
            clean_name = _norm_user(requester)
            ukey = clean_name.lower()
            item = QueueItem(
                queue_id=secrets.token_hex(6),
                track=yt_track,
                requester=clean_name,
                is_host=is_host,
                priority=bool(priority and is_host),
                added_at=time.time(),
            )
            if item.priority:
                self._priority_queue.append(item)
                self._emit_log("jukebox", f"Host Priority YouTube Stream: {clean_artist} — {clean_title}", "warn")
            else:
                if ukey not in self._buckets:
                    self._buckets[ukey] = deque()
                if ukey not in self._turn_order:
                    self._turn_order.append(ukey)
                self._display_names[ukey] = clean_name
                self._buckets[ukey].append(item)
                self._emit_log("jukebox", f"{clean_name} queued YouTube stream: {clean_artist} — {clean_title}", "info")

            if request_id:
                for r in self._missing_requests:
                    if r.request_id == request_id:
                        r.matched_track_id = track_id
                        r.matched_label = f"YT Stream: {clean_title}"
                        r.status = "queued"
                        break

        if self._now_playing is None:
            nxt = self._pop_next()
            if nxt:
                self._start_item(nxt)
        return item

    def mark_youtube_ended(self, queue_id: str = "") -> bool:
        """Advance cleanly when the official YouTube IFrame or Firefox handoff finishes a streamed track."""
        with self._lock:
            cur = self._now_playing
            if cur is None:
                return False
            if not str(cur.track.get("path", "")).startswith("youtube://"):
                return False
            if queue_id and cur.queue_id != queue_id:
                return False
            had_ff = bool(self._ff_handoff and (not queue_id or self._ff_handoff.get("queue_id") == queue_id))
        if had_ff:
            self._reclaim_firefox_handoff("track finished")
        nxt = self._pop_next()
        if nxt:
            self._start_item(nxt)
        return True

    def _gui_env(self) -> dict[str, str]:
        env = os.environ.copy()
        if not env.get("DISPLAY") and not env.get("WAYLAND_DISPLAY"):
            env["DISPLAY"] = ":0"
        if not env.get("XAUTHORITY"):
            xauth = Path.home() / ".Xauthority"
            if xauth.exists():
                env["XAUTHORITY"] = str(xauth)
        if not env.get("DBUS_SESSION_BUS_ADDRESS") and hasattr(os, "getuid"):
            bus = f"/run/user/{os.getuid()}/bus"
            if os.path.exists(bus):
                env["DBUS_SESSION_BUS_ADDRESS"] = f"unix:path={bus}"
        return env

    def _list_x11_windows(self) -> list[tuple[str, str]]:
        """Return [(window_id, title), ...] on X11 via wmctrl or xdotool."""
        env = self._gui_env()
        out: list[tuple[str, str]] = []
        if self._wmctrl_bin:
            try:
                proc = subprocess.run(
                    [self._wmctrl_bin, "-l"],
                    capture_output=True, text=True, timeout=2.0, check=False, env=env,
                )
                if proc.returncode == 0:
                    for line in proc.stdout.splitlines():
                        parts = line.split(None, 3)
                        if len(parts) >= 4:
                            out.append((parts[0], parts[3].strip()))
                    return out
            except (OSError, subprocess.TimeoutExpired):
                pass
        if self._xdotool_bin:
            try:
                proc = subprocess.run(
                    [self._xdotool_bin, "search", "--onlyvisible", "--name", "."],
                    capture_output=True, text=True, timeout=2.0, check=False, env=env,
                )
                if proc.returncode == 0:
                    for wid in proc.stdout.splitlines():
                        wid = wid.strip()
                        if not wid:
                            continue
                        nm = subprocess.run(
                            [self._xdotool_bin, "getwindowname", wid],
                            capture_output=True, text=True, timeout=1.0, check=False, env=env,
                        )
                        out.append((wid, (nm.stdout or "").strip()))
            except (OSError, subprocess.TimeoutExpired):
                pass
        return out

    def _find_firefox_mpris_player(self) -> str | None:
        if not self._playerctl_bin:
            return None
        env = self._gui_env()
        try:
            proc = subprocess.run(
                [self._playerctl_bin, "-l"],
                capture_output=True, text=True, timeout=1.5, check=False, env=env,
            )
            if proc.returncode != 0:
                return None
            ff_players = [p.strip() for p in proc.stdout.splitlines() if p.strip().lower().startswith("firefox")]
            if not ff_players:
                return None
            if len(ff_players) == 1:
                return ff_players[0]
            # Prefer whichever Firefox MPRIS instance is actively Playing
            for pl in ff_players:
                st = subprocess.run(
                    [self._playerctl_bin, "-p", pl, "status"],
                    capture_output=True, text=True, timeout=1.0, check=False, env=env,
                )
                if (st.stdout or "").strip().lower() == "playing":
                    return pl
            return ff_players[0]
        except (OSError, subprocess.TimeoutExpired):
            return None

    def _query_firefox_mpris(self) -> tuple[str, str, float, float, str] | None:
        """Return (player, status, length_sec, pos_sec, title) for active Firefox MPRIS session."""
        pl = self._find_firefox_mpris_player()
        if not pl or not self._playerctl_bin:
            return None
        env = self._gui_env()
        try:
            proc = subprocess.run(
                [
                    self._playerctl_bin, "-p", pl, "metadata", "--format",
                    "{{status}}\t{{mpris:length}}\t{{position}}\t{{xesam:title}}",
                ],
                capture_output=True, text=True, timeout=1.5, check=False, env=env,
            )
            if proc.returncode != 0 or not proc.stdout.strip():
                return None
            parts = proc.stdout.strip().split("\t", 3)
            while len(parts) < 4:
                parts.append("")
            status = parts[0].strip()
            try:
                length_sec = float(int(parts[1].strip())) / 1_000_000.0 if parts[1].strip().isdigit() else 0.0
            except ValueError:
                length_sec = 0.0
            try:
                pos_sec = float(int(parts[2].strip())) / 1_000_000.0 if parts[2].strip().isdigit() else 0.0
            except ValueError:
                pos_sec = 0.0
            title = parts[3].strip()
            return pl, status, length_sec, pos_sec, title
        except (OSError, subprocess.TimeoutExpired):
            return None

    def _control_firefox_mpris(self, action: str) -> bool:
        pl = self._find_firefox_mpris_player()
        if not pl or not self._playerctl_bin:
            return False
        env = self._gui_env()
        try:
            proc = subprocess.run(
                [self._playerctl_bin, "-p", pl, action],
                capture_output=True, text=True, timeout=1.5, check=False, env=env,
            )
            return proc.returncode == 0
        except (OSError, subprocess.TimeoutExpired):
            return False

    def _focus_jukebox_window(self) -> None:
        """Raise & focus our Latveria TouchTunes / BT Bouncer browser window back on top of the TV."""
        env = self._gui_env()
        protected_words = ("latveria", "touchtunes", "bt bouncer", "host console", "ifi go blu")
        for wid, wtitle in self._list_x11_windows():
            if any(p in wtitle.lower() for p in protected_words):
                if self._wmctrl_bin:
                    subprocess.run([self._wmctrl_bin, "-ia", wid], capture_output=True, timeout=1.5, check=False, env=env)
                elif self._xdotool_bin:
                    subprocess.run([self._xdotool_bin, "windowactivate", wid], capture_output=True, timeout=1.5, check=False, env=env)
                return

    def _reclaim_firefox_handoff(self, reason: str = "") -> None:
        """Stop Firefox YouTube playback, close ONLY the dedicated spawned YouTube window, and refocus our Jukebox."""
        with self._lock:
            handoff = self._ff_handoff
            self._ff_handoff = None
        if not handoff:
            return
        if self.demo:
            self._emit_log("jukebox", f"[Demo] Reclaimed control from Firefox YouTube ({reason or 'done'}).", "info")
            return

        # 1. Immediately pause Firefox media so YouTube Autoplay never starts a second random song
        self._control_firefox_mpris("pause")

        # 2. Close ONLY the dedicated YouTube window spawned for this track (never touch Rob's main Jukebox window!)
        env = self._gui_env()
        baseline: set[str] = set(handoff.get("baseline_windows") or [])
        windows = self._list_x11_windows()
        closed_any = False
        protected_words = ("latveria", "touchtunes", "bt bouncer", "host console", "ifi go blu")

        for wid, wtitle in windows:
            tl = wtitle.lower()
            if any(p in tl for p in protected_words):
                continue
            if baseline:
                is_spawned_yt = (wid not in baseline) and ("youtube" in tl or "mozilla firefox" in tl)
            else:
                is_spawned_yt = ("youtube music" in tl) or ("- youtube" in tl)
            if is_spawned_yt:
                if self._wmctrl_bin:
                    subprocess.run([self._wmctrl_bin, "-ic", wid], capture_output=True, timeout=1.5, check=False, env=env)
                    closed_any = True
                elif self._xdotool_bin:
                    subprocess.run([self._xdotool_bin, "windowclose", wid], capture_output=True, timeout=1.5, check=False, env=env)
                    closed_any = True

        # 3. Raise & refocus our Jukebox / TV Karaoke window back to the front
        self._focus_jukebox_window()

        msg = f"Reclaimed control from Firefox YouTube ({reason or 'song finished'})"
        if closed_any:
            msg += " — closed YouTube window & returned to Jukebox."
        self._emit_log("jukebox", msg, "info")

    def _poll_firefox_handoff(self) -> None:
        """Monitor an active one-and-done Firefox YouTube song and take back control the instant it ends."""
        with self._lock:
            handoff = dict(self._ff_handoff) if self._ff_handoff else None
            cur = self._now_playing
            paused = self._paused
        if not handoff or cur is None or cur.queue_id != handoff.get("queue_id"):
            if handoff:
                self._reclaim_firefox_handoff("queue moved on")
            return

        now = time.time()
        launched_at = float(handoff.get("launched_at") or now)
        expected_dur = float(handoff.get("duration_sec") or 0.0)
        qid = str(handoff.get("queue_id") or "")
        track_words = {
            w for w in re.findall(r"[a-z0-9]+", f"{handoff.get('title', '')} {handoff.get('artist', '')}".lower())
            if len(w) >= 3
        }

        mpris = self._query_firefox_mpris()
        should_reclaim = False
        reclaim_reason = ""
        should_refocus_tv = False

        if mpris is not None:
            _pl, status, length_sec, pos_sec, mtitle = mpris
            st_low = status.lower()
            mtitle_words = {w for w in re.findall(r"[a-z0-9]+", mtitle.lower()) if len(w) >= 3}
            title_overlaps = bool(track_words and mtitle_words and (track_words & mtitle_words))

            # If Firefox opened paused due to browser policy, nudge MPRIS play once automatically
            if st_low == "paused" and not paused and not handoff.get("kickstarted") and (now - launched_at) >= 2.2:
                with self._lock:
                    if self._ff_handoff and self._ff_handoff.get("queue_id") == qid:
                        self._ff_handoff["kickstarted"] = True
                self._control_firefox_mpris("play")

            # Detect short pre-roll ads so we never cut off before the actual song starts
            is_short_ad = (
                expected_dur >= 60.0
                and 0.0 < length_sec < 40.0
                and not title_overlaps
            )

            if st_low == "playing" and not is_short_ad:
                with self._lock:
                    h = self._ff_handoff
                    if h and h.get("queue_id") == qid:
                        prev_locked = str(h.get("locked_title") or "")
                        playing_since = float(h.get("playing_since") or 0.0)
                        last_pos = float(h.get("last_pos") or 0.0)
                        locked_len = float(h.get("locked_length") or 0.0)

                        if playing_since == 0.0:
                            h["playing_since"] = now
                            h["locked_title"] = mtitle
                            h["locked_length"] = length_sec if length_sec > 10.0 else expected_dur
                            h["last_pos"] = pos_sec
                            self._elapsed_accum = max(0.0, pos_sec)
                            self._started_at = now
                            if h["locked_length"] > 0 and self._now_playing and self._now_playing.queue_id == qid:
                                self._now_playing.track["duration_sec"] = round(h["locked_length"], 1)
                            if not h.get("refocused"):
                                h["refocused"] = True
                                should_refocus_tv = True
                        else:
                            if length_sec > 10.0 and locked_len == 0.0:
                                h["locked_length"] = length_sec
                                locked_len = length_sec
                                if self._now_playing and self._now_playing.queue_id == qid:
                                    self._now_playing.track["duration_sec"] = round(length_sec, 1)

                            # Sync live progress bar & Karaoke lyrics in /jukebox
                            if pos_sec >= 0.0:
                                self._elapsed_accum = pos_sec
                                self._started_at = now

                            # Trigger 1: Song reached the very end (pre-empt YouTube Autoplay!)
                            eff_len = locked_len or expected_dur
                            if eff_len > 15.0 and pos_sec >= (eff_len - 1.5) and (now - playing_since) >= 8.0:
                                should_reclaim = True
                                reclaim_reason = "song reached end"
                            # Trigger 2: YouTube Autoplay jumped to a different song title!
                            elif (
                                prev_locked
                                and mtitle
                                and mtitle.lower() != prev_locked.lower()
                                and (now - playing_since) >= 10.0
                            ):
                                should_reclaim = True
                                reclaim_reason = "stopped YouTube Autoplay jump"
                            # Trigger 3: Position wrapped back to 0s after playing >20s (Autoplay next track)
                            elif last_pos > 20.0 and pos_sec < 4.0 and (now - playing_since) >= 12.0:
                                should_reclaim = True
                                reclaim_reason = "track restarted/autoplayed"

                            h["last_pos"] = pos_sec
            elif st_low == "stopped":
                playing_since = float(handoff.get("playing_since") or 0.0)
                if playing_since > 0.0 and (now - playing_since) >= 8.0:
                    should_reclaim = True
                    reclaim_reason = "playback stopped"
        else:
            # No MPRIS player visible — check if user closed the spawned YouTube window manually
            if (now - launched_at) >= 12.0:
                baseline: set[str] = set(handoff.get("baseline_windows") or [])
                windows = self._list_x11_windows()
                if windows and baseline:
                    has_spawned = any(wid not in baseline for wid, _ in windows)
                    if not has_spawned:
                        should_reclaim = True
                        reclaim_reason = "YouTube window closed"

        # Bring Big-Screen TV Karaoke Jukebox back on top shortly after the background YouTube window starts playing
        if should_refocus_tv or (not handoff.get("refocused") and (now - launched_at) >= 4.0):
            with self._lock:
                if self._ff_handoff and self._ff_handoff.get("queue_id") == qid:
                    self._ff_handoff["refocused"] = True
            self._focus_jukebox_window()

        # Failsafe duration timer in case MPRIS never reported length/status
        if not should_reclaim and not paused and expected_dur > 15.0:
            locked_len = float(handoff.get("locked_length") or expected_dur)
            last_pos = float(handoff.get("last_pos") or 0.0)
            mpris_actively_mid_song = (mpris is not None and mpris[1].lower() == "playing" and 0.0 < last_pos < (locked_len - 5.0))
            if not mpris_actively_mid_song and (now - launched_at) >= (expected_dur + 12.0):
                should_reclaim = True
                reclaim_reason = "track duration elapsed"

        if should_reclaim:
            self._reclaim_firefox_handoff(reclaim_reason)
            self.mark_youtube_ended(qid)

    def open_youtube_in_firefox(
        self,
        url: str = "",
        query: str = "",
        one_and_done_queue_id: str = "",
        track_title: str = "",
        track_artist: str = "",
        duration_sec: float = 0.0,
    ) -> dict[str, Any]:
        """Launch a YouTube song or search directly in Firefox on the host machine.

        When one_and_done_queue_id is supplied, opens a dedicated Firefox window on
        www.youtube.com/watch (which autoplays reliably even when signed out), monitors
        playback via MPRIS, keeps the TV Karaoke Jukebox window on top, closes ONLY that
        window before YouTube Autoplay takes over, and advances the queue automatically.
        """
        vid = extract_youtube_video_id(url)
        if vid:
            # www.youtube.com/watch autoplays reliably even when signed out (unlike music.youtube.com)
            target_url = f"https://www.youtube.com/watch?v={vid}" if one_and_done_queue_id else f"https://music.youtube.com/watch?v={vid}"
        elif query.strip():
            target_url = f"https://music.youtube.com/search?q={urllib.parse.quote(query.strip())}"
        else:
            target_url = "https://music.youtube.com/"

        # Pause local mpv playback so Firefox YouTube plays cleanly without overlap
        with self._lock:
            if self._now_playing and not self._paused and not str(self._now_playing.track.get("path", "")).startswith("youtube://"):
                self._elapsed_accum += max(0.0, time.time() - self._started_at)
                self._paused = True
                self._send_mpv_ipc(["set_property", "pause", True])

        if one_and_done_queue_id:
            self._reclaim_firefox_handoff("replacing previous handoff")

        if self.demo:
            if one_and_done_queue_id:
                with self._lock:
                    self._ff_handoff = {
                        "queue_id": one_and_done_queue_id,
                        "video_id": vid or "",
                        "title": track_title,
                        "artist": track_artist,
                        "duration_sec": float(duration_sec or 0.0),
                        "launched_at": time.time(),
                        "playing_since": 0.0,
                        "locked_title": "",
                        "locked_length": 0.0,
                        "last_pos": 0.0,
                        "kickstarted": False,
                        "refocused": False,
                        "baseline_windows": [],
                    }
            self._emit_log("jukebox", f"[Demo] Opened in Firefox: {target_url}", "info")
            return {"ok": True, "browser": "firefox", "url": target_url, "one_and_done": bool(one_and_done_queue_id)}

        baseline_windows = [wid for wid, _ in self._list_x11_windows()] if one_and_done_queue_id else []
        open_flag = "--new-window" if one_and_done_queue_id else "--new-tab"

        cmd: list[str] | None = None
        for candidate in ("firefox", "firefox-esr", "/usr/bin/firefox", "/snap/bin/firefox"):
            found = shutil.which(candidate) if not candidate.startswith("/") else (candidate if os.path.exists(candidate) else None)
            if found:
                cmd = [found, open_flag, target_url]
                break
        if cmd is None and shutil.which("flatpak"):
            cmd = ["flatpak", "run", "org.mozilla.firefox", open_flag, target_url]
        if cmd is None:
            raise ValueError("Firefox not found on the host PC (install with: sudo apt install firefox).")

        env = self._gui_env()
        try:
            subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=env)
        except OSError as exc:
            raise ValueError(f"Could not launch Firefox: {exc}") from exc

        if one_and_done_queue_id:
            with self._lock:
                self._ff_handoff = {
                    "queue_id": one_and_done_queue_id,
                    "video_id": vid or "",
                    "title": track_title,
                    "artist": track_artist,
                    "duration_sec": float(duration_sec or 0.0),
                    "launched_at": time.time(),
                    "playing_since": 0.0,
                    "locked_title": "",
                    "locked_length": 0.0,
                    "last_pos": 0.0,
                    "kickstarted": False,
                    "refocused": False,
                    "baseline_windows": baseline_windows,
                }
            self._emit_log(
                "jukebox",
                f"One-and-done Firefox handoff started for '{track_title or vid}' — keeping TV Karaoke on top & reclaiming when done.",
                "info",
            )
        else:
            self._emit_log("jukebox", f"Opened YouTube in Firefox: {target_url}", "info")
        return {"ok": True, "browser": "firefox", "url": target_url, "one_and_done": bool(one_and_done_queue_id)}

    # Player helpers
    def _kill_proc(self) -> None:
        with self._lock:
            proc, self._proc = self._proc, None
            ipc, self._ipc_path = self._ipc_path, ""
        if proc and proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=1.2)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
        if ipc and os.path.exists(ipc):
            try:
                os.unlink(ipc)
            except OSError:
                pass

    def _send_mpv_ipc(self, command: list[Any]) -> bool:
        if not self._ipc_path or sys.platform == "win32" or not os.path.exists(self._ipc_path):
            return False
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
                s.settimeout(0.8)
                s.connect(self._ipc_path)
                s.sendall((json.dumps({"command": command}) + "\n").encode("utf-8"))
            return True
        except OSError:
            return False

    def _start_item(self, item: QueueItem) -> None:
        self._kill_proc()
        self._reclaim_firefox_handoff("starting next track")
        path = str(item.track.get("path", ""))
        with self._lock:
            self._paused = False
            self._elapsed_accum = 0.0
            self._started_at = time.time()
        if self.demo or path.startswith("demo://"):
            return
        if path.startswith("youtube://"):
            # Launch one-and-done Firefox player immediately from the server (zero reliance on a focused browser tab!)
            vid = str(item.track.get("youtube_id") or "")
            if vid:
                def _launch_yt() -> None:
                    try:
                        self.open_youtube_in_firefox(
                            url=vid,
                            one_and_done_queue_id=item.queue_id,
                            track_title=str(item.track.get("title") or ""),
                            track_artist=str(item.track.get("artist") or ""),
                            duration_sec=float(item.track.get("duration_sec") or 0.0),
                        )
                    except Exception as exc:
                        self._emit_log("jukebox", f"Firefox YouTube launch failed: {exc}", "warn")

                threading.Thread(target=_launch_yt, name="bouncer-yt-launch", daemon=True).start()
            return

        vol = int(self.get_settings().get("volume", 90))
        if self._mpv_bin:
            cmd = [self._mpv_bin, "--no-video", "--really-quiet", f"--volume={vol}"]
            ipc_file = ""
            if sys.platform != "win32":
                ipc_file = os.path.join(tempfile.gettempdir(), f"bouncer-mpv-{os.getpid()}-{int(time.time()*1000)}.sock")
                cmd.append(f"--input-ipc-server={ipc_file}")
            cmd.append(path)
            try:
                proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                with self._lock:
                    self._proc = proc
                    self._ipc_path = ipc_file
                return
            except OSError:
                pass

        if self._ffplay_bin:
            try:
                proc = subprocess.Popen(
                    [self._ffplay_bin, "-nodisp", "-autoexit", "-loglevel", "quiet", "-volume", str(vol), path],
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                )
                with self._lock:
                    self._proc = proc
            except OSError:
                pass

    def _tick_player(self) -> None:
        if self._now_playing is None:
            nxt = self._pop_next()
            if nxt:
                self._start_item(nxt)
            return
        with self._lock:
            proc, paused = self._proc, self._paused
            cur_path = str(self._now_playing.track.get("path", "")) if self._now_playing else ""
            has_ff_handoff = self._ff_handoff is not None
        if cur_path.startswith("youtube://") and not self.demo:
            if has_ff_handoff:
                self._poll_firefox_handoff()
            return
        if proc is not None:
            if proc.poll() is not None:
                nxt = self._pop_next()
                if nxt:
                    self._start_item(nxt)
                else:
                    self._kill_proc()
            return
        if not paused:
            dur = float(self._now_playing.track.get("duration_sec") or 180.0)
            sim_dur = min(dur, 45.0) if self.demo else dur
            if self._elapsed() >= sim_dur:
                nxt = self._pop_next()
                if nxt:
                    self._start_item(nxt)

    def _elapsed(self) -> float:
        with self._lock:
            if self._now_playing is None:
                return 0.0
            if self._ff_handoff is not None and float(self._ff_handoff.get("playing_since") or 0.0) == 0.0:
                return 0.0
            if self._paused:
                return round(self._elapsed_accum, 1)
            return round(self._elapsed_accum + max(0.0, time.time() - self._started_at), 1)

    def _library_stats(self) -> dict[str, Any]:
        with self._lock:
            total = len(self._tracks)
            hires = sum(1 for t in self._tracks.values() if t.is_hires)
            lossless = sum(1 for t in self._tracks.values() if t.is_lossless)
            artists = len({t.artist.lower() for t in self._tracks.values()})
        return {
            "music_dir": self.get_settings()["music_dir"],
            "total_tracks": total,
            "lossless_tracks": lossless,
            "hires_tracks": hires,
            "artists": artists,
            "folders_scanned": self._folders_scanned,
            "max_depth": self._max_depth,
            "last_scan_ts": self._last_scan_ts,
        }

    def get_now_playing_lyrics(self, force_refresh: bool = False) -> dict[str, Any]:
        """Resolve synced or plain lyrics for the currently playing local or YouTube track."""
        with self._lock:
            cur = self._now_playing
            if cur is None or not isinstance(cur.track, dict):
                return {
                    "ok": True,
                    "queue_id": "",
                    "track_id": "",
                    "title": "",
                    "artist": "",
                    "source": "none",
                    "synced": False,
                    "instrumental": False,
                    "lines": [],
                    "plain": "",
                }
            qid = cur.queue_id
            tr = dict(cur.track)
        res = self._lyrics.resolve(
            track_id=str(tr.get("track_id") or ""),
            path=str(tr.get("path") or ""),
            title=str(tr.get("title") or ""),
            artist=str(tr.get("artist") or ""),
            album=str(tr.get("album") or ""),
            duration_sec=float(tr.get("duration_sec") or 0.0),
            force_refresh=force_refresh,
        )
        res["queue_id"] = qid
        return res

    def state(self, kiosk_url: str = "") -> dict[str, Any]:
        with self._lock:
            s = self.get_settings()
            cur = self._now_playing
            dur = float(cur.track.get("duration_sec") or 0.0) if cur else 0.0
            elapsed = min(dur, self._elapsed()) if dur > 0 else self._elapsed()
            participants = [
                {
                    "name": self._display_names.get(u, u),
                    "queued_count": len(self._buckets.get(u) or []),
                    "is_current_turn": u == self._current_user_key,
                }
                for u in self._turn_order
                if (self._buckets.get(u) or u == self._current_user_key)
            ]
            return {
                "kiosk_url": kiosk_url,
                "demo": self.demo,
                "settings": s,
                "library": self._library_stats(),
                "player": {
                    "backend": "demo" if self.demo else ("mpv" if self._mpv_bin else ("ffplay" if self._ffplay_bin else "simulated")),
                    "playing": bool(cur is not None and not self._paused),
                    "paused": bool(cur is not None and self._paused),
                    "elapsed_sec": elapsed,
                    "duration_sec": dur,
                    "volume": s["volume"],
                    "routed_through_eq": bool(self._use_eq_sink_fn and self._use_eq_sink_fn()),
                    "firefox_handoff": bool(self._ff_handoff is not None),
                },
                "now_playing": cur.to_dict() if cur else None,
                "songs_per_turn": s["songs_per_turn"],
                "participants": participants,
                "queue": self.preview_queue(),
                "history": list(self._history),
                "missing_requests": [r.to_dict() for r in self._missing_requests if r.status != "dismissed"],
                "pending_request_count": sum(1 for r in self._missing_requests if r.status == "pending"),
            }
