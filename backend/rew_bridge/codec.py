"""Codecs for REW Base64 big-endian 32-bit float arrays and distortion tables."""

from __future__ import annotations

import base64
from typing import Any, Iterable, Optional

import numpy as np

from backend.rew_bridge.models import DistortionData

_BIG_ENDIAN_F32 = np.dtype(">f4")


def decode_base64_float32(encoded: Optional[str]) -> list[float]:
    """Decode a REW Base64 big-endian 32-bit float string into Python floats."""
    if not encoded:
        return []
    raw = base64.b64decode(encoded)
    if len(raw) % 4 != 0:
        raise ValueError(f"REW float32 buffer length ({len(raw)}) is not a multiple of 4 bytes.")
    if not raw:
        return []
    arr = np.frombuffer(raw, dtype=_BIG_ENDIAN_F32)
    return arr.astype(np.float64).tolist()


def encode_base64_float32(values: Iterable[float]) -> str:
    """Encode numeric values as a REW-compatible Base64 big-endian 32-bit float string."""
    arr = np.asarray(list(values), dtype=_BIG_ENDIAN_F32)
    return base64.b64encode(arr.tobytes()).decode("ascii")


def build_frequency_axis(
    count: int,
    start_freq_hz: float,
    ppo: Optional[int] = None,
    freq_step_hz: Optional[float] = None,
) -> list[float]:
    """Reconstruct frequency axis (Hz) from REW startFreq and ppo or freqStep."""
    if count <= 0:
        return []
    indices = np.arange(count, dtype=np.float64)
    if ppo and ppo > 0:
        freqs = start_freq_hz * np.power(2.0, indices / float(ppo))
        return freqs.tolist()
    if freq_step_hz and freq_step_hz > 0:
        freqs = start_freq_hz + indices * float(freq_step_hz)
        return freqs.tolist()
    raise ValueError("Either positive 'ppo' or 'freq_step_hz' must be provided to build frequency axis.")


def parse_distortion_payload(payload: dict[str, Any]) -> DistortionData:
    """Parse REW /measurements/{id}/distortion JSON response into DistortionData."""
    raw_headers = payload.get("columnHeaders") or payload.get("headers") or []
    headers = [str(h) for h in raw_headers]
    rows = payload.get("data", []) or []

    if not rows or not headers:
        return DistortionData(frequencies_hz=[], headers=headers)

    lowered = [h.lower() for h in headers]

    def _find_exact_or_prefix(candidates: tuple[str, ...]) -> Optional[int]:
        for cand in candidates:
            for idx, name in enumerate(lowered):
                if name == cand or name.startswith(cand + " "):
                    return idx
        return None

    freq_col = _find_exact_or_prefix(("frequency", "frequency (hz)", "freq"))
    if freq_col is None:
        freq_col = 0
    fund_col = _find_exact_or_prefix(("fundamental (db)", "fundamental"))
    thd_col = _find_exact_or_prefix(("thd (%)", "thd (db)", "thd"))

    freqs: list[float] = []
    fundamental: list[float] = []
    thd_vals: list[float] = []
    harmonics: dict[str, list[float]] = {}

    harmonic_cols: list[tuple[int, str]] = []
    for idx, name in enumerate(headers):
        if idx in (freq_col, fund_col, thd_col):
            continue
        harmonic_cols.append((idx, name))
        harmonics[name] = []

    for row in rows:
        if not isinstance(row, (list, tuple)) or len(row) <= freq_col:
            continue
        freqs.append(float(row[freq_col]))
        if fund_col is not None and fund_col < len(row):
            fundamental.append(float(row[fund_col]))
        if thd_col is not None and thd_col < len(row):
            thd_vals.append(float(row[thd_col]))
        for idx, name in harmonic_cols:
            if idx < len(row):
                harmonics[name].append(float(row[idx]))

    is_percent = any("%" in h or "percent" in h for h in lowered if "thd" in h)
    return DistortionData(
        frequencies_hz=freqs,
        fundamental_db=fundamental,
        thd_percent=thd_vals if is_percent else [],
        thd_db=[] if is_percent else thd_vals,
        harmonics_db=harmonics,
        headers=headers,
    )
