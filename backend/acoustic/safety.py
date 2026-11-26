"""Speaker protection guardrails: hard-locked sweep and band-limited pink noise limits by driver type."""

from __future__ import annotations

from typing import Optional

from backend.session.models import ChannelConfig, DriverType


class SafetyViolationError(ValueError):
    """Raised when a sweep frequency range or pink noise HPF violates speaker protection limits."""


PINK_NOISE_DEFAULT_HPF_HZ: dict[DriverType, float] = {
    DriverType.TWEETER: 600.0,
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
