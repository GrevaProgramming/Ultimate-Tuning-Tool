"""Step 7: Unsmoothed-Aware EQ Engine (cancellation null masking + surgical reflection cuts)."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

import numpy as np

from backend.acoustic.targets import evaluate_target_curve

HARD_MAX_BOOST_DB = 6.0


@dataclass(slots=True)
class NullMaskZone:
    """Narrow acoustic cancellation null where boosting must be blocked."""

    center_hz: float
    low_hz: float
    high_hz: float
    depth_db: float
    reason: str


@dataclass(slots=True)
class ReflectionSpikeMarker:
    """Narrow resonant/reflection peak targeted with a high-Q surgical cut."""

    freq_hz: float
    prominence_db: float
    q: float
    cut_db: float
    reason: str


@dataclass(slots=True)
class PeqBand:
    """Single Parametric EQ filter band."""

    freq_hz: float
    gain_db: float
    q: float
    role: str  # "surgical_cut" | "tonal_shape"
    notes: str = ""


@dataclass(slots=True)
class EqEngineResult:
    """Complete Unsmoothed-Aware EQ optimization output."""

    target_curve_id: str
    max_boost_db: float
    frequencies_hz: list[float]
    raw_db: list[float]
    smoothed_db: list[float]
    target_db: list[float]
    predicted_db: list[float]
    null_masks: list[NullMaskZone] = field(default_factory=list)
    reflection_spikes: list[ReflectionSpikeMarker] = field(default_factory=list)
    bands: list[PeqBand] = field(default_factory=list)


def fractional_octave_smooth(
    freqs: np.ndarray,
    mags: np.ndarray,
    fraction_oct: float = 1.0 / 6.0,
) -> np.ndarray:
    """Compute Gaussian-weighted fractional-octave smoothed magnitude curve."""
    log2_f = np.log2(np.maximum(freqs, 1.0))
    sigma = max(0.02, fraction_oct * 0.5)
    diff = log2_f[:, None] - log2_f[None, :]
    weights = np.exp(-0.5 * (diff / sigma) ** 2)
    weights /= np.sum(weights, axis=1, keepdims=True)
    return weights @ mags


def rbj_peaking_eq_mag_db(
    freqs: np.ndarray,
    fc_hz: float,
    gain_db: float,
    q: float,
    sample_rate: float = 48000.0,
) -> np.ndarray:
    """Exact RBJ Audio EQ Cookbook peaking filter magnitude response in dB."""
    if abs(gain_db) < 1e-6:
        return np.zeros_like(freqs)
    a = 10.0 ** (gain_db / 40.0)
    w0 = 2.0 * np.pi * min(fc_hz, sample_rate * 0.45) / sample_rate
    alpha = np.sin(w0) / (2.0 * max(0.2, q))

    b0 = 1.0 + alpha * a
    b1 = -2.0 * np.cos(w0)
    b2 = 1.0 - alpha * a
    a0 = 1.0 + alpha / a
    a1 = -2.0 * np.cos(w0)
    a2 = 1.0 - alpha / a

    w = 2.0 * np.pi * np.clip(freqs, 1.0, sample_rate * 0.49) / sample_rate
    z1 = np.exp(-1j * w)
    z2 = np.exp(-2j * w)
    num = b0 + b1 * z1 + b2 * z2
    den = a0 + a1 * z1 + a2 * z2
    mag = np.abs(num) / np.maximum(np.abs(den), 1e-12)
    return 20.0 * np.log10(np.maximum(mag, 1e-12))


def apply_peq_cascade(freqs: np.ndarray, base_db: np.ndarray, bands: list[PeqBand]) -> np.ndarray:
    """Apply a cascade of PEQ bands to a magnitude response."""
    out = base_db.copy()
    for b in bands:
        out = out + rbj_peaking_eq_mag_db(freqs, b.freq_hz, b.gain_db, b.q)
    return out


def _detect_nulls_and_spikes(
    grid: np.ndarray,
    raw_db: np.ndarray,
    smooth_db: np.ndarray,
    phase_deg: Optional[np.ndarray],
    lo_hz: float,
    hi_hz: float,
) -> tuple[list[NullMaskZone], list[ReflectionSpikeMarker]]:
    """Compare unsmoothed vs 1/6-oct smoothed FR (and phase jumps) to catch hidden nulls/spikes."""
    delta = raw_db - smooth_db
    in_band = (grid >= lo_hz) & (grid <= hi_hz)

    phase_jump = np.zeros_like(grid)
    if phase_deg is not None and len(phase_deg) == len(grid) and np.all(np.isfinite(phase_deg)):
        unwrapped = np.unwrap(np.deg2rad(phase_deg))
        grad = np.abs(np.gradient(np.rad2deg(unwrapped)))
        phase_jump = grad

    nulls: list[NullMaskZone] = []
    # Find local minima where unsmoothed drops sharply below smoothed curve
    for i in range(1, len(grid) - 1):
        if not in_band[i]:
            continue
        if delta[i] <= -4.5 and delta[i] <= delta[i - 1] and delta[i] <= delta[i + 1]:
            f = float(grid[i])
            if any(abs(np.log2(f / n.center_hz)) < 0.22 for n in nulls):
                continue
            low = round(f * (2.0 ** (-1.0 / 8.0)), 1)
            high = round(f * (2.0 ** (1.0 / 8.0)), 1)
            phase_note = " + sharp phase jump" if phase_jump[i] > 22.0 else ""
            nulls.append(
                NullMaskZone(
                    center_hz=round(f, 1),
                    low_hz=low,
                    high_hz=high,
                    depth_db=round(float(delta[i]), 2),
                    reason=f"Narrow acoustic cancellation ({delta[i]:.1f} dB vs smoothed{phase_note}) — DO NOT BOOST",
                )
            )

    spikes: list[ReflectionSpikeMarker] = []
    # Find narrow local maxima hidden inside broad swells
    for i in range(1, len(grid) - 1):
        if not in_band[i]:
            continue
        if delta[i] >= 3.0 and delta[i] >= delta[i - 1] and delta[i] >= delta[i + 1]:
            f = float(grid[i])
            if any(abs(np.log2(f / s.freq_hz)) < 0.22 for s in spikes):
                continue
            prom = float(delta[i])
            # Estimate narrow Q from half-prominence width
            left_idx = i
            while left_idx > 0 and delta[left_idx] > prom * 0.45:
                left_idx -= 1
            right_idx = i
            while right_idx < len(grid) - 1 and delta[right_idx] > prom * 0.45:
                right_idx += 1
            bw_oct = max(0.08, float(np.log2(grid[right_idx] / max(grid[left_idx], 1.0))))
            q_val = float(np.clip(round(1.414 / bw_oct, 1), 4.0, 10.0))
            cut_db = round(-min(10.0, prom * 0.85), 1)
            spikes.append(
                ReflectionSpikeMarker(
                    freq_hz=round(f, 1),
                    prominence_db=round(prom, 2),
                    q=q_val,
                    cut_db=cut_db,
                    reason=f"Narrow reflection peak (+{prom:.1f} dB vs smoothed) — surgical cut Q={q_val}",
                )
            )

    spikes.sort(key=lambda s: -s.prominence_db)
    return nulls, spikes


def run_unsmoothed_eq_engine(
    frequencies_hz: list[float],
    magnitude_db: list[float],
    target_curve_id: str,
    phase_deg: Optional[list[float]] = None,
    hpf_hz: Optional[float] = None,
    lpf_hz: Optional[float] = None,
    max_boost_db: float = 3.0,
    max_bands: int = 10,
) -> EqEngineResult:
    """Analyze raw unsmoothed FR, mask cancellations, cut reflection spikes, and shape to target."""
    if not frequencies_hz or not magnitude_db or len(frequencies_hz) != len(magnitude_db):
        raise ValueError("Valid non-empty frequency and magnitude arrays are required for EQ optimization.")

    capped_boost = float(np.clip(max_boost_db, 0.0, HARD_MAX_BOOST_DB))

    raw_f = np.asarray(frequencies_hz, dtype=np.float64)
    raw_m = np.asarray(magnitude_db, dtype=np.float64)
    order = np.argsort(raw_f)
    raw_f = raw_f[order]
    raw_m = raw_m[order]

    # Resample onto 288 high-resolution log bins (20 Hz - 20 kHz) preserving narrow features
    lo_grid = max(20.0, float(raw_f[0]))
    hi_grid = min(20000.0, float(raw_f[-1]))
    grid = np.geomspace(lo_grid, hi_grid, 288)
    raw_db = np.interp(grid, raw_f, raw_m)

    phase_grid: Optional[np.ndarray] = None
    if phase_deg and len(phase_deg) == len(frequencies_hz):
        raw_p = np.unwrap(np.deg2rad(np.asarray(phase_deg, dtype=np.float64)[order]))
        phase_grid = np.rad2deg(np.interp(grid, raw_f, raw_p))

    smooth_db = fractional_octave_smooth(grid, raw_db, fraction_oct=1.0 / 3.0)

    lo_band = max(lo_grid, float(hpf_hz or 35.0))
    hi_band = min(hi_grid, float(lpf_hz or 16000.0))
    if hi_band <= lo_band * 1.2:
        lo_band, hi_band = lo_grid, hi_grid

    nulls, spikes = _detect_nulls_and_spikes(grid, raw_db, smooth_db, phase_grid, lo_band, hi_band)

    # Level-align target curve to the driver's median passband SPL (ignoring nulls)
    rel_target = np.asarray(evaluate_target_curve(target_curve_id, grid.tolist()), dtype=np.float64)
    pass_mask = (grid >= lo_band) & (grid <= hi_band)
    for n in nulls:
        pass_mask &= ~((grid >= n.low_hz) & (grid <= n.high_hz))
    if not np.any(pass_mask):
        pass_mask = (grid >= lo_band) & (grid <= hi_band)

    level_offset = float(np.median(smooth_db[pass_mask] - rel_target[pass_mask]))
    target_db = rel_target + level_offset

    # 1. Add surgical high-Q cuts on detected reflection spikes first
    bands: list[PeqBand] = []
    for sp in spikes[: min(4, max_bands // 2)]:
        bands.append(
            PeqBand(
                freq_hz=sp.freq_hz,
                gain_db=sp.cut_db,
                q=sp.q,
                role="surgical_cut",
                notes=sp.reason,
            )
        )

    # Build mask forbidding boosts inside cancellation null zones
    boost_forbidden = np.zeros_like(grid, dtype=bool)
    for n in nulls:
        boost_forbidden |= (grid >= n.low_hz) & (grid <= n.high_hz)

    # 2. Iterative greedy broad tonal shaping across remaining passband
    current_smooth = fractional_octave_smooth(grid, apply_peq_cascade(grid, raw_db, bands), 1.0 / 6.0)
    candidate_freqs = np.geomspace(lo_band * 1.05, hi_band * 0.92, 48)

    while len(bands) < max_bands:
        best_score = 0.0
        best_band: Optional[PeqBand] = None
        residual = target_db - current_smooth

        for fc in candidate_freqs:
            # Skip any candidate inside or adjacent to a masked cancellation null when boosting
            idx_nearest = int(np.argmin(np.abs(grid - fc)))
            err = float(residual[idx_nearest])
            if abs(err) < 1.0:
                continue
            if err > 0 and boost_forbidden[idx_nearest]:
                continue
            if any(abs(np.log2(fc / b.freq_hz)) < 0.25 for b in bands if b.role == "tonal_shape"):
                continue

            gain = float(np.clip(err * 0.75, -9.0, capped_boost))
            if abs(gain) < 0.8:
                continue
            if gain > 0 and boost_forbidden[idx_nearest]:
                continue

            q_val = 1.4 if gain > 0 else 2.2
            trial_curve = current_smooth + rbj_peaking_eq_mag_db(grid, float(fc), gain, q_val)

            # Penalize pouring energy into masked null regions
            eval_mask = (grid >= lo_band) & (grid <= hi_band) & ~boost_forbidden
            before_mse = float(np.mean((target_db[eval_mask] - current_smooth[eval_mask]) ** 2))
            after_mse = float(np.mean((target_db[eval_mask] - trial_curve[eval_mask]) ** 2))
            improvement = before_mse - after_mse
            if improvement > best_score:
                best_score = improvement
                best_band = PeqBand(
                    freq_hz=round(float(fc), 1),
                    gain_db=round(gain, 1),
                    q=q_val,
                    role="tonal_shape",
                    notes="Broad tonal shaping (null-masked)" if gain > 0 else "Broad swell cut",
                )

        if best_band is None or best_score < 0.15:
            break
        bands.append(best_band)
        current_smooth = fractional_octave_smooth(grid, apply_peq_cascade(grid, raw_db, bands), 1.0 / 6.0)

    predicted_db = apply_peq_cascade(grid, raw_db, bands)

    return EqEngineResult(
        target_curve_id=target_curve_id,
        max_boost_db=round(capped_boost, 1),
        frequencies_hz=np.round(grid, 2).tolist(),
        raw_db=np.round(raw_db, 2).tolist(),
        smoothed_db=np.round(smooth_db, 2).tolist(),
        target_db=np.round(target_db, 2).tolist(),
        predicted_db=np.round(predicted_db, 2).tolist(),
        null_masks=nulls,
        reflection_spikes=spikes,
        bands=bands,
    )
