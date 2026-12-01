"""Speaker protection guardrails: hard-locked sweep and band-limited pink noise limits by driver type."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

import numpy as np

from backend.session.models import ChannelConfig, DriverType


class SafetyViolationError(ValueError):
    """Raised when a sweep frequency range or pink noise HPF violates speaker protection limits."""


STARTER_HPF_HZ: dict[DriverType, float] = {
    DriverType.TWEETER: 3500.0,
    DriverType.MIDRANGE: 300.0,
    DriverType.MIDBASS: 80.0,
    DriverType.FULL_RANGE: 80.0,
    DriverType.SUBWOOFER: 25.0,
}


@dataclass(slots=True)
class SweepSafetyReport:
    """Automatic acoustic sanity checks on captured frequency-response and distortion sweeps."""

    missing_starter_hpf: bool = False
    wrong_speaker_suspected: bool = False
    bypassed_crossover_suspected: bool = False
    warnings: list[str] = field(default_factory=list)


PINK_NOISE_DEFAULT_HPF_HZ: dict[DriverType, float] = {
    DriverType.TWEETER: 1500.0,
    DriverType.MIDRANGE: 100.0,
    DriverType.MIDBASS: 40.0,
    DriverType.SUBWOOFER: 18.0,
    DriverType.FULL_RANGE: 40.0,
}

PINK_NOISE_MIN_HPF_HZ: dict[DriverType, float] = {
    DriverType.TWEETER: 600.0,
    DriverType.MIDRANGE: 100.0,
    DriverType.MIDBASS: 40.0,
    DriverType.SUBWOOFER: 15.0,
    DriverType.FULL_RANGE: 40.0,
}


def validate_pink_noise_hpf(
    channel: ChannelConfig,
    highpass_hz: Optional[float] = None,
    crossovers_active: bool = False,
) -> float:
    """Validate and return the effective high-pass cutoff (Hz) for Step 2 band-limited pink noise."""
    default_hpf = PINK_NOISE_DEFAULT_HPF_HZ[channel.driver_type]
    min_hpf = PINK_NOISE_MIN_HPF_HZ[channel.driver_type]
    effective = default_hpf if highpass_hz is None else float(highpass_hz)

    if effective <= 0.0 or effective >= 20000.0:
        raise SafetyViolationError(
            f"Invalid pink-noise high-pass cutoff {effective:.1f} Hz for '{channel.label}'."
        )

    if not crossovers_active and effective < min_hpf:
        raise SafetyViolationError(
            f"Speaker protection lock: '{channel.label}' ({channel.driver_type.value}) requires "
            f"band-limited pink noise >= {min_hpf:.0f} Hz before crossovers are set "
            f"(requested {effective:.0f} Hz)."
        )
    return effective


def validate_sweep_range(
    channel: ChannelConfig,
    start_freq_hz: float,
    end_freq_hz: float,
    crossovers_active: bool = False,
) -> None:
    """Enforce driver-type minimum sweep frequencies before crossovers are active."""
    if start_freq_hz <= 0 or end_freq_hz <= 0 or start_freq_hz >= end_freq_hz:
        raise SafetyViolationError(
            f"Invalid sweep range {start_freq_hz:.1f}–{end_freq_hz:.1f} Hz for '{channel.label}'."
        )
    if end_freq_hz > 24000.0:
        raise SafetyViolationError(
            f"End frequency {end_freq_hz:.1f} Hz exceeds 24,000 Hz safety ceiling."
        )

    if not crossovers_active and start_freq_hz < channel.min_safe_hz:
        raise SafetyViolationError(
            f"Speaker protection lock: '{channel.label}' ({channel.driver_type.value}) "
            f"cannot be swept below {channel.min_safe_hz:.0f} Hz before its high-pass crossover is set "
            f"(requested {start_freq_hz:.0f} Hz)."
        )


def _median_spl_in_band(
    freqs: np.ndarray,
    mags: np.ndarray,
    lo_hz: float,
    hi_hz: float,
) -> Optional[float]:
    mask = (freqs >= lo_hz) & (freqs <= hi_hz) & np.isfinite(mags)
    if not np.any(mask):
        return None
    return float(np.median(mags[mask]))


def _passband_range(driver_type: DriverType) -> tuple[float, float]:
    if driver_type == DriverType.TWEETER:
        return (4000.0, 14000.0)
    if driver_type == DriverType.MIDRANGE:
        return (500.0, 3500.0)
    if driver_type == DriverType.SUBWOOFER:
        return (35.0, 90.0)
    return (150.0, 1800.0)


def detect_sweep_safety_issues(
    channel: ChannelConfig,
    frequencies_hz: list[float],
    magnitude_db: list[float],
    thd_freqs_hz: Optional[list[float]] = None,
    thd_percent: Optional[list[float]] = None,
    check_starter_hpf: bool = False,
    check_active_crossovers: bool = False,
    ambient_noise_floor_db: Optional[float] = None,
) -> SweepSafetyReport:
    """Detect bypassed starter HPFs, wrong unmuted speakers, or bypassed active crossovers."""
    report = SweepSafetyReport()
    if not frequencies_hz or len(frequencies_hz) != len(magnitude_db):
        return report

    freqs = np.asarray(frequencies_hz, dtype=np.float64)
    mags = np.asarray(magnitude_db, dtype=np.float64)
    pb_lo, pb_hi = _passband_range(channel.driver_type)
    pb_spl = _median_spl_in_band(freqs, mags, pb_lo, pb_hi)
    if pb_spl is None:
        return report

    # 1. Missing Starter HPF Detector (Step 3 near-field sweeps)
    if check_starter_hpf:
        starter_hz = STARTER_HPF_HZ.get(channel.driver_type, 80.0)
        if channel.driver_type == DriverType.SUBWOOFER:
            below_lo, below_hi = 14.0, 22.0
        else:
            below_lo, below_hi = starter_hz * 0.42, starter_hz * 0.65
        below_spl = _median_spl_in_band(freqs, mags, below_lo, below_hi)

        low_thd_spike = False
        if thd_freqs_hz and thd_percent and len(thd_freqs_hz) == len(thd_percent):
            tf = np.asarray(thd_freqs_hz, dtype=np.float64)
            tp = np.asarray(thd_percent, dtype=np.float64)
            tmask = (tf >= below_lo * 0.8) & (tf <= starter_hz * 0.75) & np.isfinite(tp)
            if np.any(tmask) and float(np.max(tp[tmask])) >= 18.0:
                low_thd_spike = True

        attenuation_db = (pb_spl - below_spl) if below_spl is not None else None
        min_atten_db = 2.5 if channel.driver_type == DriverType.SUBWOOFER else 6.0
        noise_masked = ambient_noise_floor_db is not None and (
            (pb_spl - ambient_noise_floor_db) < 15.0
            or (below_spl is not None and below_spl <= ambient_noise_floor_db + 11.0)
        )
        if not noise_masked and (
            (attenuation_db is not None and attenuation_db < min_atten_db)
            or (low_thd_spike and (attenuation_db is None or attenuation_db < (min_atten_db + 4.0)))
        ):
            report.missing_starter_hpf = True
            report.warnings.append(
                f"STOP — Starter HPF looks OFF on {channel.label}! Go set your conservative starter HPF "
                f"(~{starter_hz:.0f} Hz) in your DSP before continuing."
            )

    # 2. Wrong-Speaker Unmuted Detector
    if channel.driver_type == DriverType.TWEETER:
        low_leak = _median_spl_in_band(freqs, mags, 60.0, 450.0)
        if low_leak is not None and (pb_spl - low_leak) < 12.0:
            report.wrong_speaker_suspected = True
            report.warnings.append(
                f"This doesn't look like the selected speaker ({channel.label}) — strong low/mid energy below 500 Hz detected. Check your DSP mutes."
            )
    elif channel.driver_type == DriverType.SUBWOOFER:
        high_leak = _median_spl_in_band(freqs, mags, 600.0, 4000.0)
        if high_leak is not None and (pb_spl - high_leak) < 12.0:
            report.wrong_speaker_suspected = True
            report.warnings.append(
                f"This doesn't look like the selected speaker ({channel.label}) — strong energy above 500 Hz detected. Check your DSP mutes."
            )

    # 3. Bypassed Active Crossover Detector (Step 7 EQ)
    if check_active_crossovers:
        hpf = channel.dsp_state.hpf_hz
        if hpf is not None and hpf >= 35.0:
            below_spl = _median_spl_in_band(freqs, mags, max(20.0, hpf * 0.42), hpf * 0.62)
            noise_masked_hpf = ambient_noise_floor_db is not None and (
                (pb_spl - ambient_noise_floor_db) < 12.0
                or (below_spl is not None and below_spl <= ambient_noise_floor_db + 8.0)
            )
            if below_spl is not None and not noise_masked_hpf and (pb_spl - below_spl) < 6.0:
                report.bypassed_crossover_suspected = True
                report.warnings.append(
                    f"Bypassed HPF suspected on {channel.label}: response 1 octave below {hpf:.0f} Hz shows "
                    f"only {(pb_spl - below_spl):.1f} dB roll-off. Ensure HPF & LPF are ON during Step 7 EQ."
                )
        lpf = channel.dsp_state.lpf_hz
        if lpf is not None and lpf <= 8000.0:
            above_spl = _median_spl_in_band(freqs, mags, lpf * 1.65, min(20000.0, lpf * 2.35))
            noise_masked_lpf = ambient_noise_floor_db is not None and (
                (pb_spl - ambient_noise_floor_db) < 12.0
                or (above_spl is not None and above_spl <= ambient_noise_floor_db + 8.0)
            )
            if above_spl is not None and not noise_masked_lpf and (pb_spl - above_spl) < 6.0:
                report.bypassed_crossover_suspected = True
                report.warnings.append(
                    f"Bypassed LPF suspected on {channel.label}: response 1 octave above {lpf:.0f} Hz shows "
                    f"only {(pb_spl - above_spl):.1f} dB roll-off. Ensure HPF & LPF are ON during Step 7 EQ."
                )

    return report
