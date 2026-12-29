"""Step 8: Post-EQ Intra-Pair (L vs R) and Inter-Pair (Crossover Region) Phase Alignment."""

from __future__ import annotations

from dataclasses import dataclass, field
import math
from typing import Optional

import numpy as np

from backend.acoustic.crossovers import _filter_response_db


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
    driver_a_db: list[float] = field(default_factory=list)
    driver_b_db: list[float] = field(default_factory=list)
    sum_gain_at_xo_db: float = 0.0
    geometric_null_detected: bool = False
    geometric_null_freq_hz: Optional[float] = None
    geometric_null_warning: Optional[str] = None


@dataclass(slots=True)
class PhaseAlignmentReport:
    """Combined Step 8 Intra-Pair and Inter-Pair phase alignment report."""

    intra_pair: list[IntraPairPhaseResult] = field(default_factory=list)
    inter_pair: list[InterPairPhaseResult] = field(default_factory=list)


@dataclass(slots=True)
class AdjacentDriverMeasurement:
    """Neighboring driver measurement on the same side for APF crossover collateral check."""

    channel_id: str
    crossover_hz: float
    frequencies_hz: list[float]
    magnitude_db: list[float]
    phase_deg: list[float]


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
    beneficial: bool = True
    peak_group_delay_ms: float = 0.0
    rejected_crossover_collateral_damage: bool = False
    collateral_damage_detail: Optional[str] = None
    frequencies_hz: list[float] = field(default_factory=list)
    phase_diff_before_deg: list[float] = field(default_factory=list)
    phase_diff_after_deg: list[float] = field(default_factory=list)
    apf_group_delay_ms: list[float] = field(default_factory=list)
    blauert_ceiling_ms: list[float] = field(default_factory=list)
    guidance: str = ""


@dataclass(slots=True)
class SubAlignTrial:
    """Single measurement step in the Sub-to-Midbass guided alignment wizard."""

    step_index: int
    delay_ms: float
    inverted: bool
    crossover_band_spl_db: float


@dataclass(slots=True)
class SubAlignAdvice:
    """Guided adaptive stepping decision for Sub-to-Midbass summation or inverted-null lock."""

    mode: str  # "max_summation" | "inverted_null"
    crossover_hz: float
    baseline_delay_ms: float
    min_delay_ms: float
    max_delay_ms: float
    half_cycle_ms: float
    recommended_delay_ms: float
    recommended_inverted: bool
    next_step_delta_ms: float
    converged: bool
    must_flip_polarity_back: bool
    out_of_cycle_guard: bool
    best_delay_ms: float
    best_inverted: bool
    best_spl_db: float
    instruction: str
    warnings: list[str] = field(default_factory=list)


def _wrap_deg(angle_deg: np.ndarray) -> np.ndarray:
    return (angle_deg + 180.0) % 360.0 - 180.0


def _duplex_itd_weights(freqs: np.ndarray) -> np.ndarray:
    """Duplex Theory weighting: strong 200-1200 Hz ITD dominance, smooth roll-off > 1.2 kHz."""
    f = np.maximum(np.asarray(freqs, dtype=np.float64), 1.0)
    w = np.ones_like(f)
    w = np.where(f < 200.0, 0.85, w)
    mid_roll = (f > 1200.0) & (f <= 2000.0)
    w = np.where(
        mid_roll,
        1.0 - 0.75 * (np.log2(np.maximum(f, 1200.0) / 1200.0) / math.log2(2000.0 / 1200.0)),
        w,
    )
    hi_band = (f > 2000.0) & (f <= 6000.0)
    w = np.where(
        hi_band,
        0.15 - 0.10 * (np.log2(np.maximum(f, 2000.0) / 2000.0) / math.log2(6000.0 / 2000.0)),
        w,
    )
    w = np.where(f > 6000.0, 0.05, w)
    return w


def _max_audible_group_delay_ms(fc_hz: float) -> float:
    """Blauert & Laws (1978) frequency-dependent peak group-delay audibility ceiling (ms)."""
    fc = max(20.0, float(fc_hz))
    if fc <= 100.0:
        return 12.0
    if fc <= 500.0:
        t = math.log2(fc / 100.0) / math.log2(500.0 / 100.0)
        return 12.0 - t * (12.0 - 4.0)
    if fc <= 1500.0:
        t = math.log2(fc / 500.0) / math.log2(1500.0 / 500.0)
        return 4.0 - t * (4.0 - 2.0)
    if fc <= 2500.0:
        t = math.log2(fc / 1500.0) / math.log2(2500.0 / 1500.0)
        return 2.0 - t * (2.0 - 1.5)
    return 1.5


def blauert_ceiling_curve_ms(freqs: np.ndarray) -> np.ndarray:
    """Evaluate Blauert & Laws (1978) audibility ceiling (ms) across a frequency array."""
    f = np.maximum(np.asarray(freqs, dtype=np.float64), 20.0)
    return np.asarray([_max_audible_group_delay_ms(float(hz)) for hz in f], dtype=np.float64)


def compute_apf_group_delay_ms(
    freqs: np.ndarray,
    order: int,
    fc_hz: float,
    q: Optional[float] = None,
) -> np.ndarray:
    """Analytical group delay (ms) of a 1st- or 2nd-order continuous all-pass filter."""
    f = np.maximum(np.asarray(freqs, dtype=np.float64), 1.0)
    fc = max(float(fc_hz), 1.0)
    u = f / fc
    if order == 1:
        return 1000.0 / (math.pi * fc * (1.0 + u * u))
    q_safe = max(float(q or 0.71), 0.1)
    denom = np.maximum((1.0 - u * u) ** 2 + (u / q_safe) ** 2, 1e-12)
    return (1000.0 / (math.pi * fc)) * ((1.0 / q_safe) * (1.0 + u * u)) / denom


def _evaluate_candidate_delay_and_polarity(
    freqs: np.ndarray,
    phase_a_deg: np.ndarray,
    phase_b_deg: np.ndarray,
    delay_range_ms: float = 0.5,
    steps: int = 41,
    weights: Optional[np.ndarray] = None,
) -> tuple[bool, float, float, float]:
    """Find polarity flip + fine delay offset (ms) on channel B that minimizes weighted |phase_A - phase_B|."""
    if weights is not None and len(weights) == len(freqs) and float(np.sum(weights)) > 0.0:
        w = weights / float(np.sum(weights))
    else:
        w = np.full_like(freqs, 1.0 / max(len(freqs), 1), dtype=np.float64)

    diff_before = float(np.sum(w * np.abs(_wrap_deg(phase_a_deg - phase_b_deg))))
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
            err = float(np.sum(w * np.abs(_wrap_deg(phase_a_deg - b_adj))))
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
    if (
        not left_freqs_hz
        or not left_phase_deg
        or not right_freqs_hz
        or not right_phase_deg
        or len(left_freqs_hz) != len(left_phase_deg)
        or len(right_freqs_hz) != len(right_phase_deg)
    ):
        return None

    lf_raw = np.asarray(left_freqs_hz, dtype=np.float64)
    lp_raw = np.asarray(left_phase_deg, dtype=np.float64)
    l_fin = np.isfinite(lf_raw) & np.isfinite(lp_raw) & (lf_raw > 0.0)
    if int(np.sum(l_fin)) < 4:
        return None
    l_ord = np.argsort(lf_raw[l_fin])
    lf = lf_raw[l_fin][l_ord]
    lp = np.unwrap(np.deg2rad(lp_raw[l_fin][l_ord]))

    rf_raw = np.asarray(right_freqs_hz, dtype=np.float64)
    rp_raw = np.asarray(right_phase_deg, dtype=np.float64)
    r_fin = np.isfinite(rf_raw) & np.isfinite(rp_raw) & (rf_raw > 0.0)
    if int(np.sum(r_fin)) < 4:
        return None
    r_ord = np.argsort(rf_raw[r_fin])
    rf = rf_raw[r_fin][r_ord]
    rp = np.unwrap(np.deg2rad(rp_raw[r_fin][r_ord]))

    lo = max(20.0, passband_lo_hz, float(lf[0]), float(rf[0]))
    hi = min(20000.0, passband_hi_hz, float(lf[-1]), float(rf[-1]))
    if hi <= lo * 1.15:
        lo = max(float(lf[0]), float(rf[0]))
        hi = min(float(lf[-1]), float(rf[-1]))
    if hi <= lo * 1.01:
        return None

    grid = np.geomspace(lo, hi, 64)
    p_l = np.rad2deg(np.interp(grid, lf, lp))
    p_r = np.rad2deg(np.interp(grid, rf, rp))

    duplex_w = _duplex_itd_weights(grid)
    delay_limit_ms = 0.5
    if lo >= 2000.0:
        # Pure tweeter passband (> 2 kHz): focus strictly on lower edge & tight ±0.15 ms window
        # so 180° polarity inversions still resolve without chasing 6-16 kHz reflection phase.
        edge_hi = min(hi, lo * 2.0)
        duplex_w = np.where(grid <= edge_hi, 1.0, 0.05)
        delay_limit_ms = 0.15

    invert, delay_ms, err_before, err_after = _evaluate_candidate_delay_and_polarity(
        grid, p_l, p_r, delay_range_ms=delay_limit_ms, steps=41, weights=duplex_w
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


def detect_geometric_crossover_null(
    freqs_hz: list[float],
    mag_db: list[float],
    crossover_hz: float,
    min_dip_db: float = 9.0,
    role: str = "upper",
) -> tuple[bool, Optional[float], float]:
    """Detect an unfixable single-driver SBIR/geometric dip inside crossover_hz ± ~1/3 oct."""
    if not freqs_hz or not mag_db or len(freqs_hz) != len(mag_db) or crossover_hz <= 0.0:
        return False, None, 0.0

    f = np.asarray(freqs_hz, dtype=np.float64)
    m = np.asarray(mag_db, dtype=np.float64)
    finite = np.isfinite(f) & np.isfinite(m) & (f > 0.0)
    if int(np.sum(finite)) < 16:
        return False, None, 0.0
    f = f[finite]
    m = m[finite]

    # Compensate for the expected LR24 crossover skirt so monotonic HPF/LPF knees stay flat
    # while true geometric/SBIR dips right on top of the crossover remain clearly exposed.
    kind = "lpf" if role == "lower" else "hpf"
    xo_skirt_db = np.maximum(-30.0, _filter_response_db(f, float(crossover_hz), 24, "Linkwitz-Riley", kind))
    m_comp = m - xo_skirt_db

    xo_lo = crossover_hz * 0.78
    xo_hi = crossover_hz * 1.28
    in_band = np.where((f >= xo_lo) & (f <= xo_hi))[0]
    if len(in_band) == 0:
        return False, None, 0.0

    # Sample up to 24 candidate center bins across the crossover zone and measure V/U valley depth
    best_dip = 0.0
    best_freq: Optional[float] = None
    step = max(1, len(in_band) // 24)
    for idx in in_band[::step]:
        fc = float(f[idx])
        c_mask = (f >= fc * 0.94) & (f <= fc * 1.06)
        l_mask = (f >= fc / 1.85) & (f <= fc / 1.22)
        r_mask = (f >= fc * 1.22) & (f <= fc * 1.85)
        if not (np.any(c_mask) and np.any(l_mask) and np.any(r_mask)):
            continue
        m_c = float(np.median(m_comp[c_mask]))
        m_l = float(np.percentile(m_comp[l_mask], 80))
        m_r = float(np.percentile(m_comp[r_mask], 80))
        if min(m_l, m_r) - m_c < 4.0:
            continue
        bridge = 0.5 * (m_l + m_r)
        dip = bridge - m_c
        if dip > best_dip:
            best_dip = dip
            local_idxs = np.where(c_mask)[0]
            min_idx = int(local_idxs[int(np.argmin(m_comp[local_idxs]))])
            best_freq = float(f[min_idx])

    if best_freq is not None and best_dip >= min_dip_db:
        return True, round(best_freq, 1), round(best_dip, 1)
    return False, None, round(best_dip, 1)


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
    if (
        not lower_freqs_hz
        or not lower_phase_deg
        or not upper_freqs_hz
        or not upper_phase_deg
        or len(lower_freqs_hz) != len(lower_phase_deg)
        or len(upper_freqs_hz) != len(upper_phase_deg)
    ):
        return None

    lf_raw = np.asarray(lower_freqs_hz, dtype=np.float64)
    lp_raw = np.asarray(lower_phase_deg, dtype=np.float64)
    l_fin = np.isfinite(lf_raw) & np.isfinite(lp_raw) & (lf_raw > 0.0)
    if int(np.sum(l_fin)) < 4:
        return None
    l_ord = np.argsort(lf_raw[l_fin])
    lf = lf_raw[l_fin][l_ord]
    lp = np.unwrap(np.deg2rad(lp_raw[l_fin][l_ord]))
    lm: Optional[np.ndarray] = None
    if lower_mag_db and len(lower_mag_db) == len(lower_freqs_hz):
        lm = np.asarray(lower_mag_db, dtype=np.float64)[l_fin][l_ord]

    uf_raw = np.asarray(upper_freqs_hz, dtype=np.float64)
    up_raw = np.asarray(upper_phase_deg, dtype=np.float64)
    u_fin = np.isfinite(uf_raw) & np.isfinite(up_raw) & (uf_raw > 0.0)
    if int(np.sum(u_fin)) < 4:
        return None
    u_ord = np.argsort(uf_raw[u_fin])
    uf = uf_raw[u_fin][u_ord]
    up = np.unwrap(np.deg2rad(up_raw[u_fin][u_ord]))
    um: Optional[np.ndarray] = None
    if upper_mag_db and len(upper_mag_db) == len(upper_freqs_hz):
        um = np.asarray(upper_mag_db, dtype=np.float64)[u_fin][u_ord]

    lo = max(20.0, crossover_hz * (2.0 ** (-0.25)), float(lf[0]), float(uf[0]))
    hi = min(20000.0, crossover_hz * (2.0 ** 0.25), float(lf[-1]), float(uf[-1]))
    if hi <= lo * 1.05:
        return None

    grid = np.geomspace(lo, hi, 32)
    p_lo = np.rad2deg(np.interp(grid, lf, lp))
    p_hi = np.rad2deg(np.interp(grid, uf, up))

    lm_fin = np.isfinite(lm) if lm is not None else None
    if lm is not None and lm_fin is not None and int(np.sum(lm_fin)) >= 4:
        m_lo = 10.0 ** (np.interp(grid, lf[lm_fin], lm[lm_fin]) / 20.0)
    else:
        m_lo = np.ones_like(grid)
    um_fin = np.isfinite(um) if um is not None else None
    if um is not None and um_fin is not None and int(np.sum(um_fin)) >= 4:
        m_hi = 10.0 ** (np.interp(grid, uf[um_fin], um[um_fin]) / 20.0)
    else:
        m_hi = np.ones_like(grid)

    geo_null_detected = False
    geo_null_freq: Optional[float] = None
    geo_null_warning: Optional[str] = None
    affected_label = lower_label
    if lower_mag_db and len(lower_mag_db) == len(lower_freqs_hz):
        hit_lo, f_lo_null, dip_lo = detect_geometric_crossover_null(
            lower_freqs_hz, lower_mag_db, crossover_hz, role="lower"
        )
    else:
        hit_lo, f_lo_null, dip_lo = False, None, 0.0
    if upper_mag_db and len(upper_mag_db) == len(upper_freqs_hz):
        hit_hi, f_hi_null, dip_hi = detect_geometric_crossover_null(
            upper_freqs_hz, upper_mag_db, crossover_hz, role="upper"
        )
    else:
        hit_hi, f_hi_null, dip_hi = False, None, 0.0

    if hit_lo or hit_hi:
        geo_null_detected = True
        if hit_hi and (not hit_lo or dip_hi >= dip_lo):
            geo_null_freq = f_hi_null
            affected_label = upper_label
        else:
            geo_null_freq = f_lo_null
            affected_label = lower_label
        freq_str = f" (~{geo_null_freq:.0f} Hz on {affected_label})" if geo_null_freq else ""
        geo_null_warning = (
            f"Geometric null detected in crossover range{freq_str} — phase/polarity adjustments cannot fix this; "
            f"try shifting the crossover frequency up or down."
        )

    # Weight phase error by joint magnitude (clamped so collapsed nulls are down-weighted and peaks don't dominate)
    joint_mag = np.sqrt(np.maximum(m_lo * m_hi, 1e-12))
    med_mag = max(float(np.median(joint_mag)), 1e-6)
    mag_weights = np.clip(joint_mag / med_mag, 0.05, 1.5)

    # Allow wider delay window (half-period at low crossover frequencies, capped at 6 ms)
    max_delay = min(6.0, max(0.5, 500.0 / max(crossover_hz, 40.0)))
    invert, delay_ms, err_before, err_after = _evaluate_candidate_delay_and_polarity(
        grid, p_hi, p_lo, delay_range_ms=max_delay, steps=61, weights=mag_weights
    )

    z_lo_before = m_lo * np.exp(1j * np.deg2rad(p_lo))
    z_hi = m_hi * np.exp(1j * np.deg2rad(p_hi))
    sum_before = 20.0 * np.log10(np.maximum(np.abs(z_lo_before + z_hi), 1e-6))

    p_lo_after = p_lo + (180.0 if invert else 0.0) - (360.0 * grid * (delay_ms / 1000.0))
    z_lo_after = m_lo * np.exp(1j * np.deg2rad(p_lo_after))
    sum_after = 20.0 * np.log10(np.maximum(np.abs(z_lo_after + z_hi), 1e-6))
    sum_gain_db = round(float(np.mean(sum_after) - np.mean(sum_before)), 2)

    # Avoid bogus polarity flips / delay shifts when chasing a single-driver geometric dip with <1.5 dB real gain
    if geo_null_detected and sum_gain_db < 1.5 and (invert or abs(delay_ms) >= 0.02):
        invert = False
        delay_ms = 0.0
        err_after = err_before
        sum_after = sum_before
        sum_gain_db = 0.0

    # Display summation curves across ±1.5 octaves around crossover_hz clamped strictly
    # to the valid measured frequency overlap within [20 Hz, 20 kHz] (never extrapolate).
    lf_mask = np.isfinite(lf) & (lf > 0.0)
    if lm_fin is not None:
        lf_mask &= lm_fin
    uf_mask = np.isfinite(uf) & (uf > 0.0)
    if um_fin is not None:
        uf_mask &= um_fin
    lf_valid = lf[lf_mask]
    uf_valid = uf[uf_mask]

    if lf_valid.size > 0 and uf_valid.size > 0:
        plot_lo = max(20.0, crossover_hz / (2.0 ** 1.5), float(np.min(lf_valid)), float(np.min(uf_valid)))
        plot_hi = min(20000.0, crossover_hz * (2.0 ** 1.5), float(np.max(lf_valid)), float(np.max(uf_valid)))
    else:
        plot_lo, plot_hi = lo, hi

    if plot_hi > plot_lo * 1.15:
        plot_grid = np.geomspace(plot_lo, plot_hi, 64)
        plot_p_lo = np.rad2deg(np.interp(plot_grid, lf, lp))
        plot_p_hi = np.rad2deg(np.interp(plot_grid, uf, up))
        if lm is not None and lm_fin is not None and int(np.sum(lm_fin)) >= 4:
            plot_m_lo = 10.0 ** (np.interp(plot_grid, lf[lm_fin], lm[lm_fin]) / 20.0)
        else:
            plot_m_lo = np.ones_like(plot_grid)
        if um is not None and um_fin is not None and int(np.sum(um_fin)) >= 4:
            plot_m_hi = 10.0 ** (np.interp(plot_grid, uf[um_fin], um[um_fin]) / 20.0)
        else:
            plot_m_hi = np.ones_like(plot_grid)
        plot_z_lo_before = plot_m_lo * np.exp(1j * np.deg2rad(plot_p_lo))
        plot_z_hi = plot_m_hi * np.exp(1j * np.deg2rad(plot_p_hi))
        plot_sum_before = 20.0 * np.log10(np.maximum(np.abs(plot_z_lo_before + plot_z_hi), 1e-6))
        plot_p_lo_after = plot_p_lo + (180.0 if invert else 0.0) - (360.0 * plot_grid * (delay_ms / 1000.0))
        plot_z_lo_after = plot_m_lo * np.exp(1j * np.deg2rad(plot_p_lo_after))
        plot_sum_after = 20.0 * np.log10(np.maximum(np.abs(plot_z_lo_after + plot_z_hi), 1e-6))
        plot_driver_a = 20.0 * np.log10(np.maximum(plot_m_lo, 1e-6))
        plot_driver_b = 20.0 * np.log10(np.maximum(plot_m_hi, 1e-6))
    else:
        plot_grid = grid
        plot_sum_before = sum_before
        plot_sum_after = sum_after
        plot_driver_a = 20.0 * np.log10(np.maximum(m_lo, 1e-6))
        plot_driver_b = 20.0 * np.log10(np.maximum(m_hi, 1e-6))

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
    if geo_null_warning:
        guidance = f"{guidance} {geo_null_warning}"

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
        sum_freqs_hz=np.round(plot_grid, 2).tolist(),
        sum_before_db=np.round(plot_sum_before, 2).tolist(),
        sum_after_db=np.round(plot_sum_after, 2).tolist(),
        driver_a_db=np.round(plot_driver_a, 2).tolist(),
        driver_b_db=np.round(plot_driver_b, 2).tolist(),
        sum_gain_at_xo_db=sum_gain_db,
        geometric_null_detected=geo_null_detected,
        geometric_null_freq_hz=geo_null_freq,
        geometric_null_warning=geo_null_warning,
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
    left_mag_db: Optional[list[float]] = None,
    right_mag_db: Optional[list[float]] = None,
    adjacent_by_channel: Optional[dict[str, list[AdjacentDriverMeasurement]]] = None,
) -> Optional[ApfRecommendation]:
    """Strip linear delay phase slope, compute Phase L - Phase R, and fit 1st/2nd-order APF."""
    if (
        not left_freqs_hz
        or not left_phase_deg
        or not right_freqs_hz
        or not right_phase_deg
        or len(left_freqs_hz) != len(left_phase_deg)
        or len(right_freqs_hz) != len(right_phase_deg)
    ):
        return None

    lf_raw = np.asarray(left_freqs_hz, dtype=np.float64)
    lp_raw = np.asarray(left_phase_deg, dtype=np.float64)
    l_fin = np.isfinite(lf_raw) & np.isfinite(lp_raw) & (lf_raw > 0.0)
    if int(np.sum(l_fin)) < 4:
        return None
    l_ord = np.argsort(lf_raw[l_fin])
    lf = lf_raw[l_fin][l_ord]
    lp = np.unwrap(np.deg2rad(lp_raw[l_fin][l_ord]))
    lm = (
        np.asarray(left_mag_db, dtype=np.float64)[l_fin][l_ord]
        if left_mag_db and len(left_mag_db) == len(left_freqs_hz)
        else None
    )

    rf_raw = np.asarray(right_freqs_hz, dtype=np.float64)
    rp_raw = np.asarray(right_phase_deg, dtype=np.float64)
    r_fin = np.isfinite(rf_raw) & np.isfinite(rp_raw) & (rf_raw > 0.0)
    if int(np.sum(r_fin)) < 4:
        return None
    r_ord = np.argsort(rf_raw[r_fin])
    rf = rf_raw[r_fin][r_ord]
    rp = np.unwrap(np.deg2rad(rp_raw[r_fin][r_ord]))
    rm = (
        np.asarray(right_mag_db, dtype=np.float64)[r_fin][r_ord]
        if right_mag_db and len(right_mag_db) == len(right_freqs_hz)
        else None
    )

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

    itd_w = _duplex_itd_weights(grid)
    w_sum = max(float(np.sum(itd_w)), 1e-12)
    sqrt_w = np.sqrt(itd_w)

    def _weighted_rms_deg(arr: np.ndarray) -> float:
        return float(np.sqrt(np.sum(itd_w * (arr ** 2)) / w_sum))

    def _weighted_coh(arr: np.ndarray) -> float:
        return float(np.sum(itd_w * np.cos(np.deg2rad(arr))) / w_sum)

    # Baseline: strip Duplex-weighted linear time-delay phase slope from raw_diff
    base_slope, base_c0 = np.polyfit(grid, raw_diff, 1, w=sqrt_w)
    base_delay_ms = round(float(base_slope / 0.36), 3)
    residual_before = _wrap_deg(raw_diff - (base_c0 + base_slope * grid))
    rms_before = _weighted_rms_deg(residual_before)
    base_coherence = _weighted_coh(residual_before)

    # Search 1st-order & 2nd-order APF applied to Left (+apf) or Right (-apf),
    # stripping residual linear delay jointly so localized APF bends aren't masked by WLS tilt.
    fc_candidates = np.geomspace(lo * 1.1, hi * 0.9, 36)
    q_candidates = (0.5, 0.71, 1.0, 1.5, 2.5, 4.0)

    best_rms = rms_before
    best_cfg: Optional[tuple[str, int, float, Optional[float], float, float, np.ndarray, np.ndarray]] = None
    collateral_rejections: list[str] = []

    def _exact_peak_gd_ms(order: int, fc: float, q_val: Optional[float]) -> float:
        fc_safe = max(float(fc), 1.0)
        if order == 1:
            return 1000.0 / (math.pi * fc_safe)
        q_safe = max(float(q_val or 0.71), 0.1)
        if q_safe <= (1.0 / math.sqrt(2.0)) + 1e-6:
            return 1000.0 / (math.pi * fc_safe * q_safe)
        gd_probe = np.unique(
            np.concatenate((
                np.array([1.0, fc_safe]),
                np.geomspace(1.0, max(hi, fc_safe * 2.0), 64),
                np.linspace(max(1.0, fc_safe * 0.5), fc_safe * 1.35, 33),
            ))
        )
        return float(np.max(compute_apf_group_delay_ms(gd_probe, order, fc_safe, q_safe)))

    def _check_crossover_collateral(
        target_id: str,
        order: int,
        fc: float,
        q_val: Optional[float],
    ) -> Optional[str]:
        if not adjacent_by_channel:
            return None
        adj_list = adjacent_by_channel.get(target_id)
        if not adj_list:
            return None
        is_left = target_id == left_channel_id
        t_freqs = lf if is_left else rf
        t_phase = lp if is_left else rp
        t_mag = lm if is_left else rm
        if t_mag is None or len(t_mag) != len(t_freqs):
            return None
        t_mag_fin = np.isfinite(t_mag)
        if int(np.sum(t_mag_fin)) < 4:
            return None

        for adj in adj_list:
            if not adj.frequencies_hz or len(adj.magnitude_db) != len(adj.frequencies_hz) or len(adj.phase_deg) != len(adj.frequencies_hz):
                continue
            af_raw = np.asarray(adj.frequencies_hz, dtype=np.float64)
            am_raw = np.asarray(adj.magnitude_db, dtype=np.float64)
            ap_raw = np.asarray(adj.phase_deg, dtype=np.float64)
            a_fin = np.isfinite(af_raw) & np.isfinite(am_raw) & np.isfinite(ap_raw) & (af_raw > 0.0)
            if int(np.sum(a_fin)) < 4:
                continue
            a_ord = np.argsort(af_raw[a_fin])
            af = af_raw[a_fin][a_ord]
            am = am_raw[a_fin][a_ord]
            ap = np.unwrap(np.deg2rad(ap_raw[a_fin][a_ord]))
            w_lo = max(float(t_freqs[t_mag_fin][0]), float(af[0]), 0.65 * float(adj.crossover_hz))
            w_hi = min(float(t_freqs[t_mag_fin][-1]), float(af[-1]), 1.5 * float(adj.crossover_hz))
            if w_hi <= w_lo * 1.05:
                continue
            xo_grid = np.geomspace(w_lo, w_hi, 48)
            h_t = np.power(10.0, np.interp(xo_grid, t_freqs[t_mag_fin], t_mag[t_mag_fin]) / 20.0) * np.exp(
                1j * np.interp(xo_grid, t_freqs, t_phase)
            )
            h_adj = np.power(10.0, np.interp(xo_grid, af, am) / 20.0) * np.exp(
                1j * np.interp(xo_grid, af, ap)
            )
            phi_apf = (
                first_order_apf_phase_deg(xo_grid, fc)
                if order == 1
                else second_order_apf_phase_deg(xo_grid, fc, float(q_val or 0.71))
            )
            h_apf = np.exp(1j * np.deg2rad(phi_apf))
            sum_before_db = 20.0 * np.log10(np.abs(h_t + h_adj) + 1e-9)
            sum_after_db = 20.0 * np.log10(np.abs(h_t * h_apf + h_adj) + 1e-9)
            delta_db = sum_after_db - sum_before_db
            mean_delta = float(np.mean(delta_db))
            worst_dip = float(np.min(delta_db))
            if mean_delta < -1.5 or worst_dip < -2.5:
                return (
                    f"rejected_crossover_collateral_damage: APF on {target_id} ({fc:.0f} Hz) "
                    f"degrades {target_id} + {adj.channel_id} summation around {adj.crossover_hz:.0f} Hz "
                    f"(mean {mean_delta:+.2f} dB, worst {worst_dip:+.2f} dB)"
                )
        return None

    def _eval_candidate(
        target_id: str,
        order: int,
        fc: float,
        q_val: Optional[float],
        adjusted: np.ndarray,
    ) -> None:
        nonlocal best_rms, best_cfg
        slope, c0 = np.polyfit(grid, adjusted, 1, w=sqrt_w)
        delay_ms = float(slope / 0.36)
        if abs(delay_ms) > 2.5:
            return
        peak_gd_ms = _exact_peak_gd_ms(order, fc, q_val)
        if peak_gd_ms > _max_audible_group_delay_ms(fc):
            return
        cand_after = _wrap_deg(adjusted - (c0 + slope * grid))
        cand_before = _wrap_deg(raw_diff - (c0 + slope * grid))
        rms_true_before = _weighted_rms_deg(cand_before)
        true_before_coh = _weighted_coh(cand_before)
        cand_coh = _weighted_coh(cand_after)
        if cand_coh <= max(base_coherence, true_before_coh) + 0.02:
            return
        rms = _weighted_rms_deg(cand_after)
        if rms >= 75.0 or (rms_true_before - rms) < 5.0:
            return
        collateral_reason = _check_crossover_collateral(target_id, order, fc, q_val)
        if collateral_reason is not None:
            collateral_rejections.append(collateral_reason)
            return
        if rms < best_rms:
            best_rms = rms
            best_cfg = (target_id, order, fc, q_val, round(delay_ms, 3), round(peak_gd_ms, 2), cand_before, cand_after)

    for fc in fc_candidates:
        phi1 = first_order_apf_phase_deg(grid, float(fc))
        for target_id, sign in ((left_channel_id, 1.0), (right_channel_id, -1.0)):
            _eval_candidate(target_id, 1, float(fc), None, raw_diff + sign * phi1)

        for q_val in q_candidates:
            phi2 = second_order_apf_phase_deg(grid, float(fc), q_val)
            for target_id, sign in ((left_channel_id, 1.0), (right_channel_id, -1.0)):
                _eval_candidate(target_id, 2, float(fc), q_val, raw_diff + sign * phi2)

    if best_cfg is None or (rms_before - best_rms) < 5.0:
        rejected_collateral = best_cfg is None and len(collateral_rejections) > 0
        detail = collateral_rejections[0] if rejected_collateral else None
        guidance = (
            f"Bypassed APF ({detail}) — L/R phase alignment cannot improve safely without hurting adjacent crossover summation."
            if rejected_collateral
            else (
                f"No beneficial APF found — bypassed is better (residual L/R phase RMS {rms_before:.1f}° "
                f"after stripping {base_delay_ms:+.2f} ms linear delay; an APF would not cleanly improve L/R coherence or group delay)."
            )
        )
        ceiling_curve = blauert_ceiling_curve_ms(grid)
        return ApfRecommendation(
            pair_key=pair_key,
            target_channel_id=right_channel_id,
            order=1,
            freq_hz=round(float(np.sqrt(lo * hi)), 1),
            q=None,
            rms_phase_error_before_deg=round(rms_before, 1),
            rms_phase_error_after_deg=round(rms_before, 1),
            linear_delay_stripped_ms=base_delay_ms,
            beneficial=False,
            peak_group_delay_ms=0.0,
            rejected_crossover_collateral_damage=rejected_collateral,
            collateral_damage_detail=detail,
            frequencies_hz=np.round(grid, 2).tolist(),
            phase_diff_before_deg=np.round(residual_before, 2).tolist(),
            phase_diff_after_deg=np.round(residual_before, 2).tolist(),
            apf_group_delay_ms=[0.0] * len(grid),
            blauert_ceiling_ms=np.round(ceiling_curve, 3).tolist(),
            guidance=guidance,
        )

    target_id, order, fc_hz, q_opt, stripped_ms, peak_gd_ms, best_before, best_after = best_cfg
    rms_true_before = _weighted_rms_deg(best_before)
    q_text = f", Q={q_opt:.2f}" if q_opt is not None else ""
    gd_curve = compute_apf_group_delay_ms(grid, order, fc_hz, q_opt)
    ceiling_curve = blauert_ceiling_curve_ms(grid)
    return ApfRecommendation(
        pair_key=pair_key,
        target_channel_id=target_id,
        order=order,
        freq_hz=round(fc_hz, 1),
        q=q_opt,
        rms_phase_error_before_deg=round(rms_true_before, 1),
        rms_phase_error_after_deg=round(best_rms, 1),
        linear_delay_stripped_ms=stripped_ms,
        beneficial=True,
        peak_group_delay_ms=peak_gd_ms,
        frequencies_hz=np.round(grid, 2).tolist(),
        phase_diff_before_deg=np.round(best_before, 2).tolist(),
        phase_diff_after_deg=np.round(best_after, 2).tolist(),
        apf_group_delay_ms=np.round(gd_curve, 3).tolist(),
        blauert_ceiling_ms=np.round(ceiling_curve, 3).tolist(),
        guidance=(
            f"Apply {order}{'st' if order == 1 else 'nd'}-order All-Pass Filter on {target_id} at "
            f"{fc_hz:.1f} Hz{q_text} (drops localized L-R phase error from {rms_true_before:.1f}° to {best_rms:.1f}° RMS "
            f"after stripping {stripped_ms:+.2f} ms linear delay; peak group delay +{peak_gd_ms:.2f} ms)."
        ),
    )


def evaluate_sub_midbass_step(
    mode: str,
    crossover_hz: float,
    baseline_delay_ms: float,
    history: list[SubAlignTrial],
) -> SubAlignAdvice:
    """Guide Sub-to-Midbass alignment via Max Summation or Inverted Null within ±1/2 cycle."""
    xo_hz = max(30.0, min(200.0, float(crossover_hz or 80.0)))
    half_cycle_ms = round(500.0 / xo_hz, 2)
    min_delay = round(baseline_delay_ms - half_cycle_ms, 2)
    max_delay = round(baseline_delay_ms + half_cycle_ms, 2)
    want_max = mode != "inverted_null"

    def _format_delay_step_instruction(target_delay: float, delta: float, prefix: str = "") -> str:
        if target_delay < 0.0:
            return (
                f"{prefix}Keep Sub at 0.00 ms and add +{abs(target_delay):.2f} ms to all non-Subwoofer channels "
                f"(relative Sub offset {target_delay:.2f} ms), then press Measure."
            )
        verb = "Increase" if delta >= 0 else "Decrease"
        return f"{prefix}{verb} Sub delay by {abs(delta):.2f} ms (to {target_delay:.2f} ms) and press Measure."

    warnings: list[str] = []
    if not history:
        init_inv = not want_max
        if baseline_delay_ms < 0.0:
            msg = (
                f"Verify Subwoofer polarity is {'Inverted' if init_inv else 'Normal'}, keep Sub at 0.00 ms "
                f"and add +{abs(baseline_delay_ms):.2f} ms to all non-Subwoofer channels, then measure Midbasses + Sub playing together."
            )
        else:
            msg = (
                f"Verify Subwoofer polarity is {'Inverted' if init_inv else 'Normal'} and Sub delay is "
                f"{baseline_delay_ms:.2f} ms (Ruler baseline), then measure Midbasses + Sub playing together."
            )
        return SubAlignAdvice(
            mode=mode,
            crossover_hz=xo_hz,
            baseline_delay_ms=round(baseline_delay_ms, 2),
            min_delay_ms=min_delay,
            max_delay_ms=max_delay,
            half_cycle_ms=half_cycle_ms,
            recommended_delay_ms=round(baseline_delay_ms, 2),
            recommended_inverted=init_inv,
            next_step_delta_ms=0.0,
            converged=False,
            must_flip_polarity_back=False,
            out_of_cycle_guard=False,
            best_delay_ms=round(baseline_delay_ms, 2),
            best_inverted=init_inv,
            best_spl_db=0.0,
            instruction=msg,
            warnings=warnings,
        )

    last = history[-1]
    out_of_cycle = last.delay_ms < (min_delay - 0.05) or last.delay_ms > (max_delay + 0.05)
    if out_of_cycle:
        warnings.append(
            f"Delay {last.delay_ms:.2f} ms strayed outside ±1/2 wavelength Cycle Guard "
            f"[{min_delay:.2f}..{max_delay:.2f} ms around {baseline_delay_ms:.2f} ms] — stay on the same acoustic cycle!"
        )

    scorer = (lambda t: t.crossover_band_spl_db) if want_max else (lambda t: -t.crossover_band_spl_db)
    best = max(history, key=scorer)

    # In Max Summation mode, check Normal vs Inverted polarity at baseline on the first capture
    if want_max and len(history) == 1:
        other_inv = not last.inverted
        delay_note = (
            f"keep Sub at 0.00 ms and +{abs(last.delay_ms):.2f} ms on non-Subwoofer channels"
            if last.delay_ms < 0.0
            else f"keep delay at {last.delay_ms:.2f} ms"
        )
        return SubAlignAdvice(
            mode=mode,
            crossover_hz=xo_hz,
            baseline_delay_ms=round(baseline_delay_ms, 2),
            min_delay_ms=min_delay,
            max_delay_ms=max_delay,
            half_cycle_ms=half_cycle_ms,
            recommended_delay_ms=round(last.delay_ms, 2),
            recommended_inverted=other_inv,
            next_step_delta_ms=0.0,
            converged=False,
            must_flip_polarity_back=False,
            out_of_cycle_guard=out_of_cycle,
            best_delay_ms=round(best.delay_ms, 2),
            best_inverted=best.inverted,
            best_spl_db=round(best.crossover_band_spl_db, 2),
            instruction=(
                f"Polarity check (1/2): Flip Subwoofer polarity to {'INVERTED' if other_inv else 'Normal'} "
                f"({delay_note}) and press Measure to catch any 180° inversion."
            ),
            warnings=warnings,
        )

    # Filter trials for the winning polarity so adaptive step sizing tracks a monotonic curve
    target_pol = best.inverted if (want_max and len(history) >= 2) else last.inverted
    pol_trials = sorted(
        (t for t in history if t.inverted == target_pol),
        key=lambda t: t.delay_ms,
    )

    if len(pol_trials) <= 1:
        anchor = best.delay_ms
        cand_plus = round(min(max_delay, anchor + 2.0), 2)
        cand = cand_plus if cand_plus > anchor + 0.1 else round(max(min_delay, anchor - 2.0), 2)
        delta = round(cand - anchor, 2)
        pol_prefix = (
            f"Keep {'INVERTED' if target_pol else 'Normal'} polarity (stronger summation). "
            if want_max
            else ""
        )
        return SubAlignAdvice(
            mode=mode,
            crossover_hz=xo_hz,
            baseline_delay_ms=round(baseline_delay_ms, 2),
            min_delay_ms=min_delay,
            max_delay_ms=max_delay,
            half_cycle_ms=half_cycle_ms,
            recommended_delay_ms=cand,
            recommended_inverted=target_pol,
            next_step_delta_ms=delta,
            converged=False,
            must_flip_polarity_back=False,
            out_of_cycle_guard=out_of_cycle,
            best_delay_ms=round(best.delay_ms, 2),
            best_inverted=best.inverted,
            best_spl_db=round(best.crossover_band_spl_db, 2),
            instruction=_format_delay_step_instruction(cand, delta, prefix=pol_prefix),
            warnings=warnings,
        )

    # Adaptive bracket / neighbor search across measured delays for target_pol
    best_pol = max(pol_trials, key=scorer)
    b_idx = pol_trials.index(best_pol)
    measured_delays = [t.delay_ms for t in pol_trials]

    # Candidate step sizes shrinking from 2.0 -> 1.0 -> 0.5 -> 0.25 ms
    next_cand: Optional[float] = None
    if b_idx == 0:
        # Best is at left edge — explore further left if inside cycle guard, else probe half-step right
        if best_pol.delay_ms > min_delay + 0.24:
            step = min(2.0, round(best_pol.delay_ms - min_delay, 2))
            next_cand = round(best_pol.delay_ms - step, 2)
        else:
            right_gap = pol_trials[1].delay_ms - best_pol.delay_ms
            if right_gap > 0.35:
                next_cand = round(best_pol.delay_ms + right_gap * 0.5, 2)
    elif b_idx == len(pol_trials) - 1:
        # Best is at right edge — explore further right if inside cycle guard, else probe half-step left
        if best_pol.delay_ms < max_delay - 0.24:
            step = min(2.0, round(max_delay - best_pol.delay_ms, 2))
            next_cand = round(best_pol.delay_ms + step, 2)
        else:
            left_gap = best_pol.delay_ms - pol_trials[-2].delay_ms
            if left_gap > 0.35:
                next_cand = round(best_pol.delay_ms - left_gap * 0.5, 2)
    else:
        left_gap = best_pol.delay_ms - pol_trials[b_idx - 1].delay_ms
        right_gap = pol_trials[b_idx + 1].delay_ms - best_pol.delay_ms
        # Subdivide whichever side has the larger spacing down to 0.25 ms resolution
        if left_gap >= right_gap and left_gap >= 0.45:
            next_cand = round(best_pol.delay_ms - max(0.25, left_gap * 0.5), 2)
        elif right_gap >= 0.45:
            next_cand = round(best_pol.delay_ms + max(0.25, right_gap * 0.5), 2)

    if next_cand is not None and all(abs(next_cand - d) >= 0.15 for d in measured_delays):
        next_cand = round(max(min_delay, min(max_delay, next_cand)), 2)
        delta = round(next_cand - last.delay_ms, 2)
        step_msg = _format_delay_step_instruction(next_cand, delta)
        return SubAlignAdvice(
            mode=mode,
            crossover_hz=xo_hz,
            baseline_delay_ms=round(baseline_delay_ms, 2),
            min_delay_ms=min_delay,
            max_delay_ms=max_delay,
            half_cycle_ms=half_cycle_ms,
            recommended_delay_ms=next_cand,
            recommended_inverted=target_pol,
            next_step_delta_ms=delta,
            converged=False,
            must_flip_polarity_back=False,
            out_of_cycle_guard=out_of_cycle,
            best_delay_ms=round(best_pol.delay_ms, 2),
            best_inverted=best_pol.inverted,
            best_spl_db=round(best_pol.crossover_band_spl_db, 2),
            instruction=(
                f"{step_msg[:-1]} (current best: {best_pol.crossover_band_spl_db:.1f} dB @ {best_pol.delay_ms:.2f} ms)."
            ),
            warnings=warnings,
        )

    # Converged to <= ~0.25 ms optimum!
    must_flip_back = not want_max
    final_inv = not best_pol.inverted if must_flip_back else best_pol.inverted
    if best_pol.delay_ms < 0.0:
        neg_shift_msg = (
            f"Keep Sub at 0.00 ms and add +{abs(best_pol.delay_ms):.2f} ms to all non-Subwoofer channels"
        )
        instr = (
            f"CONVERGED on deepest cancellation notch ({best_pol.crossover_band_spl_db:.1f} dB) at {best_pol.delay_ms:.2f} ms! "
            f"{neg_shift_msg}. MANDATORY FINAL STEP: Flip Subwoofer polarity BACK to Normal and click Apply & Lock below."
            if must_flip_back
            else (
                f"CONVERGED on maximum summation ({best_pol.crossover_band_spl_db:.1f} dB) at "
                f"{best_pol.delay_ms:.2f} ms ({'Inverted' if best_pol.inverted else 'Normal'} polarity) — "
                f"{neg_shift_msg}. Click Apply & Lock below."
            )
        )
    else:
        instr = (
            f"CONVERGED on deepest cancellation notch ({best_pol.crossover_band_spl_db:.1f} dB) at {best_pol.delay_ms:.2f} ms! "
            f"MANDATORY FINAL STEP: Flip Subwoofer polarity BACK to Normal and click Apply & Lock below."
            if must_flip_back
            else (
                f"CONVERGED on maximum summation ({best_pol.crossover_band_spl_db:.1f} dB) at "
                f"{best_pol.delay_ms:.2f} ms ({'Inverted' if best_pol.inverted else 'Normal'} polarity). "
                f"Click Apply & Lock below."
            )
        )
    return SubAlignAdvice(
        mode=mode,
        crossover_hz=xo_hz,
        baseline_delay_ms=round(baseline_delay_ms, 2),
        min_delay_ms=min_delay,
        max_delay_ms=max_delay,
        half_cycle_ms=half_cycle_ms,
        recommended_delay_ms=round(best_pol.delay_ms, 2),
        recommended_inverted=final_inv,
        next_step_delta_ms=round(best_pol.delay_ms - last.delay_ms, 2),
        converged=True,
        must_flip_polarity_back=must_flip_back,
        out_of_cycle_guard=out_of_cycle,
        best_delay_ms=round(best_pol.delay_ms, 2),
        best_inverted=best_pol.inverted,
        best_spl_db=round(best_pol.crossover_band_spl_db, 2),
        instruction=instr,
        warnings=warnings,
    )
