"""Step 3: Near-field THD distortion floor discovery."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Optional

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
    current_hpf_hz: Optional[float] = None
    action: str = "hold"  # "raise" | "lower" | "hold"
    action_summary: str = ""
    eval_window_hz: Optional[tuple[float, float]] = None
    crossover_thd_pct: Optional[float] = None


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

DRIVER_HARD_HPF_FLOOR_HZ: dict[DriverType, float] = {
    DriverType.TWEETER: 1500.0,
    DriverType.MIDRANGE: 200.0,
    DriverType.MIDBASS: 50.0,
    DriverType.SUBWOOFER: 18.0,
    DriverType.FULL_RANGE: 60.0,
}

CROSSOVER_EVAL_CAP_HZ: dict[DriverType, float] = {
    DriverType.TWEETER: 3500.0,
    DriverType.MIDRANGE: 1200.0,
    DriverType.MIDBASS: 300.0,
    DriverType.SUBWOOFER: 120.0,
    DriverType.FULL_RANGE: 400.0,
}

DEFAULT_STARTING_HPF_HZ: dict[DriverType, float] = {
    DriverType.TWEETER: 2500.0,
    DriverType.MIDRANGE: 300.0,
    DriverType.MIDBASS: 80.0,
    DriverType.SUBWOOFER: 25.0,
    DriverType.FULL_RANGE: 120.0,
}


def compute_nearfield_sweep_start_hz(
    driver_type: DriverType,
    min_safe_hz: float,
    current_hpf_hz: Optional[float] = None,
) -> float:
    """Compute a driver-safe near-field sweep floor (never sweeping 20 Hz into a tweeter)."""
    hard_floor = max(float(min_safe_hz), DRIVER_HARD_HPF_FLOOR_HZ[driver_type])
    safe_driver_floor = max(float(min_safe_hz), round(hard_floor * 0.6))
    if current_hpf_hz is not None and float(current_hpf_hz) > 0.0:
        return round(max(safe_driver_floor, 0.5 * float(current_hpf_hz)), 1)
    return round(safe_driver_floor, 1)


def snap_crossover_frequency(freq_hz: float) -> float:
    """Snap a frequency to clean standard car-DSP intervals."""
    if freq_hz < 60.0:
        return float(round(freq_hz / 2.0) * 2)
    if freq_hz < 250.0:
        return float(round(freq_hz / 5.0) * 5)
    if freq_hz < 1000.0:
        return float(round(freq_hz / 10.0) * 10)
    return float(round(freq_hz / 50.0) * 50)


def detect_forgotten_dsp_hpf_change(
    prev_hpf_hz: Optional[float],
    curr_hpf_hz: Optional[float],
    prev_freqs_hz: list[float],
    prev_mags_db: list[float],
    curr_freqs_hz: list[float],
    curr_mags_db: list[float],
) -> Optional[str]:
    """Flag when user updates Current HPF (Hz) by >= 10% between passes without moving the acoustic skirt."""
    if (
        prev_hpf_hz is None
        or curr_hpf_hz is None
        or prev_hpf_hz <= 0.0
        or curr_hpf_hz <= 0.0
        or not prev_freqs_hz
        or not curr_freqs_hz
    ):
        return None
    if abs(float(curr_hpf_hz) - float(prev_hpf_hz)) / max(float(prev_hpf_hz), 1.0) < 0.10:
        return None

    pf = np.asarray(prev_freqs_hz, dtype=np.float64)
    pm = np.asarray(prev_mags_db, dtype=np.float64)
    cf = np.asarray(curr_freqs_hz, dtype=np.float64)
    cm = np.asarray(curr_mags_db, dtype=np.float64)

    lo_f = min(float(prev_hpf_hz), float(curr_hpf_hz))
    hi_f = max(float(prev_hpf_hz), float(curr_hpf_hz))
    skirt_lo = max(15.0, lo_f * 0.72)
    skirt_hi = max(skirt_lo * 1.25, hi_f * 0.95)
    pb_lo = hi_f * 1.35
    pb_hi = min(16000.0, hi_f * 4.0)

    def _rel_skirt_db(freqs: np.ndarray, mags: np.ndarray) -> Optional[float]:
        valid = np.isfinite(freqs) & np.isfinite(mags)
        smask = valid & (freqs >= skirt_lo) & (freqs <= skirt_hi)
        pmask = valid & (freqs >= pb_lo) & (freqs <= pb_hi)
        if not np.any(smask) or not np.any(pmask):
            return None
        return float(np.median(mags[smask]) - np.median(mags[pmask]))

    prev_rel = _rel_skirt_db(pf, pm)
    curr_rel = _rel_skirt_db(cf, cm)
    if prev_rel is None or curr_rel is None:
        return None

    if abs(curr_rel - prev_rel) < 2.5:
        return (
            "It looks like you forgot to update the HPF in your DSP—please apply the new "
            "crossover frequency in your DSP and re-run."
        )
    return None


def analyze_nearfield_distortion(
    frequencies_hz: list[float],
    thd_percent: list[float],
    driver_type: DriverType,
    min_safe_hz: float,
    mic_clipped_backoff: bool = False,
    current_hpf_hz: Optional[float] = None,
) -> DistortionFloorResult:
    """Scan distortion strictly inside the crossover region to decide raise / lower / hold HPF."""
    margin_mult = 1.35 if mic_clipped_backoff else 1.15
    thresh_mult = 0.75 if mic_clipped_backoff else 1.0
    pb_mult = 2.2 if mic_clipped_backoff else 3.0
    hard_floor = max(float(min_safe_hz), DRIVER_HARD_HPF_FLOOR_HZ[driver_type])
    eff_cur_hpf = (
        max(hard_floor, float(current_hpf_hz))
        if current_hpf_hz is not None and float(current_hpf_hz) > 0.0
        else None
    )

    if not frequencies_hz or not thd_percent or len(frequencies_hz) != len(thd_percent):
        fallback = max(hard_floor, snap_crossover_frequency((eff_cur_hpf or min_safe_hz) * (1.15 if eff_cur_hpf else 1.25)))
        if eff_cur_hpf is not None:
            fallback = eff_cur_hpf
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
            current_hpf_hz=eff_cur_hpf,
            action="hold",
            action_summary=f"Hold HPF: {fallback:,.0f} Hz (distortion curve unavailable)",
            crossover_thd_pct=None,
        )

    freqs = np.asarray(frequencies_hz, dtype=np.float64)
    thd = np.asarray(thd_percent, dtype=np.float64)
    finite = np.isfinite(freqs) & np.isfinite(thd) & (freqs > 0.0)
    freqs = freqs[finite]
    thd = thd[finite]
    if len(freqs) == 0:
        fallback = max(
            hard_floor,
            snap_crossover_frequency((eff_cur_hpf or min_safe_hz) * (1.15 if eff_cur_hpf else 1.25)),
        )
        if eff_cur_hpf is not None:
            fallback = eff_cur_hpf
        return DistortionFloorResult(
            distortion_spike_hz=min_safe_hz,
            recommended_hpf_hz=fallback,
            thd_threshold_pct=round(_DRIVER_THD_THRESHOLD[driver_type] * thresh_mult, 2),
            passband_thd_pct=0.0,
            rationale=(
                "Distortion curve contains no finite points; using conservative safety margin above driver floor"
                + (" (mic-clipping conservative backoff active)." if mic_clipped_backoff else ".")
            ),
            mic_clipped_backoff=mic_clipped_backoff,
            current_hpf_hz=eff_cur_hpf,
            action="hold",
            action_summary=f"Hold HPF: {fallback:,.0f} Hz (distortion curve unavailable)",
            crossover_thd_pct=None,
        )
    order = np.argsort(freqs)
    freqs = freqs[order]
    thd = thd[order]

    threshold = _DRIVER_THD_THRESHOLD[driver_type] * thresh_mult
    passband_min = max(_DRIVER_PASSBAND_MIN[driver_type], min_safe_hz * 1.5)
    passband_mask = (freqs >= passband_min) & (freqs <= min(12000.0, passband_min * 4.0))
    passband_thd = float(np.median(thd[passband_mask])) if np.any(passband_mask) else float(np.median(thd))
    if not np.isfinite(passband_thd):
        passband_thd = 0.0
    effective_thresh = max(threshold, passband_thd * pb_mult)

    if eff_cur_hpf is not None:
        sweep_lo = compute_nearfield_sweep_start_hz(driver_type, min_safe_hz, eff_cur_hpf)
        eval_cap = min(CROSSOVER_EVAL_CAP_HZ[driver_type], max(eff_cur_hpf * 1.75, hard_floor * 1.25))
        if eval_cap <= sweep_lo:
            eval_cap = CROSSOVER_EVAL_CAP_HZ[driver_type]
        search_indices = np.where((freqs >= sweep_lo) & (freqs <= eval_cap))[0]
        finite_win = thd[search_indices]
        finite_win = finite_win[np.isfinite(finite_win)]
        window_peak_thd = round(float(np.max(finite_win)), 2) if len(finite_win) > 0 else round(passband_thd, 2)
        spike_hz: Optional[float] = None
        for idx in reversed(search_indices):
            if np.isfinite(thd[idx]) and thd[idx] >= effective_thresh:
                spike_hz = float(freqs[idx])
                break

        prefix = "Mic-clipping conservative fallback active: " if mic_clipped_backoff else ""
        if spike_hz is not None:
            target = max(
                hard_floor,
                snap_crossover_frequency(max(spike_hz * margin_mult, eff_cur_hpf * 1.15)),
            )
            delta = int(round(target - eff_cur_hpf))
            action_summary = (
                f"Raise HPF: {eff_cur_hpf:,.0f} Hz → {target:,.0f} Hz (+{max(0, delta):,} Hz)"
                if delta > 0
                else f"Hold HPF: {target:,.0f} Hz (crossover distortion near {spike_hz:.0f} Hz)"
            )
            rationale = (
                f"{prefix}Crossover THD ({sweep_lo:.0f}–{eval_cap:.0f} Hz) exceeded {effective_thresh:.1f}% "
                f"at {spike_hz:.0f} Hz (upper-band THD > {eval_cap:.0f} Hz ignored). {action_summary}."
            )
            return DistortionFloorResult(
                distortion_spike_hz=round(spike_hz, 1),
                recommended_hpf_hz=target,
                thd_threshold_pct=round(effective_thresh, 2),
                passband_thd_pct=round(passband_thd, 2),
                rationale=rationale,
                mic_clipped_backoff=mic_clipped_backoff,
                current_hpf_hz=round(eff_cur_hpf, 1),
                action="raise" if target > eff_cur_hpf else "hold",
                action_summary=action_summary,
                eval_window_hz=(round(sweep_lo, 1), round(eval_cap, 1)),
                crossover_thd_pct=window_peak_thd,
            )

        if eff_cur_hpf > hard_floor:
            step = max(250.0, eff_cur_hpf * 0.20) if driver_type == DriverType.TWEETER else max(5.0, eff_cur_hpf * 0.20)
            target = max(hard_floor, snap_crossover_frequency(eff_cur_hpf - step))
            if target >= eff_cur_hpf:
                target = max(hard_floor, snap_crossover_frequency(eff_cur_hpf * 0.85))
            diff = int(round(eff_cur_hpf - target))
            action_summary = (
                f"Lower HPF: {eff_cur_hpf:,.0f} Hz → {target:,.0f} Hz (-{diff:,} Hz)"
                if diff > 0
                else f"Hold HPF: {target:,.0f} Hz"
            )
            rationale = (
                f"{prefix}Crossover region ({sweep_lo:.0f}–{eval_cap:.0f} Hz) stays clean below {effective_thresh:.1f}% "
                f"(upper-band THD > {eval_cap:.0f} Hz ignored). {action_summary}."
            )
            return DistortionFloorResult(
                distortion_spike_hz=round(eff_cur_hpf, 1),
                recommended_hpf_hz=target,
                thd_threshold_pct=round(effective_thresh, 2),
                passband_thd_pct=round(passband_thd, 2),
                rationale=rationale,
                mic_clipped_backoff=mic_clipped_backoff,
                current_hpf_hz=round(eff_cur_hpf, 1),
                action="lower" if target < eff_cur_hpf else "hold",
                action_summary=action_summary,
                eval_window_hz=(round(sweep_lo, 1), round(eval_cap, 1)),
                crossover_thd_pct=window_peak_thd,
            )

        action_summary = f"Hold HPF: {hard_floor:,.0f} Hz (clean at driver safety floor)"
        return DistortionFloorResult(
            distortion_spike_hz=round(hard_floor, 1),
            recommended_hpf_hz=hard_floor,
            thd_threshold_pct=round(effective_thresh, 2),
            passband_thd_pct=round(passband_thd, 2),
            rationale=(
                f"{prefix}Crossover region ({sweep_lo:.0f}–{eval_cap:.0f} Hz) is clean at driver safety floor "
                f"({hard_floor:,.0f} Hz)."
            ),
            mic_clipped_backoff=mic_clipped_backoff,
            current_hpf_hz=round(eff_cur_hpf, 1),
            action="hold",
            action_summary=action_summary,
            eval_window_hz=(round(sweep_lo, 1), round(eval_cap, 1)),
            crossover_thd_pct=window_peak_thd,
        )

    # Walk downward from crossover cap when current_hpf_hz is omitted (backwards-compatible sweep scan)
    eval_cap = min(passband_min, CROSSOVER_EVAL_CAP_HZ[driver_type])
    search_indices = np.where((freqs >= min_safe_hz * 0.7) & (freqs <= eval_cap))[0]
    finite_legacy = thd[search_indices]
    finite_legacy = finite_legacy[np.isfinite(finite_legacy)]
    legacy_peak_thd = round(float(np.max(finite_legacy)), 2) if len(finite_legacy) > 0 else round(passband_thd, 2)

    spike_hz_legacy = min_safe_hz
    for idx in reversed(search_indices):
        if np.isfinite(thd[idx]) and thd[idx] >= effective_thresh:
            spike_hz_legacy = float(freqs[idx])
            break

    recommended = max(min_safe_hz, snap_crossover_frequency(spike_hz_legacy * margin_mult))
    margin_pct = int(round((margin_mult - 1.0) * 100))
    prefix = "Mic-clipping conservative fallback active: " if mic_clipped_backoff else ""
    rationale = (
        f"{prefix}Passband median THD is {passband_thd:.2f}%. THD rises above {effective_thresh:.1f}% "
        f"below {spike_hz_legacy:.1f} Hz; adding a {margin_pct}% excursion margin gives {recommended:.0f} Hz."
    )
    return DistortionFloorResult(
        distortion_spike_hz=round(spike_hz_legacy, 1),
        recommended_hpf_hz=recommended,
        thd_threshold_pct=round(effective_thresh, 2),
        passband_thd_pct=round(passband_thd, 2),
        rationale=rationale,
        mic_clipped_backoff=mic_clipped_backoff,
        action_summary=f"Recommended HPF: {recommended:,.0f} Hz",
        eval_window_hz=(round(min_safe_hz * 0.7, 1), round(eval_cap, 1)),
        crossover_thd_pct=legacy_peak_thd,
    )


def fit_hpf_thd_curve(
    points: list[tuple[float, float]],
    optimal_min_pct: float = 0.3,
    optimal_max_pct: float = 1.5,
) -> dict[str, Any]:
    """Fit non-linear power-law decay THD(f) = a * f^(-b) + c via log-linearized OLS."""
    grouped: dict[float, list[float]] = {}
    for raw_f, raw_thd in points:
        f = float(raw_f)
        thd_v = float(raw_thd)
        if np.isfinite(f) and np.isfinite(thd_v) and f > 0.0 and thd_v >= 0.0:
            grouped.setdefault(round(f, 2), []).append(thd_v)

    if len(grouped) < 2:
        return {
            "fitted": False,
            "a": None,
            "b": None,
            "c": None,
            "curve_points": [],
            "optimal_entry_hz": None,
            "optimal_band_pct": [optimal_min_pct, optimal_max_pct],
        }

    xs = np.asarray(sorted(grouped.keys()), dtype=np.float64)
    ys = np.asarray([float(np.mean(grouped[float(k)])) for k in xs], dtype=np.float64)
    log_x = np.log(xs)
    min_y = float(np.min(ys))
    c_max = min(0.85 * min_y, 0.6)
    candidates = np.linspace(0.0, max(0.0, c_max), 13)

    best_sse = float("inf")
    best_params = (1.0, 1.0, 0.0)
    for c_val in candidates:
        y_adj = np.maximum(ys - c_val, 1e-3)
        log_y = np.log(y_adj)
        slope, intercept = np.polyfit(log_x, log_y, 1)
        b_val = float(max(0.05, -slope))
        a_val = float(np.exp(intercept if slope <= -0.05 else np.mean(log_y + b_val * log_x)))
        pred = a_val * np.power(xs, -b_val) + c_val
        sse = float(np.sum((ys - pred) ** 2))
        if sse < best_sse:
            best_sse = sse
            best_params = (a_val, b_val, float(c_val))

    a_fit, b_fit, c_fit = best_params
    lo_f = max(10.0, float(xs[0]) * 0.72)
    hi_f = min(20000.0, float(xs[-1]) * 1.38)
    grid = np.geomspace(lo_f, max(lo_f * 1.2, hi_f), 36)
    curve_points = [
        {
            "hpf_hz": round(float(fg), 1),
            "thd_pct": round(float(a_fit * (fg ** (-b_fit)) + c_fit), 3),
        }
        for fg in grid
    ]

    optimal_entry_hz: Optional[float] = None
    if c_fit < optimal_max_pct and a_fit > 0.0 and b_fit > 0.0:
        f_entry = ((optimal_max_pct - c_fit) / a_fit) ** (-1.0 / b_fit)
        if np.isfinite(f_entry) and 10.0 <= f_entry <= 20000.0:
            optimal_entry_hz = round(float(f_entry), 1)

    return {
        "fitted": True,
        "a": round(a_fit, 4),
        "b": round(b_fit, 4),
        "c": round(c_fit, 4),
        "curve_points": curve_points,
        "optimal_entry_hz": optimal_entry_hz,
        "optimal_band_pct": [optimal_min_pct, optimal_max_pct],
    }
