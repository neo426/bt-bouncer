"""Real-time synced (LRC) & plain lyrics resolver for BT Bouncer Jukebox.

Resolution cascade (100% free, zero API keys):
  1. Local sidecar `.lrc` file next to the audio file
  2. Embedded lyrics metadata inside local audio files (ID3 USLT / Vorbis LYRICS / M4A ©lyr via ffprobe)
  3. LRCLIB public synced-lyrics API (https://lrclib.net/api/get -> /api/search), cached locally in SQLite
"""

from __future__ import annotations

import json
import os
import re
import shutil
import sqlite3
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
from contextlib import closing
from pathlib import Path
from typing import Any

LRC_LINE_RE = re.compile(r"\[(\d{1,3}):(\d{2})(?:[.:](\d{1,3}))?\]")
NOISE_BRACKET_RE = re.compile(
    r"[\(\[\{]\s*(?:"
    r"official\s*(?:music\s*)?(?:video|audio|lyric(?:s)?(?:\s*video)?|visualizer|hd|4k)|"
    r"lyric(?:s)?(?:\s*video)?|audio(?:\s*only)?|visualizer|hd|4k|hq|"
    r"remaster(?:ed)?(?:\s*\d{4})?|deluxe(?:\s*edition)?|explicit|clean(?:\s*version)?|"
    r"(?:feat|ft)\.?\s+[^)\]\}]+"
    r")[\)\]\}]",
    re.IGNORECASE,
)
FEAT_INLINE_RE = re.compile(r"\s+(?:feat|ft)\.?\s+.+$", re.IGNORECASE)
TRACK_NUM_PREFIX_RE = re.compile(r"^\s*\d{1,3}\s*[-._)]\s*")
GENERIC_ARTISTS = {
    "",
    "unknown",
    "unknown artist",
    "youtube",
    "youtube music",
    "various artists",
    "various",
    "va",
}

NEGATIVE_CACHE_TTL_SEC = 86400.0  # Retry unfound lyrics after 24 hours


def parse_lrc(lrc_text: str) -> list[dict[str, Any]]:
    """Parse LRC text with [mm:ss.xx] or [mm:ss.xxx] tags into sorted [{time, text}] rows."""
    if not lrc_text or not lrc_text.strip():
        return []
    rows: list[tuple[float, str]] = []
    for raw_line in lrc_text.splitlines():
        matches = list(LRC_LINE_RE.finditer(raw_line))
        if not matches:
            continue
        lyric_text = LRC_LINE_RE.sub("", raw_line).strip()
        # Strip inline word-timing tags like <00:12.34> if enhanced LRC
        lyric_text = re.sub(r"<\d{1,3}:\d{2}(?:[.:]\d{1,3})?>", "", lyric_text).strip()
        for m in matches:
            mins = int(m.group(1))
            secs = int(m.group(2))
            frac_raw = m.group(3) or "0"
            if len(frac_raw) == 1:
                frac = int(frac_raw) / 10.0
            elif len(frac_raw) == 2:
                frac = int(frac_raw) / 100.0
            else:
                frac = int(frac_raw[:3]) / 1000.0
            ts = round(mins * 60.0 + secs + frac, 2)
            rows.append((ts, lyric_text))
    rows.sort(key=lambda r: r[0])
    # Drop trailing empty markers, keep short musical interludes cleanly
    out: list[dict[str, Any]] = []
    for ts, txt in rows:
        if not txt and (not out or not out[-1]["text"]):
            continue
        out.append({"time": ts, "text": txt or "♪"})
    while out and out[-1]["text"] == "♪":
        out.pop()
    return out


def clean_track_meta(title: str, artist: str = "", album: str = "") -> tuple[str, str, str]:
    """Normalize noisy filenames / YouTube titles into clean (title, artist, album) for lyrics matching."""
    t = (title or "").strip()
    a = (artist or "").strip()
    al = (album or "").strip()

    t = TRACK_NUM_PREFIX_RE.sub("", t)
    # Remove file extension if leaked into title
    t = re.sub(r"\.(?:flac|mp3|m4a|wav|ogg|opus|wma|aac|ape|aiff)$", "", t, flags=re.IGNORECASE)

    # Strip " - Topic" from YouTube artist names
    if a.lower().endswith(" - topic"):
        a = a[:-8].strip()
    if a.lower().endswith("vevo") and len(a) > 4:
        a = a[:-4].strip()

    # If title contains "Artist - Track" (very common on YouTube / loose MP3s), split cleanly
    if " - " in t:
        left, right = t.split(" - ", 1)
        left_s, right_s = left.strip(), right.strip()
        a_low = a.lower()
        # Use split artist when artist is generic, looks like a YouTube uploader handle, or matches left
        looks_like_handle = bool(a and " " not in a and any(ch.isdigit() for ch in a))
        if right_s and (a_low in GENERIC_ARTISTS or looks_like_handle or a_low in left_s.lower() or left_s.lower() in a_low):
            a = left_s
            t = right_s

    # Clean noise tags from title & album
    for _ in range(3):
        nt = NOISE_BRACKET_RE.sub("", t).strip()
        if nt == t:
            break
        t = nt
    t = FEAT_INLINE_RE.sub("", t).strip()
    t = re.sub(r"\s*[-–—|]\s*(?:official\s*(?:audio|video|lyric.*)|remix|remaster.*|audio|lyrics?)\s*$", "", t, flags=re.IGNORECASE).strip()
    t = re.sub(r"\s+", " ", t).strip(" -–—|")

    # Clean primary artist if comma-separated collaborations exist ("2Pac, Snoop Dogg, Nate Dogg" -> "2Pac")
    if "," in a:
        a = a.split(",", 1)[0].strip()
    a = FEAT_INLINE_RE.sub("", a).strip()
    a = re.sub(r"\s+", " ", a).strip()

    if al.lower() in ("youtube music stream", "singles", "unknown album", "music"):
        al = ""
    else:
        al = NOISE_BRACKET_RE.sub("", al).strip()

    return t, a, al


def read_local_lrc(audio_path: str) -> tuple[str, str]:
    """Check for a sidecar `.lrc` file next to the local audio file. Returns (synced_lrc, plain)."""
    if not audio_path or audio_path.startswith(("youtube://", "demo://")):
        return "", ""
    p = Path(audio_path)
    if not p.is_file():
        return "", ""
    for cand in (p.with_suffix(".lrc"), p.with_suffix(".LRC")):
        if cand.is_file():
            try:
                raw = cand.read_text(encoding="utf-8", errors="ignore").strip()
                if raw:
                    if LRC_LINE_RE.search(raw):
                        return raw, ""
                    return "", raw
            except OSError:
                pass
    return "", ""


def read_embedded_lyrics(audio_path: str) -> tuple[str, str]:
    """Read embedded lyrics tags from local audio files via ffprobe. Returns (synced_lrc, plain)."""
    if not audio_path or audio_path.startswith(("youtube://", "demo://")):
        return "", ""
    p = Path(audio_path)
    if not p.is_file():
        return "", ""
    ffprobe = shutil.which("ffprobe")
    if not ffprobe:
        return "", ""
    try:
        proc = subprocess.run(
            [ffprobe, "-v", "quiet", "-print_format", "json", "-show_format", str(p)],
            capture_output=True,
            text=True,
            timeout=3.0,
            check=False,
        )
        if proc.returncode != 0 or not proc.stdout:
            return "", ""
        tags = (json.loads(proc.stdout).get("format") or {}).get("tags") or {}
        for k, v in tags.items():
            kl = str(k).lower()
            if "lyric" in kl or kl in ("uslt", "sylt", "©lyr", "unsyncedlyrics"):
                txt = str(v or "").strip()
                if len(txt) >= 12:
                    if LRC_LINE_RE.search(txt):
                        return txt, ""
                    return "", txt
    except (OSError, ValueError, json.JSONDecodeError, subprocess.TimeoutExpired):
        pass
    return "", ""


def fetch_lrclib(
    title: str,
    artist: str = "",
    album: str = "",
    duration_sec: float = 0.0,
) -> dict[str, Any] | None:
    """Query free public LRCLIB API (no API key) for synced LRC or plain lyrics."""
    clean_t, clean_a, clean_al = clean_track_meta(title, artist, album)
    if len(clean_t) < 2:
        return None

    headers = {
        "User-Agent": "BT-Bouncer-Jukebox/1.0 (https://github.com/neo426/bt-bouncer)",
        "Accept": "application/json",
    }

    # 1. Try exact /api/get when we have both artist and title
    if clean_a:
        params: dict[str, str] = {"track_name": clean_t, "artist_name": clean_a}
        if clean_al:
            params["album_name"] = clean_al
        if duration_sec and duration_sec > 10.0:
            params["duration"] = str(int(round(duration_sec)))
        url = "https://lrclib.net/api/get?" + urllib.parse.urlencode(params)
        try:
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=4.5) as resp:
                data = json.loads(resp.read().decode("utf-8", errors="ignore"))
            if isinstance(data, dict) and (data.get("syncedLyrics") or data.get("plainLyrics") or data.get("instrumental")):
                return data
        except (OSError, ValueError, urllib.error.URLError, json.JSONDecodeError):
            pass

    # 2. Broad fallback: /api/search?q=<artist> <title> (handles remix/duration drift & loose YouTube titles)
    q_parts = [p for p in (clean_a, clean_t) if p]
    search_q = " ".join(q_parts)
    if len(search_q) < 2:
        return None
    url = "https://lrclib.net/api/search?" + urllib.parse.urlencode({"q": search_q})
    try:
        req = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(req, timeout=5.0) as resp:
            items = json.loads(resp.read().decode("utf-8", errors="ignore"))
        if not isinstance(items, list) or not items:
            return None
    except (OSError, ValueError, urllib.error.URLError, json.JSONDecodeError):
        return None

    # Score candidates: strongly prefer syncedLyrics + close duration + title/artist match
    t_words = {w for w in re.findall(r"[a-z0-9]+", clean_t.lower()) if len(w) >= 2}
    a_words = {w for w in re.findall(r"[a-z0-9]+", clean_a.lower()) if len(w) >= 2}

    best: dict[str, Any] | None = None
    best_score = -9999.0
    for it in items:
        if not isinstance(it, dict):
            continue
        has_synced = bool((it.get("syncedLyrics") or "").strip())
        has_plain = bool((it.get("plainLyrics") or "").strip())
        is_inst = bool(it.get("instrumental"))
        if not (has_synced or has_plain or is_inst):
            continue

        score = 0.0
        if has_synced:
            score += 40.0
        elif has_plain:
            score += 12.0

        cand_t = str(it.get("trackName") or "").lower()
        cand_a = str(it.get("artistName") or "").lower()
        ct_words = set(re.findall(r"[a-z0-9]+", cand_t))
        ca_words = set(re.findall(r"[a-z0-9]+", cand_a))
        if t_words:
            overlap = len(t_words & ct_words) / len(t_words)
            score += overlap * 30.0
        if a_words:
            overlap_a = len(a_words & ca_words) / len(a_words)
            score += overlap_a * 25.0

        cand_dur = float(it.get("duration") or 0.0)
        if duration_sec > 15.0 and cand_dur > 15.0:
            diff = abs(cand_dur - duration_sec)
            if diff <= 3.0:
                score += 18.0
            elif diff <= 10.0:
                score += 8.0
            elif diff > 35.0:
                score -= 15.0

        if score > best_score:
            best_score = score
            best = it

    return best


class LyricsResolver:
    """Thread-safe lyrics lookup with persistent SQLite caching."""

    def __init__(self, db_path: Path, demo: bool = False) -> None:
        self._db_path = db_path
        self.demo = demo
        self._init_table()

    def _init_table(self) -> None:
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self._db_path)) as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS lyrics_cache (
                    cache_key TEXT PRIMARY KEY,
                    source TEXT NOT NULL,
                    synced_lrc TEXT NOT NULL,
                    plain_text TEXT NOT NULL,
                    instrumental INTEGER NOT NULL,
                    updated_at REAL NOT NULL
                )
                """
            )
            conn.commit()

    def _cache_key(self, track_id: str, title: str, artist: str) -> str:
        clean_t, clean_a, _ = clean_track_meta(title, artist)
        if track_id:
            return f"id:{track_id}"
        return f"meta:{clean_a.lower()}|{clean_t.lower()}"

    def resolve(
        self,
        *,
        track_id: str = "",
        path: str = "",
        title: str = "",
        artist: str = "",
        album: str = "",
        duration_sec: float = 0.0,
        force_refresh: bool = False,
    ) -> dict[str, Any]:
        """Resolve synced or plain lyrics for a track using local files, tags, cache, then LRCLIB."""
        clean_t, clean_a, clean_al = clean_track_meta(title, artist, album)
        if self.demo:
            demo_lrc = (
                "[00:01.00] Welcome to Latveria TouchTunes Karaoke\n"
                "[00:05.00] Live synced lyrics follow every beat on the big screen\n"
                "[00:10.00] Guests scan the QR code to queue their next songs\n"
                "[00:15.00] Toggle Lyrics ON or OFF anytime from the top bar\n"
            )
            return {
                "ok": True,
                "track_id": track_id,
                "title": clean_t or title,
                "artist": clean_a or artist,
                "source": "demo",
                "synced": True,
                "instrumental": False,
                "lines": parse_lrc(demo_lrc),
                "plain": "",
            }

        key = self._cache_key(track_id, title, artist)

        # 1. Always check local sidecar .lrc first (fast & lets user drop custom .lrc anytime)
        lrc_synced, lrc_plain = read_local_lrc(path)
        if lrc_synced or lrc_plain:
            lines = parse_lrc(lrc_synced)
            return {
                "ok": True,
                "track_id": track_id,
                "title": clean_t or title,
                "artist": clean_a or artist,
                "source": "lrc_file",
                "synced": bool(lines),
                "instrumental": False,
                "lines": lines,
                "plain": lrc_plain,
            }

        # 2. Check SQLite cache unless force_refresh
        if not force_refresh:
            with closing(sqlite3.connect(self._db_path)) as conn:
                row = conn.execute(
                    "SELECT source, synced_lrc, plain_text, instrumental, updated_at FROM lyrics_cache WHERE cache_key = ?",
                    (key,),
                ).fetchone()
            if row:
                src, s_lrc, p_txt, inst, upd = row
                if src != "none" or (time.time() - float(upd or 0.0)) < NEGATIVE_CACHE_TTL_SEC:
                    lines = parse_lrc(s_lrc)
                    return {
                        "ok": True,
                        "track_id": track_id,
                        "title": clean_t or title,
                        "artist": clean_a or artist,
                        "source": src,
                        "synced": bool(lines),
                        "instrumental": bool(inst),
                        "lines": lines,
                        "plain": p_txt,
                    }

        # 3. Check embedded audio tags (synced or plain)
        emb_synced, emb_plain = read_embedded_lyrics(path)
        if emb_synced:
            self._save_cache(key, "embedded", emb_synced, "", False)
            return {
                "ok": True,
                "track_id": track_id,
                "title": clean_t or title,
                "artist": clean_a or artist,
                "source": "embedded",
                "synced": True,
                "instrumental": False,
                "lines": parse_lrc(emb_synced),
                "plain": "",
            }

        # 4. Query LRCLIB (prefer synced lyrics over plain embedded lyrics!)
        lrc_data = fetch_lrclib(title, artist, album, duration_sec=duration_sec)
        if lrc_data:
            s_lrc = str(lrc_data.get("syncedLyrics") or "").strip()
            p_txt = str(lrc_data.get("plainLyrics") or "").strip()
            inst = bool(lrc_data.get("instrumental"))
            lines = parse_lrc(s_lrc)
            if lines or p_txt or inst:
                self._save_cache(key, "lrclib", s_lrc, p_txt, inst)
                return {
                    "ok": True,
                    "track_id": track_id,
                    "title": clean_t or title,
                    "artist": clean_a or artist,
                    "source": "lrclib",
                    "synced": bool(lines),
                    "instrumental": inst,
                    "lines": lines,
                    "plain": p_txt,
                }

        # 5. Fallback to embedded plain lyrics if LRCLIB didn't have synced ones
        if emb_plain:
            self._save_cache(key, "embedded", "", emb_plain, False)
            return {
                "ok": True,
                "track_id": track_id,
                "title": clean_t or title,
                "artist": clean_a or artist,
                "source": "embedded",
                "synced": False,
                "instrumental": False,
                "lines": [],
                "plain": emb_plain,
            }

        # Cache miss briefly so we don't hammer LRCLIB repeatedly for instrumentals/obscure rips
        self._save_cache(key, "none", "", "", False)
        return {
            "ok": True,
            "track_id": track_id,
            "title": clean_t or title,
            "artist": clean_a or artist,
            "source": "none",
            "synced": False,
            "instrumental": False,
            "lines": [],
            "plain": "",
        }

    def _save_cache(self, key: str, source: str, synced_lrc: str, plain_text: str, instrumental: bool) -> None:
        try:
            with closing(sqlite3.connect(self._db_path)) as conn:
                conn.execute(
                    """
                    INSERT INTO lyrics_cache (cache_key, source, synced_lrc, plain_text, instrumental, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?)
                    ON CONFLICT(cache_key) DO UPDATE SET
                        source=excluded.source,
                        synced_lrc=excluded.synced_lrc,
                        plain_text=excluded.plain_text,
                        instrumental=excluded.instrumental,
                        updated_at=excluded.updated_at
                    """,
                    (key, source, synced_lrc, plain_text, int(bool(instrumental)), time.time()),
                )
                conn.commit()
        except sqlite3.Error:
            pass
