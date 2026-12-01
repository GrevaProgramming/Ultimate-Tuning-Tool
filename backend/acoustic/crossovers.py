"""Step 3: 24 dB/oct Linkwitz-Riley electrical-to-acoustic lower crossover solver."""

from __future__ import annotations

from dataclasses import dataclass

from typing import Optional

import numpy as np

from backend.session.models import ChannelConfig


@dataclass(slots=True)
class CrossoverPlotData:
    """Series for rendering Raw + Electrical = Combined vs Target 24 dB/oct LR graph."""

    frequencies_hz: list[float]
    raw_db: list[float]
    electrical_filter_db: list[float]
    combined_acoustic_db: list[float]
    target_lr24_db: list[float]
    corner_hz: float
    slope_db: int
    kind: str  # "hpf" | "lpf"


@dataclass(slots=True)
class LowerCrossoverRecommendation:
    """Solved electrical HPF settings that sum with natural roll-off to ~24 dB/oct LR."""

    channel_id: str
    target_acoustic_slope_db: int
    natural_rolloff_db_per_oct: float
    electrical_hpf_hz: float
    electrical_slope_db: int
    electrical_type: str
    notes: str
    plot: Optional[CrossoverPlotData] = None


@dataclass(slots=True)
class UpperCrossoverRecommendation:
    """Solved electrical LPF settings that sum with natural HF roll-off to ~24 dB/oct LR."""

    channel_id: str
    next_up_channel_id: Optional[str]
    target_acoustic_slope_db: int
    natural_hf_rolloff_db_per_oct: float
    electrical_lpf_hz: Optional[float]
    electrical_slope_db: Optional[int]
    electrical_type: Optional[str]
    notes: str
    plot: Optional[CrossoverPlotData] = None


def _filter_response_db(
    freqs: np.ndarray,
    corner_hz: float,
    slope_db: int,
    filter_type: str,
    kind: str,
) -> np.ndarray:
    """Compute magnitude response (dB relative to passband) of an HPF or LPF."""
    fc = max(10.0, float(corner_hz))
    ratio = freqs / fc if kind == "hpf" else fc / freqs
    ratio = np.maximum(ratio, 1e-4)

    order = max(1, min(4, int(round(slope_db / 6.0))))
    if order == 4 and "linkwitz" in filter_type.lower():
        mag = (ratio**4) / (1.0 + (ratio**4))
    else:
        mag = (ratio**order) / np.sqrt(1.0 + (ratio ** (2 * order)))
    return 20.0 * np.log10(np.maximum(mag, 1e-6))


def build_crossover_plot(
    raw_frequencies_hz: list[float],
    raw_magnitude_db: list[float],
    corner_hz: float,
    electrical_slope_db: int,
    electrical_type: str,
    kind: str = "hpf",
    target_corner_hz: Optional[float] = None,
) -> Optional[CrossoverPlotData]:
    """Generate Raw + Electrical = Combined vs Target 24 dB/oct LR curve arrays."""
    if not raw_frequencies_hz or not raw_magnitude_db or len(raw_frequencies_hz) != len(raw_magnitude_db):
        return None

    rf = np.asarray(raw_frequencies_hz, dtype=np.float64)
    rm = np.asarray(raw_magnitude_db, dtype=np.float64)
    finite = np.isfinite(rf) & np.isfinite(rm) & (rf > 0)
    if np.sum(finite) < 4:
        return None
    rf = rf[finite]
    rm = rm[finite]
    order = np.argsort(rf)
    rf = rf[order]
    rm = rm[order]

    fc = max(15.0, float(corner_hz))
    lo = max(15.0, float(rf[0]), fc * 0.25)
    hi = min(20000.0, float(rf[-1]), fc * 4.0)
    if hi <= lo * 1.3:
        lo, hi = max(15.0, float(rf[0])), min(20000.0, float(rf[-1]))
    if hi <= lo:
        return None

    grid = np.geomspace(lo, hi, 72)
    raw_interp = np.interp(grid, rf, rm)

    pb_mask = (grid >= fc * 1.4) if kind == "hpf" else (grid <= fc * 0.7)
    if not np.any(pb_mask):
        pb_mask = np.ones_like(grid, dtype=bool)
    passband_ref = float(np.median(raw_interp[pb_mask]))

    elec_db = _filter_response_db(grid, fc, electrical_slope_db, electrical_type, kind)
    combined_db = raw_interp + elec_db
    target_lr_db = passband_ref + _filter_response_db(
        grid,
        float(target_corner_hz or fc),
        24,
        "Linkwitz-Riley",
        kind,
    )

    return CrossoverPlotData(
        frequencies_hz=np.round(grid, 2).tolist(),
        raw_db=np.round(raw_interp, 2).tolist(),
        electrical_filter_db=np.round(elec_db, 2).tolist(),
        combined_acoustic_db=np.round(combined_db, 2).tolist(),
        target_lr24_db=np.round(target_lr_db, 2).tolist(),
        corner_hz=round(fc, 1),
        slope_db=int(electrical_slope_db),
        kind=kind,
    )


def estimate_natural_rolloff_db_per_oct(
    frequencies_hz: list[float],
    magnitude_db: list[float],
    target_hz: float,
) -> float:
    """Estimate the driver's natural low-frequency roll-off (positive dB/oct) below target_hz."""
    if not frequencies_hz or not magnitude_db or len(frequencies_hz) != len(magnitude_db):
        return 0.0

    freqs = np.asarray(frequencies_hz, dtype=np.float64)
    mags = np.asarray(magnitude_db, dtype=np.float64)

    # Fit linear slope vs log2(f) across [target_hz * 0.45, target_hz * 1.15]
    lo = max(12.0, target_hz * 0.45)
    hi = max(lo * 1.3, target_hz * 1.15)
    mask = (freqs >= lo) & (freqs <= hi) & np.isfinite(mags)
    if np.sum(mask) < 4:
        return 0.0

    x = np.log2(freqs[mask])
    y = mags[mask]
    slope_pos_upward, _intercept = np.polyfit(x, y, 1)
    # Positive dB/oct means SPL drops as frequency drops
    return float(max(0.0, min(24.0, round(slope_pos_upward, 1))))


def solve_lower_crossover(
    channel: ChannelConfig,
    raw_frequencies_hz: list[float],
    raw_magnitude_db: list[float],
    target_hpf_hz: float,
) -> LowerCrossoverRecommendation:
    """Compute electrical HPF slope/type so Natural Roll-off + Electrical Filter ≈ 24 dB/oct LR."""
    natural = estimate_natural_rolloff_db_per_oct(raw_frequencies_hz, raw_magnitude_db, target_hpf_hz)
    target_acoustic = 24
    needed = max(6.0, target_acoustic - natural)

    # Pick closest standard DSP filter slope (6, 12, 18, 24 dB/oct)
    if natural >= 15.0:
        elec_slope = 6
        elec_type = "Butterworth"
        note = (
            f"Driver exhibits ~{natural:.1f} dB/oct natural roll-off near {target_hpf_hz:.0f} Hz. "
            "Adding 6 dB/oct electrical reaches ~24 dB/oct acoustic; verify phase/sum in Step 8."
        )
    elif natural >= 9.0:
        elec_slope = 12
        elec_type = "Butterworth"
        note = (
            f"Driver exhibits ~{natural:.1f} dB/oct natural roll-off (~12 dB/oct sealed/baffle). "
            "12 dB/oct Butterworth electrical sums cleanly to ~24 dB/oct Linkwitz-Riley acoustic."
        )
    elif natural >= 4.0:
        elec_slope = 18
        elec_type = "Butterworth"
        note = (
            f"Mild natural roll-off (~{natural:.1f} dB/oct). 18 dB/oct Butterworth electrical "
            "approximates a 24 dB/oct acoustic target."
        )
    else:
        elec_slope = 24
        elec_type = "Linkwitz-Riley"
        note = (
            f"Driver is nearly flat through {target_hpf_hz:.0f} Hz (natural roll-off {natural:.1f} dB/oct). "
            "Use a full 24 dB/oct Linkwitz-Riley electrical high-pass."
        )

    safe_freq = max(channel.min_safe_hz, float(round(target_hpf_hz)))
    return LowerCrossoverRecommendation(
        channel_id=channel.id,
        target_acoustic_slope_db=target_acoustic,
        natural_rolloff_db_per_oct=natural,
        electrical_hpf_hz=safe_freq,
        electrical_slope_db=elec_slope,
        electrical_type=elec_type,
        notes=f"{note} Leave Upper Crossover (LPF) OFF until Step 6.",
    )


def estimate_natural_hf_rolloff_db_per_oct(
    frequencies_hz: list[float],
    magnitude_db: list[float],
    target_hz: float,
) -> float:
    """Estimate the driver's natural high-frequency roll-off (positive dB/oct drop above target_hz)."""
    if not frequencies_hz or not magnitude_db or len(frequencies_hz) != len(magnitude_db):
        return 0.0

    freqs = np.asarray(frequencies_hz, dtype=np.float64)
    mags = np.asarray(magnitude_db, dtype=np.float64)

    lo = max(40.0, target_hz * 0.85)
    hi = min(20000.0, target_hz * 2.2)
    mask = (freqs >= lo) & (freqs <= hi) & np.isfinite(mags)
    if np.sum(mask) < 4:
        return 0.0

    x = np.log2(freqs[mask])
    y = mags[mask]
    slope_upward, _ = np.polyfit(x, y, 1)
    # Negative upward slope means SPL falls as frequency increases
    return float(max(0.0, min(24.0, round(-slope_upward, 1))))


def solve_upper_crossover(
    channel: ChannelConfig,
    next_up_channel: Optional[ChannelConfig],
    raw_frequencies_hz: list[float],
    raw_magnitude_db: list[float],
) -> UpperCrossoverRecommendation:
    """Solve electrical LPF so Natural HF Roll-off + Electrical LPF ≈ 24 dB/oct LR aligned to next HPF."""
    if next_up_channel is None:
        return UpperCrossoverRecommendation(
            channel_id=channel.id,
            next_up_channel_id=None,
            target_acoustic_slope_db=24,
            natural_hf_rolloff_db_per_oct=0.0,
            electrical_lpf_hz=None,
            electrical_slope_db=None,
            electrical_type=None,
            notes="Highest driver band in topology — leave Low-Pass Filter OFF / Full-Range.",
        )

    next_hpf = next_up_channel.dsp_state.hpf_hz or next_up_channel.min_safe_hz
    target_lpf_hz = float(round(next_hpf))
    natural_hf = estimate_natural_hf_rolloff_db_per_oct(raw_frequencies_hz, raw_magnitude_db, target_lpf_hz)

    if natural_hf >= 15.0:
        elec_slope = 6
        elec_type = "Butterworth"
        # Slightly higher electrical corner to align acoustic -6 dB point with next HPF
        aligned_lpf = float(round(target_lpf_hz * 1.12))
        note = (
            f"Driver rolls off naturally at ~{natural_hf:.1f} dB/oct above {target_lpf_hz:.0f} Hz; "
            f"6 dB/oct Butterworth LPF at {aligned_lpf:.0f} Hz aligns to {next_up_channel.label}'s {next_hpf:.0f} Hz HPF."
        )
    elif natural_hf >= 9.0:
        elec_slope = 12
        elec_type = "Butterworth"
        aligned_lpf = float(round(target_lpf_hz * 1.05))
        note = (
            f"Natural HF roll-off is ~{natural_hf:.1f} dB/oct; 12 dB/oct Butterworth LPF sums to ~24 dB/oct LR acoustic "
            f"with {next_up_channel.label}'s {next_hpf:.0f} Hz HPF."
        )
    elif natural_hf >= 4.0:
        elec_slope = 18
        elec_type = "Butterworth"
        aligned_lpf = target_lpf_hz
        note = (
            f"Mild HF roll-off (~{natural_hf:.1f} dB/oct); 18 dB/oct Butterworth LPF aligns to 24 dB/oct LR acoustic."
        )
    else:
        elec_slope = 24
        elec_type = "Linkwitz-Riley"
        aligned_lpf = target_lpf_hz
        note = (
            f"Flat HF extension through {target_lpf_hz:.0f} Hz ({natural_hf:.1f} dB/oct natural); "
            f"use 24 dB/oct Linkwitz-Riley LPF matched to {next_up_channel.label}'s {next_hpf:.0f} Hz HPF."
        )

    return UpperCrossoverRecommendation(
        channel_id=channel.id,
        next_up_channel_id=next_up_channel.id,
        target_acoustic_slope_db=24,
        natural_hf_rolloff_db_per_oct=natural_hf,
        electrical_lpf_hz=aligned_lpf,
        electrical_slope_db=elec_slope,
        electrical_type=elec_type,
        notes=note,
    )


def assess_existing_slope_fit(
    frequencies_hz: list[float],
    magnitude_db: list[float],
    corner_hz: float,
    kind: str = "hpf",
    target_slope_db: float = 24.0,
    tol_db_per_oct: float = 4.5,
) -> tuple[bool, float]:
    """Check whether an already-crossed measurement follows the ~24 dB/oct LR slope near corner_hz."""
    if not frequencies_hz or not magnitude_db or len(frequencies_hz) != len(magnitude_db):
        return False, 0.0
    fc = float(corner_hz)
    if fc <= 10.0:
        return False, 0.0

    freqs = np.asarray(frequencies_hz, dtype=np.float64)
    mags = np.asarray(magnitude_db, dtype=np.float64)
    valid = np.isfinite(freqs) & np.isfinite(mags) & (freqs > 0)
    freqs = freqs[valid]
    mags = mags[valid]
    if len(freqs) < 6:
        return False, 0.0

    if kind == "hpf":
        lo = max(15.0, fc * 0.42)
        hi = fc * 0.92
    else:
        lo = fc * 1.08
        hi = min(20000.0, fc * 2.35)

    mask = (freqs >= lo) & (freqs <= hi)
    if np.sum(mask) < 4:
        return False, 0.0

    x = np.log2(freqs[mask])
    y = mags[mask]
    slope, _ = np.polyfit(x, y, 1)
    measured_slope = float(round(slope if kind == "hpf" else -slope, 1))
    is_fit = abs(measured_slope - float(target_slope_db)) <= float(tol_db_per_oct)
    return is_fit, measured_slope
