"""Step 7: Unsmoothed-Aware EQ Engine (cancellation null masking + surgical reflection cuts)."""

from __future__ import annotations

from dataclasses import dataclass, field
import math
import re
from typing import Any, Optional, TYPE_CHECKING

import numpy as np

from backend.acoustic.targets import evaluate_target_curve, k_weighting_db

if TYPE_CHECKING:
    from backend.session.models import ChannelConfig

HARD_MAX_BOOST_DB = 6.0
HARD_MAX_CUT_DB = 12.0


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
    role: str  # "surgical_cut" | "tonal_shape" | "null_guard" | "lr_mirror_cut"
    notes: str = ""
    pass_number: int = 1
    band_index: Optional[int] = None
    change_status: Optional[str] = None  # "unchanged" | "adjusted" | "added" | "removed"
    prev_freq_hz: Optional[float] = None
    prev_gain_db: Optional[float] = None
    prev_q: Optional[float] = None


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
    removed_bands: list[PeqBand] = field(default_factory=list)
    target_offset_db: float = 0.0
    low_end_capped: bool = True
    max_bands_budget: int = 10
    refined_in_place: bool = False
    detected_lf_rolloff_hz: Optional[float] = None
    detected_hf_rolloff_hz: Optional[float] = None
    protective_hpf_hz: Optional[float] = None
    protective_hpf_slope_db: int = 24
    protective_hpf_active: bool = False


@dataclass(slots=True)
class WeakestSpeakerTargetPlan:
    """System-wide target curve alignment anchored to the weakest speaker."""

    limiting_channel_id: str
    limiting_channel_label: str
    system_offset_db: float
    median_offset_db: float
    downward_shift_db: float
    per_channel_offset_db: dict[str, float]


def _max_boost_for_freq(freq_hz: float, user_max_boost_db: float) -> float:
    """Apply conservative frequency-weighted low-end & above-Schroeder HF boost ceiling."""
    if freq_hz < 60.0:
        return min(user_max_boost_db, 1.5)
    if freq_hz < 120.0:
        t = (freq_hz - 60.0) / 60.0
        cap = 1.5 + t * (3.0 - 1.5)
        return min(user_max_boost_db, cap)
    if freq_hz < 250.0:
        t = (freq_hz - 120.0) / 130.0
        cap = 3.0 + t * max(0.0, user_max_boost_db - 3.0)
        return min(user_max_boost_db, cap)
    if freq_hz > 2000.0:
        hf_cap = min(user_max_boost_db, 2.0)
        if freq_hz >= 4000.0:
            return hf_cap
        t = (freq_hz - 2000.0) / 2000.0
        return user_max_boost_db - t * max(0.0, user_max_boost_db - hf_cap)
    return user_max_boost_db


def _max_q_for_freq(freq_hz: float) -> float:
    """Cap high-frequency tonal filter Q above Schroeder/glass-reflection region."""
    if freq_hz > 5000.0:
        return 2.0
    if freq_hz > 2500.0:
        return 3.0
    return 10.0


def _crossover_skirt_scale(
    freq_hz: float,
    lo_band: float,
    hi_band: float,
) -> float:
    """Taper EQ authority within 0.25-0.50 octaves of active HPF/LPF crossover skirts."""
    if hi_band <= lo_band * 2.2:
        return 1.0
    scale = 1.0
    if lo_band > 35.0:
        dist_lo = math.log2(max(freq_hz, 1.0) / lo_band)
        if dist_lo < 0.25:
            return 0.0
        if dist_lo < 0.50:
            scale = min(scale, (dist_lo - 0.25) / 0.25)
    if hi_band < 16000.0:
        dist_hi = math.log2(hi_band / max(freq_hz, 1.0))
        if dist_hi < 0.25:
            return 0.0
        if dist_hi < 0.50:
            scale = min(scale, (dist_hi - 0.25) / 0.25)
    return max(0.0, min(1.0, scale))


def average_fr_traces(
    traces: list[tuple[list[float], list[float], Optional[list[float]]]],
) -> tuple[list[float], list[float], list[float]]:
    """Compute a linear-power average across 2+ MMM FR measurements."""
    if not traces:
        raise ValueError("At least one trace is required for averaging.")
    if len(traces) == 1:
        f0, m0, p0 = traces[0]
        return f0, m0, (p0 if p0 is not None else [])

    cleaned: list[tuple[np.ndarray, np.ndarray, Optional[np.ndarray]]] = []
    for freqs, mags, phases in traces:
        rf = np.asarray(freqs, dtype=np.float64)
        rm = np.asarray(mags, dtype=np.float64)
        finite = np.isfinite(rf) & np.isfinite(rm) & (rf > 0)
        if np.sum(finite) < 4:
            continue
        rf_f = rf[finite]
        rm_f = rm[finite]
        order = np.argsort(rf_f)
        rp_f = None
        if phases and len(phases) == len(freqs):
            rp_raw = np.asarray(phases, dtype=np.float64)[finite][order]
            if np.all(np.isfinite(rp_raw)):
                rp_f = rp_raw
        cleaned.append((rf_f[order], rm_f[order], rp_f))

    if not cleaned:
        raise ValueError("Measurement trace has insufficient valid frequency points.")

    lo = max(float(rf[0]) for rf, _, _ in cleaned)
    hi = min(float(rf[-1]) for rf, _, _ in cleaned)
    lo_grid = max(15.0, lo)
    hi_grid = min(22000.0, hi)
    if hi_grid <= lo_grid:
        raise ValueError("No valid overlapping frequency range across averaged traces.")
    grid = np.geomspace(lo_grid, hi_grid, 288)

    power_sum = np.zeros_like(grid)
    cos_sum = np.zeros_like(grid)
    sin_sum = np.zeros_like(grid)
    phase_count = 0

    for rf, rm, rp in cleaned:
        m_interp = np.interp(grid, rf, rm)
        power_sum += 10.0 ** (m_interp / 10.0)
        if rp is not None:
            rad = np.deg2rad(rp)
            cos_sum += np.interp(grid, rf, np.cos(rad))
            sin_sum += np.interp(grid, rf, np.sin(rad))
            phase_count += 1

    avg_mag_db = 10.0 * np.log10(np.maximum(power_sum / float(len(cleaned)), 1e-12))
    avg_phase_deg = (
        np.rad2deg(np.arctan2(sin_sum, cos_sum)) if phase_count > 0 else np.zeros_like(grid)
    )
    return (
        np.round(grid, 2).tolist(),
        np.round(avg_mag_db, 2).tolist(),
        np.round(avg_phase_deg, 2).tolist() if phase_count > 0 else [],
    )


def compute_weakest_speaker_target_shift(
    channel_specs: list[tuple[str, str, list[float], list[float], Optional[float], Optional[float]]],
    target_curve_id: str,
    max_boost_db: float = 4.5,
    custom_target_curve: Optional[dict[str, Any]] = None,
    center_anchor: bool = False,
) -> Optional[WeakestSpeakerTargetPlan]:
    """Shift system target level downward to anchor on the weakest channel (or mid-anchor in EQ Only)."""
    if not channel_specs:
        return None

    per_channel_median: dict[str, float] = {}
    per_channel_ceiling: dict[str, float] = {}
    labels: dict[str, str] = {}

    for ch_id, ch_label, freqs_hz, mag_db, hpf_hz, lpf_hz in channel_specs:
        if not freqs_hz or not mag_db:
            continue
        rf = np.asarray(freqs_hz, dtype=np.float64)
        rm = np.asarray(mag_db, dtype=np.float64)
        order = np.argsort(rf)
        rf, rm = rf[order], rm[order]
        lo = max(20.0, float(rf[0]), float(hpf_hz or 35.0))
        hi = min(20000.0, float(rf[-1]), float(lpf_hz or 16000.0))
        if hi <= lo * 1.15:
            lo, hi = max(20.0, float(rf[0])), min(20000.0, float(rf[-1]))
        # For full-range channels (e.g. EQ Only 2.0 mains), anchor around usable mid/passband
        # [80 Hz, 12 kHz] so sub-bass or extreme-HF roll-off doesn't drag the target down.
        is_full_range = (hpf_hz is None or hpf_hz <= 40.0) and (lpf_hz is None or lpf_hz >= 14000.0)
        if is_full_range and hi > 200.0 and lo < 8000.0:
            lo = max(lo, 80.0)
            hi = min(hi, 12000.0)
        grid = np.geomspace(lo, hi, 96)
        raw_interp = np.interp(grid, rf, rm)
        env_1_3 = fractional_octave_smooth(grid, raw_interp, 1.0 / 3.0)
        smooth = psychoacoustic_variable_smooth(grid, raw_interp)
        rel_target = np.asarray(
            evaluate_target_curve(target_curve_id, grid.tolist(), custom_curve=custom_target_curve),
            dtype=np.float64,
        )
        # Exclude narrow cancellation notches so single-driver nulls don't drag the target anchor down
        valid_mask = (raw_interp - env_1_3) > -4.5
        if int(np.sum(valid_mask)) < 16:
            valid_mask = np.ones_like(grid, dtype=bool)
        diff = (smooth - rel_target)[valid_mask]
        is_sub_band = (lpf_hz is not None and float(lpf_hz) <= 160.0) or float(hi) <= 200.0
        kw_weights = np.ones_like(diff) if is_sub_band else (10.0 ** (k_weighting_db(grid[valid_mask]) / 20.0))
        med_offset = _weighted_median(diff, kw_weights)
        p30_offset = float(np.percentile(diff, 30)) + min(float(max_boost_db), 3.0) * 0.35
        per_channel_median[ch_id] = round(med_offset, 2)
        per_channel_ceiling[ch_id] = round(med_offset if center_anchor else min(med_offset, p30_offset), 2)
        labels[ch_id] = ch_label

    if not per_channel_median:
        return None

    limiting_id = min(per_channel_ceiling, key=lambda k: per_channel_ceiling[k])
    median_offset = float(np.median(list(per_channel_median.values())))
    if center_anchor:
        # In EQ Only Mode, keep stereo/multi-speaker targets mid-anchored in the usable passband
        # (assuming boost+cut with Preamp/Trim compensation or user Cut-Only toggle).
        system_offset = median_offset
        shift_down = 0.0
    else:
        system_offset = per_channel_median[limiting_id]
        shift_down = max(0.0, median_offset - system_offset)

    return WeakestSpeakerTargetPlan(
        limiting_channel_id=limiting_id,
        limiting_channel_label=labels[limiting_id],
        system_offset_db=round(system_offset, 2),
        median_offset_db=round(median_offset, 2),
        downward_shift_db=round(shift_down, 2),
        per_channel_offset_db=per_channel_median,
    )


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


def psychoacoustic_variable_smooth(freqs: np.ndarray, mags: np.ndarray) -> np.ndarray:
    """Variable smoothing: 1/24 oct <=400 Hz (modal) -> 1/6 oct mids -> 1/3 oct treble."""
    f = np.maximum(np.asarray(freqs, dtype=np.float64), 1.0)
    m = np.asarray(mags, dtype=np.float64)
    if len(f) < 3:
        return m.copy()
    log2_f = np.log2(f)
    frac = np.empty_like(f)
    for idx, freq_val in enumerate(f):
        if freq_val <= 400.0:
            frac[idx] = 1.0 / 24.0
        elif freq_val <= 1500.0:
            t = math.log2(freq_val / 400.0) / math.log2(1500.0 / 400.0)
            frac[idx] = (1.0 / 24.0) + t * ((1.0 / 6.0) - (1.0 / 24.0))
        elif freq_val <= 6000.0:
            t = math.log2(freq_val / 1500.0) / math.log2(6000.0 / 1500.0)
            frac[idx] = (1.0 / 6.0) + t * ((1.0 / 3.0) - (1.0 / 6.0))
        else:
            frac[idx] = 1.0 / 3.0
    sigma = np.maximum(0.012, frac * 0.5)[:, None]
    diff = log2_f[:, None] - log2_f[None, :]
    weights = np.exp(-0.5 * (diff / sigma) ** 2)
    weights /= np.sum(weights, axis=1, keepdims=True)
    return weights @ m


def _weighted_median(values: np.ndarray, weights: np.ndarray) -> float:
    """Compute weighted median of finite values."""
    v = np.asarray(values, dtype=np.float64)
    w = np.maximum(np.asarray(weights, dtype=np.float64), 0.0)
    if len(v) == 0:
        return 0.0
    if float(np.sum(w)) <= 1e-12:
        return float(np.median(v))
    order = np.argsort(v)
    v_s = v[order]
    w_s = w[order]
    cdf = np.cumsum(w_s) / float(np.sum(w_s))
    return float(v_s[int(np.searchsorted(cdf, 0.5, side="left"))])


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
    low_snr_mask: Optional[np.ndarray] = None,
) -> tuple[list[NullMaskZone], list[ReflectionSpikeMarker]]:
    """Compare unsmoothed vs 1/6-oct smoothed FR (and phase jumps) to catch hidden nulls/spikes."""
    delta = raw_db - smooth_db
    in_band = (grid >= lo_hz) & (grid <= hi_hz)
    if low_snr_mask is not None and len(low_snr_mask) == len(grid):
        in_band = in_band & (~low_snr_mask)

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
            shoulder_mask = (grid >= f * 0.45) & (grid <= f * 2.2) & (np.abs(np.log2(grid / f)) >= 0.12)
            if np.any(shoulder_mask):
                shoulder_db = float(np.percentile(raw_db[shoulder_mask], 80))
                half_level = float(raw_db[i]) + 0.55 * max(0.0, shoulder_db - float(raw_db[i]))
                left_idx = i
                while left_idx > 0 and raw_db[left_idx - 1] < half_level:
                    left_idx -= 1
                right_idx = i
                while right_idx < len(grid) - 1 and raw_db[right_idx + 1] < half_level:
                    right_idx += 1
            else:
                half_depth = float(delta[i]) * 0.45
                left_idx = i
                while left_idx > 0 and delta[left_idx - 1] < half_depth:
                    left_idx -= 1
                right_idx = i
                while right_idx < len(grid) - 1 and delta[right_idx + 1] < half_depth:
                    right_idx += 1
            lo_oct = float(np.clip(math.log2(max(f, 1.0) / max(float(grid[left_idx]), 1.0)), 0.06, 0.35))
            hi_oct = float(np.clip(math.log2(max(float(grid[right_idx]), 1.0) / max(f, 1.0)), 0.06, 0.35))
            low = round(f * (2.0 ** (-lo_oct)), 1)
            high = round(f * (2.0 ** hi_oct), 1)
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
            # Protect active crossover skirts (~0.35 oct) from steep surgical PEQ cuts
            if hi_hz > lo_hz * 2.2:
                if lo_hz > 35.0 and math.log2(f / lo_hz) < 0.35:
                    continue
                if hi_hz < 16000.0 and math.log2(hi_hz / f) < 0.35:
                    continue
            prom = float(delta[i])
            # Above 2.5 kHz, ignore moderate cabin-reflection bumps; cut only extreme breakup spikes >= 8 dB
            if f > 2500.0 and prom < 8.0:
                continue
            if any(abs(np.log2(f / s.freq_hz)) < 0.22 for s in spikes):
                continue
            # Estimate narrow Q from half-prominence width
            left_idx = i
            while left_idx > 0 and delta[left_idx] > prom * 0.45:
                left_idx -= 1
            right_idx = i
            while right_idx < len(grid) - 1 and delta[right_idx] > prom * 0.45:
                right_idx += 1
            bw_oct = max(0.08, float(np.log2(grid[right_idx] / max(grid[left_idx], 1.0))))
            q_val = float(np.clip(round(1.414 / bw_oct, 1), 4.0, 10.0))
            cut_db = round(-min(HARD_MAX_CUT_DB, prom * 0.85), 1)
            spikes.append(
                ReflectionSpikeMarker(
                    freq_hz=round(f, 1),
                    prominence_db=round(prom, 2),
                    q=q_val,
                    cut_db=cut_db,
                    reason=f"Narrow reflection peak (+{prom:.1f} dB vs smoothed) — surgical cut Q={q_val}",
                )
            )

    # Suppress windshield/dash comb-filter tooth chasing above 1.2 kHz:
    # Periodic HF reflections create >=3 tightly-packed alternating moderate peaks & deep notches.
    hf_nulls = [n for n in nulls if n.center_hz >= 1200.0]
    hf_mod_spikes = [s for s in spikes if s.freq_hz >= 1200.0 and s.prominence_db < 6.5]
    if len(hf_nulls) >= 2 and len(hf_mod_spikes) >= 3:
        comb_freqs: set[float] = set()
        for s in hf_mod_spikes:
            has_close_peer = any(
                other is not s and abs(np.log2(s.freq_hz / other.freq_hz)) <= 0.75
                for other in hf_mod_spikes
            )
            if has_close_peer:
                comb_freqs.add(s.freq_hz)
        if len(comb_freqs) >= 3:
            spikes = [s for s in spikes if s.freq_hz not in comb_freqs]

    spikes.sort(key=lambda s: -s.prominence_db)
    return nulls, spikes


_REW_PEQ_LINE_RE = re.compile(
    r"Filter\s+\d+\s*:\s*ON\s+(?:PK|PEQ)\s+Fc\s+([0-9]+(?:\.[0-9]+)?)\s*Hz\s+Gain\s+([+-]?[0-9]+(?:\.[0-9]+)?)\s*dB\s+Q\s+([0-9]+(?:\.[0-9]+)?)",
    re.IGNORECASE,
)


def parse_rew_peq_txt(content: str) -> list[dict[str, Any]]:
    """Parse a REW Generic Equalizer .txt file into PEQ band dicts for Iterate subtraction."""
    bands: list[dict[str, Any]] = []
    for raw_line in content.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        m = _REW_PEQ_LINE_RE.search(line)
        if not m:
            continue
        freq = float(m.group(1))
        gain = float(m.group(2))
        q_val = max(0.2, min(20.0, float(m.group(3))))
        if 10.0 <= freq <= 22000.0 and -30.0 <= gain <= 20.0:
            bands.append(
                {
                    "freq_hz": round(freq, 2),
                    "gain_db": round(gain, 2),
                    "q": round(q_val, 3),
                    "role": "imported",
                    "notes": "Imported existing DSP PEQ",
                }
            )
    return bands


def _subtract_existing_peq_mag(
    freqs: np.ndarray,
    mags: np.ndarray,
    existing_peq_bands: list[dict[str, Any]],
) -> np.ndarray:
    """Subtract combined RBJ peaking EQ response of active DSP filters from measured FR."""
    out = mags.copy()
    for b in existing_peq_bands:
        if b.get("change_status") == "removed":
            continue
        try:
            fc = float(b.get("freq_hz", 0.0))
            gain = float(b.get("gain_db", 0.0))
            q_val = float(b.get("q", 1.0))
        except (TypeError, ValueError):
            continue
        if fc >= 10.0 and abs(gain) >= 0.05 and q_val > 0.1:
            out = out - rbj_peaking_eq_mag_db(freqs, fc, gain, q_val)
    return out


def _passband_weights(
    grid: np.ndarray,
    lo_band: float,
    hi_band: float,
    nulls: list[NullMaskZone],
    low_snr_mask: Optional[np.ndarray] = None,
) -> np.ndarray:
    """Compute continuous ERB/ISO-226 ear-sensitivity weights (0 outside passband, nulls, and low-SNR)."""
    w = np.where((grid >= lo_band) & (grid <= hi_band), 1.0, 0.0)
    # Peak 1.45x across 500 Hz - 4 kHz where timbre/vocal sensitivity peaks, tapering to 1.15x at shoulders
    log_f = np.log2(np.maximum(grid, 1.0))
    ear_curve = np.ones_like(grid)
    m_lo = (grid >= 150.0) & (grid < 500.0)
    ear_curve = np.where(
        m_lo,
        1.15 + 0.30 * (log_f - math.log2(150.0)) / math.log2(500.0 / 150.0),
        ear_curve,
    )
    m_peak = (grid >= 500.0) & (grid <= 4000.0)
    ear_curve = np.where(m_peak, 1.45, ear_curve)
    m_hi = (grid > 4000.0) & (grid <= 8000.0)
    ear_curve = np.where(
        m_hi,
        1.45 - 0.30 * (log_f - math.log2(4000.0)) / math.log2(8000.0 / 4000.0),
        ear_curve,
    )
    m_shoulder = ((grid >= 100.0) & (grid < 150.0)) | ((grid > 8000.0) & (grid <= 12000.0))
    ear_curve = np.where(m_shoulder, 1.08, ear_curve)
    w = w * ear_curve
    for n in nulls:
        w = np.where((grid >= n.low_hz) & (grid <= n.high_hz), 0.0, w)
    if low_snr_mask is not None and len(low_snr_mask) == len(grid):
        w = np.where(low_snr_mask, 0.0, w)
    if float(np.sum(w)) <= 1e-6:
        w = np.where((grid >= lo_band) & (grid <= hi_band), 1.0, 0.0)
    return w


def _weighted_rms(residual: np.ndarray, weights: np.ndarray) -> float:
    denom = float(np.sum(weights))
    if denom <= 1e-9:
        return float(np.sqrt(np.mean(residual ** 2)))
    return float(np.sqrt(np.sum(weights * (residual ** 2)) / denom))


def _band_touches_null(freq_hz: float, nulls: list[NullMaskZone]) -> bool:
    r_val = round(float(freq_hz), 1)
    return any((n.low_hz <= freq_hz <= n.high_hz) or (n.low_hz <= r_val <= n.high_hz) for n in nulls)


def _max_null_leakage_db(grid: np.ndarray, eq_db: np.ndarray, nulls: list[NullMaskZone]) -> float:
    if not nulls:
        return 0.0
    worst = 0.0
    for n in nulls:
        n_mask = (grid >= n.low_hz) & (grid <= n.high_hz)
        if not np.any(n_mask):
            idx = int(np.argmin(np.abs(grid - n.center_hz)))
            worst = max(worst, float(eq_db[idx]))
        else:
            worst = max(worst, float(np.max(eq_db[n_mask])))
    return worst


def rbj_hpf_mag_db(
    freqs_hz: np.ndarray,
    fc_hz: float,
    slope_db: int = 12,
    sample_rate: float = 48000.0,
) -> np.ndarray:
    """Compute exact 2nd-order Butterworth (12 dB/oct) or cascaded 4th-order LR (24 dB/oct) HPF magnitude."""
    if fc_hz <= 0.0:
        return np.zeros_like(freqs_hz, dtype=np.float64)
    q_val = 1.0 / math.sqrt(2.0)
    w0 = 2.0 * math.pi * min(float(fc_hz), sample_rate * 0.45) / sample_rate
    cos_w0 = math.cos(w0)
    alpha = math.sin(w0) / (2.0 * q_val)

    b0 = (1.0 + cos_w0) * 0.5
    b1 = -(1.0 + cos_w0)
    b2 = (1.0 + cos_w0) * 0.5
    a0 = 1.0 + alpha
    a1 = -2.0 * cos_w0
    a2 = 1.0 - alpha

    w = 2.0 * math.pi * np.clip(freqs_hz, 1.0, sample_rate * 0.49) / sample_rate
    z1 = np.exp(-1j * w)
    z2 = np.exp(-2j * w)
    h = (b0 + b1 * z1 + b2 * z2) / (a0 + a1 * z1 + a2 * z2)
    stages = 1 if int(slope_db) <= 12 else 2
    mag_db = 20.0 * stages * np.log10(np.maximum(np.abs(h), 1e-12))
    return np.asarray(mag_db, dtype=np.float64)


def detect_natural_rolloff_limits(
    grid: np.ndarray,
    smooth_db: np.ndarray,
    nulls: list[NullMaskZone],
    *,
    hpf_hz: Optional[float] = None,
    lpf_hz: Optional[float] = None,
    driver_type: Optional[str] = None,
    low_snr_mask: Optional[np.ndarray] = None,
) -> tuple[Optional[float], Optional[float]]:
    """Detect physical LF/HF speaker roll-off knees while ignoring recoverable local dips and subwoofers."""
    valid = np.isfinite(grid) & np.isfinite(smooth_db)
    for n in nulls:
        valid &= ~((grid >= n.low_hz) & (grid <= n.high_hz))
    if low_snr_mask is not None and len(low_snr_mask) == len(grid):
        valid &= ~low_snr_mask

    ref_mask = valid & (grid >= 300.0) & (grid <= 3000.0)
    if int(np.sum(ref_mask)) < 4:
        ref_mask = valid & (grid >= 120.0) & (grid <= 6000.0)
    if int(np.sum(ref_mask)) < 4:
        return (None, None)

    kw = 10.0 ** (k_weighting_db(grid[ref_mask]) / 20.0)
    ref_db = _weighted_median(smooth_db[ref_mask], kw)
    env_db = fractional_octave_smooth(grid, smooth_db, fraction_oct=1.0 / 4.0)

    detected_lf: Optional[float] = None
    skip_lf = (
        driver_type == "subwoofer"
        or (hpf_hz is not None and float(hpf_hz) > 35.0)
        or (lpf_hz is not None and float(lpf_hz) <= 200.0)
    )
    if not skip_lf and float(grid[0]) <= 220.0:
        cand_indices = [
            i for i in range(len(grid) - 1, -1, -1)
            if 28.0 <= float(grid[i]) <= 350.0 and bool(valid[i])
        ]
        for idx in cand_indices:
            f_cur = float(grid[idx])
            if env_db[idx] > ref_db - 6.0:
                continue
            below = (grid < f_cur * 0.96) & valid
            if int(np.sum(below)) < 3:
                continue
            # A local SBIR dip that recovers back near passband below is NOT natural roll-off.
            if float(np.max(env_db[below])) > ref_db - 4.0:
                continue
            f_probe_lo = max(float(grid[0]), f_cur / 1.55)
            oct_span = math.log2(max(f_cur, 1.0) / max(f_probe_lo, 1.0))
            if oct_span < 0.25:
                continue
            level_lo = float(np.interp(f_probe_lo, grid, env_db))
            slope_oct = (float(env_db[idx]) - level_lo) / oct_span
            if slope_oct >= 8.0:
                # Report the acoustic -6 dB knee cleanly
                detected_lf = round(f_cur, 1)
                break

    detected_hf: Optional[float] = None
    skip_hf = lpf_hz is not None and float(lpf_hz) < 14000.0
    if not skip_hf and float(grid[-1]) >= 8000.0:
        hf_ref_mask = valid & (grid >= 2000.0) & (grid <= 6000.0)
        hf_ref_db = (
            float(np.median(smooth_db[hf_ref_mask]))
            if int(np.sum(hf_ref_mask)) >= 4
            else ref_db
        )
        cand_hi = [
            i for i in range(len(grid))
            if 4000.0 <= float(grid[i]) <= min(19200.0, float(grid[-1]) * 0.96) and bool(valid[i])
        ]
        for idx in cand_hi:
            f_cur = float(grid[idx])
            if smooth_db[idx] > hf_ref_db - 6.0:
                continue
            above = (grid > f_cur * 1.03) & valid
            if int(np.sum(above)) < 2:
                continue
            if float(np.max(smooth_db[above])) > hf_ref_db - 4.5:
                continue
            f_probe_hi = min(float(grid[-1]), f_cur * 1.35)
            oct_span = math.log2(max(f_probe_hi, 1.0) / max(f_cur, 1.0))
            if oct_span < 0.08:
                continue
            level_hi = float(np.interp(f_probe_hi, grid, smooth_db))
            slope_oct = (float(smooth_db[idx]) - level_hi) / oct_span
            if slope_oct >= 10.0:
                detected_hf = round(f_cur, 1)
                break

    return (detected_lf, detected_hf)


def _compute_auto_protective_hpf_hz(
    grid: np.ndarray,
    smooth_db: np.ndarray,
    detected_lf_hz: float,
    nulls: list[NullMaskZone],
    low_snr_mask: Optional[np.ndarray] = None,
) -> float:
    """Place Auto protective HPF conservatively below the -6 dB knee (around -10 to -12 dB)."""
    knee = float(detected_lf_hz)
    lo_clamp = max(20.0, knee * 0.55)
    hi_clamp = min(500.0, knee * 0.82)
    fallback_fc = max(20.0, min(500.0, knee * 0.78))

    valid = np.isfinite(grid) & np.isfinite(smooth_db)
    for n in nulls:
        valid &= ~((grid >= n.low_hz) & (grid <= n.high_hz))
    if low_snr_mask is not None and len(low_snr_mask) == len(grid):
        valid &= ~low_snr_mask

    ref_mask = valid & (grid >= 300.0) & (grid <= 3000.0)
    if int(np.sum(ref_mask)) < 4:
        ref_mask = valid & (grid >= 120.0) & (grid <= 6000.0)
    if int(np.sum(ref_mask)) < 4:
        return round(fallback_fc, 1)

    kw = 10.0 ** (k_weighting_db(grid[ref_mask]) / 20.0)
    ref_db = _weighted_median(smooth_db[ref_mask], kw)
    env_db = fractional_octave_smooth(grid, smooth_db, fraction_oct=1.0 / 4.0)

    cand_fc: Optional[float] = None
    for idx in range(len(grid) - 1, -1, -1):
        f_cur = float(grid[idx])
        if f_cur >= knee * 0.96 or f_cur < 20.0:
            continue
        if not bool(valid[idx]):
            continue
        if float(env_db[idx]) <= ref_db - 11.0:
            cand_fc = f_cur
            break
    if cand_fc is None:
        return round(fallback_fc, 1)
    return round(float(np.clip(cand_fc, lo_clamp, max(lo_clamp, hi_clamp))), 1)


def _enforce_rolloff_boost_guard(
    grid: np.ndarray,
    bands: list[PeqBand],
    detected_lf: Optional[float],
    detected_hf: Optional[float],
) -> list[PeqBand]:
    """Ensure net positive PEQ boost never leaks > 0.08 dB past physical LF/HF roll-off boundaries."""
    if not bands or (detected_lf is None and detected_hf is None):
        return bands
    guarded = [
        PeqBand(
            freq_hz=b.freq_hz,
            gain_db=b.gain_db,
            q=b.q,
            role=b.role,
            notes=b.notes,
            pass_number=b.pass_number,
            band_index=b.band_index,
            change_status=b.change_status,
            prev_freq_hz=b.prev_freq_hz,
            prev_gain_db=b.prev_gain_db,
            prev_q=b.prev_q,
        )
        for b in bands
    ]
    out_mask = np.zeros(len(grid), dtype=bool)
    if detected_lf is not None:
        out_mask |= grid <= float(detected_lf)
    if detected_hf is not None:
        out_mask |= grid >= float(detected_hf)
    if not np.any(out_mask):
        return guarded

    zeros = np.zeros_like(grid)
    for _ in range(10):
        net_eq = apply_peq_cascade(grid, zeros, guarded)
        excess = float(np.max(net_eq[out_mask]))
        if excess <= 0.08:
            break
        # Find boosting filter with strongest spillover into the roll-off zone
        worst_idx = int(np.argmax(np.where(out_mask, net_eq, -999.0)))
        worst_f = float(grid[worst_idx])
        best_bi = -1
        best_contrib = 0.0
        for i, b in enumerate(guarded):
            if b.gain_db <= 0.05 or b.change_status == "removed":
                continue
            c = float(rbj_peaking_eq_mag_db(np.array([worst_f]), b.freq_hz, b.gain_db, b.q)[0])
            if c > best_contrib:
                best_contrib = c
                best_bi = i
        if best_bi < 0 or best_contrib <= 0.01:
            break
        b = guarded[best_bi]
        # Tighten Q toward edges or attenuate gain so spillover drops below threshold
        if b.q < 2.2:
            b.q = round(min(3.5, b.q * 1.45), 2)
        else:
            scale = max(0.0, 1.0 - (excess / max(best_contrib, 0.25)))
            b.gain_db = round(b.gain_db * scale, 1)
    return [b for b in guarded if abs(b.gain_db) >= 0.3 or b.change_status == "removed"]


def _merge_nearby_bands(
    bands: list[PeqBand],
    *,
    lo_band: float,
    hi_band: float,
    capped_boost: float,
    max_oct: float = 0.16,
) -> list[PeqBand]:
    """Consolidate overlapping same-sign filters into a single cleaner filter."""
    if len(bands) <= 1:
        return list(bands)
    ordered = sorted(bands, key=lambda b: b.freq_hz)
    merged: list[PeqBand] = []
    for cur in ordered:
        placed = False
        for i, prev in enumerate(merged):
            if (prev.gain_db * cur.gain_db) <= 0:
                continue
            # Keep distinct narrow resonant cuts intact unless virtually identical center
            if prev.role == "surgical_cut" and cur.role == "surgical_cut":
                oct_limit = 0.08
            elif prev.role == "surgical_cut" or cur.role == "surgical_cut":
                continue
            else:
                oct_limit = max_oct
            oct_dist = abs(math.log2(max(cur.freq_hz, 1.0) / max(prev.freq_hz, 1.0)))
            if oct_dist <= oct_limit:
                w1 = abs(prev.gain_db)
                w2 = abs(cur.gain_db)
                tot_w = max(w1 + w2, 1e-6)
                new_fc = round((prev.freq_hz * w1 + cur.freq_hz * w2) / tot_w, 1)
                skirt = _crossover_skirt_scale(new_fc, lo_band, hi_band) or 1.0
                # Never collapse two stacked deep cuts into one clipped filter
                if prev.gain_db < 0 and (prev.gain_db + cur.gain_db) < (-HARD_MAX_CUT_DB * skirt - 0.1):
                    continue
                max_b = _max_boost_for_freq(new_fc, capped_boost) * skirt
                new_gain = round(float(np.clip(prev.gain_db + cur.gain_db, -HARD_MAX_CUT_DB * skirt, max_b)), 1)
                new_q = round(float(np.clip(min(prev.q, cur.q) * 0.9, 0.5, _max_q_for_freq(new_fc))), 2)
                kept_idx = prev.band_index if prev.band_index is not None else cur.band_index
                merged[i] = PeqBand(
                    freq_hz=new_fc,
                    gain_db=new_gain,
                    q=new_q,
                    role=prev.role,
                    notes=prev.notes or cur.notes,
                    pass_number=prev.pass_number,
                    band_index=kept_idx,
                )
                placed = True
                break
        if not placed:
            merged.append(cur)
    return merged


def _enforce_null_protection(
    grid: np.ndarray,
    raw_db: np.ndarray,
    target_db: np.ndarray,
    bands: list[PeqBand],
    nulls: list[NullMaskZone],
    weights: np.ndarray,
    *,
    max_bands: int,
    lo_band: float,
    hi_band: float,
    capped_boost: float,
) -> list[PeqBand]:
    """Ensure net PEQ transfer inside every masked null remains <= 0.0 dB."""
    if not nulls or not bands:
        return bands

    working = list(bands)
    for n in nulls:
        n_mask = (grid >= n.low_hz) & (grid <= n.high_hz)
        if not np.any(n_mask):
            idx_c = int(np.argmin(np.abs(grid - n.center_hz)))
            n_mask = np.zeros_like(grid, dtype=bool)
            n_mask[idx_c] = True

        net_eq = apply_peq_cascade(grid, np.zeros_like(grid), working)
        peak_leak = float(np.max(net_eq[n_mask]))
        if peak_leak <= 0.02:
            continue

        # 1. Consider carving/notching back the positive bleed at null center if a boost is nearby
        bw_oct = max(0.18, math.log2(max(n.high_hz, 1.0) / max(n.low_hz, 1.0)))
        guard_q = round(float(np.clip(1.414 / bw_oct, 3.5, min(8.0, _max_q_for_freq(n.center_hz)))), 2)
        guard_gain = round(-min(6.0, peak_leak + 0.25), 1)
        if guard_gain <= -0.4:
            cur_rms = _weighted_rms(target_db - (raw_db + net_eq), weights)
            notch_band = PeqBand(
                freq_hz=round(float(n.center_hz), 1),
                gain_db=guard_gain,
                q=guard_q,
                role="null_guard",
                notes=f"Null protection notch guarding {round(n.center_hz)} Hz against adjacent boost bleed",
            )
            if len(working) < max_bands:
                trial = working + [notch_band]
                trial_eq = apply_peq_cascade(grid, np.zeros_like(grid), trial)
                if float(np.max(trial_eq[n_mask])) <= 0.05 and (
                    _weighted_rms(target_db - (raw_db + trial_eq), weights) <= cur_rms + 0.05
                ):
                    working = trial
                    continue
            elif len(working) >= max_bands and max_bands >= 3:
                non_res = [i for i, b in enumerate(working) if b.role != "surgical_cut" and b.role != "null_guard"]
                if non_res:
                    evict_i = min(non_res, key=lambda i: abs(working[i].gain_db))
                    trial = [b for idx_w, b in enumerate(working) if idx_w != evict_i] + [notch_band]
                    trial_eq = apply_peq_cascade(grid, np.zeros_like(grid), trial)
                    if float(np.max(trial_eq[n_mask])) <= 0.05 and (
                        _weighted_rms(target_db - (raw_db + trial_eq), weights) <= cur_rms
                    ):
                        working = trial
                        continue

        # 2. Trim overlapping positive-gain band(s) until net EQ in the null is strictly <= 0.0 dB
        for _ in range(32):
            net_eq = apply_peq_cascade(grid, np.zeros_like(grid), working)
            peak_leak = float(np.max(net_eq[n_mask]))
            if peak_leak <= 0.0:
                break
            boost_idxs = [i for i, b in enumerate(working) if b.gain_db > 0.0]
            if not boost_idxs:
                break
            # Find boost contributing the largest positive gain inside n_mask
            culprit = max(
                boost_idxs,
                key=lambda i: float(
                    np.max(rbj_peaking_eq_mag_db(grid, working[i].freq_hz, working[i].gain_db, working[i].q)[n_mask])
                ),
            )
            b = working[culprit]
            # First try narrowing Q if safe and still reasonably wide
            max_q = min(3.5, _max_q_for_freq(b.freq_hz))
            if b.q < max_q - 0.3:
                narrower = PeqBand(
                    freq_hz=b.freq_hz,
                    gain_db=b.gain_db,
                    q=round(min(max_q, b.q + 0.7), 2),
                    role=b.role,
                    notes=b.notes,
                    pass_number=b.pass_number,
                    band_index=b.band_index,
                    change_status=b.change_status,
                    prev_freq_hz=b.prev_freq_hz,
                    prev_gain_db=b.prev_gain_db,
                    prev_q=b.prev_q,
                )
                working[culprit] = narrower
                new_eq = apply_peq_cascade(grid, np.zeros_like(grid), working)
                if float(np.max(new_eq[n_mask])) < peak_leak - 0.15:
                    continue
            # Otherwise reduce boost gain
            next_g = round(b.gain_db - max(0.2, min(0.8, peak_leak * 0.7)), 1)
            if next_g < 0.35:
                working.pop(culprit)
            else:
                skirt = _crossover_skirt_scale(b.freq_hz, lo_band, hi_band) or 1.0
                max_b = _max_boost_for_freq(b.freq_hz, capped_boost) * skirt
                working[culprit] = PeqBand(
                    freq_hz=b.freq_hz,
                    gain_db=min(next_g, round(max_b, 1)),
                    q=b.q,
                    role=b.role,
                    notes=b.notes,
                    pass_number=b.pass_number,
                    band_index=b.band_index,
                    change_status=b.change_status,
                    prev_freq_hz=b.prev_freq_hz,
                    prev_gain_db=b.prev_gain_db,
                    prev_q=b.prev_q,
                )
    kept_active = [b for b in working if abs(b.gain_db) >= 0.3]
    if len(kept_active) > max_bands:
        kept_active = sorted(kept_active, key=lambda b: -abs(b.gain_db))[:max_bands]
    return kept_active


def _refine_bands_jointly(
    grid: np.ndarray,
    raw_db: np.ndarray,
    target_db: np.ndarray,
    bands: list[PeqBand],
    weights: np.ndarray,
    nulls: list[NullMaskZone],
    lo_band: float,
    hi_band: float,
    capped_boost: float,
    *,
    n_passes: int = 2,
    low_band_mode: bool = False,
    low_snr_mask: Optional[np.ndarray] = None,
) -> list[PeqBand]:
    """Fast bounded coordinate descent refining (fc, gain, Q) jointly under safety caps."""
    if not bands:
        return []
    working = list(bands)
    h_list = [rbj_peaking_eq_mag_db(grid, b.freq_hz, b.gain_db, b.q) for b in working]
    total_eq = np.sum(h_list, axis=0) if h_list else np.zeros_like(grid)
    cur_rms = _weighted_rms(target_db - (raw_db + total_eq), weights)

    for _pass_idx in range(n_passes):
        for i, b in enumerate(working):
            without_i = total_eq - h_list[i]
            fc0, g0, q0 = b.freq_hz, b.gain_db, b.q
            if b.role == "surgical_cut":
                fc_candidates = [fc0, round(fc0 * 0.96, 1), round(fc0 * 1.04, 1)]
            elif low_band_mode:
                fc_candidates = [
                    fc0,
                    round(fc0 * 0.78, 1),
                    round(fc0 * 0.90, 1),
                    round(fc0 * 1.11, 1),
                    round(fc0 * 1.28, 1),
                ]
            else:
                fc_candidates = [fc0, round(fc0 * 0.91, 1), round(fc0 * 1.09, 1)]

            g_candidates = (
                [
                    g0,
                    round(g0 - 1.5, 1),
                    round(g0 - 0.7, 1),
                    round(g0 - 0.3, 1),
                    round(g0 + 0.3, 1),
                    round(g0 + 0.7, 1),
                    round(g0 + 1.5, 1),
                ]
                if low_band_mode
                else [
                    g0,
                    round(g0 - 0.8, 1),
                    round(g0 - 0.3, 1),
                    round(g0 + 0.3, 1),
                    round(g0 + 0.8, 1),
                ]
            )
            q_candidates = (
                [
                    q0,
                    0.5,
                    round(max(0.5, q0 * 0.65), 2),
                    round(min(_max_q_for_freq(fc0), q0 * 1.45), 2),
                ]
                if low_band_mode and b.role != "surgical_cut"
                else [
                    q0,
                    round(max(0.5, q0 * 0.72), 2),
                    round(min(_max_q_for_freq(fc0), q0 * 1.35), 2),
                ]
            )

            best_tuple: Optional[tuple[float, float, float, float, np.ndarray]] = None
            for fc_t in fc_candidates:
                if fc_t < lo_band * 0.95 or fc_t > hi_band * 1.02:
                    continue
                if low_snr_mask is not None and len(low_snr_mask) == len(grid):
                    idx_fc = int(np.argmin(np.abs(grid - fc_t)))
                    if bool(low_snr_mask[idx_fc]):
                        continue
                skirt = _crossover_skirt_scale(fc_t, lo_band, hi_band)
                if skirt <= 0.05:
                    continue
                max_b = _max_boost_for_freq(fc_t, capped_boost) * skirt
                max_c = HARD_MAX_CUT_DB * skirt
                max_q = _max_q_for_freq(fc_t)
                if b.role == "tonal_shape":
                    max_q = min(max_q, 2.5 if b.gain_db > 0 else 4.5)
                    if b.gain_db > 0 and any(
                        j != i
                        and working[j].role == "tonal_shape"
                        and abs(math.log2(fc_t / max(working[j].freq_hz, 1.0))) < 0.20
                        and (working[j].gain_db * b.gain_db) > 0
                        for j in range(len(working))
                    ):
                        continue
                in_null = _band_touches_null(fc_t, nulls)

                for g_t in g_candidates:
                    if abs(g_t) < 0.3:
                        continue
                    if g_t > 0 and in_null:
                        continue
                    if g_t > max_b + 1e-6 or g_t < -max_c - 1e-6:
                        continue
                    # Keep surgical cuts negative
                    if b.role == "surgical_cut" and g_t >= -0.5:
                        continue
                    eff_max_q = min(max_q, 2.5) if (b.role == "tonal_shape" and g_t > 0) else max_q
                    for q_t in q_candidates:
                        q_clamped = round(float(np.clip(q_t, 0.5, eff_max_q)), 2)
                        h_try = rbj_peaking_eq_mag_db(grid, fc_t, g_t, q_clamped)
                        trial_eq = without_i + h_try
                        if g_t > 0 and float(np.max(trial_eq)) > capped_boost + 0.35:
                            continue
                        if _max_null_leakage_db(grid, trial_eq, nulls) > 0.05:
                            continue
                        rms_try = _weighted_rms(target_db - (raw_db + trial_eq), weights)
                        if rms_try + 1e-4 < (best_tuple[0] if best_tuple else cur_rms):
                            best_tuple = (rms_try, fc_t, g_t, q_clamped, h_try)

            if best_tuple is not None:
                cur_rms, fc_new, g_new, q_new, h_new = best_tuple
                working[i] = PeqBand(
                    freq_hz=fc_new,
                    gain_db=g_new,
                    q=q_new,
                    role=b.role,
                    notes=b.notes,
                    pass_number=b.pass_number,
                    band_index=b.band_index,
                    change_status=b.change_status,
                    prev_freq_hz=b.prev_freq_hz,
                    prev_gain_db=b.prev_gain_db,
                    prev_q=b.prev_q,
                )
                h_list[i] = h_new
                total_eq = without_i + h_new

    return working


def _enforce_budget_with_priority(
    grid: np.ndarray,
    raw_db: np.ndarray,
    target_db: np.ndarray,
    bands: list[PeqBand],
    weights: np.ndarray,
    max_bands: int,
    spikes: list[ReflectionSpikeMarker],
) -> tuple[list[PeqBand], list[PeqBand]]:
    """Trim bands down to max_bands by audible impact, protecting prominent resonant peak cuts."""
    kept = list(bands)
    dropped: list[PeqBand] = []
    if len(kept) <= max_bands:
        return kept, dropped

    prominent_spike_freqs = [s.freq_hz for s in spikes if s.prominence_db >= 2.5 or abs(s.cut_db) >= 2.5]

    while len(kept) > max_bands:
        full_eq = apply_peq_cascade(grid, np.zeros_like(grid), kept)
        full_rms = _weighted_rms(target_db - (raw_db + full_eq), weights)

        worst_score = float("inf")
        drop_idx = 0
        for i, b in enumerate(kept):
            without_eq = full_eq - rbj_peaking_eq_mag_db(grid, b.freq_hz, b.gain_db, b.q)
            without_rms = _weighted_rms(target_db - (raw_db + without_eq), weights)
            rms_penalty = max(0.0, without_rms - full_rms)

            is_prominent_resonance = (
                b.role == "surgical_cut"
                and (
                    abs(b.gain_db) >= 2.5
                    or any(abs(math.log2(max(b.freq_hz, 1.0) / max(sf, 1.0))) < 0.12 for sf in prominent_spike_freqs)
                )
            )
            # Prominent resonant peak cuts receive an audible priority bonus so they aren't
            # dropped merely for having high Q (narrow weighted-RMS footprint).
            priority = rms_penalty + (2.5 if is_prominent_resonance else 0.0)
            if abs(b.gain_db) < 1.25 and not is_prominent_resonance:
                priority *= 0.45
            if priority < worst_score:
                worst_score = priority
                drop_idx = i

        dropped.append(kept.pop(drop_idx))

    return kept, dropped


def _greedy_fill_peq_slots(
    grid: np.ndarray,
    raw_db: np.ndarray,
    target_db: np.ndarray,
    bands: list[PeqBand],
    weights: np.ndarray,
    nulls: list[NullMaskZone],
    lo_band: float,
    hi_band: float,
    capped_boost: float,
    max_bands: int,
    *,
    min_improvement_rms: float = 0.05,
    low_band_mode: bool = False,
    low_snr_mask: Optional[np.ndarray] = None,
) -> list[PeqBand]:
    """Greedily fill remaining PEQ budget across frequency and Q candidates."""
    working = list(bands)
    candidate_freqs = np.geomspace(max(lo_band * 1.05, 22.0), min(hi_band * 0.94, 18000.0), 48)
    eval_mask = weights > 0.0
    err_floor = 0.5 if low_band_mode else 0.85
    gain_scales = (0.78, 1.0) if low_band_mode else (0.78,)

    while len(working) < max_bands:
        cur_eq = apply_peq_cascade(grid, np.zeros_like(grid), working)
        cur_curve = raw_db + cur_eq
        cur_smooth = psychoacoustic_variable_smooth(grid, cur_curve)
        cur_rms = _weighted_rms(target_db - cur_curve, weights)
        residual = target_db - cur_smooth

        best_gain_rms = 0.0
        best_band: Optional[PeqBand] = None

        for fc in candidate_freqs:
            fc_f = float(fc)
            idx_nearest = int(np.argmin(np.abs(grid - fc_f)))
            if low_snr_mask is not None and len(low_snr_mask) == len(grid) and bool(low_snr_mask[idx_nearest]):
                continue
            err = float(residual[idx_nearest])
            # Consider direct raw residual too if narrow swell exists
            raw_err = float(target_db[idx_nearest] - cur_curve[idx_nearest])
            eff_err = err if abs(err) >= abs(raw_err) * 0.65 else raw_err
            if abs(eff_err) < err_floor:
                continue
            # Allow spare bands to stack cuts when a prominent peak (> +3 dB above target) still remains;
            # keep 0.22-oct separation strict for boosts and smaller adjustments.
            allow_stacked_cut = eff_err <= -3.0
            if not allow_stacked_cut and any(
                abs(math.log2(fc_f / max(b.freq_hz, 1.0))) < 0.22 for b in working if b.role == "tonal_shape"
            ):
                continue

            skirt = _crossover_skirt_scale(fc_f, lo_band, hi_band)
            if skirt <= 0.05:
                continue

            in_null = _band_touches_null(fc_f, nulls)
            if eff_err > 0 and in_null:
                continue

            local_max_boost = _max_boost_for_freq(fc_f, capped_boost) * skirt
            local_max_cut = HARD_MAX_CUT_DB * skirt
            cut_max_q = 4.5 if eff_err <= -6.0 else 3.0
            max_q = min(_max_q_for_freq(fc_f), 2.5 if eff_err > 0 else cut_max_q)
            if low_band_mode:
                q_choices = [0.5, 0.75, 1.1, 1.6] if eff_err > 0 else [0.5, 0.8, 1.3, 2.2, 3.0]
            elif eff_err <= -6.0:
                q_choices = [0.9, 1.6, 2.6, 4.0]
            else:
                q_choices = [0.9, 1.4, 2.2] if eff_err > 0 else [0.9, 1.6, 2.6]
            cand_gain_scales = (0.78, 1.0) if (low_band_mode or eff_err <= -3.0) else gain_scales

            for q_try in q_choices:
                q_val = round(min(q_try, max_q), 2)
                if q_val < 0.5:
                    continue
                for g_scale in cand_gain_scales:
                    gain = float(np.clip(eff_err * g_scale * skirt, -local_max_cut, local_max_boost))
                    if abs(gain) < 0.6:
                        continue
                    if gain > 0 and (in_null or capped_boost <= 0.0):
                        continue

                    h_try = rbj_peaking_eq_mag_db(grid, fc_f, gain, q_val)
                    trial_eq = cur_eq + h_try
                    # Reject stacked boosts that breach user's max_boost_db ceiling
                    if gain > 0 and float(np.max(trial_eq)) > capped_boost + 0.35:
                        continue
                    # Reject broad boost that leaks materially into a masked null
                    if gain > 0 and _max_null_leakage_db(grid, trial_eq, nulls) > 0.75:
                        continue
                    if not np.any(eval_mask):
                        continue
                    trial_rms = _weighted_rms(target_db - (raw_db + trial_eq), weights)
                    gain_rms = cur_rms - trial_rms
                    if gain_rms > best_gain_rms:
                        best_gain_rms = gain_rms
                        best_band = PeqBand(
                            freq_hz=round(fc_f, 1),
                            gain_db=round(gain, 1),
                            q=q_val,
                            role="tonal_shape",
                            notes="Broad tonal shaping (null-masked)" if gain > 0 else "Broad swell cut",
                        )

        if best_band is None or best_gain_rms < min_improvement_rms:
            break
        working.append(best_band)

    return working


def _parse_previous_bands(previous_peq_bands: list[dict[str, Any]]) -> list[PeqBand]:
    out: list[PeqBand] = []
    for idx, b in enumerate(previous_peq_bands, start=1):
        if b.get("change_status") == "removed":
            continue
        try:
            fc = float(b["freq_hz"])
            gain = float(b["gain_db"])
            q_val = float(b["q"])
        except (KeyError, TypeError, ValueError):
            continue
        if fc < 10.0 or q_val <= 0.1 or abs(gain) < 0.05:
            continue
        slot = int(b.get("band_index") or idx)
        out.append(
            PeqBand(
                freq_hz=round(fc, 1),
                gain_db=round(gain, 1),
                q=round(q_val, 2),
                role=str(b.get("role") or ("surgical_cut" if q_val >= 3.5 and gain < 0 else "tonal_shape")),
                notes=str(b.get("notes") or ""),
                pass_number=1,
                band_index=slot,
                prev_freq_hz=round(fc, 1),
                prev_gain_db=round(gain, 1),
                prev_q=round(q_val, 2),
            )
        )
    return out


def _finalize_inplace_diffs(
    final_bands: list[PeqBand],
    pruned_bands: list[PeqBand],
    prev_bands: list[PeqBand],
    max_bands: int,
) -> tuple[list[PeqBand], list[PeqBand]]:
    """Assign stable slot indices and change_status diffs (unchanged/adjusted/added/removed)."""
    prev_by_slot: dict[int, PeqBand] = {
        int(pb.band_index): pb for pb in prev_bands if pb.band_index is not None
    }
    matched_slots: set[int] = set()
    used_slots: set[int] = set()
    annotated: list[PeqBand] = []

    for b in final_bands:
        if b.band_index is not None and b.band_index in prev_by_slot and b.band_index not in used_slots:
            pb = prev_by_slot[b.band_index]
            matched_slots.add(b.band_index)
            used_slots.add(b.band_index)
            df_rel = abs(b.freq_hz - pb.freq_hz) / max(pb.freq_hz, 1.0)
            dg = abs(b.gain_db - pb.gain_db)
            dq = abs(b.q - pb.q)
            is_unchanged = df_rel < 0.025 and dg < 0.2 and dq < 0.2
            annotated.append(
                PeqBand(
                    freq_hz=pb.freq_hz if is_unchanged else b.freq_hz,
                    gain_db=pb.gain_db if is_unchanged else b.gain_db,
                    q=pb.q if is_unchanged else b.q,
                    role=b.role,
                    notes=b.notes,
                    pass_number=1,
                    band_index=pb.band_index,
                    change_status="unchanged" if is_unchanged else "adjusted",
                    prev_freq_hz=pb.freq_hz,
                    prev_gain_db=pb.gain_db,
                    prev_q=pb.q,
                )
            )
        else:
            annotated.append(b)

    # Assign free 1..max_bands slots to newly added bands
    next_slot = 1
    out_bands: list[PeqBand] = []
    for b in annotated:
        if b.band_index is not None and b.band_index in used_slots and b.change_status in ("unchanged", "adjusted"):
            out_bands.append(b)
            continue
        while next_slot in used_slots:
            next_slot += 1
        used_slots.add(next_slot)
        out_bands.append(
            PeqBand(
                freq_hz=b.freq_hz,
                gain_db=b.gain_db,
                q=b.q,
                role=b.role,
                notes=b.notes,
                pass_number=1,
                band_index=next_slot,
                change_status="added",
            )
        )
        next_slot += 1

    out_bands.sort(key=lambda b: (b.band_index or 999, b.freq_hz))

    removed: list[PeqBand] = []
    pruned_note_by_slot = {rb.band_index: rb.notes for rb in pruned_bands if rb.band_index is not None}
    for pb in prev_bands:
        if pb.band_index is not None and pb.band_index not in matched_slots:
            removed.append(
                PeqBand(
                    freq_hz=pb.freq_hz,
                    gain_db=0.0,
                    q=pb.q,
                    role=pb.role,
                    notes=pruned_note_by_slot.get(pb.band_index) or "Removed during in-place consolidation",
                    pass_number=1,
                    band_index=pb.band_index,
                    change_status="removed",
                    prev_freq_hz=pb.freq_hz,
                    prev_gain_db=pb.gain_db,
                    prev_q=pb.q,
                )
            )

    return out_bands[:max_bands], removed


def run_unsmoothed_eq_engine(
    frequencies_hz: list[float],
    magnitude_db: list[float],
    target_curve_id: str,
    phase_deg: Optional[list[float]] = None,
    hpf_hz: Optional[float] = None,
    lpf_hz: Optional[float] = None,
    max_boost_db: float = 4.5,
    max_bands: int = 10,
    forced_target_offset_db: Optional[float] = None,
    custom_target_curve: Optional[dict[str, Any]] = None,
    existing_peq_bands: Optional[list[dict[str, Any]]] = None,
    previous_peq_bands: Optional[list[dict[str, Any]]] = None,
    refine_in_place: bool = False,
    ambient_freqs_hz: Optional[list[float]] = None,
    ambient_mag_db: Optional[list[float]] = None,
    min_snr_db: float = 8.0,
    target_level_offset_db: Optional[float] = None,
    rolloff_protection: bool = True,
    protective_hpf_enabled: bool = True,
    protective_hpf_hz: Optional[float] = None,
    protective_hpf_slope_db: int = 12,
    driver_type: Optional[str] = None,
    locked_lf_rolloff_hz: Optional[float] = None,
    locked_hf_rolloff_hz: Optional[float] = None,
    existing_protective_hpf: Optional[dict[str, Any]] = None,
) -> EqEngineResult:
    """Analyze raw unsmoothed FR, mask cancellations, cut reflection spikes, and shape/refine under max_bands."""
    if not frequencies_hz or not magnitude_db or len(frequencies_hz) != len(magnitude_db):
        raise ValueError("Valid non-empty frequency and magnitude arrays are required for EQ optimization.")

    budget = max(1, min(31, int(max_bands)))
    capped_boost = float(np.clip(max_boost_db, 0.0, HARD_MAX_BOOST_DB))

    raw_f = np.asarray(frequencies_hz, dtype=np.float64)
    raw_m = np.asarray(magnitude_db, dtype=np.float64)
    finite = np.isfinite(raw_f) & np.isfinite(raw_m) & (raw_f > 0)
    if np.sum(finite) < 8:
        raise ValueError(
            "Measurement trace has insufficient valid frequency points (check that speaker is unmuted and mic is connected)."
        )
    raw_f = raw_f[finite]
    raw_m = raw_m[finite]
    order = np.argsort(raw_f)
    raw_f = raw_f[order]
    raw_m = raw_m[order]
    raw_m_measured = raw_m.copy()

    use_in_place = bool(refine_in_place and previous_peq_bands)
    parsed_prev = _parse_previous_bands(previous_peq_bands or []) if use_in_place else []
    if use_in_place and not parsed_prev:
        use_in_place = False

    if use_in_place:
        raw_m = _subtract_existing_peq_mag(raw_f, raw_m, previous_peq_bands or [])
    elif existing_peq_bands:
        raw_m = _subtract_existing_peq_mag(raw_f, raw_m, existing_peq_bands)
    if existing_protective_hpf and float(existing_protective_hpf.get("freq_hz") or 0.0) > 0.0:
        prev_fc = float(existing_protective_hpf["freq_hz"])
        prev_slope = 12 if int(existing_protective_hpf.get("slope_db") or 12) <= 12 else 24
        raw_m = raw_m - np.maximum(-24.0, rbj_hpf_mag_db(raw_f, prev_fc, slope_db=prev_slope))

    # Resample onto 288 high-resolution log bins (20 Hz - 20 kHz) preserving narrow features
    lo_grid = max(20.0, float(raw_f[0]))
    hi_grid = min(20000.0, float(raw_f[-1]))
    if hi_grid <= lo_grid:
        raise ValueError(
            "Measurement trace has insufficient valid frequency points (check that speaker is unmuted and mic is connected)."
        )
    grid = np.geomspace(lo_grid, hi_grid, 288)
    raw_db = np.interp(grid, raw_f, raw_m)

    phase_grid: Optional[np.ndarray] = None
    if phase_deg and len(phase_deg) == len(frequencies_hz):
        raw_p_all = np.asarray(phase_deg, dtype=np.float64)[finite][order]
        if np.all(np.isfinite(raw_p_all)):
            raw_p = np.unwrap(np.deg2rad(raw_p_all))
            phase_grid = np.rad2deg(np.interp(grid, raw_f, raw_p))

    envelope_1_3_db = fractional_octave_smooth(grid, raw_db, fraction_oct=1.0 / 3.0)
    smooth_db = psychoacoustic_variable_smooth(grid, raw_db)

    lo_band = max(lo_grid, float(hpf_hz or 35.0))
    hi_band = min(hi_grid, float(lpf_hz or 16000.0))
    if hi_band <= lo_band * 1.2:
        lo_band, hi_band = lo_grid, hi_grid

    # Mask bins where the acoustic measurement sits within min_snr_db of the ambient noise floor
    active_low_snr_mask: Optional[np.ndarray] = None
    if ambient_freqs_hz and ambient_mag_db and len(ambient_freqs_hz) == len(ambient_mag_db) and len(ambient_freqs_hz) >= 4:
        amb_f = np.asarray(ambient_freqs_hz, dtype=np.float64)
        amb_m = np.asarray(ambient_mag_db, dtype=np.float64)
        amb_finite = np.isfinite(amb_f) & np.isfinite(amb_m) & (amb_f > 0)
        if np.sum(amb_finite) >= 4:
            amb_f = amb_f[amb_finite]
            amb_m = amb_m[amb_finite]
            amb_order = np.argsort(amb_f)
            amb_f = amb_f[amb_order]
            amb_m = amb_m[amb_order]
            amb_grid = np.interp(grid, amb_f, amb_m)
            measured_grid = np.interp(grid, raw_f, raw_m_measured)
            amb_cover = (grid >= float(amb_f[0]) * 0.9) & (grid <= float(amb_f[-1]) * 1.1)
            candidate_low_snr = amb_cover & ((measured_grid - amb_grid) < float(min_snr_db))
            in_pass = (grid >= lo_band) & (grid <= hi_band)
            if int(np.sum(in_pass & (~candidate_low_snr))) >= 12:
                active_low_snr_mask = candidate_low_snr

    nulls, spikes = _detect_nulls_and_spikes(
        grid, raw_db, envelope_1_3_db, phase_grid, lo_band, hi_band, low_snr_mask=active_low_snr_mask
    )

    detected_lf, detected_hf = detect_natural_rolloff_limits(
        grid,
        smooth_db,
        nulls,
        hpf_hz=hpf_hz,
        lpf_hz=lpf_hz,
        driver_type=driver_type,
        low_snr_mask=active_low_snr_mask,
    )
    if locked_lf_rolloff_hz is not None and float(locked_lf_rolloff_hz) > 0.0:
        detected_lf = round(float(locked_lf_rolloff_hz), 1)
    if locked_hf_rolloff_hz is not None and float(locked_hf_rolloff_hz) > 0.0:
        detected_hf = round(float(locked_hf_rolloff_hz), 1)
    eff_lo_band = max(lo_band, float(detected_lf)) if (rolloff_protection and detected_lf is not None) else lo_band
    eff_hi_band = min(hi_band, float(detected_hf)) if (rolloff_protection and detected_hf is not None) else hi_band
    if eff_hi_band <= eff_lo_band * 1.2:
        eff_lo_band, eff_hi_band = lo_band, hi_band

    # Level-align target curve to the driver's median passband SPL (ignoring nulls, low-SNR, and natural roll-off)
    rel_target = np.asarray(
        evaluate_target_curve(target_curve_id, grid.tolist(), custom_curve=custom_target_curve),
        dtype=np.float64,
    )
    pass_mask = (grid >= eff_lo_band) & (grid <= eff_hi_band)
    for n in nulls:
        pass_mask &= ~((grid >= n.low_hz) & (grid <= n.high_hz))
    if active_low_snr_mask is not None:
        pass_mask &= ~active_low_snr_mask
    if not np.any(pass_mask):
        pass_mask = (grid >= lo_band) & (grid <= hi_band)

    is_full_range = (hpf_hz is None or hpf_hz <= 40.0) and (lpf_hz is None or lpf_hz >= 14000.0)
    anchor_mask = pass_mask & (grid >= 80.0) & (grid <= 12000.0) if is_full_range else pass_mask
    if not np.any(anchor_mask):
        anchor_mask = pass_mask

    anchor_diff = smooth_db[anchor_mask] - rel_target[anchor_mask]
    is_sub_band = (lpf_hz is not None and float(lpf_hz) <= 160.0) or float(hi_band) <= 200.0
    anchor_kw = (
        np.ones_like(anchor_diff)
        if is_sub_band
        else (10.0 ** (k_weighting_db(grid[anchor_mask]) / 20.0))
    )
    base_level_offset = (
        float(forced_target_offset_db)
        if forced_target_offset_db is not None
        else _weighted_median(anchor_diff, anchor_kw)
    )
    level_offset = base_level_offset + (float(target_level_offset_db) if target_level_offset_db is not None else 0.0)
    target_db = rel_target + level_offset
    if rolloff_protection:
        if detected_lf is not None:
            lf_alpha = np.where(
                grid < detected_lf,
                np.clip(np.log2(float(detected_lf) / np.maximum(grid, 1.0)) / 0.5, 0.0, 1.0),
                0.0,
            )
            target_db = (1.0 - lf_alpha) * target_db + lf_alpha * smooth_db
        if detected_hf is not None:
            hf_alpha = np.where(
                grid > detected_hf,
                np.clip(np.log2(np.maximum(grid, 1.0) / float(detected_hf)) / 0.35, 0.0, 1.0),
                0.0,
            )
            target_db = (1.0 - hf_alpha) * target_db + hf_alpha * smooth_db
    lo_band, hi_band = eff_lo_band, eff_hi_band
    weights = _passband_weights(grid, lo_band, hi_band, nulls, low_snr_mask=active_low_snr_mask)

    removed_bands: list[PeqBand] = []

    if use_in_place:
        # Warm-start from prior bands, refine against reconstructed effective pre-EQ FR, and consolidate
        working = _merge_nearby_bands(
            list(parsed_prev),
            lo_band=lo_band,
            hi_band=hi_band,
            capped_boost=capped_boost,
            max_oct=0.18,
        )
        working = _refine_bands_jointly(
            grid,
            raw_db,
            target_db,
            working,
            weights,
            nulls,
            lo_band,
            hi_band,
            capped_boost,
            n_passes=2,
            low_snr_mask=active_low_snr_mask,
        )
        working = [b for b in working if abs(b.gain_db) >= 0.3]

        # Only add new slots if budget remains and a resonant peak or residual >= 0.15 dB RMS warrants it
        if len(working) < budget:
            for sp in spikes:
                if len(working) >= budget:
                    break
                if sp.prominence_db < 2.5:
                    continue
                if any(abs(math.log2(sp.freq_hz / max(b.freq_hz, 1.0))) < 0.14 for b in working if b.gain_db < 0):
                    continue
                working.append(
                    PeqBand(
                        freq_hz=sp.freq_hz,
                        gain_db=sp.cut_db,
                        q=sp.q,
                        role="surgical_cut",
                        notes=sp.reason,
                    )
                )
            if len(working) < budget:
                working = _greedy_fill_peq_slots(
                    grid,
                    raw_db,
                    target_db,
                    working,
                    weights,
                    nulls,
                    lo_band,
                    hi_band,
                    capped_boost,
                    budget,
                    min_improvement_rms=0.15,
                    low_snr_mask=active_low_snr_mask,
                )

        working, dropped_budget = _enforce_budget_with_priority(
            grid, raw_db, target_db, working, weights, budget, spikes
        )
        working = _enforce_null_protection(
            grid,
            raw_db,
            target_db,
            working,
            nulls,
            weights,
            max_bands=budget,
            lo_band=lo_band,
            hi_band=hi_band,
            capped_boost=capped_boost,
        )
        working = _refine_bands_jointly(
            grid,
            raw_db,
            target_db,
            working,
            weights,
            nulls,
            lo_band,
            hi_band,
            capped_boost,
            n_passes=1,
            low_snr_mask=active_low_snr_mask,
        )
        bands, removed_bands = _finalize_inplace_diffs(working, dropped_budget, parsed_prev, budget)
    else:
        # 1. Seed surgical high-Q cuts on prominent resonant peaks (never penalize narrow spikes)
        low_band_mode = budget <= 4
        bands = []
        if low_band_mode:
            spike_candidates = [s for s in spikes if s.prominence_db >= 4.0]
            spike_cap = 0 if budget <= 2 else 1
        else:
            spike_candidates = spikes
            spike_cap = max(1, min(6, budget if budget <= 5 else (budget * 2) // 3))
        for sp in spike_candidates[:spike_cap]:
            cut_db = sp.cut_db
            if sp.freq_hz < 250.0:
                idx_sp = int(np.argmin(np.abs(grid - sp.freq_hz)))
                raw_excess = float(raw_db[idx_sp] - target_db[idx_sp])
                if raw_excess > sp.prominence_db + 2.0:
                    cut_db = round(-min(HARD_MAX_CUT_DB, max(abs(sp.cut_db), raw_excess * 0.55)), 1)
            bands.append(
                PeqBand(
                    freq_hz=sp.freq_hz,
                    gain_db=cut_db,
                    q=sp.q,
                    role="surgical_cut",
                    notes=sp.reason,
                )
            )

        # Reserve at least ~2 slots for broad tonal balance when budget >= 3 so wide swings and
        # resonant spikes both fit cleanly under tight caps (e.g., max_bands=3 or 5).
        if budget >= 3 and len(bands) > max(1, budget - 2):
            bands = bands[: max(1, budget - 2)]

        # 2. Fill remaining budget greedily with broad tonal shaping (multi-Q + null-masked)
        bands = _greedy_fill_peq_slots(
            grid,
            raw_db,
            target_db,
            bands,
            weights,
            nulls,
            lo_band,
            hi_band,
            capped_boost,
            budget,
            min_improvement_rms=0.02 if low_band_mode else 0.04,
            low_band_mode=low_band_mode,
            low_snr_mask=active_low_snr_mask,
        )

        # 3. Consolidate overlapping same-sign bands, then refill any freed slot if helpful
        bands = _merge_nearby_bands(bands, lo_band=lo_band, hi_band=hi_band, capped_boost=capped_boost)
        if len(bands) < budget:
            bands = _greedy_fill_peq_slots(
                grid,
                raw_db,
                target_db,
                bands,
                weights,
                nulls,
                lo_band,
                hi_band,
                capped_boost,
                budget,
                min_improvement_rms=0.03 if low_band_mode else 0.06,
                low_band_mode=low_band_mode,
                low_snr_mask=active_low_snr_mask,
            )

        # 4. Priority-trim to budget, strictly protect nulls (net EQ <= 0 dB), and jointly refine
        bands, _ = _enforce_budget_with_priority(grid, raw_db, target_db, bands, weights, budget, spikes)
        bands = _enforce_null_protection(
            grid,
            raw_db,
            target_db,
            bands,
            nulls,
            weights,
            max_bands=budget,
            lo_band=lo_band,
            hi_band=hi_band,
            capped_boost=capped_boost,
        )
        bands = _refine_bands_jointly(
            grid,
            raw_db,
            target_db,
            bands,
            weights,
            nulls,
            lo_band,
            hi_band,
            capped_boost,
            n_passes=4 if low_band_mode else 2,
            low_band_mode=low_band_mode,
            low_snr_mask=active_low_snr_mask,
        )
        bands, _ = _enforce_budget_with_priority(grid, raw_db, target_db, bands, weights, budget, spikes)
        bands = sorted([b for b in bands if abs(b.gain_db) >= 0.3], key=lambda b: b.freq_hz)
        if capped_boost <= 0.0:
            bands = [b for b in bands if b.gain_db <= 0.0]
        for idx, b in enumerate(bands, start=1):
            b.band_index = idx

    if capped_boost <= 0.0:
        bands = [b for b in bands if b.gain_db <= 0.0]

    if rolloff_protection and (detected_lf is not None or detected_hf is not None):
        bands = _enforce_rolloff_boost_guard(grid, bands, detected_lf, detected_hf)

    active_prot_hpf_hz: Optional[float] = None
    eff_prot_slope = 12 if int(protective_hpf_slope_db) <= 12 else 24
    prot_active = False
    if protective_hpf_enabled and (hpf_hz is None or float(hpf_hz) <= 35.0) and driver_type != "subwoofer":
        if protective_hpf_hz is not None:
            cand_hpf = float(protective_hpf_hz)
        elif detected_lf is not None:
            cand_hpf = _compute_auto_protective_hpf_hz(
                grid, smooth_db, float(detected_lf), nulls, active_low_snr_mask
            )
        else:
            cand_hpf = 0.0
        if 20.0 <= cand_hpf <= 500.0:
            active_prot_hpf_hz = round(cand_hpf, 1)
            prot_active = True

    predicted_db = apply_peq_cascade(grid, raw_db, bands)
    if prot_active and active_prot_hpf_hz is not None:
        predicted_db = predicted_db + rbj_hpf_mag_db(grid, active_prot_hpf_hz, slope_db=eff_prot_slope)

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
        removed_bands=removed_bands,
        target_offset_db=round(level_offset, 2),
        low_end_capped=True,
        max_bands_budget=budget,
        refined_in_place=use_in_place,
        detected_lf_rolloff_hz=detected_lf,
        detected_hf_rolloff_hz=detected_hf,
        protective_hpf_hz=active_prot_hpf_hz,
        protective_hpf_slope_db=eff_prot_slope,
        protective_hpf_active=prot_active,
    )


def enforce_lr_eq_divergence_guardrail(
    left_res: EqEngineResult,
    right_res: EqEngineResult,
    passband_lo_hz: float,
    passband_hi_hz: float,
    max_divergence_db: float = 6.0,
) -> Optional[str]:
    """Constrain opposing L/R EQ divergence across shared passband and advise on unfixable null asymmetry."""
    lo = max(150.0, float(passband_lo_hz))
    hi = min(6000.0, float(passband_hi_hz))
    if hi <= lo * 1.15 or not left_res.frequencies_hz or not right_res.frequencies_hz:
        return None

    eval_grid = np.geomspace(lo, hi, 160)
    non_null_mask = np.ones_like(eval_grid, dtype=bool)
    for n in left_res.null_masks + right_res.null_masks:
        non_null_mask &= ~((eval_grid >= n.low_hz) & (eval_grid <= n.high_hz))

    def _peq_gain(bands: list[PeqBand]) -> np.ndarray:
        if not bands:
            return np.zeros_like(eval_grid)
        return apply_peq_cascade(eval_grid, np.zeros_like(eval_grid), bands)

    if np.any(non_null_mask):
        for _ in range(24):
            eq_l = _peq_gain(left_res.bands)
            eq_r = _peq_gain(right_res.bands)
            diff = eq_l - eq_r
            masked_abs = np.where(non_null_mask, np.abs(diff), 0.0)
            peak_idx = int(np.argmax(masked_abs))
            peak_div = float(masked_abs[peak_idx])
            if peak_div <= max_divergence_db + 0.05:
                break
            f_peak = float(eval_grid[peak_idx])
            sign_diff = float(diff[peak_idx])

            candidates: list[tuple[float, list[PeqBand], int]] = []
            for side_sign, blist in ((1.0, left_res.bands), (-1.0, right_res.bands)):
                for b_idx, b in enumerate(blist):
                    # Prefer damping bands pushing L and R in opposite directions around f_peak
                    dir_score = side_sign * b.gain_db * (1.0 if sign_diff > 0 else -1.0)
                    if dir_score <= 0:
                        continue
                    oct_dist = abs(math.log2(max(b.freq_hz, 1.0) / f_peak))
                    if oct_dist <= 0.65:
                        score = abs(b.gain_db) / (1.0 + 3.0 * oct_dist)
                        candidates.append((score, blist, b_idx))
            if not candidates:
                for blist in (left_res.bands, right_res.bands):
                    for b_idx, b in enumerate(blist):
                        oct_dist = abs(math.log2(max(b.freq_hz, 1.0) / f_peak))
                        if oct_dist <= 0.65 and abs(b.gain_db) >= 0.4:
                            candidates.append((abs(b.gain_db) / (1.0 + 3.0 * oct_dist), blist, b_idx))
            if not candidates:
                break

            candidates.sort(key=lambda item: -item[0])
            damped_any = False
            for _sc, blist, b_idx in candidates[:2]:
                old_g = blist[b_idx].gain_db
                new_g = round(old_g * 0.85, 1)
                if new_g == old_g:
                    new_g = round(old_g - (0.1 if old_g > 0 else -0.1), 1)
                if abs(new_g) < 0.3:
                    new_g = 0.0
                blist[b_idx].gain_db = new_g
                damped_any = True
            if not damped_any:
                break

        # Prune zeroed bands and recompute predicted FR curves (preserving active protective HPF)
        left_res.bands = [b for b in left_res.bands if abs(b.gain_db) >= 0.3]
        right_res.bands = [b for b in right_res.bands if abs(b.gain_db) >= 0.3]
        lf_grid = np.asarray(left_res.frequencies_hz, dtype=np.float64)
        rf_grid = np.asarray(right_res.frequencies_hz, dtype=np.float64)
        left_pred = apply_peq_cascade(lf_grid, np.asarray(left_res.raw_db, dtype=np.float64), left_res.bands)
        if left_res.protective_hpf_active and left_res.protective_hpf_hz is not None:
            left_pred = left_pred + rbj_hpf_mag_db(
                lf_grid, left_res.protective_hpf_hz, slope_db=left_res.protective_hpf_slope_db
            )
        right_pred = apply_peq_cascade(rf_grid, np.asarray(right_res.raw_db, dtype=np.float64), right_res.bands)
        if right_res.protective_hpf_active and right_res.protective_hpf_hz is not None:
            right_pred = right_pred + rbj_hpf_mag_db(
                rf_grid, right_res.protective_hpf_hz, slope_db=right_res.protective_hpf_slope_db
            )
        left_res.predicted_db = np.round(left_pred, 2).tolist()
        right_res.predicted_db = np.round(right_pred, 2).tolist()

    # Check whether an unfixable single-side null still leaves > 5 dB L/R asymmetry
    pred_l = np.interp(eval_grid, np.asarray(left_res.frequencies_hz, dtype=np.float64), np.asarray(left_res.predicted_db, dtype=np.float64))
    pred_r = np.interp(eval_grid, np.asarray(right_res.frequencies_hz, dtype=np.float64), np.asarray(right_res.predicted_db, dtype=np.float64))
    asym_abs = np.abs(pred_l - pred_r)
    max_asym_idx = int(np.argmax(asym_abs))
    max_asym_db = float(asym_abs[max_asym_idx])
    asym_freq_hz = float(eval_grid[max_asym_idx])
    if max_asym_db > 5.0 and not non_null_mask[max_asym_idx]:
        return (
            f"lr_divergence_warning: Unfixable single-side null near {asym_freq_hz:.0f} Hz leaves "
            f"{max_asym_db:.1f} dB predicted L/R asymmetry — gently mirroring a cut on the stronger side can lock center focus."
        )
    if max_asym_db > 5.0:
        has_any_null = any((n.low_hz <= asym_freq_hz <= n.high_hz) for n in left_res.null_masks + right_res.null_masks)
        if has_any_null:
            return (
                f"lr_divergence_warning: Asymmetric null near {asym_freq_hz:.0f} Hz leaves "
                f"{max_asym_db:.1f} dB predicted L/R asymmetry — gently mirroring a cut on the stronger side can lock center focus."
            )
    return None


@dataclass(slots=True)
class LrDipCompensationOffer:
    """Guided recommendation to gently cut the stronger side to match an unfixable cabin dip."""

    pair_key: str
    weaker_channel_id: str
    weaker_channel_label: str
    stronger_channel_id: str
    stronger_channel_label: str
    center_hz: float
    asymmetry_db: float
    proposed_cut_db: float
    proposed_q: float
    summary: str


def detect_lr_dip_compensation_offer(
    *,
    pair_key: str,
    left_channel_id: str,
    left_channel_label: str,
    right_channel_id: str,
    right_channel_label: str,
    left_res: EqEngineResult,
    right_res: EqEngineResult,
    passband_lo_hz: float,
    passband_hi_hz: float,
    threshold_db: float = 4.5,
    min_width_oct: float = 0.25,
) -> Optional[LrDipCompensationOffer]:
    """Detect sustained 1/3-oct L/R asymmetry (>= 4.5 dB over >= 0.25 oct) in 200-4000 Hz."""
    if not left_res.frequencies_hz or not right_res.frequencies_hz:
        return None
    if not left_res.predicted_db or not right_res.predicted_db:
        return None

    lo_hz = max(200.0, float(passband_lo_hz))
    hi_hz = min(4000.0, float(passband_hi_hz))
    if hi_hz <= lo_hz * (2.0 ** min_width_oct):
        return None

    lf = np.asarray(left_res.frequencies_hz, dtype=np.float64)
    lp = np.asarray(left_res.predicted_db, dtype=np.float64)
    rf = np.asarray(right_res.frequencies_hz, dtype=np.float64)
    rp = np.asarray(right_res.predicted_db, dtype=np.float64)

    grid_lo = max(20.0, float(min(lf[0], rf[0])))
    grid_hi = min(20000.0, float(max(lf[-1], rf[-1])))
    if grid_hi <= lo_hz or grid_lo >= hi_hz:
        return None

    eval_grid = np.geomspace(grid_lo, grid_hi, 288)
    pred_l = np.interp(eval_grid, lf, lp)
    pred_r = np.interp(eval_grid, rf, rp)
    sm_l = fractional_octave_smooth(eval_grid, pred_l, fraction_oct=1.0 / 3.0)
    sm_r = fractional_octave_smooth(eval_grid, pred_r, fraction_oct=1.0 / 3.0)
    diff = sm_l - sm_r  # >0 => Left stronger (Right weaker); <0 => Right stronger (Left weaker)

    in_band = (eval_grid >= lo_hz) & (eval_grid <= hi_hz)
    band_indices = np.where(in_band)[0]
    if len(band_indices) < 2:
        return None

    span_floor_db = min(float(threshold_db), 3.0)
    qualifying_runs: list[tuple[float, int, int, int]] = []  # (score, start_idx, end_idx, sign)
    run_start: Optional[int] = None
    run_sign = 0

    def _flush_run(start_i: Optional[int], end_i: Optional[int], sign_val: int) -> None:
        if start_i is None or end_i is None or end_i <= start_i:
            return
        seg = np.abs(diff[start_i : end_i + 1])
        peak_val = float(np.max(seg))
        if peak_val < threshold_db:
            return
        width_oct = math.log2(float(eval_grid[end_i] / max(eval_grid[start_i], 1.0)))
        if width_oct < min_width_oct:
            return
        qualifying_runs.append((peak_val * width_oct, start_i, end_i, sign_val))

    prev_idx: Optional[int] = None
    for idx_np in band_indices:
        idx = int(idx_np)
        d = float(diff[idx])
        if abs(d) >= span_floor_db:
            sgn = 1 if d > 0 else -1
            if run_start is None:
                run_start = idx
                run_sign = sgn
            elif sgn != run_sign or (prev_idx is not None and idx != prev_idx + 1):
                _flush_run(run_start, prev_idx, run_sign)
                run_start = idx
                run_sign = sgn
            prev_idx = idx
        else:
            if run_start is not None:
                _flush_run(run_start, prev_idx, run_sign)
                run_start = None
                run_sign = 0
                prev_idx = None
    if run_start is not None:
        _flush_run(run_start, prev_idx, run_sign)

    if not qualifying_runs:
        return None

    qualifying_runs.sort(key=lambda item: -item[0])
    _score, start_idx, end_idx, run_sign = qualifying_runs[0]
    width_oct = math.log2(float(eval_grid[end_idx] / max(eval_grid[start_idx], 1.0)))
    local_abs = np.abs(diff[start_idx : end_idx + 1])
    idx_peak = start_idx + int(np.argmax(local_abs))

    center_hz = round(float(eval_grid[idx_peak]), 1)
    asymmetry_db = round(float(abs(diff[idx_peak])), 1)
    if run_sign > 0:
        weaker_id, weaker_label = right_channel_id, right_channel_label
        stronger_id, stronger_label = left_channel_id, left_channel_label
    else:
        weaker_id, weaker_label = left_channel_id, left_channel_label
        stronger_id, stronger_label = right_channel_id, right_channel_label

    proposed_cut_db = round(float(max(-5.0, min(-1.5, -0.75 * asymmetry_db))), 1)
    proposed_q = round(float(np.clip(1.414 / max(width_oct, 0.55), 1.2, 2.5)), 2)
    summary = (
        f"Your {weaker_label} has a -{asymmetry_db:.1f} dB cabin dip around {int(round(center_hz))} Hz "
        f"that EQ can't safely boost. Gently cutting {stronger_label} by {proposed_cut_db:+.1f} dB here "
        f"will keep vocals centered instead of pulling toward {stronger_label}."
    )
    return LrDipCompensationOffer(
        pair_key=pair_key,
        weaker_channel_id=weaker_id,
        weaker_channel_label=weaker_label,
        stronger_channel_id=stronger_id,
        stronger_channel_label=stronger_label,
        center_hz=center_hz,
        asymmetry_db=asymmetry_db,
        proposed_cut_db=proposed_cut_db,
        proposed_q=proposed_q,
        summary=summary,
    )


def apply_lr_mirror_cut(
    bands: list[PeqBand],
    offer: LrDipCompensationOffer,
    max_bands: int = 10,
) -> list[PeqBand]:
    """Append a bounded gentle mirror cut band to the stronger channel without exceeding max_bands."""
    cleaned = [b for b in bands if b.role != "lr_mirror_cut"]
    limit = max(1, int(max_bands))
    while len(cleaned) >= limit:
        drop_idx = min(range(len(cleaned)), key=lambda i: abs(cleaned[i].gain_db))
        cleaned.pop(drop_idx)

    mirror_band = PeqBand(
        freq_hz=round(float(offer.center_hz), 1),
        gain_db=round(float(max(-5.0, min(0.0, offer.proposed_cut_db))), 1),
        q=round(float(np.clip(offer.proposed_q, 1.2, 2.5)), 2),
        role="lr_mirror_cut",
        notes=f"Guided L/R mirror cut matching {offer.weaker_channel_label} cabin dip at {int(round(offer.center_hz))} Hz",
    )
    cleaned.append(mirror_band)
    cleaned.sort(key=lambda b: b.freq_hz)
    return cleaned


def recompute_predicted_eq_curve(
    frequencies_hz: list[float],
    magnitude_db: list[float],
    bands: list[PeqBand],
    existing_peq_bands: Optional[list[dict[str, Any]]] = None,
    protective_hpf: Optional[dict[str, Any]] = None,
) -> tuple[list[float], list[float]]:
    """Resample raw FR onto the 288-bin log grid and evaluate PEQ cascade (plus optional protective HPF)."""
    raw_f = np.asarray(frequencies_hz, dtype=np.float64)
    raw_m = np.asarray(magnitude_db, dtype=np.float64)
    finite = np.isfinite(raw_f) & np.isfinite(raw_m) & (raw_f > 0)
    raw_f, raw_m = raw_f[finite], raw_m[finite]
    if len(raw_f) == 0:
        return [], []
    order = np.argsort(raw_f)
    raw_f, raw_m = raw_f[order], raw_m[order]
    if existing_peq_bands:
        raw_m = _subtract_existing_peq_mag(raw_f, raw_m, existing_peq_bands)
    grid = np.geomspace(max(20.0, float(raw_f[0])), min(20000.0, float(raw_f[-1])), 288)
    raw_db = np.interp(grid, raw_f, raw_m)
    pred = apply_peq_cascade(grid, raw_db, bands)
    if (
        protective_hpf
        and protective_hpf.get("enabled", True)
        and float(protective_hpf.get("freq_hz") or 0.0) > 0.0
    ):
        pred = pred + rbj_hpf_mag_db(
            grid,
            float(protective_hpf["freq_hz"]),
            slope_db=int(protective_hpf.get("slope_db") or 24),
        )
    return np.round(grid, 2).tolist(), np.round(pred, 2).tolist()


@dataclass(slots=True)
class ChannelHeadroomAudit:
    """Electrical digital headroom audit for one DSP channel."""

    channel_id: str
    channel_label: str
    peq_peak_db: float
    channel_gain_db: float
    net_peak_db: float
    peak_freq_hz: float
    exceeds_zero_dbfs: bool


@dataclass(slots=True)
class SystemHeadroomPlan:
    """System-wide 0 dBFS digital peak audit and uniform headroom trim recommendation."""

    safe: bool
    max_net_peak_db: float
    limiting_channel_id: Optional[str]
    limiting_channel_label: Optional[str]
    limiting_freq_hz: Optional[float]
    recommended_uniform_trim_db: float
    channels: list[ChannelHeadroomAudit] = field(default_factory=list)


def evaluate_channel_electrical_peak(
    bands: list[dict[str, Any]] | list[PeqBand],
    channel_gain_db: float = 0.0,
    protective_hpf: Optional[dict[str, Any]] = None,
) -> tuple[float, float, float]:
    """Evaluate worst-case electrical transfer peak (dBFS relative to 0 dBFS input).

    Returns (peq_peak_db, net_peak_db, peak_freq_hz).
    """
    grid = np.geomspace(20.0, 20000.0, 360)
    h_peq = np.zeros_like(grid)
    for b in bands:
        if isinstance(b, dict):
            if b.get("change_status") == "removed":
                continue
            fc = float(b.get("freq_hz", 1000.0))
            gain = float(b.get("gain_db", 0.0))
            q_val = float(b.get("q", 1.0))
        else:
            fc = float(b.freq_hz)
            gain = float(b.gain_db)
            q_val = float(b.q)
        h_peq += rbj_peaking_eq_mag_db(grid, fc, gain, q_val)

    has_prot_hpf = bool(
        protective_hpf
        and protective_hpf.get("enabled", True)
        and float(protective_hpf.get("freq_hz") or 0.0) > 0.0
    )
    if has_prot_hpf and protective_hpf is not None:
        h_peq += rbj_hpf_mag_db(
            grid,
            float(protective_hpf["freq_hz"]),
            slope_db=int(protective_hpf.get("slope_db") or 24),
        )

    peq_peak = float(np.max(h_peq)) if (bands or has_prot_hpf) else 0.0
    net_curve = float(channel_gain_db) + h_peq
    peak_idx = int(np.argmax(net_curve))
    net_peak = float(net_curve[peak_idx])
    peak_freq = float(grid[peak_idx])
    return (round(peq_peak, 2), round(net_peak, 2), round(peak_freq, 1))


def recommended_isp_margin_db(
    peq_bands_by_channel: dict[str, list[dict[str, Any]]],
    *,
    cut_only: bool = False,
) -> float:
    """Return 1.0 dB ISP margin only when trimming active boost+cut EQ (never on Cut-Only Mode)."""
    if cut_only:
        return 0.0
    has_positive_boost = any(
        float(b.get("gain_db", 0.0)) > 0.05
        for bs in peq_bands_by_channel.values()
        for b in bs
        if b.get("change_status") != "removed"
    )
    return 1.0 if has_positive_boost else 0.0


def compute_system_headroom_plan(
    channels: list["ChannelConfig"],
    peq_bands_by_channel: dict[str, list[dict[str, Any]]],
    isp_margin_db: float = 0.0,
    protective_hpf_by_channel: Optional[dict[str, dict[str, Any]]] = None,
) -> SystemHeadroomPlan:
    """Audit all channels for >0 dBFS electrical boosts and compute uniform master trim."""
    audits: list[ChannelHeadroomAudit] = []
    for ch in channels:
        bands = peq_bands_by_channel.get(ch.id, [])
        prot_hpf = protective_hpf_by_channel.get(ch.id) if protective_hpf_by_channel else None
        if prot_hpf and ch.dsp_state.hpf_hz is not None and ch.dsp_state.hpf_hz > 0.0:
            prot_hpf = None
        peq_peak, net_peak, peak_freq = evaluate_channel_electrical_peak(
            bands,
            channel_gain_db=float(ch.dsp_state.gain_db),
            protective_hpf=prot_hpf,
        )
        audits.append(
            ChannelHeadroomAudit(
                channel_id=ch.id,
                channel_label=ch.label,
                peq_peak_db=peq_peak,
                channel_gain_db=round(float(ch.dsp_state.gain_db), 2),
                net_peak_db=net_peak,
                peak_freq_hz=peak_freq,
                exceeds_zero_dbfs=net_peak > 0.05,
            )
        )

    if not audits:
        return SystemHeadroomPlan(
            safe=True,
            max_net_peak_db=0.0,
            limiting_channel_id=None,
            limiting_channel_label=None,
            limiting_freq_hz=None,
            recommended_uniform_trim_db=0.0,
            channels=[],
        )

    worst = max(audits, key=lambda a: a.net_peak_db)
    eff_isp = max(0.0, float(isp_margin_db))
    if worst.net_peak_db > 0.05:
        trim_db = -math.ceil((worst.net_peak_db + eff_isp) * 10.0) / 10.0
        safe = False
    else:
        trim_db = 0.0
        safe = True

    return SystemHeadroomPlan(
        safe=safe,
        max_net_peak_db=worst.net_peak_db,
        limiting_channel_id=worst.channel_id,
        limiting_channel_label=worst.channel_label,
        limiting_freq_hz=worst.peak_freq_hz,
        recommended_uniform_trim_db=round(trim_db, 1),
        channels=audits,
    )
