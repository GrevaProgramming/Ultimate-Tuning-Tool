"""Signal-to-noise ratio (SNR) validation against ambient cabin noise baseline."""

from __future__ import annotations

from typing import Optional

import numpy as np
from pydantic import BaseModel


LOW_SNR_WARNING = (
    "Signal level is too close to the cabin noise floor for a clean SNR. "
    "Please turn volume up and repeat all sweeps so every speaker is measured at the same relative level. "
    "(If your mic picks up normal sound but pink noise is strangely low, uncheck Windows Sound → "
    "Recording → Mic Properties → Advanced → Enable audio enhancements.)"
)


class SnrCheckResult(BaseModel):
    """Comparison of a measurement's in-band SPL against the silent cabin baseline."""

    baseline_available: bool
    passed: bool
    signal_median_db: float
    ambient_median_db: Optional[float] = None
    snr_margin_db: Optional[float] = None
    min_required_margin_db: float = 15.0
    eval_band_hz: tuple[float, float] = (80.0, 12000.0)
    warning: Optional[str] = None


def evaluate_snr(
    signal_freqs_hz: list[float],
    signal_spl_db: list[float],
    ambient_freqs_hz: Optional[list[float]] = None,
    ambient_spl_db: Optional[list[float]] = None,
    band_hz: tuple[float, float] = (80.0, 12000.0),
    min_margin_db: float = 15.0,
    highpass_hz: Optional[float] = None,
    lowpass_hz: Optional[float] = None,
) -> SnrCheckResult:
    """Evaluate median in-band SPL margin over the silent cabin noise floor."""
    sig_f = np.asarray(signal_freqs_hz, dtype=float)
    sig_m = np.asarray(signal_spl_db, dtype=float)
    lo, hi = float(band_hz[0]), float(band_hz[1])
    if highpass_hz is not None and float(highpass_hz) > 0.0:
        lo = max(lo, float(highpass_hz))
    if lowpass_hz is not None and float(lowpass_hz) > 0.0:
        hi = min(hi, float(lowpass_hz))
    if lo >= hi:
        hi = max(lo * 1.5, float(band_hz[1]))
    eval_band = (round(lo, 1), round(hi, 1))

    mask = np.isfinite(sig_f) & np.isfinite(sig_m) & (sig_f >= lo) & (sig_f <= hi)
    if not np.any(mask):
        mask = np.isfinite(sig_f) & np.isfinite(sig_m)
    sig_median = float(np.median(sig_m[mask])) if np.any(mask) else 0.0

    if not ambient_freqs_hz or not ambient_spl_db:
        return SnrCheckResult(
            baseline_available=False,
            passed=True,
            signal_median_db=round(sig_median, 2),
            ambient_median_db=None,
            snr_margin_db=None,
            min_required_margin_db=float(min_margin_db),
            eval_band_hz=eval_band,
            warning=None,
        )

    amb_f = np.asarray(ambient_freqs_hz, dtype=float)
    amb_m = np.asarray(ambient_spl_db, dtype=float)
    valid_amb = np.isfinite(amb_f) & np.isfinite(amb_m)
    if not np.any(valid_amb) or not np.any(mask):
        return SnrCheckResult(
            baseline_available=False,
            passed=True,
            signal_median_db=round(sig_median, 2),
            min_required_margin_db=float(min_margin_db),
            eval_band_hz=eval_band,
        )

    amb_interp = np.interp(sig_f[mask], amb_f[valid_amb], amb_m[valid_amb])
    amb_median = float(np.median(amb_interp))
    # Compare upper quartile of active signal vs median ambient so driver roll-offs don't skew SNR low
    sig_upper_median = float(np.percentile(sig_m[mask], 65))
    margin_db = sig_upper_median - amb_median
    passed = margin_db >= float(min_margin_db)

    return SnrCheckResult(
        baseline_available=True,
        passed=passed,
        signal_median_db=round(sig_upper_median, 2),
        ambient_median_db=round(amb_median, 2),
        snr_margin_db=round(margin_db, 2),
        min_required_margin_db=float(min_margin_db),
        eval_band_hz=eval_band,
        warning=None if passed else LOW_SNR_WARNING,
    )
