"""Master Quality & Fake FLAC Spectral Analyzer (Pure-Python FFT + ffmpeg/WAV decoder)."""

from __future__ import annotations

import cmath
import json
import math
import shutil
import struct
import subprocess
import wave
from pathlib import Path
from typing import Any

AUDIO_EXTENSIONS = {".flac", ".wav", ".aiff", ".aif", ".alac", ".m4a", ".mp3", ".ogg", ".opus", ".wv"}
LOSSLESS_EXTENSIONS = {".flac", ".wav", ".aiff", ".aif", ".alac", ".wv"}

FFT_SIZE = 2048
SPECTRO_COLS = 64
SPECTRO_ROWS = 80


def _precompute_fft_tables(n: int) -> tuple[list[int], list[float], list[list[complex]]]:
    bits = n.bit_length() - 1
    bit_rev = [0] * n
    for i in range(n):
        rev = 0
        x = i
        for _ in range(bits):
            rev = (rev << 1) | (x & 1)
            x >>= 1
        bit_rev[i] = rev

    hann = [0.5 * (1.0 - math.cos(2.0 * math.pi * i / (n - 1))) for i in range(n)]

    twiddles: list[list[complex]] = []
    step = 2
    while step <= n:
        half = step // 2
        angle = -2.0 * math.pi / step
        twiddles.append([cmath.exp(1j * angle * k) for k in range(half)])
        step *= 2
    return bit_rev, hann, twiddles


_BIT_REV, _HANN, _TWIDDLES = _precompute_fft_tables(FFT_SIZE)
_HANN_SUM = sum(_HANN)


def fft_magnitude_db(frame: list[float]) -> list[float]:
    """Compute single-sided magnitude spectrum in dBFS for a real frame of length FFT_SIZE."""
    n = FFT_SIZE
    data = [complex(frame[_BIT_REV[i]] * _HANN[_BIT_REV[i]], 0.0) for i in range(n)]

    stage = 0
    step = 2
    while step <= n:
        half = step // 2
        tw = _TWIDDLES[stage]
        for start in range(0, n, step):
            for k in range(half):
                u = data[start + k]
                v = data[start + k + half] * tw[k]
                data[start + k] = u + v
                data[start + k + half] = u - v
        stage += 1
        step *= 2

    scale = 2.0 / _HANN_SUM
    half_n = n // 2 + 1
    mags_db: list[float] = []
    for k in range(half_n):
        mag = abs(data[k]) * scale
        if mag <= 1e-6:
            mags_db.append(-120.0)
        else:
            mags_db.append(max(-120.0, min(0.0, 20.0 * math.log10(mag))))
    return mags_db


def parse_flac_streaminfo(path: Path) -> dict[str, Any] | None:
    """Parse native FLAC STREAMINFO header block without external tools."""
    try:
        with path.open("rb") as f:
            header = f.read(42)
    except OSError:
        return None
    if len(header) < 42 or header[:4] != b"fLaC":
        return None
    block_type = header[4] & 0x7F
    if block_type != 0:  # STREAMINFO must be first block
        return None
    # Bytes 18..25 contain sample_rate (20b), channels-1 (3b), bps-1 (5b), total_samples (36b)
    packed = int.from_bytes(header[18:26], "big")
    sample_rate = (packed >> 44) & 0xFFFFF
    channels = ((packed >> 41) & 0x7) + 1
    bit_depth = ((packed >> 36) & 0x1F) + 1
    total_samples = packed & 0xFFFFFFFFF
    duration = total_samples / sample_rate if sample_rate > 0 else 0.0
    file_size = path.stat().st_size
    bitrate_kbps = int(round((file_size * 8.0) / max(duration, 0.1) / 1000.0)) if duration > 0 else 0
    return {
        "codec": "flac",
        "container": "FLAC",
        "sample_rate": sample_rate,
        "channels": channels,
        "bit_depth": bit_depth,
        "duration_sec": round(duration, 2),
        "bitrate_kbps": bitrate_kbps,
        "file_size_bytes": file_size,
    }


def _probe_with_ffprobe(path: Path) -> dict[str, Any] | None:
    ffprobe = shutil.which("ffprobe")
    if not ffprobe:
        return None
    try:
        proc = subprocess.run(
            [
                ffprobe,
                "-v",
                "quiet",
                "-print_format",
                "json",
                "-show_format",
                "-show_streams",
                "-select_streams",
                "a:0",
                str(path),
            ],
            capture_output=True,
            text=True,
            timeout=10.0,
            check=False,
        )
        if proc.returncode != 0 or not proc.stdout:
            return None
        info = json.loads(proc.stdout)
        streams = info.get("streams") or []
        fmt = info.get("format") or {}
        if not streams:
            return None
        st = streams[0]
        sr = int(st.get("sample_rate") or 44100)
        ch = int(st.get("channels") or 2)
        bps = int(st.get("bits_per_raw_sample") or st.get("bits_per_sample") or 0)
        if bps == 0:
            sfmt = str(st.get("sample_fmt") or "")
            bps = 24 if "32" in sfmt or "24" in sfmt else 16
        dur = float(st.get("duration") or fmt.get("duration") or 0.0)
        br = int(round(float(st.get("bit_rate") or fmt.get("bit_rate") or 0) / 1000.0))
        return {
            "codec": str(st.get("codec_name") or path.suffix.lstrip(".")).lower(),
            "container": path.suffix.lstrip(".").upper() or "AUDIO",
            "sample_rate": sr,
            "channels": ch,
            "bit_depth": bps,
            "duration_sec": round(dur, 2),
            "bitrate_kbps": br,
            "file_size_bytes": path.stat().st_size,
        }
    except (OSError, ValueError, json.JSONDecodeError, subprocess.TimeoutExpired):
        return None


def _decode_wav_stdlib(path: Path) -> tuple[dict[str, Any], list[float], list[int]]:
    """Decode standard uncompressed WAV PCM using Python stdlib wave module."""
    with wave.open(str(path), "rb") as wf:
        channels = wf.getnchannels()
        sampwidth = wf.getsampwidth()
        sample_rate = wf.getframerate()
        nframes = wf.getnframes()
        duration = nframes / sample_rate if sample_rate > 0 else 0.0

        # Sample up to 3 windows across track (or full file if <= 12s)
        max_window_frames = min(nframes, sample_rate * 4)
        if nframes <= sample_rate * 12:
            starts = [0]
            read_len = nframes
        else:
            starts = [int(nframes * 0.15), int(nframes * 0.45), int(nframes * 0.72)]
            read_len = max_window_frames

        mono: list[float] = []
        raw_24_lsbs: list[int] = []
        for pos in starts:
            wf.setpos(min(pos, max(0, nframes - 1)))
            raw = wf.readframes(read_len)
            step = sampwidth * channels
            for offset in range(0, len(raw) - step + 1, step):
                ch_sum = 0.0
                for c in range(channels):
                    idx = offset + c * sampwidth
                    if sampwidth == 2:
                        val = struct.unpack_from("<h", raw, idx)[0]
                        ch_sum += val / 32768.0
                    elif sampwidth == 3:
                        b0, b1, b2 = raw[idx], raw[idx + 1], raw[idx + 2]
                        ival = b0 | (b1 << 8) | (b2 << 16)
                        if ival & 0x800000:
                            ival -= 0x1000000
                        if ival != 0 and len(raw_24_lsbs) < 8000:
                            raw_24_lsbs.append(b0)
                        ch_sum += ival / 8388608.0
                    elif sampwidth == 4:
                        val = struct.unpack_from("<i", raw, idx)[0]
                        if val != 0 and len(raw_24_lsbs) < 8000:
                            raw_24_lsbs.append((val >> 8) & 0xFF)
                        ch_sum += val / 2147483648.0
                    else:
                        ch_sum += (raw[idx] - 128) / 128.0
                mono.append(ch_sum / channels)

        file_size = path.stat().st_size
        meta = {
            "codec": "pcm",
            "container": "WAV",
            "sample_rate": sample_rate,
            "channels": channels,
            "bit_depth": sampwidth * 8,
            "duration_sec": round(duration, 2),
            "bitrate_kbps": int(round((file_size * 8.0) / max(duration, 0.1) / 1000.0)) if duration > 0 else 0,
            "file_size_bytes": file_size,
        }
        return meta, mono, raw_24_lsbs


def _decode_with_ffmpeg(path: Path, meta: dict[str, Any]) -> tuple[list[float], list[int]]:
    """Decode any audio format (FLAC/ALAC/MP3/AAC/OGG/AIFF/WAV) at native sample rate via ffmpeg."""
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise RuntimeError(
            "ffmpeg is required on Linux to decode FLAC/MP3/ALAC/M4A files "
            "(install with: sudo apt install ffmpeg  or  sudo pacman -S ffmpeg). "
            "Uncompressed .wav files work without ffmpeg."
        )

    sr = int(meta.get("sample_rate") or 44100)
    dur = float(meta.get("duration_sec") or 0.0)
    if dur > 24.0:
        offsets = [dur * 0.18, dur * 0.48, dur * 0.75]
        seg_sec = 3.5
    else:
        offsets = [0.0]
        seg_sec = min(12.0, max(dur, 4.0))

    mono: list[float] = []
    raw_24_lsbs: list[int] = []

    for start in offsets:
        cmd = [
            ffmpeg,
            "-v",
            "error",
            "-ss",
            f"{start:.2f}",
            "-t",
            f"{seg_sec:.2f}",
            "-i",
            str(path),
            "-ac",
            "1",
            "-ar",
            str(sr),
            "-f",
            "s32le",
            "-",
        ]
        proc = subprocess.run(cmd, capture_output=True, timeout=15.0, check=False)
        if proc.returncode != 0 or not proc.stdout:
            continue
        raw = proc.stdout
        count = len(raw) // 4
        if count <= 0:
            continue
        ints = struct.unpack(f"<{count}i", raw[: count * 4])
        for v in ints:
            if v != 0 and len(raw_24_lsbs) < 8000:
                raw_24_lsbs.append((v >> 8) & 0xFF)
            mono.append(v / 2147483648.0)

    if len(mono) < FFT_SIZE:
        raise RuntimeError("Could not decode enough audio samples from this file.")
    return mono, raw_24_lsbs


def analyze_pcm_samples(
    mono: list[float],
    meta: dict[str, Any],
    filename: str,
    raw_24_lsbs: list[int] | None = None,
) -> dict[str, Any]:
    """Run STFT spectrogram, frequency roll-off, fake FLAC detection, bit-depth, and DR analysis."""
    sr = int(meta.get("sample_rate") or 44100)
    nyquist = sr / 2.0
    bit_depth = int(meta.get("bit_depth") or 16)
    codec = str(meta.get("codec") or "unknown").lower()
    ext = Path(filename).suffix.lower()
    is_lossless_container = ext in LOSSLESS_EXTENSIONS or codec in ("flac", "pcm", "alac", "wavpack")

    if len(mono) < FFT_SIZE:
        mono = mono + [0.0] * (FFT_SIZE - len(mono))

    # Dynamic range, peak, RMS, and clipping stats
    peak = 0.0
    sq_sum = 0.0
    clipped = 0
    consecutive_clip = 0
    for s in mono:
        a = abs(s)
        if a > peak:
            peak = a
        sq_sum += s * s
        if a >= 0.999:
            consecutive_clip += 1
            if consecutive_clip >= 2:
                clipped += 1
        else:
            consecutive_clip = 0

    rms = math.sqrt(sq_sum / max(1, len(mono)))
    peak_dbfs = round(20.0 * math.log10(max(peak, 1e-6)), 2)
    rms_dbfs = round(20.0 * math.log10(max(rms, 1e-6)), 2)
    crest_db = round(max(0.0, peak_dbfs - rms_dbfs), 1)

    # Check whether claimed 24-bit file is actually 16-bit zero-padded into 24-bit
    padded_24bit = False
    if bit_depth >= 24 and raw_24_lsbs and len(raw_24_lsbs) >= 500:
        zero_lsbs = sum(1 for b in raw_24_lsbs if b == 0)
        if (zero_lsbs / len(raw_24_lsbs)) > 0.995:
            padded_24bit = True

    # STFT across SPECTRO_COLS evenly spaced frames
    max_start = max(0, len(mono) - FFT_SIZE)
    num_frames = min(SPECTRO_COLS, max(8, len(mono) // (FFT_SIZE // 2)))
    spectra: list[list[float]] = []
    for i in range(num_frames):
        pos = int((i / max(1, num_frames - 1)) * max_start) if num_frames > 1 else 0
        frame = mono[pos : pos + FFT_SIZE]
        # Skip near-silent frames from spectral shelf calculation, still keep for spectrogram
        spectra.append(fft_magnitude_db(frame))

    bins_count = FFT_SIZE // 2 + 1
    hz_per_bin = sr / FFT_SIZE

    # Compute 95th percentile & average spectrum across active frames (midband > -65 dBFS)
    mid_lo = max(1, int(500 / hz_per_bin))
    mid_hi = min(bins_count - 1, int(4000 / hz_per_bin))
    active_spectra = [
        sp for sp in spectra if (sum(sp[mid_lo:mid_hi]) / max(1, mid_hi - mid_lo)) > -72.0
    ]
    if not active_spectra:
        active_spectra = spectra

    avg_spec: list[float] = []
    p95_spec: list[float] = []
    p95_idx = min(len(active_spectra) - 1, max(0, int(round(len(active_spectra) * 0.92)) - 1))
    for b in range(bins_count):
        vals = sorted(sp[b] for sp in active_spectra)
        avg_spec.append(sum(vals) / len(vals))
        p95_spec.append(vals[p95_idx])

    def band_energy(f_lo: float, f_hi: float, use_p95: bool = True) -> float | None:
        if f_lo >= nyquist:
            return None
        i0 = max(1, int(f_lo / hz_per_bin))
        i1 = min(bins_count - 1, int(min(f_hi, nyquist) / hz_per_bin))
        if i1 <= i0:
            return None
        src = p95_spec if use_p95 else avg_spec
        return round(sum(src[i0:i1]) / (i1 - i0), 1)

    mid_ref = band_energy(1000, 4000, use_p95=True) or -35.0
    # Dynamic floor relative to track loudness + absolute floor
    floor_db = max(-86.0, mid_ref - 56.0)

    # Scan downwards from Nyquist using a ~400 Hz moving average to find true upper bandwidth
    win_bins = max(4, int(400 / hz_per_bin))
    cutoff_hz = 0.0
    for b in range(bins_count - 1 - win_bins, 2, -1):
        avg_win = sum(p95_spec[b : b + win_bins]) / win_bins
        if avg_win > floor_db:
            cutoff_hz = (b + win_bins / 2.0) * hz_per_bin
            break
    cutoff_hz = round(min(nyquist, cutoff_hz), 0)

    # Measure sharpness of spectral cliff right across cutoff_hz (brickwall shelf indicator)
    below_band = band_energy(max(4000, cutoff_hz - 1800), max(5500, cutoff_hz - 300), use_p95=True)
    above_band = band_energy(min(nyquist - 500, cutoff_hz + 400), min(nyquist, cutoff_hz + 2200), use_p95=True)
    shelf_drop_db = round((below_band - above_band), 1) if (below_band is not None and above_band is not None) else 0.0

    # Frequency band telemetry for user display
    band_levels = [
        {"label": "Sub (20–60 Hz)", "db": band_energy(20, 60)},
        {"label": "Bass (60–250 Hz)", "db": band_energy(60, 250)},
        {"label": "Mids (250–2 kHz)", "db": band_energy(250, 2000)},
        {"label": "Presence (2–8 kHz)", "db": band_energy(2000, 8000)},
        {"label": "Brilliance (8–16 kHz)", "db": band_energy(8000, 16000)},
        {"label": "Upper Air (16–20 kHz)", "db": band_energy(16000, 20000)},
        {"label": "CD Edge (20–22 kHz)", "db": band_energy(20000, 22050)},
        {"label": "Hi-Res (>22.5 kHz)", "db": band_energy(22500, min(nyquist, 44000))},
    ]

    # Classify authenticity / Master Quality verdict
    verdict, badge, confidence, explanation = _classify_master_quality(
        sr=sr,
        bit_depth=bit_depth,
        is_lossless_container=is_lossless_container,
        cutoff_hz=cutoff_hz,
        shelf_drop_db=shelf_drop_db,
        padded_24bit=padded_24bit,
        codec=codec,
    )

    # Downsample spectrogram to SPECTRO_COLS x SPECTRO_ROWS for snappy UI canvas rendering
    spectro_grid: list[list[float]] = []
    for sp in spectra:
        col: list[float] = []
        for r in range(SPECTRO_ROWS):
            b0 = int((r / SPECTRO_ROWS) * (bins_count - 1))
            b1 = max(b0 + 1, int(((r + 1) / SPECTRO_ROWS) * (bins_count - 1)))
            col.append(round(max(sp[b0:b1]), 1))
        spectro_grid.append(col)

    # Downsample p95 spectrum curve to 120 points for frequency roll-off overlay
    curve_points: list[list[float]] = []
    for i in range(120):
        b = int((i / 119.0) * (bins_count - 1))
        curve_points.append([round(b * hz_per_bin, 1), round(p95_spec[b], 1)])

    return {
        "filename": filename,
        "verdict": verdict,
        "badge": badge,
        "confidence": confidence,
        "explanation": explanation,
        "metadata": {
            "codec": codec.upper(),
            "container": meta.get("container", ext.lstrip(".").upper()),
            "sample_rate": sr,
            "nyquist_hz": int(nyquist),
            "bit_depth": bit_depth,
            "effective_bit_depth": 16 if padded_24bit else bit_depth,
            "padded_24bit": padded_24bit,
            "channels": int(meta.get("channels") or 2),
            "duration_sec": float(meta.get("duration_sec") or 0.0),
            "bitrate_kbps": int(meta.get("bitrate_kbps") or 0),
            "file_size_bytes": int(meta.get("file_size_bytes") or 0),
        },
        "metrics": {
            "cutoff_hz": int(cutoff_hz),
            "shelf_drop_db": shelf_drop_db,
            "peak_dbfs": peak_dbfs,
            "rms_dbfs": rms_dbfs,
            "crest_factor_db": crest_db,
            "clipped_samples": clipped,
            "band_levels": band_levels,
        },
        "spectrogram": {
            "cols": len(spectro_grid),
            "rows": SPECTRO_ROWS,
            "max_freq_hz": int(nyquist),
            "data": spectro_grid,
        },
        "spectrum_curve": curve_points,
    }


def _classify_master_quality(
    *,
    sr: int,
    bit_depth: int,
    is_lossless_container: bool,
    cutoff_hz: float,
    shelf_drop_db: float,
    padded_24bit: bool,
    codec: str,
) -> tuple[str, str, str, str]:
    """Determine authenticity verdict (Genuine Hi-Res / Lossless / Upsampled / Fake FLAC)."""
    if not is_lossless_container:
        return (
            "LOSSY_SOURCE",
            "Lossy Audio",
            "High",
            f"Native lossy {codec.upper()} file with measured frequency ceiling around {cutoff_hz / 1000:.1f} kHz.",
        )

    # Lossless container checks (FLAC / WAV / AIFF / ALAC)
    sharp_shelf = shelf_drop_db >= 14.0

    if cutoff_hz < 16800:
        if sharp_shelf:
            return (
                "FAKE_FLAC_128K",
                "FAKE FLAC (≈128k MP3)",
                "High",
                f"Sharp brickwall cutoff at {cutoff_hz / 1000:.1f} kHz ({shelf_drop_db:.1f} dB cliff). "
                "Classic signature of a 128 kbps MP3/AAC transcoded into a lossless container.",
            )
        return (
            "SUSPICIOUS",
            "Suspicious Roll-Off",
            "Medium",
            f"Audio ends near {cutoff_hz / 1000:.1f} kHz without a steep brickwall cliff — could be a low-bitrate transcode OR a warm vintage analog/vinyl master.",
        )

    if cutoff_hz < 19300:
        if sharp_shelf:
            return (
                "FAKE_FLAC_192K",
                "FAKE FLAC (≈192k MP3)",
                "High",
                f"Brickwall low-pass shelf at {cutoff_hz / 1000:.1f} kHz ({shelf_drop_db:.1f} dB drop). "
                "Strongly matches a 192–256 kbps lossy MP3/AAC wrapped as lossless.",
            )
        return (
            "SUSPICIOUS",
            "Suspicious Bandwidth",
            "Medium",
            f"Frequency energy tapers off around {cutoff_hz / 1000:.1f} kHz. Inspect the spectrogram for a flat horizontal shelf.",
        )

    if cutoff_hz < 20700 and sharp_shelf:
        return (
            "FAKE_FLAC_320K",
            "FAKE FLAC (≈320k MP3)",
            "High",
            f"Clean horizontal brickwall shelf at {cutoff_hz / 1000:.1f} kHz ({shelf_drop_db:.1f} dB drop) — "
            "classic 320 kbps MP3 / 256k AAC transcoded into a FLAC/WAV file.",
        )

    # Hi-Res container (88.2 kHz / 96 kHz / 192 kHz) checks
    if sr >= 88200:
        if cutoff_hz < 23500:
            pad_note = " Also zero-padded 16-bit samples inside a 24-bit container." if padded_24bit else ""
            return (
                "UPSAMPLED_CD",
                "FAKE HI-RES (Upsampled CD)",
                "High",
                f"File claims {bit_depth}-bit/{sr / 1000:.1f} kHz Hi-Res, but all musical energy stops at {cutoff_hz / 1000:.1f} kHz (CD ceiling).{pad_note}",
            )
        if padded_24bit:
            return (
                "UPSAMPLED_CD",
                "Padded 16-bit in 24-bit",
                "High",
                f"Frequency extends to {cutoff_hz / 1000:.1f} kHz, but lower 8 bits of 24-bit samples are empty zeros (16-bit source).",
            )
        return (
            "GENUINE_HIRES",
            "GENUINE HI-RES MASTER",
            "High",
            f"Verified {bit_depth}-bit/{sr / 1000:.1f} kHz master with genuine ultrasonic energy extending to {cutoff_hz / 1000:.1f} kHz and active 24-bit resolution.",
        )

    # Standard CD / 48 kHz lossless
    if padded_24bit:
        return (
            "UPSAMPLED_CD",
            "Padded 16-bit in 24-bit",
            "Medium",
            f"Full bandwidth to {cutoff_hz / 1000:.1f} kHz, but lower 8 bits are zero-padded (effectively 16-bit lossless).",
        )

    return (
        "GENUINE_LOSSLESS",
        "GENUINE LOSSLESS",
        "High",
        f"Clean lossless spectrum extending to {cutoff_hz / 1000:.1f} kHz with no lossy encoder brickwall cutoff detected.",
    )


def analyze_audio_file(path: Path | str, display_name: str | None = None) -> dict[str, Any]:
    """Analyze a local audio file on disk (supports WAV natively, and FLAC/ALAC/MP3/etc. via ffmpeg)."""
    file_path = Path(path).expanduser().resolve()
    if not file_path.is_file():
        raise FileNotFoundError(f"Audio file not found: {file_path}")

    name = display_name or file_path.name
    ext = file_path.suffix.lower()

    if ext == ".wav":
        meta, mono, raw_24 = _decode_wav_stdlib(file_path)
        return analyze_pcm_samples(mono, meta, name, raw_24_lsbs=raw_24)

    meta = _probe_with_ffprobe(file_path)
    if meta is None and ext == ".flac":
        meta = parse_flac_streaminfo(file_path)
    if meta is None:
        meta = {
            "codec": ext.lstrip(".") or "audio",
            "container": ext.lstrip(".").upper() or "AUDIO",
            "sample_rate": 44100,
            "channels": 2,
            "bit_depth": 16,
            "duration_sec": 0.0,
            "bitrate_kbps": 0,
            "file_size_bytes": file_path.stat().st_size,
        }

    mono, raw_24 = _decode_with_ffmpeg(file_path, meta)
    result = analyze_pcm_samples(mono, meta, name, raw_24_lsbs=raw_24)
    result["path"] = str(file_path)
    return result


def scan_library_folder(folder_path: str, limit: int = 40) -> dict[str, Any]:
    """Scan a directory of audio files and return authenticity verdicts for each track."""
    root = Path(folder_path).expanduser().resolve()
    if not root.is_dir():
        raise FileNotFoundError(f"Directory not found: {root}")

    audio_files = sorted(
        p for p in root.rglob("*") if p.is_file() and p.suffix.lower() in AUDIO_EXTENSIONS
    )[: max(1, min(limit, 80))]

    results: list[dict[str, Any]] = []
    counts = {"genuine": 0, "fake": 0, "suspicious": 0, "lossy": 0, "error": 0}
    for fpath in audio_files:
        try:
            res = analyze_audio_file(fpath)
            verdict = res["verdict"]
            if verdict in ("GENUINE_HIRES", "GENUINE_LOSSLESS"):
                counts["genuine"] += 1
            elif verdict.startswith("FAKE_") or verdict == "UPSAMPLED_CD":
                counts["fake"] += 1
            elif verdict == "LOSSY_SOURCE":
                counts["lossy"] += 1
            else:
                counts["suspicious"] += 1
            results.append(
                {
                    "filename": res["filename"],
                    "path": str(fpath),
                    "verdict": verdict,
                    "badge": res["badge"],
                    "sample_rate": res["metadata"]["sample_rate"],
                    "bit_depth": res["metadata"]["bit_depth"],
                    "cutoff_hz": res["metrics"]["cutoff_hz"],
                    "crest_factor_db": res["metrics"]["crest_factor_db"],
                    "bitrate_kbps": res["metadata"]["bitrate_kbps"],
                }
            )
        except Exception as exc:
            counts["error"] += 1
            results.append(
                {
                    "filename": fpath.name,
                    "path": str(fpath),
                    "verdict": "ERROR",
                    "badge": "Decode Error",
                    "error": str(exc),
                }
            )

    return {
        "folder": str(root),
        "total_scanned": len(results),
        "counts": counts,
        "ffmpeg_available": bool(shutil.which("ffmpeg")),
        "tracks": results,
    }


def generate_demo_analysis(sample_kind: str = "fake_320k") -> dict[str, Any]:
    """Generate a mathematically real PCM test signal & run the full FFT analyzer on it."""
    presets = {
        "genuine_hires": ("01 - Daft Punk - Giorgio (24-96 Master).flac", 96000, 24, 36000, False),
        "genuine_cd": ("02 - Massive Attack - Teardrop (16-44.1).flac", 44100, 16, 21700, False),
        "fake_320k": ("03 - Suspicious Rip (320k MP3 in FLAC).flac", 44100, 16, 19800, False),
        "fake_128k": ("04 - YouTube Rip (128k MP3 in FLAC).flac", 44100, 16, 15800, False),
        "upsampled_hires": ("05 - Fake Hi-Res (44.1k Upsampled to 96k).flac", 96000, 24, 21600, True),
    }
    filename, sr, bit_depth, ceiling_hz, padded = presets.get(sample_kind, presets["fake_320k"])

    # Build a rich broadband harmonic signal up to ceiling_hz (deterministic, zero-dependency)
    num_samples = FFT_SIZE * 14
    mono = [0.0] * num_samples
    # Multi-tone dense harmonic comb spanning 80 Hz .. ceiling_hz
    step_hz = 380.0
    freqs: list[float] = []
    f = 90.0
    while f <= ceiling_hz:
        freqs.append(f)
        f += step_hz
    norm = 0.65 / max(1.0, math.sqrt(len(freqs)))

    # Synthesize fast via phase increments
    for idx, freq in enumerate(freqs):
        # Natural gentle musical tilt (-3 dB/octave above 2 kHz)
        tilt = 1.0 if freq < 2000 else (2000.0 / freq) ** 0.35
        amp = norm * tilt
        w = 2.0 * math.pi * freq / sr
        phase = (idx * 1.6180339) % (2.0 * math.pi)
        # Keep synthesis snappy while maintaining full dense broadband bins
        c_step = math.cos(w)
        s_step = math.sin(w)
        c_cur = math.cos(phase)
        s_cur = math.sin(phase)
        for n in range(num_samples):
            mono[n] += amp * s_cur
            c_new = c_cur * c_step - s_cur * s_step
            s_cur = s_cur * c_step + c_cur * s_step
            c_cur = c_new

    raw_24_lsbs = [0] * 1000 if padded else [(i * 37 + 13) & 0xFF for i in range(1000)]
    meta = {
        "codec": "flac",
        "container": "FLAC",
        "sample_rate": sr,
        "channels": 2,
        "bit_depth": bit_depth,
        "duration_sec": 248.4,
        "bitrate_kbps": 2940 if sr >= 88200 else 968,
        "file_size_bytes": 91_200_000 if sr >= 88200 else 30_100_000,
    }
    return analyze_pcm_samples(mono, meta, filename, raw_24_lsbs=raw_24_lsbs)
