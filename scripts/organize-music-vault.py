#!/usr/bin/env python3
"""
Music Vault Deduplicator, True-Lossless Spectral Verifier & Non-Destructive Organizer
====================================================================================

Standalone, aggressive music library organizer for deeply nested libraries:
  1. Recursively traverses arbitrary nesting depth using os.walk(..., followlinks=False)
     to prevent infinite symlink loops, targeting all major lossless & lossy extensions.
  2. Never deletes any file — routes everything non-destructively with shutil.move
     (safe numeric collision suffixing) into:
       <dest>/organized/lossless_albums/<Artist>/<Album_Folder>/
       <dest>/organized/lossy_or_mixed/<Artist>/<Album_Folder>/
       <dest>/organized/duplicates/<Original_Relative_Path>
     Optionally carries cover art/logs/cues/lyrics when moving complete album folders.
  3. Mathematically verifies true lossless audio via multi-segment Hann-windowed FFT
     spectral cutoff analysis (catching fake-lossless MP3->FLAC brick-wall shelves
     around ~16-20.5 kHz).
  4. Strict Nested-Safe 2-File Album Promotion Rule:
       - Groups by exact parent directory + normalized Album + Album Artist +
         Release Year + Catalog + Total Tracks + Edition + Bit-Depth/Sample-Rate tier.
       - Unifies nested multi-disc folders (Disc 1, CD1, Part 2) ONLY if they share
         the exact parent album folder and matching release tags; otherwise isolated.
       - Never bleeds across separate folders or different masterings/pressings.
  5. Hard Live vs. Studio Guardrail:
       - Combines Chromaprint (fpcalc) acoustic fingerprinting with metadata + full
         nested path/filename regex checks (all ancestor folders + filename + tags).
       - Never treats live as a duplicate of studio (or vice versa), and never merges
         tracks whose acoustic fingerprints do not match above threshold.
  6. Strict Duplicate Keeper Ranking:
       1) Verified True Lossless (higher bit depth / sample rate wins)
       2) Container / Unverified Lossless (.flac/.wav/.alac/.aiff/.ape/.wv)
       3) Native Lossy (measured actual bitrate: 320 CBR > V0 > 256 > 128)
       4) Fake-Lossless (upscaled lossy inside a lossless container — demoted below
          clean native high-bitrate lossy)
  7. Defaults to --dry-run and writes a full CSV report:
       Source Path | Depth | Album Group | Classification | Spectral Result | Match Group | Proposed Destination
     Pass --execute to perform moves.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

try:
    import numpy as np
except ImportError:
    print("ERROR: numpy is required. Install with: pip install numpy", file=sys.stderr)
    sys.exit(1)

# ---------------------------------------------------------------------------
# Constants & Patterns
# ---------------------------------------------------------------------------

AUDIO_EXTENSIONS = {
    ".flac", ".wav", ".alac", ".aiff", ".aif", ".ape", ".wv",
    ".mp3", ".m4a", ".aac", ".ogg", ".opus", ".wma",
}

LOSSLESS_EXTENSIONS = {".flac", ".wav", ".alac", ".aiff", ".aif", ".ape", ".wv"}
LOSSLESS_CODECS = {
    "flac", "alac", "wavpack", "ape", "tta", "tak", "mlp", "truehd",
    "pcm_s16le", "pcm_s16be", "pcm_s24le", "pcm_s24be",
    "pcm_s32le", "pcm_s32be", "pcm_f32le", "pcm_f32be", "pcm_f64le",
}

# Album sidecar files carried over ONLY when moving a complete album folder
ALBUM_EXTRA_EXTENSIONS = {
    ".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp",
    ".log", ".cue", ".m3u", ".m3u8", ".nfo", ".txt", ".lrc", ".pdf",
}

# Multi-disc subfolder detector (e.g., "Disc 1", "CD1", "CD 02", "Part 2", "Side A")
DISC_DIR_REGEX = re.compile(
    r"^(?:disc|disk|cd|part|pt|side|vol(?:ume)?)\s*[-._#]?\s*"
    r"(?:\d{1,2}|[ivx]{1,4}|[a-d])(?:\s*[-–:]\s*.*)?$",
    re.IGNORECASE,
)

# Trailing disc marker inside album tags when tracks sit in a multi-disc subfolder
ALBUM_DISC_SUFFIX_REGEX = re.compile(
    r"[\s\-–:,]*[\(\[]?\s*(?:disc|disk|cd|part|pt)\s*[-._#]?\s*\d{1,2}\s*[\)\]]?\s*$",
    re.IGNORECASE,
)

# Hard Live vs. Studio guardrail regexes (evaluated across tags, filename, AND all ancestor folders)
LIVE_REGEX = re.compile(
    r"(?:"
    r"\b(?:live|unplugged|in\s+concert|concert|bootleg|on\s+stage|soundboard|sbd|aud\s+rip)\b"
    r"|\b(?:mtv\s+unplugged|bbc\s+session|peel\s+session|tiny\s+desk|kexp|live\s+session|sessions?)\b"
    r"|\b(?:world\s+tour|tour\s+\d{4}|\d{4}\s+tour|tour\s+edition|live\s+tour|\btour\b)\b"
    r"|(?:[\(\[\-–]\s*(?:at|from)\s+[A-Z0-9][^\)\]]{2,})"
    r"|\blive\s+at\b"
    r"|\bat\s+(?:the\s+)?[A-Z][A-Za-z0-9'.&\s]{2,}\b(?:19|20)\d{2}\b"
    r")",
    re.IGNORECASE,
)

# Folder-specific venue pattern (e.g. folder literally named "At MSG 1995" or "At Fillmore East")
LIVE_FOLDER_AT_REGEX = re.compile(
    r"^(?:at\s+(?:the\s+)?[A-Z0-9][A-Za-z0-9'.&\s\-]{2,})$",
    re.IGNORECASE,
)

ALT_TAKE_REGEX = re.compile(
    r"\b(?:acoustic|demo|demos|early\s+version|rough\s+mix|alternate\s+take|alt\s+take|"
    r"instrumental|a\s*cappella|acapella|karaoke)\b",
    re.IGNORECASE,
)

REMASTER_REGEX = re.compile(
    r"\b(?:remaster(?:ed)?(?:\s*\d{4})?|\d{4}\s+remaster(?:ed)?)\b",
    re.IGNORECASE,
)

EDITION_TOKENS_REGEX = re.compile(
    r"\b(remaster(?:ed)?(?:\s*\d{4})?|deluxe(?:\s*edition)?|expanded(?:\s*edition)?|"
    r"anniversary(?:\s*edition)?|collector'?s|vinyl(?:\s*rip)?|sacd|mfsl|mo-?fi|shm-?cd|"
    r"japan(?:ese)?\s*edition|24[\s-]?bit|hi[\s-]?res|hdtracks|mono|stereo\s*mix|"
    r"special\s*edition|bonus\s*track|demo)\b",
    re.IGNORECASE,
)

COMPILATION_REGEX = re.compile(
    r"\b(?:greatest\s+hits|best\s+of|the\s+very\s+best|essential|anthology|collection|"
    r"hits|singles|compilation|various\s+artists|soundtrack|ost|mixtape|sampler)\b",
    re.IGNORECASE,
)

# Fast popcount lookup table for 8-bit integers (exact Chromaprint bit similarity)
POPCOUNT_LUT = np.array([bin(i).count("1") for i in range(256)], dtype=np.uint8)

# ---------------------------------------------------------------------------
# Data Structures
# ---------------------------------------------------------------------------


@dataclass
class TrackInfo:
    path: Path
    rel_path: Path
    depth: int
    size_bytes: int
    ext: str
    codec: str = ""
    is_lossless_container: bool = False
    sample_rate: int = 44100
    bit_depth: int = 0
    bitrate_kbps: float = 0.0
    duration_sec: float = 0.0
    channels: int = 2
    title: str = ""
    artist: str = ""
    album_artist: str = ""
    album: str = ""
    year: str = ""
    catalog: str = ""
    total_tracks: int = 0
    track_number: int = 0
    disc_number: int = 0
    disc_total: int = 0
    comment: str = ""
    recording_type: str = "studio"  # "studio" | "studio_remaster" | "live" | "alt_take"
    album_entity_key: str = ""
    album_group_display: str = ""
    artist_folder_label: str = ""
    album_folder_label: str = ""
    disc_subdir: str = ""

    # Spectral verification
    spectral_status: str = "NOT_APPLICABLE"  # VERIFIED_TRUE_LOSSLESS | ALBUM_PROMOTED_LOSSLESS | UNVERIFIED_LOSSLESS | FAKE_LOSSLESS | NATIVE_LOSSY | ERROR
    spectral_detail: str = ""

    # Chromaprint acoustic fingerprint
    fp_raw: np.ndarray | None = field(default=None, repr=False)
    fp_duration: float = 0.0
    fp_error: str = ""

    # Deduplication & Routing
    match_group: str = ""
    is_duplicate: bool = False
    classification: str = ""
    proposed_dest: Path | None = None


@dataclass
class ExtraFileMove:
    src: Path
    dst: Path


# ---------------------------------------------------------------------------
# Utility Helpers
# ---------------------------------------------------------------------------


def norm_text(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (text or "").lower()).strip()


def sanitize_filename(name: str, fallback: str = "Unknown") -> str:
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", (name or "").strip())
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" .")
    return cleaned[:120] if cleaned else fallback


def check_dependencies(require_fpcalc: bool = True) -> dict[str, str]:
    bins: dict[str, str] = {}
    for name in ("ffmpeg", "ffprobe"):
        path = shutil.which(name)
        if not path:
            print(f"ERROR: Required tool '{name}' not found on PATH.", file=sys.stderr)
            sys.exit(2)
        bins[name] = path

    fpcalc = shutil.which("fpcalc")
    if not fpcalc:
        if require_fpcalc:
            print(
                "ERROR: Required tool 'fpcalc' (Chromaprint) not found on PATH.\n"
                "Install it with:\n"
                "  Ubuntu/Debian/Mint : sudo apt-get install -y libchromaprint-tools\n"
                "  Arch               : sudo pacman -S chromaprint\n"
                "  macOS              : brew install chromaprint",
                file=sys.stderr,
            )
            sys.exit(2)
    else:
        bins["fpcalc"] = fpcalc
    return bins


def parse_bit_depth(stream: dict[str, Any], codec: str) -> int:
    for key in ("bits_per_raw_sample", "bits_per_sample"):
        val = stream.get(key)
        if val is not None and str(val).isdigit() and int(val) > 0:
            return int(val)
    sample_fmt = str(stream.get("sample_fmt") or "").lower()
    if "s32" in sample_fmt or "flt" in sample_fmt:
        return 32 if ("flt" in sample_fmt or "pcm_s32" in codec) else 24
    if "s24" in sample_fmt or "24" in codec:
        return 24
    if "s16" in sample_fmt or "16" in codec:
        return 16
    return 16 if codec in LOSSLESS_CODECS else 0


def classify_recording_type(
    title: str,
    album: str,
    filename: str,
    ancestor_dirs: tuple[str, ...],
    comment: str,
) -> str:
    """Hard Live vs. Studio classifier inspecting tags, filename, AND all nested ancestor folders."""
    ancestor_blob = " | ".join(ancestor_dirs)
    full_blob = " | ".join(filter(None, [title, album, filename, ancestor_blob, comment]))

    if LIVE_REGEX.search(full_blob):
        return "live"
    for folder in ancestor_dirs:
        if LIVE_FOLDER_AT_REGEX.match(folder.strip()):
            return "live"

    if ALT_TAKE_REGEX.search(f"{title} | {filename} | {album} | {ancestor_blob}"):
        return "alt_take"

    if REMASTER_REGEX.search(full_blob):
        return "studio_remaster"

    return "studio"


def extract_edition_signature(album: str, folder_names: tuple[str, ...]) -> str:
    """Capture mastering/edition tokens so standard vs remaster vs vinyl never bleed together."""
    found = set()
    for text in (album, *folder_names):
        for m in EDITION_TOKENS_REGEX.finditer(text or ""):
            found.add(norm_text(m.group(1)))
    return "+".join(sorted(found))


def build_album_entity(track: TrackInfo, source_root: Path) -> tuple[str, str, str, str, str]:
    """Build a strict, nested-safe album entity key + destination folder labels.

    Hard boundary:
      - Exact parent directory is ALWAYS part of the key, EXCEPT nested multi-disc
        folders (Disc 1, CD1, Part 2) which anchor to their immediate parent album
        folder ONLY when sharing matching release tags (Artist + Album + Year +
        Catalog + Edition + Bit-Depth/SR tier).
      - Different folders or different masterings/pressings NEVER bleed together.

    Returns:
      (album_entity_key, album_group_display, artist_folder_label, album_folder_label, disc_subdir)
    """
    parent_dir = track.path.parent
    disc_subdir = ""
    is_disc_folder = (
        parent_dir != source_root
        and bool(DISC_DIR_REGEX.match(parent_dir.name.strip()))
    )

    if is_disc_folder:
        anchor_dir = parent_dir.parent
        disc_subdir = sanitize_filename(parent_dir.name, "Disc")
        folder_context = (anchor_dir.name, parent_dir.name)
        fallback_album = anchor_dir.name if anchor_dir != source_root else parent_dir.name
    else:
        anchor_dir = parent_dir
        folder_context = (parent_dir.name,)
        fallback_album = parent_dir.name if parent_dir != source_root else "Unknown Album"

    anchor_resolved = str(anchor_dir.resolve())
    primary_artist = track.album_artist or track.artist or "Unknown Artist"

    raw_album = track.album or fallback_album or "Unknown Album"
    # Normalize trailing disc markers (e.g. "The Wall (Disc 1)" -> "The Wall") ONLY inside multi-disc subdirs
    release_album = (
        ALBUM_DISC_SUFFIX_REGEX.sub("", raw_album).strip() or raw_album
        if is_disc_folder
        else raw_album
    )

    year_norm = re.sub(r"[^0-9]", "", track.year)[:4]
    edition_sig = extract_edition_signature(release_album, folder_context)

    # Separate CD-quality (<=48k / <=16-bit) from Hi-Res (>48k or >=24-bit) and exact bit/SR tiers
    if track.is_lossless_container:
        hires_tier = "hires" if (track.sample_rate > 48000 or track.bit_depth >= 24) else "cd"
        sr_tier = f"{track.bit_depth}b-{track.sample_rate}"
    else:
        hires_tier = "lossy"
        sr_tier = "lossy"

    # For multi-disc subdirs, Disc 1 and Disc 2 often have different per-disc track counts;
    # use disc_total instead so matching discs under the same album folder unify cleanly.
    track_count_token = f"discs:{track.disc_total}" if is_disc_folder else f"tracks:{track.total_tracks}"

    raw_key = "|".join([
        anchor_resolved,
        norm_text(primary_artist),
        norm_text(release_album),
        year_norm,
        norm_text(track.catalog),
        track_count_token,
        edition_sig,
        hires_tier,
        sr_tier,
    ])
    key_hash = hashlib.sha1(raw_key.encode("utf-8")).hexdigest()[:12]

    artist_label = sanitize_filename(primary_artist, "Unknown Artist")
    album_base = sanitize_filename(release_album, "Unknown Album")
    suffix_parts: list[str] = []
    if year_norm and year_norm not in album_base:
        suffix_parts.append(year_norm)
    if track.catalog:
        suffix_parts.append(sanitize_filename(track.catalog))
    if track.is_lossless_container and (track.sample_rate > 48000 or track.bit_depth >= 24):
        khz = f"{track.sample_rate / 1000.0:.1f}".rstrip("0").rstrip(".")
        suffix_parts.append(f"{track.bit_depth}bit-{khz}kHz")
    if edition_sig and not any(tok in norm_text(album_base) for tok in edition_sig.split("+")):
        suffix_parts.append(sanitize_filename(edition_sig.replace("+", " ")))

    album_label = album_base
    if suffix_parts:
        album_label = f"{album_base} [{' '.join(suffix_parts)}]"
    album_label = sanitize_filename(album_label, "Unknown Album")

    entity_key = f"ALB_{key_hash}"
    group_display = f"{entity_key} | {artist_label} / {album_label}"
    return entity_key, group_display, artist_label, album_label, disc_subdir


# ---------------------------------------------------------------------------
# Step 1: Recursive Deep-Folder Discovery & Metadata Probing (ffprobe)
# ---------------------------------------------------------------------------


def discover_audio_files(source_root: Path, dest_root: Path) -> list[Path]:
    """Recursively traverse arbitrary nesting depth with followlinks=False (zero symlink loops)."""
    found: list[Path] = []
    org_resolved = (dest_root / "organized").resolve()

    for root, dirs, files in os.walk(source_root, followlinks=False):
        root_path = Path(root)
        root_resolved = root_path.resolve()

        kept_dirs: list[str] = []
        for d in sorted(dirs):
            if d.startswith("."):
                continue
            cand_dir = root_path / d
            if cand_dir.is_symlink():
                continue
            if cand_dir.resolve() == org_resolved:
                continue
            kept_dirs.append(d)
        dirs[:] = kept_dirs

        for fname in sorted(files):
            if fname.startswith("."):
                continue
            p = root_path / fname
            if p.is_symlink():
                continue
            if p.suffix.lower() in AUDIO_EXTENSIONS and p.is_file():
                found.append(root_resolved / fname)
    return found


def probe_track(path: Path, source_root: Path, ffprobe_bin: str) -> TrackInfo:
    rel_path = path.relative_to(source_root)
    depth = max(0, len(rel_path.parts) - 1)
    size_bytes = path.stat().st_size
    ext = path.suffix.lower()
    info = TrackInfo(path=path, rel_path=rel_path, depth=depth, size_bytes=size_bytes, ext=ext)

    try:
        proc = subprocess.run(
            [
                ffprobe_bin,
                "-v", "quiet",
                "-print_format", "json",
                "-show_format",
                "-show_streams",
                str(path),
            ],
            capture_output=True,
            text=True,
            timeout=15.0,
            check=False,
        )
        if proc.returncode == 0 and proc.stdout:
            data = json.loads(proc.stdout)
            fmt = data.get("format") or {}
            streams = data.get("streams") or []
            astream = next((s for s in streams if s.get("codec_type") == "audio"), {})

            codec = str(astream.get("codec_name") or "").lower()
            info.codec = codec
            info.sample_rate = int(astream.get("sample_rate") or 44100)
            info.channels = int(astream.get("channels") or 2)
            info.duration_sec = round(float(fmt.get("duration") or astream.get("duration") or 0.0), 3)
            info.is_lossless_container = (codec in LOSSLESS_CODECS) or (
                not codec and ext in LOSSLESS_EXTENSIONS
            )
            info.bit_depth = parse_bit_depth(astream, codec)

            raw_br = astream.get("bit_rate") or fmt.get("bit_rate")
            if raw_br and str(raw_br).isdigit():
                info.bitrate_kbps = round(int(raw_br) / 1000.0, 1)
            elif info.duration_sec > 0.5:
                info.bitrate_kbps = round((size_bytes * 8.0) / info.duration_sec / 1000.0, 1)

            # Merge format tags and stream tags (Ogg/Opus often store tags on the stream)
            merged_tags: dict[str, str] = {}
            for src_tags in (astream.get("tags") or {}, fmt.get("tags") or {}):
                for k, v in src_tags.items():
                    if v is not None and str(v).strip():
                        merged_tags[str(k).lower().replace("_", "").replace(" ", "")] = str(v).strip()

            info.title = merged_tags.get("title", "")
            info.artist = merged_tags.get("artist", "")
            info.album_artist = merged_tags.get("albumartist", "") or merged_tags.get("band", "")
            info.album = merged_tags.get("album", "")
            info.year = (
                merged_tags.get("date", "")
                or merged_tags.get("year", "")
                or merged_tags.get("originalyear", "")
            )
            info.catalog = (
                merged_tags.get("catalognumber", "")
                or merged_tags.get("catalog", "")
                or merged_tags.get("labelno", "")
            )
            info.comment = merged_tags.get("comment", "")

            track_raw = merged_tags.get("track", "") or merged_tags.get("tracknumber", "")
            if "/" in track_raw:
                tnum, ttot = track_raw.split("/", 1)
                if tnum.strip().isdigit():
                    info.track_number = int(tnum.strip())
                if ttot.strip().isdigit():
                    info.total_tracks = int(ttot.strip())
            elif track_raw.strip().isdigit():
                info.track_number = int(track_raw.strip())

            tot_raw = merged_tags.get("tracktotal", "") or merged_tags.get("totaltracks", "")
            if tot_raw.strip().isdigit():
                info.total_tracks = int(tot_raw.strip())

            disc_raw = merged_tags.get("disc", "") or merged_tags.get("discnumber", "")
            if "/" in disc_raw:
                dnum, dtot = disc_raw.split("/", 1)
                if dnum.strip().isdigit():
                    info.disc_number = int(dnum.strip())
                if dtot.strip().isdigit():
                    info.disc_total = int(dtot.strip())
            elif disc_raw.strip().isdigit():
                info.disc_number = int(disc_raw.strip())

            dtot_raw = merged_tags.get("disctotal", "") or merged_tags.get("totaldiscs", "")
            if dtot_raw.strip().isdigit():
                info.disc_total = int(dtot_raw.strip())
    except (OSError, ValueError, json.JSONDecodeError, subprocess.TimeoutExpired):
        info.is_lossless_container = ext in LOSSLESS_EXTENSIONS

    if not info.title:
        info.title = re.sub(r"^\s*\d{1,3}\s*[-._)]\s*", "", path.stem).strip() or path.stem

    ancestor_dirs = tuple(rel_path.parent.parts) if rel_path.parent != Path(".") else ()
    info.recording_type = classify_recording_type(
        info.title, info.album, path.stem, ancestor_dirs, info.comment
    )
    (
        info.album_entity_key,
        info.album_group_display,
        info.artist_folder_label,
        info.album_folder_label,
        info.disc_subdir,
    ) = build_album_entity(info, source_root)

    if not info.is_lossless_container:
        info.spectral_status = "NATIVE_LOSSY"
        info.spectral_detail = f"Lossy {info.codec or ext.lstrip('.')} @ {info.bitrate_kbps:.0f} kbps"

    return info


# ---------------------------------------------------------------------------
# Step 2: True Lossless Spectral Verification (Multi-Segment Hann FFT)
# ---------------------------------------------------------------------------


def _decode_pcm_segment(
    ffmpeg_bin: str,
    path: Path,
    start_sec: float,
    dur_sec: float,
    sample_rate: int,
) -> np.ndarray:
    cmd = [
        ffmpeg_bin,
        "-v", "error",
        "-ss", f"{max(0.0, start_sec):.2f}",
        "-t", f"{dur_sec:.2f}",
        "-i", str(path),
        "-ac", "1",
        "-ar", str(sample_rate),
        "-f", "f32le",
        "pipe:1",
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, timeout=20.0, check=False)
        if proc.returncode != 0 or not proc.stdout:
            return np.empty(0, dtype=np.float32)
        n_bytes = len(proc.stdout) - (len(proc.stdout) % 4)
        if n_bytes < 4096 * 4:
            return np.empty(0, dtype=np.float32)
        return np.frombuffer(proc.stdout[:n_bytes], dtype=np.float32)
    except (OSError, subprocess.TimeoutExpired):
        return np.empty(0, dtype=np.float32)


def analyze_spectral_lossless(track: TrackInfo, ffmpeg_bin: str) -> tuple[str, str]:
    """Run multi-segment Hann-windowed FFT spectral shelf analysis on a lossless-container file.

    Returns (status, detail_string):
      - VERIFIED_TRUE_LOSSLESS : genuine broadband content past lossy cutoffs, no brick-wall shelf
      - FAKE_LOSSLESS          : hard brick-wall spectral cutoff consistent with lossy transcode
      - UNVERIFIED_LOSSLESS    : naturally dark/lo-fi/short recording without clear brick-wall cliff
      - ERROR                  : could not decode audio
    """
    if not track.is_lossless_container:
        return "NATIVE_LOSSY", f"Lossy {track.codec or track.ext} @ {track.bitrate_kbps:.0f} kbps"

    sr = max(44100, min(track.sample_rate or 44100, 192000))
    if track.sample_rate and track.sample_rate < 44100:
        return "FAKE_LOSSLESS", f"Sub-CD sample rate ({track.sample_rate} Hz) in lossless container"

    dur = track.duration_sec
    if dur > 25.0:
        offsets = [dur * 0.20, dur * 0.50, dur * 0.75]
        seg_len = 6.0
    else:
        offsets = [0.0]
        seg_len = max(4.0, min(dur or 15.0, 15.0))

    fft_size = 4096
    hop = 2048
    window = np.hanning(fft_size).astype(np.float32)
    win_norm = float(np.sum(window)) + 1e-12
    freqs = np.fft.rfftfreq(fft_size, d=1.0 / sr)

    frame_spectra_db: list[np.ndarray] = []
    for off in offsets:
        samples = _decode_pcm_segment(ffmpeg_bin, track.path, off, seg_len, sr)
        if len(samples) < fft_size:
            continue
        for start in range(0, len(samples) - fft_size + 1, hop):
            frame = samples[start : start + fft_size]
            rms = float(np.sqrt(np.mean(frame * frame)))
            if rms < 0.003:  # Skip silence / quiet intros (< ~-50 dBFS)
                continue
            spec = np.abs(np.fft.rfft(frame * window)) / (win_norm * 0.5)
            spec_db = 20.0 * np.log10(spec + 1e-10)
            frame_spectra_db.append(spec_db)

    if len(frame_spectra_db) < 5:
        return "UNVERIFIED_LOSSLESS", "Too quiet or too short for confident FFT shelf analysis"

    # 90th-percentile spectrum preserves real cymbal/harmonic peaks while rejecting isolated clicks
    psd = np.percentile(np.vstack(frame_spectra_db), 90, axis=0)

    def band_db(f_lo: float, f_hi: float) -> float:
        mask = (freqs >= f_lo) & (freqs < f_hi)
        if not np.any(mask):
            return -120.0
        return float(np.median(psd[mask]))

    ref_db = band_db(1000.0, 8000.0)
    b_12_15 = band_db(12000.0, 15000.0)
    b_15_16 = band_db(15000.0, 16000.0)
    b_16_175 = band_db(16000.0, 17500.0)
    b_175_195 = band_db(17500.0, 19500.0)
    b_195_204 = band_db(19500.0, 20400.0)
    b_205_218 = band_db(20500.0, min(21800.0, sr * 0.495))
    b_22_plus = band_db(22100.0, min(35000.0, sr * 0.49)) if sr >= 88200 else -120.0

    # Estimate upper effective frequency where energy stays > -80 dB and within 52 dB of mid-band ref
    nyquist_check = min(21900.0, sr * 0.495)
    est_cutoff_khz = 0.0
    for f_edge in np.arange(8000.0, nyquist_check, 500.0):
        val = band_db(float(f_edge), float(f_edge + 500.0))
        if val > -80.0 and (ref_db - val) < 52.0:
            est_cutoff_khz = (f_edge + 500.0) / 1000.0

    # 1. Check hard brick-wall cutoffs typical of lossy codecs upscaled to FLAC/WAV
    #    ~16 kHz brickwall (MP3 128k / low AAC)
    if (ref_db - b_12_15) < 38.0 and b_16_175 < -80.0 and (b_12_15 - b_16_175) >= 18.0:
        return (
            "FAKE_LOSSLESS",
            f"Hard ~16 kHz brickwall (12-15k:{b_12_15:.1f}dB -> 16-17.5k:{b_16_175:.1f}dB; likely ~128k transcode)",
        )

    #    ~18-19 kHz brickwall (MP3 192k-256k / V2)
    if (ref_db - b_15_16) < 42.0 and b_175_195 < -82.0 and (b_15_16 - b_175_195) >= 18.0:
        return (
            "FAKE_LOSSLESS",
            f"Hard ~18 kHz brickwall (15-16k:{b_15_16:.1f}dB -> 17.5-19.5k:{b_175_195:.1f}dB; likely 192-256k transcode)",
        )

    #    ~20.0-20.5 kHz brickwall (MP3 320k CBR / LAME -b 320 lowpass at ~20.5 kHz)
    if b_175_195 > -74.0 and b_205_218 < -86.0 and (b_175_195 - b_205_218) >= 18.0:
        return (
            "FAKE_LOSSLESS",
            f"Hard ~20 kHz brickwall (17.5-19.5k:{b_175_195:.1f}dB -> 20.5-21.8k:{b_205_218:.1f}dB; likely MP3 320k transcode)",
        )

    #    Sharp 1.5 kHz cliff scanner across 15.5 - 20.5 kHz
    for f_test in np.arange(15500.0, 20500.0, 500.0):
        before = band_db(float(f_test - 1500.0), float(f_test))
        after = band_db(float(f_test + 200.0), float(min(f_test + 1700.0, nyquist_check)))
        above_tail = band_db(float(min(f_test + 1200.0, nyquist_check - 500.0)), float(nyquist_check))
        if before > -74.0 and (before - after) >= 20.0 and after < -84.0 and above_tail < -86.0:
            return (
                "FAKE_LOSSLESS",
                f"Sharp brickwall shelf at ~{f_test/1000.0:.1f} kHz ({before:.1f}dB -> {after:.1f}dB)",
            )

    # 2. Verify genuine lossless content extending cleanly past 20.5 kHz (or >22 kHz ultrasonic for hi-res)
    if sr >= 88200 and b_22_plus > -78.0 and (ref_db - b_22_plus) < 55.0:
        return (
            "VERIFIED_TRUE_LOSSLESS",
            f"Verified Hi-Res ultrasonic extension >22 kHz ({b_22_plus:.1f}dB, {track.bit_depth}b/{sr/1000.0:.1f}kHz)",
        )

    if b_205_218 > -82.0 and (ref_db - b_205_218) < 56.0:
        return (
            "VERIFIED_TRUE_LOSSLESS",
            f"Verified full-band lossless to ~{max(est_cutoff_khz, 21.0):.1f} kHz (20.5-21.8k:{b_205_218:.1f}dB)",
        )

    # Smooth natural acoustic/analog roll-off (e.g., vintage jazz/vinyl) without brickwall shelf
    if b_195_204 > -78.0 and (b_195_204 - b_205_218) < 12.0:
        return (
            "VERIFIED_TRUE_LOSSLESS",
            f"Smooth natural roll-off past 20 kHz (19.5-20.4k:{b_195_204:.1f}dB, 20.5-21.8k:{b_205_218:.1f}dB)",
        )

    return (
        "UNVERIFIED_LOSSLESS",
        f"Naturally dark/rolled-off master (est ceiling ~{est_cutoff_khz:.1f} kHz, no sharp lossy brickwall)",
    )


# ---------------------------------------------------------------------------
# Step 3: Chromaprint Acoustic Fingerprinting (fpcalc)
# ---------------------------------------------------------------------------


def compute_fingerprint(track: TrackInfo, fpcalc_bin: str) -> None:
    try:
        proc = subprocess.run(
            [fpcalc_bin, "-raw", "-length", "120", "-json", str(track.path)],
            capture_output=True,
            text=True,
            timeout=25.0,
            check=False,
        )
        if proc.returncode != 0 or not proc.stdout.strip():
            track.fp_error = (proc.stderr or "fpcalc returned non-zero").strip()[:120]
            return
        payload = json.loads(proc.stdout)
        raw_fp = payload.get("fingerprint")
        track.fp_duration = float(payload.get("duration") or track.duration_sec or 0.0)
        if isinstance(raw_fp, list) and len(raw_fp) >= 16:
            track.fp_raw = np.array([int(x) & 0xFFFFFFFF for x in raw_fp], dtype=np.uint32)
        else:
            track.fp_error = "Fingerprint too short"
    except (OSError, ValueError, json.JSONDecodeError, subprocess.TimeoutExpired) as exc:
        track.fp_error = str(exc)[:120]


def fingerprint_similarity(fp_a: np.ndarray, fp_b: np.ndarray, max_offset: int = 12) -> float:
    """Compute optimal offset-aligned Chromaprint bit similarity in [0.0, 1.0]."""
    la, lb = len(fp_a), len(fp_b)
    if la < 16 or lb < 16:
        return 0.0

    best_sim = 0.0
    for offset in range(-max_offset, max_offset + 1):
        if offset >= 0:
            a_start, b_start = offset, 0
        else:
            a_start, b_start = 0, -offset
        overlap = min(la - a_start, lb - b_start)
        if overlap < 16:
            continue
        xor_arr = np.bitwise_xor(fp_a[a_start : a_start + overlap], fp_b[b_start : b_start + overlap])
        diff_bits = int(POPCOUNT_LUT[xor_arr.view(np.uint8)].sum())
        sim = 1.0 - (diff_bits / (overlap * 32.0))
        if sim > best_sim:
            best_sim = sim
            if best_sim >= 0.985:
                break
    return best_sim


# ---------------------------------------------------------------------------
# Step 4: 2-File Album Promotion & Aggressive Deduplication Ranking
# ---------------------------------------------------------------------------


def run_spectral_verification_with_album_rule(
    tracks: list[TrackInfo],
    ffmpeg_bin: str,
    workers: int,
    full_fft: bool = False,
) -> dict[str, str]:
    """Verify lossless tracks with the strict nested-safe 2-File Album Promotion Rule.

    Returns mapping: album_entity_key -> 'LOSSLESS_ALBUM' | 'LOSSY_OR_MIXED'
    """
    entities: dict[str, list[TrackInfo]] = defaultdict(list)
    for t in tracks:
        entities[t.album_entity_key].append(t)

    to_analyze: list[TrackInfo] = []
    deferred_by_entity: dict[str, list[TrackInfo]] = {}

    if full_fft:
        to_analyze = [t for t in tracks if t.is_lossless_container]
    else:
        # Phase A: Sample up to 3 representative distinct lossless tracks per album entity
        for key, members in entities.items():
            lossless_members = [m for m in members if m.is_lossless_container]
            if not lossless_members:
                continue
            ordered = sorted(
                lossless_members,
                key=lambda m: (0 if m.duration_sec >= 60.0 else 1, -m.duration_sec, m.path.name.lower()),
            )
            sample_count = min(len(ordered), 3)
            to_analyze.extend(ordered[:sample_count])
            if len(ordered) > sample_count:
                deferred_by_entity[key] = ordered[sample_count:]

    def _verify_one(tr: TrackInfo) -> tuple[TrackInfo, str, str]:
        st, det = analyze_spectral_lossless(tr, ffmpeg_bin)
        return tr, st, det

    if to_analyze:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            for tr, st, det in pool.map(_verify_one, to_analyze):
                tr.spectral_status = st
                tr.spectral_detail = det

    # Phase B: Evaluate each strict album entity independently (ZERO cross-folder / cross-edition bleed)
    entity_verdicts: dict[str, str] = {}
    need_extra_fft: list[TrackInfo] = []

    for key, members in entities.items():
        has_native_lossy = any(not m.is_lossless_container for m in members)
        has_fake_lossless = any(m.spectral_status == "FAKE_LOSSLESS" for m in members)

        verified_distinct = {
            f"{m.disc_subdir}|{norm_text(m.title) or m.path.stem.lower()}"
            for m in members
            if m.spectral_status == "VERIFIED_TRUE_LOSSLESS"
        }

        if len(verified_distinct) >= 2 and not has_native_lossy and not has_fake_lossless:
            entity_verdicts[key] = "LOSSLESS_ALBUM"
            for rem in deferred_by_entity.get(key, []):
                rem.spectral_status = "ALBUM_PROMOTED_LOSSLESS"
                rem.spectral_detail = (
                    f"Promoted by 2-File Album Rule ({len(verified_distinct)} verified tracks in {key})"
                )
        else:
            rem_list = deferred_by_entity.get(key, [])
            if rem_list:
                need_extra_fft.extend(rem_list)

    if need_extra_fft:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            for tr, st, det in pool.map(_verify_one, need_extra_fft):
                tr.spectral_status = st
                tr.spectral_detail = det

    # Final verdict pass after any extra FFT completes
    for key, members in entities.items():
        if key in entity_verdicts:
            continue
        has_native_lossy = any(not m.is_lossless_container for m in members)
        has_fake_lossless = any(m.spectral_status == "FAKE_LOSSLESS" for m in members)
        verified_distinct = {
            f"{m.disc_subdir}|{norm_text(m.title) or m.path.stem.lower()}"
            for m in members
            if m.spectral_status in ("VERIFIED_TRUE_LOSSLESS", "ALBUM_PROMOTED_LOSSLESS")
        }
        if len(verified_distinct) >= 2 and not has_native_lossy and not has_fake_lossless:
            entity_verdicts[key] = "LOSSLESS_ALBUM"
            for m in members:
                if m.is_lossless_container and m.spectral_status == "UNVERIFIED_LOSSLESS":
                    m.spectral_status = "ALBUM_PROMOTED_LOSSLESS"
                    m.spectral_detail = f"Promoted by 2-File Album Rule ({m.spectral_detail})"
        else:
            entity_verdicts[key] = "LOSSY_OR_MIXED"

    return entity_verdicts


def quality_rank_key(track: TrackInfo, entity_verdicts: dict[str, str]) -> tuple[Any, ...]:
    """Strict Keeper ranking tuple (higher value wins):
      Tier 4: Verified True Lossless (higher bit depth / sample rate wins)
      Tier 3: Container / Unverified Lossless (.flac / .wav / .alac / .aiff / .ape / .wv)
      Tier 2: Native Lossy (higher measured bitrate wins: 320 CBR > V0 > 256 > 128)
      Tier 1: Fake-Lossless (upscaled lossy inside lossless container — demoted below native lossy)
    Tie-break on equal quality prefers verified lossless albums and original studio albums
    over Greatest Hits / Best Of / compilations.
    """
    st = track.spectral_status
    in_promoted_album = 1 if entity_verdicts.get(track.album_entity_key) == "LOSSLESS_ALBUM" else 0
    is_original_album = 0 if COMPILATION_REGEX.search(f"{track.album} | {track.album_folder_label}") else 1

    if st in ("VERIFIED_TRUE_LOSSLESS", "ALBUM_PROMOTED_LOSSLESS"):
        exact_verified = 1 if st == "VERIFIED_TRUE_LOSSLESS" else 0
        return (
            4,
            track.bit_depth,
            track.sample_rate,
            in_promoted_album,
            is_original_album,
            exact_verified,
            track.size_bytes,
        )

    if st == "UNVERIFIED_LOSSLESS":
        return (
            3,
            track.bit_depth,
            track.sample_rate,
            in_promoted_album,
            is_original_album,
            0,
            track.size_bytes,
        )

    if st == "NATIVE_LOSSY":
        codec_bonus = 1 if track.codec in ("opus", "aac") else 0
        return (
            2,
            round(track.bitrate_kbps, 1),
            codec_bonus,
            track.sample_rate,
            is_original_album,
            0,
            track.size_bytes,
        )

    # FAKE_LOSSLESS or ERROR: strictly demoted below clean native high-bitrate lossy
    return (1, 0, 0, 0, is_original_album, 0, track.size_bytes)


class UnionFind:
    def __init__(self, n: int) -> None:
        self.parent = list(range(n))

    def find(self, x: int) -> int:
        while self.parent[x] != x:
            self.parent[x] = self.parent[self.parent[x]]
            x = self.parent[x]
        return x

    def union(self, a: int, b: int) -> None:
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self.parent[rb] = ra


def deduplicate_tracks(
    tracks: list[TrackInfo],
    entity_verdicts: dict[str, str],
    fp_threshold: float = 0.85,
    max_dur_diff: float = 10.0,
    preserve_lossless_albums: bool = False,
) -> None:
    """Group true acoustic duplicates across the entire nested tree (same recording_type +
    matching Chromaprint >= fp_threshold) and select the single highest-ranked Keeper.

    Hard Guardrail: Live, Studio, Remaster, and Alt-Take buckets are NEVER cross-merged.
    When preserve_lossless_albums=True, an equal-quality verified lossless track belonging
    to a DIFFERENT complete verified lossless album (e.g. All Eyez On Me vs Greatest Hits)
    is kept intact instead of punching a hole in the album, while redundant copies of the
    same album, lower-resolution copies, lossy copies, and fake-lossless copies are still
    deduplicated into /organized/duplicates/.
    """
    n = len(tracks)
    uf = UnionFind(n)

    by_rec_type: dict[str, list[int]] = defaultdict(list)
    for idx, tr in enumerate(tracks):
        if tr.fp_raw is not None:
            by_rec_type[tr.recording_type].append(idx)

    for _rec_type, indices in by_rec_type.items():
        indices.sort(key=lambda i: tracks[i].fp_duration or tracks[i].duration_sec)
        count = len(indices)
        for pos_a in range(count):
            ia = indices[pos_a]
            ta = tracks[ia]
            dur_a = ta.fp_duration or ta.duration_sec
            for pos_b in range(pos_a + 1, count):
                ib = indices[pos_b]
                tb = tracks[ib]
                dur_b = tb.fp_duration or tb.duration_sec
                if (dur_b - dur_a) > max_dur_diff:
                    break
                if (
                    dur_a > 0
                    and dur_b > 0
                    and abs(dur_b - dur_a) > max(3.0, min(max_dur_diff, 0.10 * min(dur_a, dur_b)))
                ):
                    continue
                if ta.fp_raw is None or tb.fp_raw is None:
                    continue
                sim = fingerprint_similarity(ta.fp_raw, tb.fp_raw)
                if sim >= fp_threshold:
                    uf.union(ia, ib)

    groups: dict[int, list[int]] = defaultdict(list)
    for idx in range(n):
        groups[uf.find(idx)].append(idx)

    group_counter = 0
    for _root, member_indices in sorted(groups.items(), key=lambda kv: kv[1][0]):
        if len(member_indices) == 1:
            t = tracks[member_indices[0]]
            t.match_group = "UNIQUE"
            t.is_duplicate = False
            continue

        group_counter += 1
        gid = f"DUP-{group_counter:04d}"
        ranked = sorted(
            member_indices,
            key=lambda i: (quality_rank_key(tracks[i], entity_verdicts), -i),
            reverse=True,
        )
        keeper = tracks[ranked[0]]
        keeper.match_group = f"{gid} (KEEPER)"
        keeper.is_duplicate = False

        keeper_is_verified_lossless = keeper.spectral_status in (
            "VERIFIED_TRUE_LOSSLESS",
            "ALBUM_PROMOTED_LOSSLESS",
        )
        seen_album_releases: set[tuple[str, str]] = {
            (
                norm_text(keeper.album_artist or keeper.artist),
                norm_text(keeper.album or keeper.album_folder_label),
            )
        }
        seen_entities: set[str] = {keeper.album_entity_key}

        for dup_idx in ranked[1:]:
            cand = tracks[dup_idx]
            cand_release = (
                norm_text(cand.album_artist or cand.artist),
                norm_text(cand.album or cand.album_folder_label),
            )
            can_preserve = (
                preserve_lossless_albums
                and keeper_is_verified_lossless
                and entity_verdicts.get(cand.album_entity_key) == "LOSSLESS_ALBUM"
                and cand.spectral_status in ("VERIFIED_TRUE_LOSSLESS", "ALBUM_PROMOTED_LOSSLESS")
                and (cand.bit_depth, cand.sample_rate) == (keeper.bit_depth, keeper.sample_rate)
                and cand.album_entity_key not in seen_entities
                and cand_release not in seen_album_releases
            )
            if can_preserve:
                cand.match_group = f"{gid} (PRESERVED_ALBUM)"
                cand.is_duplicate = False
                seen_entities.add(cand.album_entity_key)
                seen_album_releases.add(cand_release)
            else:
                cand.match_group = f"{gid} (DUPLICATE)"
                cand.is_duplicate = True


# ---------------------------------------------------------------------------
# Step 5: Non-Destructive Routing & Safe Collision Resolution
# ---------------------------------------------------------------------------


def reserve_unique_dest(desired: Path, reserved: set[Path]) -> Path:
    """Guarantee zero overwrites against both existing filesystem paths and planned moves."""
    cand = desired
    counter = 1
    while cand in reserved or cand.exists():
        cand = desired.with_name(f"{desired.stem}_{counter}{desired.suffix}")
        counter += 1
    reserved.add(cand)
    return cand


def plan_routing(
    tracks: list[TrackInfo],
    entity_verdicts: dict[str, str],
    dest_root: Path,
    carry_extras: bool = True,
) -> list[ExtraFileMove]:
    """Compute exact destination paths for every track (and optional album extras) without touching disk."""
    org_root = dest_root / "organized"
    lossless_root = org_root / "lossless_albums"
    lossy_root = org_root / "lossy_or_mixed"
    dup_root = org_root / "duplicates"

    reserved: set[Path] = set()
    dir_album_targets: dict[Path, set[Path]] = defaultdict(set)
    dir_has_duplicates: dict[Path, bool] = defaultdict(bool)

    for t in sorted(tracks, key=lambda x: str(x.path)):
        if t.is_duplicate:
            t.classification = f"DUPLICATE ({t.recording_type.upper()})"
            desired = dup_root / t.rel_path
            t.proposed_dest = reserve_unique_dest(desired, reserved)
            dir_has_duplicates[t.path.parent] = True
            continue

        verdict = entity_verdicts.get(t.album_entity_key, "LOSSY_OR_MIXED")
        if verdict == "LOSSLESS_ALBUM":
            t.classification = f"LOSSLESS_ALBUM ({t.recording_type.upper()})"
            base_dir = lossless_root / t.artist_folder_label / t.album_folder_label
        else:
            if t.spectral_status == "FAKE_LOSSLESS":
                t.classification = f"FAKE_LOSSLESS ({t.recording_type.upper()})"
            elif t.spectral_status == "VERIFIED_TRUE_LOSSLESS":
                t.classification = f"SINGLE_OR_MIXED_LOSSLESS ({t.recording_type.upper()})"
            elif t.spectral_status == "UNVERIFIED_LOSSLESS":
                t.classification = f"UNVERIFIED_LOSSLESS ({t.recording_type.upper()})"
            else:
                t.classification = f"LOSSY ({t.recording_type.upper()})"
            base_dir = lossy_root / t.artist_folder_label / t.album_folder_label

        target_dir = base_dir / t.disc_subdir if t.disc_subdir else base_dir
        desired = target_dir / t.path.name
        t.proposed_dest = reserve_unique_dest(desired, reserved)
        dir_album_targets[t.path.parent].add(target_dir)

    extra_moves: list[ExtraFileMove] = []
    if carry_extras:
        # Carry cover art / logs / cues / lyrics ONLY when a complete folder routes to a single album target
        for src_dir, targets in sorted(dir_album_targets.items(), key=lambda kv: str(kv[0])):
            if len(targets) != 1 or dir_has_duplicates.get(src_dir, False):
                continue
            dest_dir = next(iter(targets))
            try:
                for entry in sorted(src_dir.iterdir()):
                    if entry.is_symlink() or not entry.is_file() or entry.name.startswith("."):
                        continue
                    if entry.suffix.lower() in ALBUM_EXTRA_EXTENSIONS:
                        dst = reserve_unique_dest(dest_dir / entry.name, reserved)
                        extra_moves.append(ExtraFileMove(src=entry, dst=dst))
            except OSError:
                continue

    return extra_moves


def write_csv_report(tracks: list[TrackInfo], report_path: Path) -> None:
    report_path.parent.mkdir(parents=True, exist_ok=True)
    with report_path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow([
            "Source Path",
            "Depth",
            "Album Group",
            "Classification",
            "Spectral Result",
            "Match Group",
            "Proposed Destination",
            "Recording Type",
            "Codec / Spec",
        ])
        for t in sorted(tracks, key=lambda x: str(x.path)):
            spec_str = (
                f"{t.codec or t.ext} {t.bit_depth}b/{t.sample_rate/1000.0:.1f}kHz"
                if t.is_lossless_container
                else f"{t.codec or t.ext} {t.bitrate_kbps:.0f}kbps"
            )
            spectral_col = f"{t.spectral_status}: {t.spectral_detail}" if t.spectral_detail else t.spectral_status
            writer.writerow([
                str(t.path),
                t.depth,
                t.album_group_display,
                t.classification,
                spectral_col,
                t.match_group,
                str(t.proposed_dest or ""),
                t.recording_type,
                spec_str,
            ])


def execute_moves(tracks: list[TrackInfo], extra_moves: list[ExtraFileMove]) -> tuple[int, int, int]:
    moved = 0
    extras_moved = 0
    errors = 0

    for t in sorted(tracks, key=lambda x: str(x.path)):
        if not t.proposed_dest:
            continue
        if t.path.resolve() == t.proposed_dest.resolve():
            continue
        try:
            t.proposed_dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(t.path), str(t.proposed_dest))
            moved += 1
        except OSError as exc:
            print(f"  [ERROR] Failed to move {t.path} -> {t.proposed_dest}: {exc}", file=sys.stderr)
            errors += 1

    for ex in extra_moves:
        if ex.src.resolve() == ex.dst.resolve() or not ex.src.exists():
            continue
        try:
            ex.dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(ex.src), str(ex.dst))
            extras_moved += 1
        except OSError as exc:
            print(f"  [ERROR] Failed to move extra {ex.src} -> {ex.dst}: {exc}", file=sys.stderr)
            errors += 1

    return moved, extras_moved, errors


# ---------------------------------------------------------------------------
# Main CLI Entrypoint
# ---------------------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Aggressive non-destructive music deduplicator, true-lossless FFT verifier, and nested vault organizer."
    )
    parser.add_argument("source", type=Path, help="Source music directory to scan recursively")
    parser.add_argument(
        "--dest",
        type=Path,
        default=None,
        help="Destination parent directory where /organized/... will be created (default: same as source)",
    )
    mode_group = parser.add_mutually_exclusive_group()
    mode_group.add_argument(
        "--dry-run",
        action="store_true",
        default=True,
        help="Analyze and write CSV report without moving any files (DEFAULT)",
    )
    mode_group.add_argument(
        "--execute",
        action="store_true",
        help="Actually perform non-destructive shutil.move routing into /organized/",
    )
    parser.add_argument(
        "--report",
        type=Path,
        default=None,
        help="CSV report output path (default: <dest>/music_vault_report.csv)",
    )
    parser.add_argument(
        "--fp-threshold",
        type=float,
        default=0.85,
        help="Minimum Chromaprint acoustic bit-similarity [0.0-1.0] for duplicate matching (default: 0.85)",
    )
    parser.add_argument(
        "--max-dur-diff",
        type=float,
        default=10.0,
        help="Maximum duration difference (seconds) allowed between acoustic duplicate candidates (default: 10.0)",
    )
    parser.add_argument(
        "--workers",
        type=int,
        default=max(2, min(8, (os.cpu_count() or 4))),
        help="Parallel worker threads for ffprobe, FFT, and fpcalc (default: auto up to 8)",
    )
    parser.add_argument(
        "--full-fft",
        action="store_true",
        help="Run FFT spectral verification on every lossless track instead of early-promoting after 2 verified tracks",
    )
    parser.add_argument(
        "--no-carry-extras",
        action="store_true",
        help="Do not carry over cover art, logs, cues, or lyrics files when moving complete album folders",
    )
    parser.add_argument(
        "--preserve-lossless-albums",
        action="store_true",
        help=(
            "Never pull an equal-quality verified lossless track out of a distinct complete "
            "verified lossless album (e.g. keeps All Eyez On Me and Greatest Hits both intact, "
            "while still deduplicating identical backup copies of the same album and all lower-quality copies)"
        ),
    )
    args = parser.parse_args(argv)

    source_root = args.source.expanduser().resolve()
    if not source_root.is_dir():
        print(f"ERROR: Source directory does not exist: {source_root}", file=sys.stderr)
        return 2

    dest_root = args.dest.expanduser().resolve() if args.dest else source_root
    report_path = args.report.expanduser().resolve() if args.report else dest_root / "music_vault_report.csv"
    is_execute = bool(args.execute)

    bins = check_dependencies(require_fpcalc=True)

    print(f"==> Recursively scanning audio files (followlinks=False): {source_root}")
    audio_files = discover_audio_files(source_root, dest_root)
    if not audio_files:
        print("No audio files found.")
        return 0
    max_depth = max((len(p.relative_to(source_root).parts) - 1) for p in audio_files)
    print(f"    Found {len(audio_files)} audio file(s) across nesting depths 0..{max_depth}.")

    print(f"==> Probing metadata & codecs via ffprobe ({args.workers} workers)...")
    tracks: list[TrackInfo] = []
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        futures = [pool.submit(probe_track, p, source_root, bins["ffprobe"]) for p in audio_files]
        for fut in as_completed(futures):
            tracks.append(fut.result())
    tracks.sort(key=lambda t: str(t.path))

    print("==> Running multi-segment Hann FFT lossless verification (Nested-Safe 2-File Album Rule)...")
    entity_verdicts = run_spectral_verification_with_album_rule(
        tracks, bins["ffmpeg"], workers=args.workers, full_fft=args.full_fft
    )

    print(f"==> Computing Chromaprint acoustic fingerprints via fpcalc ({args.workers} workers)...")
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        list(pool.map(lambda tr: compute_fingerprint(tr, bins["fpcalc"]), tracks))

    print(
        f"==> Deduplicating across nested tree with Live/Studio guardrails "
        f"(similarity >= {args.fp_threshold:.2f}, preserve_lossless_albums={args.preserve_lossless_albums})..."
    )
    deduplicate_tracks(
        tracks,
        entity_verdicts,
        fp_threshold=args.fp_threshold,
        max_dur_diff=args.max_dur_diff,
        preserve_lossless_albums=args.preserve_lossless_albums,
    )

    print("==> Planning non-destructive routing...")
    extra_moves = plan_routing(
        tracks,
        entity_verdicts,
        dest_root,
        carry_extras=not args.no_carry_extras,
    )
    write_csv_report(tracks, report_path)

    n_lossless_albums = sum(
        1 for t in tracks if not t.is_duplicate and entity_verdicts.get(t.album_entity_key) == "LOSSLESS_ALBUM"
    )
    n_preserved = sum(1 for t in tracks if "(PRESERVED_ALBUM)" in t.match_group)
    n_fake = sum(1 for t in tracks if t.spectral_status == "FAKE_LOSSLESS")
    n_dups = sum(1 for t in tracks if t.is_duplicate)
    n_live = sum(1 for t in tracks if t.recording_type == "live")
    n_lossy_mixed = len(tracks) - n_lossless_albums - n_dups

    print("\n================ MUSIC VAULT AUDIT SUMMARY ================")
    print(f"  Mode                          : {'EXECUTE (MOVING FILES)' if is_execute else 'DRY-RUN (NO FILES TOUCHED)'}")
    print(f"  Total Audio Tracks Scanned    : {len(tracks)} (max depth: {max_depth})")
    print(f"  Live Recordings Protected     : {n_live}")
    print(f"  Fake-Lossless Detected        : {n_fake}")
    if args.preserve_lossless_albums:
        print(f"  Album Tracks Preserved Intact : {n_preserved}")
    print(f"  -> /organized/lossless_albums : {n_lossless_albums} track(s)")
    print(f"  -> /organized/lossy_or_mixed  : {n_lossy_mixed} track(s)")
    print(f"  -> /organized/duplicates      : {n_dups} track(s)")
    print(f"  Album Extras (cover/log/cue)  : {len(extra_moves)} file(s)")
    print(f"  CSV Audit Report              : {report_path}")
    print("===========================================================\n")

    if is_execute:
        print("==> Moving files non-destructively via shutil.move...")
        moved, extras_moved, errs = execute_moves(tracks, extra_moves)
        print(f"    Moved {moved} audio file(s) + {extras_moved} album extra(s) with {errs} error(s). Zero files deleted.")
        return 1 if errs else 0

    print("DRY-RUN complete. Review the CSV report, then re-run with --execute to apply moves.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
