"""Step 3: Near-field THD distortion floor discovery."""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from backend.session.models import DriverType


@dataclass(slots=True)
class DistortionFloorResult:
    """Detected distortion floor and recommended safe lower crossover frequency."""

    distortion_spike_hz: float
    recommended_hpf_hz: float
    thd_threshold_pct: float
    passband_thd_pct: float
    rationale: str
    mic_clipped_backoff: bool = False


_DRIVER_THD_THRESHOLD: dict[DriverType, float] = {
    DriverType.TWEETER: 2.5,
    DriverType.MIDRANGE: 3.0,
    DriverType.MIDBASS: 5.0,
    DriverType.SUBWOOFER: 8.0,
    DriverType.FULL_RANGE: 4.0,
}

_DRIVER_PASSBAND_MIN: dict[DriverType, float] = {
    DriverType.TWEETER: 3500.0,
    DriverType.MIDRANGE: 600.0,
    DriverType.MIDBASS: 180.0,
    DriverType.SUBWOOFER: 45.0,
    DriverType.FULL_RANGE: 300.0,
}


def snap_crossover_frequency(freq_hz: float) -> float:
    """Snap a frequency to clean standard car-DSP intervals."""
    if freq_hz < 60.0:
        return float(round(freq_hz / 2.0) * 2)
    if freq_hz < 250.0:
        return float(round(freq_hz / 5.0) * 5)
    if freq_hz < 1000.0:
        return float(round(freq_hz / 10.0) * 10)
    return float(round(freq_hz / 50.0) * 50)


def analyze_nearfield_distortion(
    frequencies_hz: list[float],
    thd_percent: list[float],
    driver_type: DriverType,
    min_safe_hz: float,
    mic_clipped_backoff: bool = False,
) -> DistortionFloorResult:
    """Scan downward from the driver's passband to find where THD spikes sharply."""
    margin_mult = 1.35 if mic_clipped_backoff else 1.15
    thresh_mult = 0.75 if mic_clipped_backoff else 1.0
    pb_mult = 2.2 if mic_clipped_backoff else 3.0

    if not frequencies_hz or not thd_percent or len(frequencies_hz) != len(thd_percent):
        fallback = snap_crossover_frequency(min_safe_hz * (1.35 if mic_clipped_backoff else 1.25))
        return DistortionFloorResult(
            distortion_spike_hz=min_safe_hz,
            recommended_hpf_hz=fallback,
            thd_threshold_pct=round(_DRIVER_THD_THRESHOLD[driver_type] * thresh_mult, 2),
            passband_thd_pct=0.0,
            rationale=(
                "Distortion curve unavailable; using conservative safety margin above driver floor"
                + (" (mic-clipping conservative backoff active)." if mic_clipped_backoff else ".")
            ),
            mic_clipped_backoff=mic_clipped_backoff,
        )

    freqs = np.asarray(frequencies_hz, dtype=np.float64)
    thd = np.asarray(thd_percent, dtype=np.float64)
    order = np.argsort(freqs)
    freqs = freqs[order]
    thd = thd[order]

    threshold = _DRIVER_THD_THRESHOLD[driver_type] * thresh_mult
    passband_min = max(_DRIVER_PASSBAND_MIN[driver_type], min_safe_hz * 1.5)
    passband_mask = (freqs >= passband_min) & (freqs <= min(12000.0, passband_min * 4.0))
    passband_thd = float(np.median(thd[passband_mask])) if np.any(passband_mask) else float(np.median(thd))

    # Walk downward from passband to find first point crossing THD threshold
    effective_thresh = max(threshold, passband_thd * pb_mult)
    search_indices = np.where((freqs >= min_safe_hz * 0.7) & (freqs <= passband_min))[0]

    spike_hz = min_safe_hz
    for idx in reversed(search_indices):
        if thd[idx] >= effective_thresh:
            spike_hz = float(freqs[idx])
            break

    recommended = max(min_safe_hz, snap_crossover_frequency(spike_hz * margin_mult))
    margin_pct = int(round((margin_mult - 1.0) * 100))
    prefix = "Mic-clipping conservative fallback active: " if mic_clipped_backoff else ""
    rationale = (
        f"{prefix}Passband median THD is {passband_thd:.2f}%. THD rises above {effective_thresh:.1f}% "
        f"below {spike_hz:.1f} Hz; adding a {margin_pct}% excursion margin gives {recommended:.0f} Hz."
    )
    return DistortionFloorResult(
        distortion_spike_hz=round(spike_hz, 1),
        recommended_hpf_hz=recommended,
        thd_threshold_pct=round(effective_thresh, 2),
        passband_thd_pct=round(passband_thd, 2),
        rationale=rationale,
        mic_clipped_backoff=mic_clipped_backoff,
    )
