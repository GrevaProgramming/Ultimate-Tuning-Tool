"""Steps 4 & 5: Ruler baseline TA, 2-pass impulse TA refinement, and ear-check sanity loop."""

from __future__ import annotations

import numpy as np

from backend.session.models import ChannelConfig, DriverType, EarCheckResult

DEFAULT_SPEED_OF_SOUND_MPS = 343.0


def assess_impulse_clarity(
    samples: list[float],
    sample_rate_hz: float = 48000.0,
) -> tuple[bool, float]:
    """Check whether an impulse response has a sharp direct peak or is blurred by cabin reflections.

    Returns (is_blurred, crest_ratio). Marks blurred if crest ratio < 3.5 or if a secondary
    reflection peak (> 65% of main peak) arrives >= 0.35 ms away within ±4 ms.
    """
    if not samples or len(samples) < 16:
        return False, 0.0

    arr = np.abs(np.asarray(samples, dtype=np.float64))
    peak_idx = int(np.argmax(arr))
    peak_val = float(arr[peak_idx])
    if peak_val <= 1e-9:
        return True, 0.0

    rms = float(np.sqrt(np.mean(arr * arr)))
    crest = peak_val / max(rms, 1e-9)
    if crest < 3.5:
        return True, round(crest, 2)

    sr = max(8000.0, float(sample_rate_hz))
    guard_samples = max(1, int(round(0.00035 * sr)))
    half_window = int(round(0.004 * sr))
    lo = max(0, peak_idx - half_window)
    hi = min(len(arr), peak_idx + half_window + 1)

    side = arr[lo:hi].copy()
    rel_peak = peak_idx - lo
    g_lo = max(0, rel_peak - guard_samples)
    g_hi = min(len(side), rel_peak + guard_samples + 1)
    side[g_lo:g_hi] = 0.0

    secondary_ratio = float(np.max(side)) / peak_val if len(side) > 0 else 0.0
    blurred = secondary_ratio >= 0.65
    return blurred, round(crest, 2)


def compute_ruler_delays(
    distances_cm: dict[str, float],
    channels: list[ChannelConfig],
    speed_of_sound_mps: float = DEFAULT_SPEED_OF_SOUND_MPS,
) -> dict[str, float]:
    """Compute baseline DSP delays (ms) relative to the farthest measured speaker."""
    valid = {
        ch.id: float(distances_cm[ch.id])
        for ch in channels
        if ch.id in distances_cm and distances_cm[ch.id] > 0
    }
    if not valid:
        return {}

    max_dist_cm = max(valid.values())
    delays_ms: dict[str, float] = {}
    for ch_id, dist_cm in valid.items():
        delta_m = (max_dist_cm - dist_cm) / 100.0
        delays_ms[ch_id] = round((delta_m / speed_of_sound_mps) * 1000.0, 2)
    return delays_ms


def compute_impulse_ta_pass(
    channels: list[ChannelConfig],
    measured_peaks_ms: dict[str, float],
    pass_number: int = 1,
) -> tuple[dict[str, float], dict[str, str]]:
    """Refine per-channel DSP delays from REW impulse arrival times (2-pass workflow).

    Each channel's delta delay is added to its current DSP delay so all channels align
    to the latest-arriving (reference) speaker.
    """
    valid = {ch.id: float(measured_peaks_ms[ch.id]) for ch in channels if ch.id in measured_peaks_ms}
    if not valid:
        return {}, {}

    reference_peak_ms = max(valid.values())
    updated_delays: dict[str, float] = {}
    notes: dict[str, str] = {}

    for ch in channels:
        if ch.id not in valid:
            continue
        arrival_ms = valid[ch.id]
        delta_ms = reference_peak_ms - arrival_ms
        new_delay = max(0.0, round(ch.dsp_state.delay_ms + delta_ms, 2))
        updated_delays[ch.id] = new_delay

        caution = ""
        if ch.driver_type == DriverType.MIDBASS:
            caution = " (Note: impulse TA can be less reliable on midbass due to door reflections/group delay.)"
        elif ch.driver_type == DriverType.SUBWOOFER:
            caution = " (Subwoofer impulse peak is broad; verify acoustic alignment in Step 8 phase.)"
        notes[ch.id] = (
            f"Pass {pass_number}: peak at {arrival_ms:.2f} ms (delta +{delta_ms:.2f} ms -> {new_delay:.2f} ms).{caution}"
        )

    return updated_delays, notes


def evaluate_ear_check(
    pair_key: str,
    left_delay_ms: float,
    right_delay_ms: float,
    perception: str,
) -> EarCheckResult:
    """Evaluate listener center-image check against impulse TA and flag level mismatch."""
    delta_ms = round(left_delay_ms - right_delay_ms, 2)
    norm = perception.strip().lower()
    if norm == "centered":
        return EarCheckResult(
            pair_key=pair_key,
            impulse_delta_ms=delta_ms,
            perception="centered",
            strong_disagreement=False,
            recommend_level_recheck=False,
            guidance="Impulse time alignment agrees with your ears. Proceed without touching Phase until Step 8.",
        )

    side_word = "Left" if norm == "left" else "Right"
    return EarCheckResult(
        pair_key=pair_key,
        impulse_delta_ms=delta_ms,
        perception=norm,
        strong_disagreement=True,
        recommend_level_recheck=True,
        guidance=(
            f"Your ears hear '{pair_key}' pulled {side_word} despite impulse TA (L-R delta {delta_ms:+.2f} ms). "
            "An accurate impulse center should closely match your ears — loop back to Step 4 Level Matching "
            "to fix L/R level imbalance before trusting final TA."
        ),
    )
