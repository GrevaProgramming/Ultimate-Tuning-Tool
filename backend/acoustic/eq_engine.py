"""Step 7: Unsmoothed-Aware EQ Engine (cancellation null masking + surgical reflection cuts)."""

from __future__ import annotations

from dataclasses import dataclass, field
import math
import re
from typing import Any, Optional, TYPE_CHECKING

import numpy as np

from backend.acoustic.targets import evaluate_target_curve

if TYPE_CHECKING:
    from backend.session.models import ChannelConfig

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
    pass_number: int = 1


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
    target_offset_db: float = 0.0
    low_end_capped: bool = True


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
    phase_sum = np.zeros_like(grid)
    phase_count = 0

    for rf, rm, rp in cleaned:
        m_interp = np.interp(grid, rf, rm)
        power_sum += 10.0 ** (m_interp / 10.0)
        if rp is not None:
            phase_sum += np.rad2deg(np.interp(grid, rf, np.unwrap(np.deg2rad(rp))))
            phase_count += 1

    avg_mag_db = 10.0 * np.log10(np.maximum(power_sum / float(len(traces)), 1e-12))
    avg_phase_deg = (phase_sum / float(phase_count)) if phase_count > 0 else np.zeros_like(grid)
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
) -> Optional[WeakestSpeakerTargetPlan]:
    """Shift system target level downward to anchor on the weakest channel (avoiding boost clipping)."""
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
        grid = np.geomspace(lo, hi, 96)
        raw_interp = np.interp(grid, rf, rm)
        smooth = fractional_octave_smooth(grid, raw_interp, 1.0 / 3.0)
        rel_target = np.asarray(
            evaluate_target_curve(target_curve_id, grid.tolist(), custom_curve=custom_target_curve),
            dtype=np.float64,
        )
        # Exclude narrow cancellation notches so single-driver nulls don't drag the car's target anchor down
        valid_mask = (raw_interp - smooth) > -4.5
        if int(np.sum(valid_mask)) < 16:
            valid_mask = np.ones_like(grid, dtype=bool)
        diff = (smooth - rel_target)[valid_mask]
        med_offset = float(np.median(diff))
        p30_offset = float(np.percentile(diff, 30)) + min(float(max_boost_db), 3.0) * 0.35
        per_channel_median[ch_id] = round(med_offset, 2)
        per_channel_ceiling[ch_id] = round(min(med_offset, p30_offset), 2)
        labels[ch_id] = ch_label

    if not per_channel_median:
        return None

    limiting_id = min(per_channel_ceiling, key=lambda k: per_channel_ceiling[k])
    system_offset = per_channel_median[limiting_id]
    median_offset = float(np.median(list(per_channel_median.values())))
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
        try:
            fc = float(b.get("freq_hz", 0.0))
            gain = float(b.get("gain_db", 0.0))
            q_val = float(b.get("q", 1.0))
        except (TypeError, ValueError):
            continue
        if fc >= 10.0 and abs(gain) >= 0.05 and q_val > 0.1:
            out = out - rbj_peaking_eq_mag_db(freqs, fc, gain, q_val)
    return out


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
) -> EqEngineResult:
    """Analyze raw unsmoothed FR, mask cancellations, cut reflection spikes, and shape to target."""
    if not frequencies_hz or not magnitude_db or len(frequencies_hz) != len(magnitude_db):
        raise ValueError("Valid non-empty frequency and magnitude arrays are required for EQ optimization.")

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

    if existing_peq_bands:
        raw_m = _subtract_existing_peq_mag(raw_f, raw_m, existing_peq_bands)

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

    smooth_db = fractional_octave_smooth(grid, raw_db, fraction_oct=1.0 / 3.0)

    lo_band = max(lo_grid, float(hpf_hz or 35.0))
    hi_band = min(hi_grid, float(lpf_hz or 16000.0))
    if hi_band <= lo_band * 1.2:
        lo_band, hi_band = lo_grid, hi_grid

    nulls, spikes = _detect_nulls_and_spikes(grid, raw_db, smooth_db, phase_grid, lo_band, hi_band)

    # Level-align target curve to the driver's median passband SPL (ignoring nulls)
    rel_target = np.asarray(
        evaluate_target_curve(target_curve_id, grid.tolist(), custom_curve=custom_target_curve),
        dtype=np.float64,
    )
    pass_mask = (grid >= lo_band) & (grid <= hi_band)
    for n in nulls:
        pass_mask &= ~((grid >= n.low_hz) & (grid <= n.high_hz))
    if not np.any(pass_mask):
        pass_mask = (grid >= lo_band) & (grid <= hi_band)

    level_offset = (
        float(forced_target_offset_db)
        if forced_target_offset_db is not None
        else float(np.median(smooth_db[pass_mask] - rel_target[pass_mask]))
    )
    target_db = rel_target + level_offset

    # 1. Add surgical high-Q cuts on detected reflection spikes first
    bands: list[PeqBand] = []
    for sp in spikes[: min(4, max_bands // 2)]:
        cut_db = sp.cut_db
        if sp.freq_hz < 250.0:
            idx_sp = int(np.argmin(np.abs(grid - sp.freq_hz)))
            raw_excess = float(raw_db[idx_sp] - target_db[idx_sp])
            if raw_excess > sp.prominence_db + 2.0:
                cut_db = round(-min(10.0, max(abs(sp.cut_db), raw_excess * 0.55)), 1)
        bands.append(
            PeqBand(
                freq_hz=sp.freq_hz,
                gain_db=cut_db,
                q=sp.q,
                role="surgical_cut",
                notes=sp.reason,
            )
        )

    # Build mask forbidding boosts inside cancellation null zones
    boost_forbidden = np.zeros_like(grid, dtype=bool)
    for n in nulls:
        boost_forbidden |= (grid >= n.low_hz) & (grid <= n.high_hz)

    def _in_null_mask(freq_val: float) -> bool:
        r_val = round(float(freq_val), 1)
        return any((n.low_hz <= freq_val <= n.high_hz) or (n.low_hz <= r_val <= n.high_hz) for n in nulls)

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
            forbidden = bool(boost_forbidden[idx_nearest]) or _in_null_mask(float(fc))
            if err > 0 and forbidden:
                continue
            if any(abs(np.log2(fc / b.freq_hz)) < 0.25 for b in bands if b.role == "tonal_shape"):
                continue

            skirt_scale = _crossover_skirt_scale(float(fc), lo_band, hi_band)
            if skirt_scale <= 0.05:
                continue

            local_max_boost = _max_boost_for_freq(float(fc), capped_boost) * skirt_scale
            local_max_cut = 9.0 * skirt_scale
            gain = float(np.clip(err * 0.75 * skirt_scale, -local_max_cut, local_max_boost))
            if abs(gain) < 0.8:
                continue
            if gain > 0 and forbidden:
                continue

            base_q = 1.4 if gain > 0 else 2.2
            q_val = min(base_q, _max_q_for_freq(float(fc)))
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
        target_offset_db=round(level_offset, 2),
        low_end_capped=True,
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

        # Prune zeroed bands and recompute predicted FR curves
        left_res.bands = [b for b in left_res.bands if abs(b.gain_db) >= 0.3]
        right_res.bands = [b for b in right_res.bands if abs(b.gain_db) >= 0.3]
        lf_grid = np.asarray(left_res.frequencies_hz, dtype=np.float64)
        rf_grid = np.asarray(right_res.frequencies_hz, dtype=np.float64)
        left_res.predicted_db = np.round(
            apply_peq_cascade(lf_grid, np.asarray(left_res.raw_db, dtype=np.float64), left_res.bands),
            2,
        ).tolist()
        right_res.predicted_db = np.round(
            apply_peq_cascade(rf_grid, np.asarray(right_res.raw_db, dtype=np.float64), right_res.bands),
            2,
        ).tolist()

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
) -> tuple[list[float], list[float]]:
    """Resample raw FR onto the 288-bin log grid and evaluate PEQ cascade."""
    raw_f = np.asarray(frequencies_hz, dtype=np.float64)
    raw_m = np.asarray(magnitude_db, dtype=np.float64)
    finite = np.isfinite(raw_f) & np.isfinite(raw_m) & (raw_f > 0)
    raw_f, raw_m = raw_f[finite], raw_m[finite]
    order = np.argsort(raw_f)
    raw_f, raw_m = raw_f[order], raw_m[order]
    if existing_peq_bands:
        raw_m = _subtract_existing_peq_mag(raw_f, raw_m, existing_peq_bands)
    grid = np.geomspace(max(20.0, float(raw_f[0])), min(20000.0, float(raw_f[-1])), 288)
    raw_db = np.interp(grid, raw_f, raw_m)
    pred = apply_peq_cascade(grid, raw_db, bands)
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
) -> tuple[float, float, float]:
    """Evaluate worst-case electrical transfer peak (dBFS relative to 0 dBFS input).

    Returns (peq_peak_db, net_peak_db, peak_freq_hz).
    """
    grid = np.geomspace(20.0, 20000.0, 360)
    h_peq = np.zeros_like(grid)
    for b in bands:
        if isinstance(b, dict):
            fc = float(b.get("freq_hz", 1000.0))
            gain = float(b.get("gain_db", 0.0))
            q_val = float(b.get("q", 1.0))
        else:
            fc = float(b.freq_hz)
            gain = float(b.gain_db)
            q_val = float(b.q)
        h_peq += rbj_peaking_eq_mag_db(grid, fc, gain, q_val)

    peq_peak = float(np.max(h_peq)) if bands else 0.0
    net_curve = float(channel_gain_db) + h_peq
    peak_idx = int(np.argmax(net_curve))
    net_peak = float(net_curve[peak_idx])
    peak_freq = float(grid[peak_idx])
    return (round(peq_peak, 2), round(net_peak, 2), round(peak_freq, 1))


def compute_system_headroom_plan(
    channels: list["ChannelConfig"],
    peq_bands_by_channel: dict[str, list[dict[str, Any]]],
) -> SystemHeadroomPlan:
    """Audit all channels for >0 dBFS electrical boosts and compute uniform master trim."""
    audits: list[ChannelHeadroomAudit] = []
    for ch in channels:
        bands = peq_bands_by_channel.get(ch.id, [])
        peq_peak, net_peak, peak_freq = evaluate_channel_electrical_peak(
            bands, channel_gain_db=float(ch.dsp_state.gain_db)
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
    if worst.net_peak_db > 0.05:
        trim_db = -math.ceil(worst.net_peak_db * 10.0) / 10.0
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
