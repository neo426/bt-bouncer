"""PipeWire built-in biquad DSP Equalizer engine (10-band Graphic + Parametric PEQ)."""

from __future__ import annotations

import json
import math
import re
import shutil
import subprocess
import threading
import time
from copy import deepcopy
from pathlib import Path
from typing import Any

from .config import ConfigStore

VALID_FILTER_TYPES = {
    "peaking": "bq_peaking",
    "lowshelf": "bq_lowshelf",
    "highshelf": "bq_highshelf",
    "lowpass": "bq_lowpass",
    "highpass": "bq_highpass",
    "notch": "bq_notch",
}

APO_TO_TYPE = {
    "PK": "peaking",
    "LSC": "lowshelf",
    "LS": "lowshelf",
    "HSC": "highshelf",
    "HS": "highshelf",
    "LP": "lowpass",
    "LPQ": "lowpass",
    "HP": "highpass",
    "HPQ": "highpass",
    "NO": "notch",
}

TYPE_TO_APO = {
    "peaking": "PK",
    "lowshelf": "LSC",
    "highshelf": "HSC",
    "lowpass": "LP",
    "highpass": "HP",
    "notch": "NO",
}

GRAPHIC_FREQS = [31, 62, 125, 250, 500, 1000, 2000, 4000, 8000, 16000]
EQ_SINK_NODE_NAME = "bt_bouncer_eq_sink"

APO_PREAMP_RE = re.compile(r"^\s*Preamp:\s*([+-]?\d+(?:\.\d+)?)\s*dB", re.IGNORECASE)
APO_FILTER_RE = re.compile(
    r"^\s*Filter\s+\d+:\s*(ON|OFF)\s+([A-Z]+)\s+Fc\s+(\d+(?:\.\d+)?)\s*Hz"
    r"(?:\s+Gain\s+([+-]?\d+(?:\.\d+)?)\s*dB)?"
    r"(?:\s+Q\s+(\d+(?:\.\d+)?))?",
    re.IGNORECASE,
)


def default_parametric_bands() -> list[dict[str, Any]]:
    """Default 10-band Parametric EQ layout starting flat."""
    return [
        {"id": 1, "enabled": True, "type": "lowshelf", "freq": 60.0, "gain": 0.0, "q": 0.71},
        {"id": 2, "enabled": True, "type": "peaking", "freq": 120.0, "gain": 0.0, "q": 1.2},
        {"id": 3, "enabled": True, "type": "peaking", "freq": 250.0, "gain": 0.0, "q": 1.4},
        {"id": 4, "enabled": True, "type": "peaking", "freq": 500.0, "gain": 0.0, "q": 1.4},
        {"id": 5, "enabled": True, "type": "peaking", "freq": 1000.0, "gain": 0.0, "q": 1.4},
        {"id": 6, "enabled": True, "type": "peaking", "freq": 2500.0, "gain": 0.0, "q": 1.4},
        {"id": 7, "enabled": True, "type": "peaking", "freq": 5000.0, "gain": 0.0, "q": 1.4},
        {"id": 8, "enabled": True, "type": "peaking", "freq": 8000.0, "gain": 0.0, "q": 1.4},
        {"id": 9, "enabled": True, "type": "highshelf", "freq": 12000.0, "gain": 0.0, "q": 0.71},
        {"id": 10, "enabled": False, "type": "highpass", "freq": 28.0, "gain": 0.0, "q": 0.71},
    ]


def default_graphic_gains() -> list[float]:
    return [0.0] * len(GRAPHIC_FREQS)


def built_in_presets() -> list[dict[str, Any]]:
    """Curated audiophile presets tailored for iFi GO blu + KRK 10s + PreSonus Eris."""
    return [
        {
            "id": "flat",
            "name": "Flat (Reference)",
            "description": "Bit-transparent neutral baseline (0.0 dB).",
            "builtin": True,
            "mode": "graphic",
            "preamp": 0.0,
            "graphic_gains": [0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0],
            "parametric_bands": default_parametric_bands(),
        },
        {
            "id": "ifi-xbass",
            "name": "iFi XBass+ (Sub Punch)",
            "description": "Deep sub-bass lift for the KRK 10s while keeping Eris mids clean.",
            "builtin": True,
            "mode": "parametric",
            "preamp": -3.5,
            "graphic_gains": [3.5, 2.5, 0.5, -0.5, 0.0, 0.0, 0.5, 0.5, 0.0, 0.0],
            "parametric_bands": [
                {"id": 1, "enabled": True, "type": "lowshelf", "freq": 58.0, "gain": 3.5, "q": 0.71},
                {"id": 2, "enabled": True, "type": "peaking", "freq": 135.0, "gain": -1.2, "q": 1.6},
                {"id": 3, "enabled": True, "type": "peaking", "freq": 250.0, "gain": 0.0, "q": 1.4},
                {"id": 4, "enabled": True, "type": "peaking", "freq": 500.0, "gain": 0.0, "q": 1.4},
                {"id": 5, "enabled": True, "type": "peaking", "freq": 1000.0, "gain": 0.0, "q": 1.4},
                {"id": 6, "enabled": True, "type": "peaking", "freq": 3000.0, "gain": 0.8, "q": 1.2},
                {"id": 7, "enabled": True, "type": "peaking", "freq": 5500.0, "gain": 0.0, "q": 1.4},
                {"id": 8, "enabled": True, "type": "peaking", "freq": 8000.0, "gain": 0.0, "q": 1.4},
                {"id": 9, "enabled": True, "type": "highshelf", "freq": 11500.0, "gain": 1.0, "q": 0.71},
                {"id": 10, "enabled": True, "type": "highpass", "freq": 26.0, "gain": 0.0, "q": 0.71},
            ],
        },
        {
            "id": "krk-eris-room",
            "name": "KRK + Eris Room Tidy",
            "description": "Tames 125 Hz desk/room boom and adds gentle top-end air.",
            "builtin": True,
            "mode": "parametric",
            "preamp": -2.0,
            "graphic_gains": [1.0, 0.5, -2.5, -1.0, 0.0, 0.5, 1.0, 1.0, 1.5, 1.5],
            "parametric_bands": [
                {"id": 1, "enabled": True, "type": "lowshelf", "freq": 50.0, "gain": 1.2, "q": 0.71},
                {"id": 2, "enabled": True, "type": "peaking", "freq": 130.0, "gain": -2.8, "q": 2.2},
                {"id": 3, "enabled": True, "type": "peaking", "freq": 280.0, "gain": -1.0, "q": 1.6},
                {"id": 4, "enabled": True, "type": "peaking", "freq": 600.0, "gain": 0.0, "q": 1.4},
                {"id": 5, "enabled": True, "type": "peaking", "freq": 1200.0, "gain": 0.4, "q": 1.2},
                {"id": 6, "enabled": True, "type": "peaking", "freq": 2800.0, "gain": 1.0, "q": 1.3},
                {"id": 7, "enabled": True, "type": "peaking", "freq": 6000.0, "gain": 0.5, "q": 1.5},
                {"id": 8, "enabled": True, "type": "peaking", "freq": 9000.0, "gain": 0.0, "q": 1.4},
                {"id": 9, "enabled": True, "type": "highshelf", "freq": 11000.0, "gain": 1.8, "q": 0.71},
                {"id": 10, "enabled": True, "type": "highpass", "freq": 28.0, "gain": 0.0, "q": 0.71},
            ],
        },
        {
            "id": "late-night",
            "name": "Late Night (Sub Tamed)",
            "description": "Rolls off wall-shaking sub bass while keeping vocals clear at low volume.",
            "builtin": True,
            "mode": "graphic",
            "preamp": -2.0,
            "graphic_gains": [-6.0, -4.0, -1.5, 0.5, 1.0, 1.5, 2.0, 1.5, 0.5, -0.5],
            "parametric_bands": [
                {"id": 1, "enabled": True, "type": "lowshelf", "freq": 70.0, "gain": -5.0, "q": 0.71},
                {"id": 2, "enabled": True, "type": "peaking", "freq": 120.0, "gain": -1.5, "q": 1.2},
                {"id": 3, "enabled": True, "type": "peaking", "freq": 250.0, "gain": 0.5, "q": 1.4},
                {"id": 4, "enabled": True, "type": "peaking", "freq": 500.0, "gain": 1.0, "q": 1.4},
                {"id": 5, "enabled": True, "type": "peaking", "freq": 1500.0, "gain": 1.5, "q": 1.2},
                {"id": 6, "enabled": True, "type": "peaking", "freq": 3000.0, "gain": 2.0, "q": 1.2},
                {"id": 7, "enabled": True, "type": "peaking", "freq": 5500.0, "gain": 1.0, "q": 1.4},
                {"id": 8, "enabled": True, "type": "peaking", "freq": 8000.0, "gain": 0.0, "q": 1.4},
                {"id": 9, "enabled": True, "type": "highshelf", "freq": 12000.0, "gain": -0.5, "q": 0.71},
                {"id": 10, "enabled": True, "type": "highpass", "freq": 45.0, "gain": 0.0, "q": 0.71},
            ],
        },
        {
            "id": "vocal-clarity",
            "name": "Vocal & Acoustic",
            "description": "Forward mids and crisp upper harmonics for vocals, jazz, and acoustic.",
            "builtin": True,
            "mode": "graphic",
            "preamp": -2.5,
            "graphic_gains": [-1.0, -0.5, -0.5, 0.0, 1.0, 2.0, 2.5, 2.0, 1.0, 0.5],
            "parametric_bands": [
                {"id": 1, "enabled": True, "type": "lowshelf", "freq": 65.0, "gain": -1.0, "q": 0.71},
                {"id": 2, "enabled": True, "type": "peaking", "freq": 180.0, "gain": -0.8, "q": 1.3},
                {"id": 3, "enabled": True, "type": "peaking", "freq": 400.0, "gain": 0.0, "q": 1.4},
                {"id": 4, "enabled": True, "type": "peaking", "freq": 1000.0, "gain": 1.5, "q": 1.1},
                {"id": 5, "enabled": True, "type": "peaking", "freq": 2600.0, "gain": 2.4, "q": 1.2},
                {"id": 6, "enabled": True, "type": "peaking", "freq": 5000.0, "gain": 1.5, "q": 1.4},
                {"id": 7, "enabled": True, "type": "peaking", "freq": 8000.0, "gain": 0.5, "q": 1.4},
                {"id": 8, "enabled": True, "type": "peaking", "freq": 10000.0, "gain": 0.0, "q": 1.4},
                {"id": 9, "enabled": True, "type": "highshelf", "freq": 12000.0, "gain": 1.0, "q": 0.71},
                {"id": 10, "enabled": False, "type": "highpass", "freq": 28.0, "gain": 0.0, "q": 0.71},
            ],
        },
        {
            "id": "party-v",
            "name": "Party Energy (V-Curve)",
            "description": "Punchy bass and lively treble sparkle when guests are over.",
            "builtin": True,
            "mode": "graphic",
            "preamp": -4.0,
            "graphic_gains": [4.0, 3.0, 1.5, -0.5, -1.0, -0.5, 1.0, 2.0, 3.0, 2.5],
            "parametric_bands": [
                {"id": 1, "enabled": True, "type": "lowshelf", "freq": 75.0, "gain": 3.8, "q": 0.71},
                {"id": 2, "enabled": True, "type": "peaking", "freq": 150.0, "gain": 1.0, "q": 1.4},
                {"id": 3, "enabled": True, "type": "peaking", "freq": 450.0, "gain": -1.2, "q": 1.1},
                {"id": 4, "enabled": True, "type": "peaking", "freq": 1000.0, "gain": -0.5, "q": 1.2},
                {"id": 5, "enabled": True, "type": "peaking", "freq": 2500.0, "gain": 1.0, "q": 1.3},
                {"id": 6, "enabled": True, "type": "peaking", "freq": 5000.0, "gain": 2.0, "q": 1.2},
                {"id": 7, "enabled": True, "type": "peaking", "freq": 8000.0, "gain": 2.2, "q": 1.2},
                {"id": 8, "enabled": True, "type": "peaking", "freq": 10000.0, "gain": 0.0, "q": 1.4},
                {"id": 9, "enabled": True, "type": "highshelf", "freq": 11000.0, "gain": 2.5, "q": 0.71},
                {"id": 10, "enabled": True, "type": "highpass", "freq": 25.0, "gain": 0.0, "q": 0.71},
            ],
        },
    ]


def default_enhancements() -> dict[str, Any]:
    """Analog-inspired iFi GO blu Studio DSP sound enhancements."""
    return {
        "xbass_enabled": False,
        "xbass_db": 3.5,          # 0.0 to 8.0 dB sub-bass shelf at 62 Hz
        "xspace_enabled": False,
        "xspace_width": 1.25,     # 0.65 (Crossfeed) .. 1.00 (Neutral) .. 1.50 (XSpace Wide)
        "loudness_enabled": False,
        "loudness_level": 40,     # 0 to 100% Fletcher-Munson equal-loudness contour
        "subsonic_enabled": False,
        "subsonic_hz": 26.0,      # 20 to 50 Hz rumble filter protecting KRK 10s + Eris
        "balance": 0,             # -100 (Full Left) .. 0 (Center) .. +100 (Full Right)
    }


def sanitize_enhancements(raw: dict[str, Any] | None) -> dict[str, Any]:
    base = default_enhancements()
    if isinstance(raw, dict):
        base.update(raw)
    return {
        "xbass_enabled": bool(base.get("xbass_enabled", False)),
        "xbass_db": round(max(0.0, min(8.0, float(base.get("xbass_db", 3.5)))), 1),
        "xspace_enabled": bool(base.get("xspace_enabled", False)),
        "xspace_width": round(max(0.60, min(1.55, float(base.get("xspace_width", 1.25)))), 2),
        "loudness_enabled": bool(base.get("loudness_enabled", False)),
        "loudness_level": max(0, min(100, int(base.get("loudness_level", 40)))),
        "subsonic_enabled": bool(base.get("subsonic_enabled", False)),
        "subsonic_hz": round(max(18.0, min(55.0, float(base.get("subsonic_hz", 26.0)))), 1),
        "balance": max(-100, min(100, int(base.get("balance", 0)))),
    }


def enhancement_biquads(enhancements: dict[str, Any], master_enabled: bool = True) -> list[dict[str, Any]]:
    """Convert active Sound Enhancements into equivalent biquad filters for curve & DSP."""
    enh = sanitize_enhancements(enhancements)
    on = bool(master_enabled)
    xbass_gain = enh["xbass_db"] if (on and enh["xbass_enabled"]) else 0.0
    xbass_trim = round(-0.25 * xbass_gain, 2) if xbass_gain > 0 else 0.0
    loud_scale = (enh["loudness_level"] / 100.0) if (on and enh["loudness_enabled"]) else 0.0
    loud_lo = round(5.5 * loud_scale, 2)
    loud_hi = round(3.0 * loud_scale, 2)
    sub_on = on and enh["subsonic_enabled"]
    return [
        {
            "name": "enh_subsonic",
            "enabled": sub_on,
            "type": "highpass",
            "freq": enh["subsonic_hz"] if sub_on else 1.0,
            "gain": 0.0,
            "q": 0.71,
        },
        {
            "name": "enh_xbass",
            "enabled": xbass_gain > 0,
            "type": "lowshelf",
            "freq": 62.0,
            "gain": xbass_gain,
            "q": 0.71,
        },
        {
            "name": "enh_xbass_trim",
            "enabled": xbass_gain > 0,
            "type": "peaking",
            "freq": 150.0,
            "gain": xbass_trim,
            "q": 1.4,
        },
        {
            "name": "enh_loud_lo",
            "enabled": loud_lo > 0,
            "type": "lowshelf",
            "freq": 85.0,
            "gain": loud_lo,
            "q": 0.71,
        },
        {
            "name": "enh_loud_hi",
            "enabled": loud_hi > 0,
            "type": "highshelf",
            "freq": 9500.0,
            "gain": loud_hi,
            "q": 0.71,
        },
    ]


def stereo_matrix_gains(enhancements: dict[str, Any], master_enabled: bool = True) -> tuple[float, float, float, float]:
    """Compute (L_from_L, L_from_R, R_from_R, R_from_L) for XSpace width/crossfeed + L/R balance."""
    enh = sanitize_enhancements(enhancements)
    width = enh["xspace_width"] if (master_enabled and enh["xspace_enabled"]) else 1.0
    # M/S stereo width: L' = 0.5*(1+w)*L + 0.5*(1-w)*R, normalized so max boost doesn't clip
    same = 0.5 * (1.0 + width)
    cross = 0.5 * (1.0 - width)
    norm = max(1.0, abs(same) + abs(cross))
    same /= norm
    cross /= norm

    bal = enh["balance"] / 100.0 if master_enabled else 0.0
    left_scale = 1.0 if bal <= 0 else max(0.0, 1.0 - bal)
    right_scale = 1.0 if bal >= 0 else max(0.0, 1.0 + bal)
    return (
        round(same * left_scale, 4),
        round(cross * left_scale, 4),
        round(same * right_scale, 4),
        round(cross * right_scale, 4),
    )


def default_eq_state() -> dict[str, Any]:
    return {
        "enabled": True,
        "mode": "graphic",  # "graphic" | "parametric"
        "preamp": 0.0,
        "active_preset": "flat",
        "graphic_gains": default_graphic_gains(),
        "parametric_bands": default_parametric_bands(),
        "enhancements": default_enhancements(),
        "custom_presets": [],
    }


def sanitize_band(raw: dict[str, Any], idx: int) -> dict[str, Any]:
    ftype = str(raw.get("type", "peaking")).strip().lower()
    if ftype not in VALID_FILTER_TYPES:
        ftype = "peaking"
    freq = float(raw.get("freq", 1000.0))
    freq = round(max(20.0, min(20000.0, freq)), 1)
    gain = float(raw.get("gain", 0.0))
    gain = round(max(-15.0, min(15.0, gain)), 2)
    q = float(raw.get("q", 1.4))
    q = round(max(0.2, min(12.0, q)), 2)
    return {
        "id": int(raw.get("id", idx + 1)),
        "enabled": bool(raw.get("enabled", True)),
        "type": ftype,
        "freq": freq,
        "gain": gain,
        "q": q,
    }


def sanitize_graphic_gains(raw: list[Any]) -> list[float]:
    gains: list[float] = []
    for i in range(len(GRAPHIC_FREQS)):
        val = float(raw[i]) if i < len(raw) else 0.0
        gains.append(round(max(-12.0, min(12.0, val)), 1))
    return gains


def active_filter_bands(eq_state: dict[str, Any]) -> list[dict[str, Any]]:
    """Return the active list of biquad bands for either Graphic or Parametric mode."""
    if eq_state.get("mode") == "graphic":
        gains = sanitize_graphic_gains(eq_state.get("graphic_gains", []))
        return [
            {
                "id": i + 1,
                "enabled": True,
                "type": "peaking",
                "freq": float(GRAPHIC_FREQS[i]),
                "gain": gains[i],
                "q": 1.41,
            }
            for i in range(len(GRAPHIC_FREQS))
        ]
    raw_bands = eq_state.get("parametric_bands") or default_parametric_bands()
    return [sanitize_band(b, i) for i, b in enumerate(raw_bands[:10])]


def _biquad_coeffs(ftype: str, freq: float, gain_db: float, q: float, fs: float = 48000.0) -> tuple[float, float, float, float, float, float]:
    """Audio EQ Cookbook biquad coefficients (b0, b1, b2, a0, a1, a2)."""
    w0 = 2.0 * math.pi * min(freq, fs * 0.49) / fs
    cos_w0 = math.cos(w0)
    sin_w0 = math.sin(w0)
    alpha = sin_w0 / (2.0 * max(q, 0.1))
    a_lin = 10.0 ** (gain_db / 40.0)

    if ftype == "peaking":
        b0 = 1.0 + alpha * a_lin
        b1 = -2.0 * cos_w0
        b2 = 1.0 - alpha * a_lin
        a0 = 1.0 + alpha / a_lin
        a1 = -2.0 * cos_w0
        a2 = 1.0 - alpha / a_lin
    elif ftype == "lowshelf":
        sqrt_a = math.sqrt(a_lin)
        b0 = a_lin * ((a_lin + 1.0) - (a_lin - 1.0) * cos_w0 + 2.0 * sqrt_a * alpha)
        b1 = 2.0 * a_lin * ((a_lin - 1.0) - (a_lin + 1.0) * cos_w0)
        b2 = a_lin * ((a_lin + 1.0) - (a_lin - 1.0) * cos_w0 - 2.0 * sqrt_a * alpha)
        a0 = (a_lin + 1.0) + (a_lin - 1.0) * cos_w0 + 2.0 * sqrt_a * alpha
        a1 = -2.0 * ((a_lin - 1.0) + (a_lin + 1.0) * cos_w0)
        a2 = (a_lin + 1.0) + (a_lin - 1.0) * cos_w0 - 2.0 * sqrt_a * alpha
    elif ftype == "highshelf":
        sqrt_a = math.sqrt(a_lin)
        b0 = a_lin * ((a_lin + 1.0) + (a_lin - 1.0) * cos_w0 + 2.0 * sqrt_a * alpha)
        b1 = -2.0 * a_lin * ((a_lin - 1.0) + (a_lin + 1.0) * cos_w0)
        b2 = a_lin * ((a_lin + 1.0) + (a_lin - 1.0) * cos_w0 - 2.0 * sqrt_a * alpha)
        a0 = (a_lin + 1.0) - (a_lin - 1.0) * cos_w0 + 2.0 * sqrt_a * alpha
        a1 = 2.0 * ((a_lin - 1.0) - (a_lin + 1.0) * cos_w0)
        a2 = (a_lin + 1.0) - (a_lin - 1.0) * cos_w0 - 2.0 * sqrt_a * alpha
    elif ftype == "lowpass":
        b0 = (1.0 - cos_w0) / 2.0
        b1 = 1.0 - cos_w0
        b2 = (1.0 - cos_w0) / 2.0
        a0 = 1.0 + alpha
        a1 = -2.0 * cos_w0
        a2 = 1.0 - alpha
    elif ftype == "highpass":
        b0 = (1.0 + cos_w0) / 2.0
        b1 = -(1.0 + cos_w0)
        b2 = (1.0 + cos_w0) / 2.0
        a0 = 1.0 + alpha
        a1 = -2.0 * cos_w0
        a2 = 1.0 - alpha
    elif ftype == "notch":
        b0 = 1.0
        b1 = -2.0 * cos_w0
        b2 = 1.0
        a0 = 1.0 + alpha
        a1 = -2.0 * cos_w0
        a2 = 1.0 - alpha
    else:
        return (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)

    return (b0 / a0, b1 / a0, b2 / a0, 1.0, a1 / a0, a2 / a0)


def band_response_db(band: dict[str, Any], eval_freq: float, fs: float = 48000.0) -> float:
    """Evaluate magnitude response in dB of a single biquad band at eval_freq."""
    if not band.get("enabled", True):
        return 0.0
    ftype = band.get("type", "peaking")
    if ftype in ("peaking", "lowshelf", "highshelf") and abs(float(band.get("gain", 0.0))) < 1e-4:
        return 0.0

    b0, b1, b2, _a0, a1, a2 = _biquad_coeffs(
        ftype, float(band["freq"]), float(band["gain"]), float(band["q"]), fs=fs
    )
    w = 2.0 * math.pi * eval_freq / fs
    phi = math.sin(w / 2.0) ** 2
    num = (b0 + b1 + b2) ** 2 - 4.0 * (b0 * b1 + 4.0 * b0 * b2 + b1 * b2) * phi + 16.0 * b0 * b2 * phi * phi
    den = (1.0 + a1 + a2) ** 2 - 4.0 * (a1 + 4.0 * a2 + a1 * a2) * phi + 16.0 * a2 * phi * phi
    if num <= 1e-18 or den <= 1e-18:
        return -60.0
    return 10.0 * math.log10(num / den)


def compute_recommended_preamp(eq_state: dict[str, Any]) -> float:
    """Calculate negative preamp headroom (dB) so peak boost across EQ + enhancements never clips."""
    bands = active_filter_bands(eq_state) + enhancement_biquads(eq_state.get("enhancements") or {}, True)
    max_boost = 0.0
    # Sample 96 logarithmically spaced points from 20 Hz to 20 kHz
    for i in range(96):
        f = 20.0 * ((20000.0 / 20.0) ** (i / 95.0))
        total_db = sum(band_response_db(b, f) for b in bands)
        if total_db > max_boost:
            max_boost = total_db
    if max_boost <= 0.1:
        return 0.0
    return round(max(-12.0, -math.ceil(max_boost * 10.0) / 10.0), 1)


def parse_apo_text(text: str) -> dict[str, Any]:
    """Parse AutoEQ / Equalizer APO parametric EQ text into BT Bouncer PEQ format."""
    preamp = 0.0
    bands: list[dict[str, Any]] = []
    for line in text.splitlines():
        m_pre = APO_PREAMP_RE.match(line)
        if m_pre:
            preamp = round(max(-12.0, min(6.0, float(m_pre.group(1)))), 1)
            continue
        m_flt = APO_FILTER_RE.match(line)
        if m_flt:
            enabled = m_flt.group(1).upper() == "ON"
            apo_code = m_flt.group(2).upper()
            ftype = APO_TO_TYPE.get(apo_code, "peaking")
            freq = float(m_flt.group(3))
            gain = float(m_flt.group(4)) if m_flt.group(4) is not None else 0.0
            q = float(m_flt.group(5)) if m_flt.group(5) is not None else (0.71 if "shelf" in ftype or "pass" in ftype else 1.41)
            bands.append(
                sanitize_band(
                    {"id": len(bands) + 1, "enabled": enabled, "type": ftype, "freq": freq, "gain": gain, "q": q},
                    len(bands),
                )
            )
            if len(bands) >= 10:
                break

    if not bands:
        raise ValueError("No valid Equalizer APO filter lines found (expected e.g. 'Filter 1: ON PK Fc 100 Hz Gain 3.0 dB Q 1.0').")

    # Pad to 10 bands with disabled flat bands so the UI grid stays consistent
    defaults = default_parametric_bands()
    while len(bands) < 10:
        idx = len(bands)
        pad = deepcopy(defaults[idx])
        pad["id"] = idx + 1
        pad["enabled"] = False
        pad["gain"] = 0.0
        bands.append(pad)

    return {"preamp": preamp, "parametric_bands": bands}


def export_apo_text(eq_state: dict[str, Any]) -> str:
    """Export current EQ settings to standard AutoEQ / Equalizer APO format."""
    preamp = float(eq_state.get("preamp", 0.0))
    lines = [f"Preamp: {preamp:.1f} dB"]
    for idx, band in enumerate(active_filter_bands(eq_state), start=1):
        state_str = "ON" if band.get("enabled", True) else "OFF"
        code = TYPE_TO_APO.get(band["type"], "PK")
        if band["type"] in ("lowpass", "highpass", "notch"):
            lines.append(f"Filter {idx}: {state_str} {code} Fc {band['freq']:.1f} Hz Q {band['q']:.2f}")
        else:
            lines.append(
                f"Filter {idx}: {state_str} {code} Fc {band['freq']:.1f} Hz Gain {band['gain']:.1f} dB Q {band['q']:.2f}"
            )
    return "\n".join(lines) + "\n"


def generate_pipewire_filter_conf(eq_state: dict[str, Any], target_sink: str = "") -> str:
    """Generate a stereo PipeWire libpipewire-module-filter-chain config for EQ + Sound Enhancements."""
    enabled = bool(eq_state.get("enabled", True))
    preamp = float(eq_state.get("preamp", 0.0)) if enabled else 0.0
    bands = active_filter_bands(eq_state)
    enh_filters = enhancement_biquads(eq_state.get("enhancements") or {}, enabled)
    l_from_l, l_from_r, r_from_r, r_from_l = stereo_matrix_gains(eq_state.get("enhancements") or {}, enabled)

    nodes: list[str] = []
    links: list[str] = []

    def add_biquad_node(node_name: str, label: str, freq: float, q: float, gain: float) -> None:
        nodes.append(
            (
                "                    {\n"
                "                        type  = builtin\n"
                f"                        name  = {node_name}\n"
                f"                        label = {label}\n"
                f'                        control = {{ "Freq" = {freq:.1f} "Q" = {q:.2f} "Gain" = {gain:.2f} }}\n'
                "                    }"
            )
        )

    for ch in ("L", "R"):
        prev_name = f"preamp_{ch}"
        add_biquad_node(prev_name, "bq_highshelf", 0.0, 1.0, preamp)

        for ef in enh_filters:
            ename = f"{ef['name']}_{ch}"
            label = VALID_FILTER_TYPES.get(ef["type"], "bq_peaking")
            add_biquad_node(ename, label, float(ef["freq"]), float(ef["q"]), float(ef["gain"]))
            links.append(f'                    {{ output = "{prev_name}:Out" input = "{ename}:In" }}')
            prev_name = ename

        for i, band in enumerate(bands, start=1):
            bname = f"eq_band_{i}_{ch}"
            label = VALID_FILTER_TYPES.get(band["type"], "bq_peaking")
            band_on = enabled and bool(band.get("enabled", True))
            gain = float(band["gain"]) if band_on else 0.0
            freq = float(band["freq"])
            if not band_on and label == "bq_highpass":
                freq = 1.0
            elif not band_on and label == "bq_lowpass":
                freq = 24000.0
            add_biquad_node(bname, label, freq, float(band["q"]), gain)
            links.append(f'                    {{ output = "{prev_name}:Out" input = "{bname}:In" }}')
            prev_name = bname

    # Stereo stage mixer for XSpace Stereo Width / Headphone Crossfeed + L/R Balance
    last_l = f"eq_band_{len(bands)}_L"
    last_r = f"eq_band_{len(bands)}_R"
    nodes.append(
        (
            "                    {\n"
            "                        type  = builtin\n"
            "                        name  = stage_mix_L\n"
            "                        label = mixer\n"
            f'                        control = {{ "Gain 1" = {l_from_l:.4f} "Gain 2" = {l_from_r:.4f} }}\n'
            "                    }"
        )
    )
    nodes.append(
        (
            "                    {\n"
            "                        type  = builtin\n"
            "                        name  = stage_mix_R\n"
            "                        label = mixer\n"
            f'                        control = {{ "Gain 1" = {r_from_r:.4f} "Gain 2" = {r_from_l:.4f} }}\n'
            "                    }"
        )
    )
    links.append(f'                    {{ output = "{last_l}:Out" input = "stage_mix_L:In 1" }}')
    links.append(f'                    {{ output = "{last_r}:Out" input = "stage_mix_L:In 2" }}')
    links.append(f'                    {{ output = "{last_r}:Out" input = "stage_mix_R:In 1" }}')
    links.append(f'                    {{ output = "{last_l}:Out" input = "stage_mix_R:In 2" }}')

    target_line = ""
    if target_sink and target_sink != EQ_SINK_NODE_NAME:
        safe_target = target_sink.replace('"', '\\"')
        target_line = f'                target.object = "{safe_target}"\n'

    nodes_str = "\n".join(nodes)
    links_str = "\n".join(links)

    return (
        "# Auto-generated by iFi GO blu Studio / BT Bouncer — Stereo PipeWire DSP\n"
        "context.properties = {\n"
        "    log.level = 0\n"
        "}\n\n"
        "context.spa-libs = {\n"
        "    audio.convert.* = audioconvert/libspa-audioconvert\n"
        "    support.*       = support/libspa-support\n"
        "}\n\n"
        "context.modules = [\n"
        "    { name = libpipewire-module-rt\n"
        "        args = { nice.level = -11 }\n"
        "        flags = [ ifexists nofail ]\n"
        "    }\n"
        "    { name = libpipewire-module-protocol-native }\n"
        "    { name = libpipewire-module-client-node }\n"
        "    { name = libpipewire-module-adapter }\n"
        "    { name = libpipewire-module-filter-chain\n"
        "        args = {\n"
        '            node.description = "iFi GO blu Studio DSP"\n'
        '            media.name       = "iFi GO blu Studio DSP"\n'
        "            filter.graph = {\n"
        "                nodes = [\n"
        f"{nodes_str}\n"
        "                ]\n"
        "                links = [\n"
        f"{links_str}\n"
        "                ]\n"
        '                inputs  = [ "preamp_L:In" "preamp_R:In" ]\n'
        '                outputs = [ "stage_mix_L:Out" "stage_mix_R:Out" ]\n'
        "            }\n"
        "            audio.channels = 2\n"
        "            audio.position = [ FL FR ]\n"
        "            capture.props = {\n"
        f'                node.name   = "{EQ_SINK_NODE_NAME}"\n'
        "                media.class = Audio/Sink\n"
        "            }\n"
        "            playback.props = {\n"
        '                node.name    = "bt_bouncer_eq_output"\n'
        "                node.passive = true\n"
        f"{target_line}"
        "            }\n"
        "        }\n"
        "    }\n"
        "]\n"
    )


class EqualizerEngine:
    """Manages persistent EQ + Sound Enhancements state, presets, APO import/export, and live PipeWire DSP."""

    def __init__(self, config: ConfigStore, demo: bool = False) -> None:
        self.config = config
        self.demo = demo
        self._lock = threading.RLock()
        self._pw_bin = None if demo else shutil.which("pipewire")
        self._pw_cli = None if demo else shutil.which("pw-cli")
        self._pw_dump = None if demo else shutil.which("pw-dump")
        self._pactl = None if demo else shutil.which("pactl")
        self._proc: subprocess.Popen[str] | None = None
        self._last_topology: tuple[str, ...] = ()
        self._conf_path = Path(self.config.path).parent / "eq-filter-chain.conf"
        self._apo_dir: Path | None = None
        if not demo:
            from .windows_support import find_equalizer_apo_config_dir
            self._apo_dir = find_equalizer_apo_config_dir()
        self._dsp_error: str = ""
        self._ensure_config_defaults()

    @property
    def backend_mode(self) -> str:
        if self.demo:
            return "demo"
        if self._pw_bin and self._pw_cli:
            return "pipewire"
        if self._apo_dir is not None:
            return "equalizer-apo"
        return "software-config"

    def _ensure_config_defaults(self) -> None:
        with self._lock:
            existing = self.config.get("eq")
            if not isinstance(existing, dict):
                self.config.set_eq(default_eq_state())

    def get_state(self) -> dict[str, Any]:
        with self._lock:
            eq = deepcopy(self.config.get("eq") or default_eq_state())
            enh = sanitize_enhancements(eq.get("enhancements"))
            eq["enhancements"] = enh
            return {
                "enabled": bool(eq.get("enabled", True)),
                "mode": eq.get("mode", "graphic"),
                "preamp": float(eq.get("preamp", 0.0)),
                "recommended_preamp": compute_recommended_preamp(eq),
                "active_preset": eq.get("active_preset", "custom"),
                "graphic_freqs": list(GRAPHIC_FREQS),
                "graphic_gains": sanitize_graphic_gains(eq.get("graphic_gains", [])),
                "parametric_bands": [sanitize_band(b, i) for i, b in enumerate((eq.get("parametric_bands") or default_parametric_bands())[:10])],
                "enhancements": enh,
                "presets": built_in_presets() + list(eq.get("custom_presets", [])),
                "apo_text": export_apo_text(eq),
                "dsp": {
                    "mode": self.backend_mode,
                    "running": self.is_dsp_running(),
                    "sink_name": EQ_SINK_NODE_NAME,
                    "conf_path": str(self._conf_path),
                    "error": self._dsp_error,
                },
            }

    def is_dsp_running(self) -> bool:
        if self.demo:
            return bool((self.config.get("eq") or {}).get("enabled", True))
        if self._apo_dir is not None:
            return bool((self.config.get("eq") or {}).get("enabled", True))
        return self._proc is not None and self._proc.poll() is None

    def update(self, payload: dict[str, Any], target_sink: str = "") -> dict[str, Any]:
        with self._lock:
            eq = deepcopy(self.config.get("eq") or default_eq_state())

            if "enabled" in payload:
                eq["enabled"] = bool(payload["enabled"])

            if "mode" in payload and payload["mode"] in ("graphic", "parametric"):
                eq["mode"] = payload["mode"]

            if "preamp" in payload:
                eq["preamp"] = round(max(-12.0, min(6.0, float(payload["preamp"]))), 1)

            if "graphic_gains" in payload and isinstance(payload["graphic_gains"], list):
                eq["graphic_gains"] = sanitize_graphic_gains(payload["graphic_gains"])
                eq["active_preset"] = payload.get("active_preset", "custom")

            if "parametric_bands" in payload and isinstance(payload["parametric_bands"], list):
                eq["parametric_bands"] = [
                    sanitize_band(b, i) for i, b in enumerate(payload["parametric_bands"][:10])
                ]
                eq["active_preset"] = payload.get("active_preset", "custom")

            if "enhancements" in payload and isinstance(payload["enhancements"], dict):
                merged_enh = sanitize_enhancements(eq.get("enhancements"))
                merged_enh.update(payload["enhancements"])
                eq["enhancements"] = sanitize_enhancements(merged_enh)

            if payload.get("auto_preamp"):
                eq["preamp"] = compute_recommended_preamp(eq)

            self.config.set_eq(eq)
            self._apply_to_pipewire(eq, target_sink=target_sink)
            return self.get_state()

    def apply_preset(self, preset_id: str, target_sink: str = "") -> dict[str, Any]:
        with self._lock:
            eq = deepcopy(self.config.get("eq") or default_eq_state())
            all_presets = built_in_presets() + list(eq.get("custom_presets", []))
            preset = next((p for p in all_presets if p["id"] == preset_id), None)
            if not preset:
                raise ValueError(f"Unknown EQ preset: {preset_id}")

            eq["active_preset"] = preset["id"]
            eq["preamp"] = float(preset.get("preamp", 0.0))
            if preset.get("graphic_gains"):
                eq["graphic_gains"] = sanitize_graphic_gains(preset["graphic_gains"])
            if preset.get("parametric_bands"):
                eq["parametric_bands"] = [
                    sanitize_band(b, i) for i, b in enumerate(preset["parametric_bands"][:10])
                ]
            if preset.get("mode") in ("graphic", "parametric"):
                eq["mode"] = preset["mode"]

            self.config.set_eq(eq)
            self._apply_to_pipewire(eq, target_sink=target_sink)
            return self.get_state()

    def save_custom_preset(self, name: str) -> dict[str, Any]:
        clean_name = name.strip()[:48]
        if not clean_name:
            raise ValueError("Preset name cannot be empty.")
        slug = re.sub(r"[^a-z0-9]+", "-", clean_name.lower()).strip("-") or "custom"
        preset_id = f"user-{slug}"
        with self._lock:
            eq = deepcopy(self.config.get("eq") or default_eq_state())
            customs = [p for p in eq.get("custom_presets", []) if p.get("id") != preset_id]
            customs.append(
                {
                    "id": preset_id,
                    "name": clean_name,
                    "description": f"Custom {eq.get('mode', 'graphic')} EQ preset",
                    "builtin": False,
                    "mode": eq.get("mode", "graphic"),
                    "preamp": float(eq.get("preamp", 0.0)),
                    "graphic_gains": sanitize_graphic_gains(eq.get("graphic_gains", [])),
                    "parametric_bands": [
                        sanitize_band(b, i) for i, b in enumerate((eq.get("parametric_bands") or default_parametric_bands())[:10])
                    ],
                }
            )
            eq["custom_presets"] = customs
            eq["active_preset"] = preset_id
            self.config.set_eq(eq)
            return self.get_state()

    def delete_custom_preset(self, preset_id: str) -> dict[str, Any]:
        with self._lock:
            eq = deepcopy(self.config.get("eq") or default_eq_state())
            eq["custom_presets"] = [p for p in eq.get("custom_presets", []) if p.get("id") != preset_id]
            if eq.get("active_preset") == preset_id:
                eq["active_preset"] = "custom"
            self.config.set_eq(eq)
            return self.get_state()

    def import_apo(self, apo_text: str, target_sink: str = "") -> dict[str, Any]:
        parsed = parse_apo_text(apo_text)
        return self.update(
            {
                "mode": "parametric",
                "enabled": True,
                "preamp": parsed["preamp"],
                "parametric_bands": parsed["parametric_bands"],
                "active_preset": "custom",
            },
            target_sink=target_sink,
        )

    def start_dsp(self, target_sink: str = "") -> None:
        """Start PipeWire filter-chain DSP if running on a live Linux PipeWire host."""
        with self._lock:
            eq = deepcopy(self.config.get("eq") or default_eq_state())
            self._apply_to_pipewire(eq, target_sink=target_sink, force_restart=True)

    def stop_dsp(self) -> None:
        with self._lock:
            if self._proc and self._proc.poll() is None:
                self._proc.terminate()
                try:
                    self._proc.wait(timeout=2.0)
                except subprocess.TimeoutExpired:
                    self._proc.kill()
            self._proc = None

    def _find_eq_node_id(self) -> int | None:
        if not self._pw_dump:
            return None
        try:
            proc = subprocess.run([self._pw_dump], capture_output=True, text=True, timeout=4.0, check=False)
            if proc.returncode != 0 or not proc.stdout:
                return None
            objs = json.loads(proc.stdout)
            for obj in objs:
                props = (obj.get("info") or {}).get("props") or {}
                if props.get("node.name") == EQ_SINK_NODE_NAME:
                    return int(obj["id"])
        except (OSError, ValueError, json.JSONDecodeError, subprocess.TimeoutExpired):
            return None
        return None

    def _apply_to_pipewire(self, eq: dict[str, Any], target_sink: str = "", force_restart: bool = False) -> None:
        sink_target = target_sink or str(self.config.get("preferred_sink") or "")
        conf_text = generate_pipewire_filter_conf(eq, target_sink=sink_target)
        try:
            self._conf_path.parent.mkdir(parents=True, exist_ok=True)
            self._conf_path.write_text(conf_text, encoding="utf-8")
        except OSError as exc:
            self._dsp_error = str(exc)
            return

        if self.demo or not self._pw_bin or not self._pw_cli:
            if not self.demo and self._apo_dir is not None:
                from .windows_support import export_full_apo_config, sync_equalizer_apo_files

                try:
                    ll, lr, rr, rl = stereo_matrix_gains(eq.get("enhancements") or {}, bool(eq.get("enabled", True)))
                    apo_content = export_full_apo_config(
                        eq,
                        active_filter_bands(eq),
                        enhancement_biquads(eq.get("enhancements") or {}, bool(eq.get("enabled", True))),
                        {"ll": ll, "lr": lr, "rr": rr, "rl": rl},
                        TYPE_TO_APO,
                    )
                    sync_equalizer_apo_files(self._apo_dir, apo_content)
                    self._dsp_error = ""
                except OSError as exc:
                    self._dsp_error = str(exc)
            else:
                self._dsp_error = ""
            return

        enabled = bool(eq.get("enabled", True))
        if not enabled:
            self.stop_dsp()
            self._dsp_error = ""
            if self._pactl and sink_target and sink_target != EQ_SINK_NODE_NAME:
                subprocess.run(
                    [self._pactl, "set-default-sink", sink_target],
                    capture_output=True,
                    timeout=3.0,
                    check=False,
                )
            return

        bands = active_filter_bands(eq)
        topology = tuple(VALID_FILTER_TYPES.get(b["type"], "bq_peaking") for b in bands)
        needs_restart = force_restart or (not self.is_dsp_running()) or (topology != self._last_topology)

        if needs_restart:
            self.stop_dsp()
            try:
                self._proc = subprocess.Popen(
                    [self._pw_bin, "-c", str(self._conf_path)],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    text=True,
                )
                self._last_topology = topology
                self._dsp_error = ""
                if self._pactl:
                    time.sleep(0.35)
                    subprocess.run(
                        [self._pactl, "set-default-sink", EQ_SINK_NODE_NAME],
                        capture_output=True,
                        timeout=3.0,
                        check=False,
                    )
                    subprocess.run(
                        [self._pactl, "set-sink-mute", EQ_SINK_NODE_NAME, "0"],
                        capture_output=True,
                        timeout=3.0,
                        check=False,
                    )
                    subprocess.run(
                        [self._pactl, "set-sink-volume", EQ_SINK_NODE_NAME, "100%"],
                        capture_output=True,
                        timeout=3.0,
                        check=False,
                    )
            except OSError as exc:
                self._dsp_error = f"Could not launch PipeWire EQ filter-chain: {exc}"
                self._proc = None
            return

        # Fast path: live zero-dropout parameter update via pw-cli across both L/R channels
        node_id = self._find_eq_node_id()
        if node_id is None:
            return
        enabled = bool(eq.get("enabled", True))
        preamp = float(eq.get("preamp", 0.0)) if enabled else 0.0
        enh_filters = enhancement_biquads(eq.get("enhancements") or {}, enabled)
        l_from_l, l_from_r, r_from_r, r_from_l = stereo_matrix_gains(eq.get("enhancements") or {}, enabled)

        param_parts: list[str] = []
        for ch in ("L", "R"):
            param_parts.append(f'"preamp_{ch}:Gain" {preamp:.2f}')
            for ef in enh_filters:
                param_parts.append(f'"{ef["name"]}_{ch}:Freq" {float(ef["freq"]):.1f}')
                param_parts.append(f'"{ef["name"]}_{ch}:Q" {float(ef["q"]):.2f}')
                param_parts.append(f'"{ef["name"]}_{ch}:Gain" {float(ef["gain"]):.2f}')
            for i, band in enumerate(bands, start=1):
                band_on = enabled and bool(band.get("enabled", True))
                gain = float(band["gain"]) if band_on else 0.0
                freq = float(band["freq"])
                if not band_on and band["type"] == "highpass":
                    freq = 1.0
                elif not band_on and band["type"] == "lowpass":
                    freq = 24000.0
                q = float(band["q"])
                param_parts.append(f'"eq_band_{i}_{ch}:Freq" {freq:.1f}')
                param_parts.append(f'"eq_band_{i}_{ch}:Q" {q:.2f}')
                param_parts.append(f'"eq_band_{i}_{ch}:Gain" {gain:.2f}')

        param_parts.extend(
            [
                f'"stage_mix_L:Gain 1" {l_from_l:.4f}',
                f'"stage_mix_L:Gain 2" {l_from_r:.4f}',
                f'"stage_mix_R:Gain 1" {r_from_r:.4f}',
                f'"stage_mix_R:Gain 2" {r_from_l:.4f}',
            ]
        )

        props_arg = "{ params = [ " + " ".join(param_parts) + " ] }"
        proc = subprocess.run(
            [self._pw_cli, "set-param", str(node_id), "Props", props_arg],
            capture_output=True,
            text=True,
            timeout=3.0,
            check=False,
        )
        if proc.returncode != 0:
            self._dsp_error = (proc.stderr or proc.stdout or "").strip()
        else:
            self._dsp_error = ""
