"""Step 3: 24 dB/oct Linkwitz-Riley electrical-to-acoustic lower crossover solver."""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from backend.session.models import ChannelConfig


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
