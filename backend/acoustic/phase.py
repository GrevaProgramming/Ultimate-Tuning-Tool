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
    sum_freqs_hz: list[float] = field(default_factory=list)
    sum_before_db: list[float] = field(default_factory=list)
    sum_after_db: list[float] = field(default_factory=list)
    sum_gain_at_xo_db: float = 0.0


@dataclass(slots=True)
class PhaseAlignmentReport:
    """Combined Step 8 Intra-Pair and Inter-Pair phase alignment report."""

    intra_pair: list[IntraPairPhaseResult] = field(default_factory=list)
    inter_pair: list[InterPairPhaseResult] = field(default_factory=list)


@dataclass(slots=True)
class ApfRecommendation:
    """Step 9 Optional Advanced All-Pass Filter (APF) recommendation for L vs R."""

    pair_key: str
    target_channel_id: str
    order: int  # 1 or 2
    freq_hz: float
    q: Optional[float]
    rms_phase_error_before_deg: float
    rms_phase_error_after_deg: float
    linear_delay_stripped_ms: float
    frequencies_hz: list[float] = field(default_factory=list)
    phase_diff_before_deg: list[float] = field(default_factory=list)
    phase_diff_after_deg: list[float] = field(default_factory=list)
    guidance: str = ""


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
    lower_mag_db: Optional[list[float]] = None,
    upper_mag_db: Optional[list[float]] = None,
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

    if lower_mag_db and len(lower_mag_db) == len(lower_freqs_hz):
        m_lo = 10.0 ** (np.interp(grid, lf, np.asarray(lower_mag_db, dtype=np.float64)) / 20.0)
    else:
        m_lo = np.ones_like(grid)
    if upper_mag_db and len(upper_mag_db) == len(upper_freqs_hz):
        m_hi = 10.0 ** (np.interp(grid, uf, np.asarray(upper_mag_db, dtype=np.float64)) / 20.0)
    else:
        m_hi = np.ones_like(grid)

    # Allow wider delay window (half-period at low crossover frequencies, capped at 6 ms)
    max_delay = min(6.0, max(0.5, 500.0 / max(crossover_hz, 40.0)))
    invert, delay_ms, err_before, err_after = _evaluate_candidate_delay_and_polarity(
        grid, p_hi, p_lo, delay_range_ms=max_delay, steps=61
    )

    z_lo_before = m_lo * np.exp(1j * np.deg2rad(p_lo))
    z_hi = m_hi * np.exp(1j * np.deg2rad(p_hi))
    sum_before = 20.0 * np.log10(np.maximum(np.abs(z_lo_before + z_hi), 1e-6))

    p_lo_after = p_lo + (180.0 if invert else 0.0) - (360.0 * grid * (delay_ms / 1000.0))
    z_lo_after = m_lo * np.exp(1j * np.deg2rad(p_lo_after))
    sum_after = 20.0 * np.log10(np.maximum(np.abs(z_lo_after + z_hi), 1e-6))
    sum_gain_db = round(float(np.mean(sum_after) - np.mean(sum_before)), 2)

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
            f"(cuts crossover phase delta from {err_before:.1f}° to {err_after:.1f}°; "
            f"{sum_gain_db:+.1f} dB summed SPL gain)."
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
        sum_freqs_hz=np.round(grid, 2).tolist(),
        sum_before_db=np.round(sum_before, 2).tolist(),
        sum_after_db=np.round(sum_after, 2).tolist(),
        sum_gain_at_xo_db=sum_gain_db,
    )


def first_order_apf_phase_deg(freqs: np.ndarray, fc_hz: float) -> np.ndarray:
    """Continuous 1st-order All-Pass Filter phase response in degrees (0 to -180)."""
    return -2.0 * np.rad2deg(np.arctan(freqs / max(fc_hz, 1.0)))


def second_order_apf_phase_deg(freqs: np.ndarray, fc_hz: float, q: float) -> np.ndarray:
    """Continuous 2nd-order All-Pass Filter phase response in degrees (0 to -360)."""
    u = freqs / max(fc_hz, 1.0)
    # Continuous phase via unwrapped arctan2 around denominator zero crossing u=1
    half_angle = np.arctan2(u / max(q, 0.1), 1.0 - u * u)
    return -2.0 * np.rad2deg(half_angle)


def optimize_lr_apf(
    pair_key: str,
    left_channel_id: str,
    right_channel_id: str,
    left_freqs_hz: list[float],
    left_phase_deg: list[float],
    right_freqs_hz: list[float],
    right_phase_deg: list[float],
    passband_lo_hz: float,
    passband_hi_hz: float,
) -> Optional[ApfRecommendation]:
    """Strip linear delay phase slope, compute Phase L - Phase R, and fit 1st/2nd-order APF."""
    if not left_freqs_hz or not left_phase_deg or not right_freqs_hz or not right_phase_deg:
        return None

    lf = np.asarray(left_freqs_hz, dtype=np.float64)
    lp = np.unwrap(np.deg2rad(np.asarray(left_phase_deg, dtype=np.float64)))
    rf = np.asarray(right_freqs_hz, dtype=np.float64)
    rp = np.unwrap(np.deg2rad(np.asarray(right_phase_deg, dtype=np.float64)))

    lo = max(25.0, passband_lo_hz, float(lf[0]), float(rf[0]))
    hi = min(16000.0, passband_hi_hz, float(lf[-1]), float(rf[-1]))
    if hi <= lo * 1.25:
        lo = max(float(lf[0]), float(rf[0]))
        hi = min(float(lf[-1]), float(rf[-1]))
        if hi <= lo * 1.1:
            return None

    grid = np.geomspace(lo, hi, 96)
    p_l = np.rad2deg(np.interp(grid, lf, lp))
    p_r = np.rad2deg(np.interp(grid, rf, rp))
    raw_diff = p_l - p_r

    # Baseline: strip linear time-delay phase slope from raw_diff: delta_phi(f) ≈ c0 + slope * f
    base_slope, base_c0 = np.polyfit(grid, raw_diff, 1)
    base_delay_ms = round(float(base_slope / 0.36), 3)
    residual_before = _wrap_deg(raw_diff - (base_c0 + base_slope * grid))
    rms_before = float(np.sqrt(np.mean(residual_before**2)))

    # Search 1st-order & 2nd-order APF applied to Left (+apf) or Right (-apf),
    # stripping residual linear delay jointly so localized APF bends aren't masked by OLS tilt.
    fc_candidates = np.geomspace(lo * 1.1, hi * 0.9, 36)
    q_candidates = (0.5, 0.71, 1.0, 1.5, 2.5, 4.0)

    best_rms = rms_before
    best_cfg: Optional[tuple[str, int, float, Optional[float], float, np.ndarray, np.ndarray]] = None

    def _eval_candidate(
        target_id: str,
        order: int,
        fc: float,
        q_val: Optional[float],
        adjusted: np.ndarray,
    ) -> None:
        nonlocal best_rms, best_cfg
        slope, c0 = np.polyfit(grid, adjusted, 1)
        delay_ms = float(slope / 0.36)
        if abs(delay_ms) > 2.5:
            return
        cand_after = _wrap_deg(adjusted - (c0 + slope * grid))
        rms = float(np.sqrt(np.mean(cand_after**2)))
        if rms < best_rms:
            best_rms = rms
            # Compute before-APF residual at the true stripped linear delay for fair comparison
            cand_before = _wrap_deg(raw_diff - (c0 + slope * grid))
            best_cfg = (target_id, order, fc, q_val, round(delay_ms, 3), cand_before, cand_after)

    for fc in fc_candidates:
        phi1 = first_order_apf_phase_deg(grid, float(fc))
        for target_id, sign in ((left_channel_id, 1.0), (right_channel_id, -1.0)):
            _eval_candidate(target_id, 1, float(fc), None, raw_diff + sign * phi1)

        for q_val in q_candidates:
            phi2 = second_order_apf_phase_deg(grid, float(fc), q_val)
            for target_id, sign in ((left_channel_id, 1.0), (right_channel_id, -1.0)):
                _eval_candidate(target_id, 2, float(fc), q_val, raw_diff + sign * phi2)

    if best_cfg is None or (rms_before - best_rms) < 5.0:
        return ApfRecommendation(
            pair_key=pair_key,
            target_channel_id=right_channel_id,
            order=1,
            freq_hz=round(float(np.sqrt(lo * hi)), 1),
            q=None,
            rms_phase_error_before_deg=round(rms_before, 1),
            rms_phase_error_after_deg=round(rms_before, 1),
            linear_delay_stripped_ms=base_delay_ms,
            frequencies_hz=np.round(grid, 2).tolist(),
            phase_diff_before_deg=np.round(residual_before, 2).tolist(),
            phase_diff_after_deg=np.round(residual_before, 2).tolist(),
            guidance=(
                f"Post-EQ L/R residual phase mismatch is already low ({rms_before:.1f}° RMS after stripping "
                f"{base_delay_ms:+.2f} ms linear delay). No All-Pass Filter needed."
            ),
        )

    target_id, order, fc_hz, q_opt, stripped_ms, best_before, best_after = best_cfg
    rms_true_before = float(np.sqrt(np.mean(best_before**2)))
    q_text = f", Q={q_opt:.2f}" if q_opt is not None else ""
    return ApfRecommendation(
        pair_key=pair_key,
        target_channel_id=target_id,
        order=order,
        freq_hz=round(fc_hz, 1),
        q=q_opt,
        rms_phase_error_before_deg=round(rms_true_before, 1),
        rms_phase_error_after_deg=round(best_rms, 1),
        linear_delay_stripped_ms=stripped_ms,
        frequencies_hz=np.round(grid, 2).tolist(),
        phase_diff_before_deg=np.round(best_before, 2).tolist(),
        phase_diff_after_deg=np.round(best_after, 2).tolist(),
        guidance=(
            f"Apply {order}{'st' if order == 1 else 'nd'}-order All-Pass Filter on {target_id} at "
            f"{fc_hz:.1f} Hz{q_text} (drops localized L-R phase error from {rms_true_before:.1f}° to {best_rms:.1f}° RMS "
            f"after stripping {stripped_ms:+.2f} ms linear delay)."
        ),
    )
