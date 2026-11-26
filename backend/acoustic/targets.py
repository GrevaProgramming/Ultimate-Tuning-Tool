"""Step 6: Bundled car audio house target curves ranked by popularity."""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np


@dataclass(frozen=True, slots=True)
class TargetCurveSpec:
    """A pre-bundled car audio house target curve with popularity rank and sound tag."""

    id: str
    name: str
    rank: int
    sound_tag: str
    description: str
    anchor_freqs_hz: tuple[float, ...]
    anchor_offsets_db: tuple[float, ...]


TARGET_CURVES: tuple[TargetCurveSpec, ...] = (
    TargetCurveSpec(
        id="audiofrog_wehmeyer",
        name="Audiofrog / Andy Wehmeyer",
        rank=1,
        sound_tag="Warm & punchy bass, smooth natural top",
        description=(
            "Industry-favorite car audio curve (+8 dB sub/midbass shelf tapering smoothly into a natural 1 kHz–10 kHz glide). "
            "Sounds full-bodied without listener fatigue."
        ),
        anchor_freqs_hz=(20, 30, 50, 80, 125, 250, 500, 1000, 2000, 4000, 8000, 16000, 20000),
        anchor_offsets_db=(8.0, 8.0, 7.5, 5.5, 3.0, 1.0, 0.2, 0.0, -0.5, -1.2, -2.5, -4.5, -5.5),
    ),
    TargetCurveSpec(
        id="harman_car",
        name="Harman Car Audio Target",
        rank=2,
        sound_tag="Balanced modern bass shelf, crisp detail",
        description=(
            "Controlled +6 dB low-frequency shelf below 100 Hz with a clean, articulate midrange and gently sloped treble."
        ),
        anchor_freqs_hz=(20, 35, 60, 100, 200, 500, 1000, 2500, 5000, 10000, 20000),
        anchor_offsets_db=(6.0, 6.0, 5.2, 3.5, 1.2, 0.2, 0.0, -0.4, -1.0, -2.2, -3.5),
    ),
    TargetCurveSpec(
        id="jazzi",
        name="Jazzi House Curve",
        rank=3,
        sound_tag="Deep sub impact, relaxed upper-midrange",
        description=(
            "Generous sub-bass foundation (+9 dB) paired with a slight 2–4 kHz presence dip to tame harsh cabin reflections."
        ),
        anchor_freqs_hz=(20, 30, 50, 80, 160, 400, 1000, 3000, 6000, 12000, 20000),
        anchor_offsets_db=(9.0, 9.0, 8.0, 5.5, 2.0, 0.4, 0.0, -1.5, -1.2, -2.5, -4.0),
    ),
    TargetCurveSpec(
        id="neutral_studio",
        name="Studio Neutral",
        rank=4,
        sound_tag="Flat analytical reference, minimal tilt",
        description=(
            "Subtle +2.5 dB sub-bass support with near-flat 100 Hz–10 kHz response for critical studio-style monitoring."
        ),
        anchor_freqs_hz=(20, 40, 80, 200, 1000, 4000, 10000, 20000),
        anchor_offsets_db=(2.5, 2.5, 1.5, 0.4, 0.0, -0.3, -1.0, -2.0),
    ),
    TargetCurveSpec(
        id="bright_sq",
        name="Bright & Detailed SQ",
        rank=5,
        sound_tag="Airy highs, tight controlled bass",
        description=(
            "Modest +4 dB bass lift and lifted upper treble for crisp cymbal air and transient snap in damped cabins."
        ),
        anchor_freqs_hz=(20, 40, 80, 200, 1000, 4000, 10000, 16000, 20000),
        anchor_offsets_db=(4.0, 4.0, 2.8, 0.8, 0.0, 0.4, 0.5, -0.2, -1.0),
    ),
)

_CURVES_BY_ID = {c.id: c for c in TARGET_CURVES}


def list_target_curves() -> list[TargetCurveSpec]:
    """Return bundled target curves ordered by popularity rank."""
    return sorted(TARGET_CURVES, key=lambda c: c.rank)


def get_target_curve(curve_id: str) -> TargetCurveSpec:
    if curve_id not in _CURVES_BY_ID:
        raise ValueError(f"Unknown target curve '{curve_id}'.")
    return _CURVES_BY_ID[curve_id]


def evaluate_target_curve(curve_id: str, frequencies_hz: list[float]) -> list[float]:
    """Interpolate relative target curve offsets (dB) on log-frequency axis."""
    spec = get_target_curve(curve_id)
    if not frequencies_hz:
        return []
    log_anchors = np.log10(np.asarray(spec.anchor_freqs_hz, dtype=np.float64))
    offsets = np.asarray(spec.anchor_offsets_db, dtype=np.float64)
    log_q = np.log10(np.clip(np.asarray(frequencies_hz, dtype=np.float64), 10.0, 24000.0))
    return np.interp(log_q, log_anchors, offsets).tolist()
