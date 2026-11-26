"""Step 8: Post-EQ Intra-Pair (L vs R) and Inter-Pair (Crossover Region) Phase Alignment."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

import numpy as np


@dataclass(slots=True)
class IntraPairPhaseResult:
    """Left vs Right phase alignment recommendation for a stereo speaker pair."""

    pair_key: str
    left_channel_id: str
    right_channel_id: str
    mean_phase_error_before_deg: float
    mean_phase_error_after_deg: float
    invert_right_polarity: bool
    recommended_delay_tweak_ms: float
    target_channel_id: str
    guidance: str


@dataclass(slots=True)
class InterPairPhaseResult:
    """Adjacent crossover-region phase alignment recommendation (e.g. Sub <-> Midbass)."""

    lower_label: str
    upper_label: str
    crossover_hz: float
    phase_diff_before_deg: float
    phase_diff_after_deg: float
    invert_lower_polarity: bool
    recommended_delay_tweak_ms: float
    target_channel_ids: list[str]
    guidance: str


@dataclass(slots=True)
class PhaseAlignmentReport:
    """Combined Step 8 Intra-Pair and Inter-Pair phase alignment report."""

    intra_pair: list[IntraPairPhaseResult] = field(default_factory=list)
    inter_pair: list[InterPairPhaseResult] = field(default_factory=list)


def _wrap_deg(angle_deg: np.ndarray) -> np.ndarray:
    return (angle_deg + 180.0) % 360.0 - 180.0


def _evaluate_candidate_delay_and_polarity(
    freqs: np.ndarray,
    phase_a_deg: np.ndarray,
    phase_b_deg: np.ndarray,
    delay_range_ms: float = 0.5,
    steps: int = 41,
) -> tuple[bool, float, float, float]:
    """Find polarity flip + fine delay offset (ms) on channel B that minimizes |phase_A - phase_B|."""
    diff_before = float(np.mean(np.abs(_wrap_deg(phase_a_deg - phase_b_deg))))
    best_err = diff_before
    best_invert = False
    best_delay = 0.0

    delays = np.linspace(-delay_range_ms, delay_range_ms, steps)
    for invert in (False, True):
        pol_offset = 180.0 if invert else 0.0
        for d_ms in delays:
            # Delay shifts phase by -360 * f * delay_s
            shift_deg = -360.0 * freqs * (d_ms / 1000.0)
            b_adj = phase_b_deg + pol_offset + shift_deg
            err = float(np.mean(np.abs(_wrap_deg(phase_a_deg - b_adj))))
            if err < best_err - 0.5:
                best_err = err
                best_invert = invert
                best_delay = float(d_ms)

    return best_invert, round(best_delay, 2), round(diff_before, 1), round(best_err, 1)


def solve_intra_pair_phase(
    pair_key: str,
    left_channel_id: str,
    right_channel_id: str,
    left_freqs_hz: list[float],
    left_phase_deg: list[float],
    right_freqs_hz: list[float],
    right_phase_deg: list[float],
    passband_lo_hz: float,
    passband_hi_hz: float,
) -> Optional[IntraPairPhaseResult]:
    """Compare L vs R phase across the pair's passband and recommend polarity / fine delay."""
    if not left_freqs_hz or not left_phase_deg or not right_freqs_hz or not right_phase_deg:
        return None

    lf = np.asarray(left_freqs_hz, dtype=np.float64)
    lp = np.unwrap(np.deg2rad(np.asarray(left_phase_deg, dtype=np.float64)))
    rf = np.asarray(right_freqs_hz, dtype=np.float64)
    rp = np.unwrap(np.deg2rad(np.asarray(right_phase_deg, dtype=np.float64)))

    lo = max(20.0, passband_lo_hz, float(lf[0]), float(rf[0]))
    hi = min(20000.0, passband_hi_hz, float(lf[-1]), float(rf[-1]))
    if hi <= lo * 1.15:
        lo = max(float(lf[0]), float(rf[0]))
        hi = min(float(lf[-1]), float(rf[-1]))

    grid = np.geomspace(lo, hi, 64)
    p_l = np.rad2deg(np.interp(grid, lf, lp))
    p_r = np.rad2deg(np.interp(grid, rf, rp))

    invert, delay_ms, err_before, err_after = _evaluate_candidate_delay_and_polarity(
        grid, p_l, p_r, delay_range_ms=0.5, steps=41
    )

    actions: list[str] = []
    if invert:
        actions.append(f"Invert polarity on {right_channel_id}")
    if abs(delay_ms) >= 0.02:
        actions.append(f"adjust {right_channel_id} delay by {delay_ms:+.2f} ms")
    if not actions:
        guidance = f"L/R '{pair_key}' phase already tracks closely (mean delta {err_before:.1f}°)."
    else:
        guidance = (
            f"{' and '.join(actions)} (reduces L/R mean phase error from {err_before:.1f}° to {err_after:.1f}°)."
        )

    return IntraPairPhaseResult(
        pair_key=pair_key,
        left_channel_id=left_channel_id,
        right_channel_id=right_channel_id,
        mean_phase_error_before_deg=err_before,
        mean_phase_error_after_deg=err_after,
        invert_right_polarity=invert,
        recommended_delay_tweak_ms=delay_ms,
        target_channel_id=right_channel_id,
        guidance=guidance,
    )


def solve_inter_pair_phase(
    lower_label: str,
    upper_label: str,
    crossover_hz: float,
    lower_freqs_hz: list[float],
    lower_phase_deg: list[float],
    upper_freqs_hz: list[float],
    upper_phase_deg: list[float],
    lower_channel_ids: list[str],
) -> Optional[InterPairPhaseResult]:
    """Align phase between adjacent speaker pairs across crossover_hz ± 1/4 octave."""
    if not lower_freqs_hz or not lower_phase_deg or not upper_freqs_hz or not upper_phase_deg:
        return None

    lf = np.asarray(lower_freqs_hz, dtype=np.float64)
    lp = np.unwrap(np.deg2rad(np.asarray(lower_phase_deg, dtype=np.float64)))
    uf = np.asarray(upper_freqs_hz, dtype=np.float64)
    up = np.unwrap(np.deg2rad(np.asarray(upper_phase_deg, dtype=np.float64)))

    lo = max(20.0, crossover_hz * (2.0 ** (-0.25)), float(lf[0]), float(uf[0]))
    hi = min(20000.0, crossover_hz * (2.0 ** 0.25), float(lf[-1]), float(uf[-1]))
    if hi <= lo * 1.05:
        return None

    grid = np.geomspace(lo, hi, 32)
    p_lo = np.rad2deg(np.interp(grid, lf, lp))
    p_hi = np.rad2deg(np.interp(grid, uf, up))

    # Allow wider delay window (half-period at low crossover frequencies, capped at 6 ms)
    max_delay = min(6.0, max(0.5, 500.0 / max(crossover_hz, 40.0)))
    invert, delay_ms, err_before, err_after = _evaluate_candidate_delay_and_polarity(
        grid, p_hi, p_lo, delay_range_ms=max_delay, steps=61
    )

    actions: list[str] = []
    if invert:
        actions.append(f"Invert polarity on {lower_label}")
    if abs(delay_ms) >= 0.02:
        actions.append(f"shift {lower_label} delay by {delay_ms:+.2f} ms")
    if not actions:
        guidance = f"{lower_label} ↔ {upper_label} @ {crossover_hz:.0f} Hz already sums coherently ({err_before:.1f}° delta)."
    else:
        guidance = (
            f"Across {crossover_hz:.0f} Hz ({lower_label} ↔ {upper_label}): {' and '.join(actions)} "
            f"(cuts crossover phase delta from {err_before:.1f}° to {err_after:.1f}°)."
        )

    return InterPairPhaseResult(
        lower_label=lower_label,
        upper_label=upper_label,
        crossover_hz=round(crossover_hz, 1),
        phase_diff_before_deg=err_before,
        phase_diff_after_deg=err_after,
        invert_lower_polarity=invert,
        recommended_delay_tweak_ms=delay_ms,
        target_channel_ids=lower_channel_ids,
        guidance=guidance,
    )
