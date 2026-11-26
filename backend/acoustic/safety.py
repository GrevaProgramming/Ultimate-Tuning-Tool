"""Speaker protection guardrails: hard-locked sweep ranges by driver type."""

from __future__ import annotations

from backend.session.models import ChannelConfig


class SafetyViolationError(ValueError):
    """Raised when a sweep frequency range violates speaker protection limits."""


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
