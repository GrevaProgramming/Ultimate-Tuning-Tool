"""Impulse response first-arrival leading-edge onset detection."""

from __future__ import annotations

from typing import Optional

import numpy as np


def detect_first_arrival_ms(
    samples: list[float] | np.ndarray,
    sample_interval_s: float,
    start_time_s: float = 0.0,
) -> tuple[Optional[float], str]:
    """Locate direct first-arrival leading edge (in ms) without locking onto taller late reflections.

    Returns (arrival_ms, arrival_method) where arrival_method is 'first_arrival' or 'global_peak'.
    """
    if samples is None or len(samples) == 0:
        return None, "global_peak"

    arr = np.asarray(samples, dtype=np.float64)
    abs_ir = np.abs(arr)
    if not np.all(np.isfinite(abs_ir)):
        abs_ir = np.where(np.isfinite(abs_ir), abs_ir, 0.0)

    peak_idx = int(np.argmax(abs_ir))
    global_peak = float(abs_ir[peak_idx])
    dt = max(float(sample_interval_s), 1e-9)
    global_ms = (float(start_time_s) + peak_idx * dt) * 1000.0

    if len(arr) < 32 or global_peak <= 1e-9:
        return global_ms, "global_peak"

    # Estimate pre-arrival noise floor from quiet prefix strictly before the global peak
    prefix_end = peak_idx if peak_idx >= 16 else max(8, len(arr) // 10)
    pre_slice = arr[:prefix_end]
    med = float(np.median(pre_slice))
    mad = float(np.median(np.abs(pre_slice - med)))
    sigma = max(1.4826 * mad, global_peak * 1e-4)

    # First local peak that clearly clears noise floor and sits within -12 dB (0.25x) of global peak
    thresh = min(max(6.0 * sigma, global_peak * 0.25), global_peak * 0.99)

    first_peak: Optional[int] = None
    if abs_ir[0] >= thresh and abs_ir[0] >= abs_ir[1]:
        first_peak = 0
    else:
        for i in range(1, len(abs_ir) - 1):
            val = float(abs_ir[i])
            if val >= thresh and val >= float(abs_ir[i - 1]) and val >= float(abs_ir[i + 1]):
                first_peak = i
                break

    if first_peak is None:
        return global_ms, "global_peak"

    # Walk backward to the -12 dB leading onset (bounded to <= 0.5 ms before first_peak)
    first_amp = float(abs_ir[first_peak])
    onset_thresh = first_amp * 0.25
    max_back_samples = max(1, int(round(0.0005 / dt)))
    onset_idx = first_peak
    steps = 0
    while onset_idx > 0 and steps < max_back_samples and float(abs_ir[onset_idx - 1]) >= onset_thresh:
        onset_idx -= 1
        steps += 1

    arrival_ms = (float(start_time_s) + onset_idx * dt) * 1000.0
    return arrival_ms, "first_arrival"
