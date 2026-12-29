"""Codecs for REW Base64 big-endian 32-bit float arrays and distortion tables."""

from __future__ import annotations

import base64
import math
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


def parse_fft_length(value: Optional[str | int | float]) -> Optional[int]:
    """Parse REW RTA FFT length strings such as '16k' or '65536' into integer samples."""
    if value is None:
        return None
    if isinstance(value, (int, float)):
        iv = int(value)
        return iv if iv > 0 else None
    raw = str(value).strip().lower()
    if not raw:
        return None
    if raw.endswith("k"):
        try:
            n = int(float(raw[:-1])) * 1024
            return n if n > 0 else None
        except ValueError:
            return None
    try:
        n = int(float(raw))
        return n if n > 0 else None
    except ValueError:
        return None


def build_rew_rta_frequency_axis(
    ppo: int,
    sample_rate_hz: float = 48000.0,
    fft_length: int = 16384,
) -> list[float]:
    """Reproduce REW's hybrid linear-FFT -> ISO log fractional-octave RTA frequency vector.

    REW uses linear FFT bin centers (`k * df`) at low frequencies where 1/N-octave spacing
    is narrower than 2 FFT bins, then switches cleanly to base-10 fractional-octave centers
    up to Nyquist. Casting each center via `np.float32` matches REW's `float` centers.
    """
    if ppo <= 0 or sample_rate_hz <= 0 or fft_length <= 0:
        return []
    step_ratio = 10.0 ** (0.3 / float(ppo))
    half_step = math.sqrt(step_ratio)
    rel_bw = half_step - 1.0 / half_step
    df = float(sample_rate_hz) / float(fft_length)

    f0 = 1000.0 * (10.0 ** -1.8)
    ratio = f0 / df
    if ratio > 8.0:
        f0 /= 10.0 ** 0.6
    elif ratio > 4.0:
        f0 /= 10.0 ** 0.3

    k = int(math.floor(f0 / df + 0.5))
    bw_bins = rel_bw * k
    freqs: list[float] = []

    if bw_bins < 2.0:
        while bw_bins < 2.0:
            freqs.append(float(np.float32(df * k)))
            bw_bins = rel_bw * (k + 1)
            k += 1
        if k < 2:
            k = 2
        n = 1 + int(math.floor((math.log((k - 1) * df) - math.log(f0)) / math.log(step_ratio) + 0.5))
        freq = f0 * (step_ratio ** n)
    else:
        freq = f0

    nyquist_limit = (float(sample_rate_hz) / 2.0) / half_step
    while freq <= nyquist_limit:
        freqs.append(float(np.float32(freq)))
        freq *= step_ratio
    return freqs


def resolve_rta_frequency_axis(
    count: int,
    start_freq_hz: float,
    ppo: Optional[int] = None,
    freq_step_hz: Optional[float] = None,
    sample_rate_hz: Optional[float] = None,
    fft_length: Optional[int] = None,
) -> tuple[list[float], str]:
    """Resolve exact REW RTA frequencies (hybrid linear->log for fractional-octave RTA, else uniform)."""
    if count <= 0:
        return [], "empty"
    if ppo and ppo > 0:
        sr_candidates: list[float] = []
        for sr in (sample_rate_hz, 48000.0, 44100.0, 96000.0, 88200.0, 192000.0, 176400.0):
            if sr and float(sr) > 0 and float(sr) not in sr_candidates:
                sr_candidates.append(float(sr))
        fft_candidates: list[int] = []
        for fl in (fft_length, 16384, 32768, 65536, 8192, 4096, 131072, 262144, 524288, 1048576):
            if fl and int(fl) > 0 and int(fl) not in fft_candidates:
                fft_candidates.append(int(fl))

        for sr in sr_candidates:
            for fl in fft_candidates:
                cand = build_rew_rta_frequency_axis(ppo=ppo, sample_rate_hz=sr, fft_length=fl)
                if len(cand) == count and abs(cand[0] - start_freq_hz) <= 0.02:
                    return cand, "rew_rta_hybrid"
        return build_frequency_axis(count=count, start_freq_hz=start_freq_hz, ppo=ppo, freq_step_hz=freq_step_hz), "log_ppo"

    return build_frequency_axis(count=count, start_freq_hz=start_freq_hz, ppo=ppo, freq_step_hz=freq_step_hz), "linear"


def _safe_float(value: Any) -> float:
    """Convert a REW distortion cell to float, returning math.nan for None/empty/non-numeric."""
    if value is None:
        return math.nan
    if isinstance(value, bool):
        return math.nan
    if isinstance(value, str):
        stripped = value.strip()
        if not stripped:
            return math.nan
        try:
            return float(stripped)
        except ValueError:
            return math.nan
    try:
        return float(value)
    except (TypeError, ValueError):
        return math.nan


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
        f_val = _safe_float(row[freq_col])
        if not math.isfinite(f_val):
            continue
        freqs.append(f_val)
        if fund_col is not None:
            fundamental.append(_safe_float(row[fund_col]) if fund_col < len(row) else math.nan)
        if thd_col is not None:
            thd_vals.append(_safe_float(row[thd_col]) if thd_col < len(row) else math.nan)
        for idx, name in harmonic_cols:
            harmonics[name].append(_safe_float(row[idx]) if idx < len(row) else math.nan)

    is_percent = any("%" in h or "percent" in h for h in lowered if "thd" in h)
    return DistortionData(
        frequencies_hz=freqs,
        fundamental_db=fundamental,
        thd_percent=thd_vals if is_percent else [],
        thd_db=[] if is_percent else thd_vals,
        harmonics_db=harmonics,
        headers=headers,
    )
