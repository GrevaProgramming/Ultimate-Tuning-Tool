"""Step 6: Real community car audio house target curves + custom REW .txt import."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Optional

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
        sound_tag="Classic balanced car target",
        description=(
            "Proven +8 dB sub/midbass shelf tapering smoothly through the midrange into a gentle top-end roll-off. "
            "Full-bodied low end without upper-mid fatigue."
        ),
        anchor_freqs_hz=(20, 30, 50, 80, 125, 250, 500, 1000, 2000, 4000, 8000, 16000, 20000),
        anchor_offsets_db=(8.0, 8.0, 7.5, 5.5, 3.0, 1.0, 0.2, 0.0, -0.5, -1.2, -2.5, -4.5, -5.5),
    ),
    TargetCurveSpec(
        id="resonix_accurate",
        name='ResoNix "Accurate"',
        rank=2,
        sound_tag="Modern reference — flat midrange, controlled bass tilt, crisp top-end accuracy",
        description=(
            "Controlled +6 dB sub-bass rise tapering cleanly by ~200 Hz with neutral midrange and accurate, "
            "unveiled upper-treble extension."
        ),
        anchor_freqs_hz=(20, 30, 50, 80, 125, 200, 500, 1000, 2000, 4000, 8000, 16000, 20000),
        anchor_offsets_db=(6.0, 6.0, 5.2, 3.6, 1.8, 0.5, 0.0, 0.0, 0.0, -0.4, -0.9, -1.8, -2.4),
    ),
    TargetCurveSpec(
        id="resonix_laid_back",
        name='ResoNix "Laid Back"',
        rank=3,
        sound_tag="Smoother, warmer top end for long listening sessions",
        description=(
            "Shares the controlled ResoNix low-end tilt (+6.5 dB) with a progressively softer upper-midrange "
            "and treble glide (-4 dB at 16 kHz) for relaxed listening."
        ),
        anchor_freqs_hz=(20, 30, 50, 80, 125, 200, 500, 1000, 2000, 4000, 8000, 16000, 20000),
        anchor_offsets_db=(6.5, 6.5, 5.8, 4.0, 2.0, 0.7, 0.1, 0.0, -0.7, -1.6, -2.8, -4.2, -5.2),
    ),
    TargetCurveSpec(
        id="jazzi_v2",
        name="Jazzi v2",
        rank=4,
        sound_tag="Gentle 3 kHz / treble roll-off to tame harsh car cabins",
        description=(
            "Updated community Jazzi contour: deep +8.5 dB low-end weight paired with a subtle 2.5–4 kHz presence dip "
            "and smooth treble taper to calm reflective glass."
        ),
        anchor_freqs_hz=(20, 30, 50, 80, 125, 250, 500, 1000, 2000, 3150, 6000, 12000, 20000),
        anchor_offsets_db=(8.5, 8.5, 7.6, 5.4, 2.8, 0.9, 0.2, 0.0, -1.0, -1.8, -1.5, -2.8, -4.2),
    ),
    TargetCurveSpec(
        id="harman_car",
        name="Harman Car Audio Target",
        rank=5,
        sound_tag="Research-backed warm bass shelf with smooth downward tilt",
        description=(
            "Derived from Harman listener preference research: controlled +6.2 dB bass shelf below 100 Hz "
            "with a continuous downward slope through the treble."
        ),
        anchor_freqs_hz=(20, 35, 60, 100, 200, 500, 1000, 2500, 5000, 10000, 20000),
        anchor_offsets_db=(6.2, 6.2, 5.3, 3.5, 1.2, 0.2, 0.0, -0.5, -1.2, -2.4, -3.8),
    ),
    TargetCurveSpec(
        id="raw_cat",
        name="RAW-Cat",
        rank=6,
        sound_tag='Heavier sub-bass lift below 40 Hz for a punchy "fun" tune',
        description=(
            "Maintains an articulate midbass/midrange transition while adding an assertive +10.5 dB sub-bass rise "
            "below 40–50 Hz for visceral low-end weight."
        ),
        anchor_freqs_hz=(20, 30, 40, 60, 100, 200, 500, 1000, 2500, 6000, 12000, 20000),
        anchor_offsets_db=(10.5, 10.5, 9.2, 6.5, 3.2, 1.0, 0.2, 0.0, -0.4, -1.0, -2.2, -3.5),
    ),
    TargetCurveSpec(
        id="half_whitledge",
        name="Half-Whitledge",
        rank=7,
        sound_tag="Extra warmth around 200 Hz and deep bass over Audiofrog",
        description=(
            "Blends deep sub impact (+9 dB) with slightly extra upper-bass/lower-midbody warmth (+2.2 dB around 160–250 Hz) "
            "and a smooth natural top-end slope."
        ),
        anchor_freqs_hz=(20, 30, 50, 80, 125, 200, 350, 600, 1000, 2000, 4000, 8000, 16000, 20000),
        anchor_offsets_db=(9.0, 9.0, 8.3, 6.5, 4.2, 2.2, 0.9, 0.3, 0.0, -0.6, -1.3, -2.6, -4.4, -5.4),
    ),
    TargetCurveSpec(
        id="flat_studio",
        name="Flat / Studio Monitor",
        rank=8,
        sound_tag="Neutral 0 dB reference response across 20 Hz – 20 kHz",
        description=(
            "Flat 0.0 dB target contour suited for studio monitors, near-field desk setups, and EQ-only room flattening."
        ),
        anchor_freqs_hz=(20, 50, 100, 250, 500, 1000, 2000, 5000, 10000, 20000),
        anchor_offsets_db=(0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0),
    ),
)

_CURVES_BY_ID = {c.id: c for c in TARGET_CURVES}
_CURVE_ALIASES = {"jazzi": "jazzi_v2"}


def list_target_curves() -> list[TargetCurveSpec]:
    """Return bundled target curves ordered by popularity rank."""
    return sorted(TARGET_CURVES, key=lambda c: c.rank)


def get_target_curve(curve_id: str) -> TargetCurveSpec:
    resolved = _CURVE_ALIASES.get(curve_id, curve_id)
    if resolved not in _CURVES_BY_ID:
        raise ValueError(f"Unknown target curve '{curve_id}'.")
    return _CURVES_BY_ID[resolved]


def parse_rew_house_curve_txt(content: str, name: str = "Custom House Curve") -> TargetCurveSpec:
    """Parse a REW-compatible house curve text file (whitespace/comma-separated 'freq dB' pairs)."""
    points: list[tuple[float, float]] = []
    for raw_line in content.splitlines():
        line = raw_line.strip()
        if not line or line.startswith(("*", "#", ";")):
            continue
        parts = line.replace(",", " ").replace("\t", " ").split()
        if len(parts) < 2:
            continue
        try:
            freq = float(parts[0])
            db = float(parts[1])
        except ValueError:
            continue
        if 5.0 <= freq <= 30000.0 and -40.0 <= db <= 40.0:
            points.append((freq, db))

    if len(points) < 2:
        raise ValueError("House curve file must contain at least 2 valid 'frequency_hz  offset_db' rows.")

    points.sort(key=lambda p: p[0])
    # Deduplicate same frequencies by keeping latest
    dedup: dict[float, float] = {}
    for f, db in points:
        dedup[round(f, 3)] = db
    sorted_pts = sorted(dedup.items(), key=lambda p: p[0])

    return TargetCurveSpec(
        id="custom",
        name=name.strip() or "Custom House Curve",
        rank=99,
        sound_tag="Imported REW house curve (.txt)",
        description=f"User-imported REW house curve ({len(sorted_pts)} anchor points, {sorted_pts[0][0]:.0f}–{sorted_pts[-1][0]:.0f} Hz).",
        anchor_freqs_hz=tuple(p[0] for p in sorted_pts),
        anchor_offsets_db=tuple(p[1] for p in sorted_pts),
    )


def evaluate_target_curve(
    curve_id: str,
    frequencies_hz: list[float],
    custom_curve: Optional[dict[str, Any]] = None,
) -> list[float]:
    """Interpolate relative target curve offsets (dB) on log-frequency axis."""
    if not frequencies_hz:
        return []
    if curve_id == "custom" and custom_curve:
        freqs_arr = custom_curve.get("anchor_freqs_hz") or []
        offs_arr = custom_curve.get("anchor_offsets_db") or []
        if len(freqs_arr) >= 2 and len(freqs_arr) == len(offs_arr):
            log_anchors = np.log10(np.asarray(freqs_arr, dtype=np.float64))
            offsets = np.asarray(offs_arr, dtype=np.float64)
            log_q = np.log10(np.clip(np.asarray(frequencies_hz, dtype=np.float64), 10.0, 24000.0))
            return np.interp(log_q, log_anchors, offsets).tolist()
        raise ValueError("Custom house curve selected, but no valid custom anchor points are saved.")

    spec = get_target_curve(curve_id)
    log_anchors = np.log10(np.asarray(spec.anchor_freqs_hz, dtype=np.float64))
    offsets = np.asarray(spec.anchor_offsets_db, dtype=np.float64)
    log_q = np.log10(np.clip(np.asarray(frequencies_hz, dtype=np.float64), 10.0, 24000.0))
    return np.interp(log_q, log_anchors, offsets).tolist()


def compute_pair_target_curve(
    curve_id: str,
    frequencies_hz: list[float],
    hpf_hz: Optional[float] = None,
    lpf_hz: Optional[float] = None,
    custom_curve: Optional[dict[str, Any]] = None,
) -> list[float]:
    """Compute acoustic target offsets (dB) shaped by 24 dB/oct Linkwitz-Riley HPF/LPF roll-offs."""
    if not frequencies_hz:
        return []
    base = np.asarray(
        evaluate_target_curve(curve_id, frequencies_hz, custom_curve=custom_curve),
        dtype=np.float64,
    )
    freqs = np.maximum(np.asarray(frequencies_hz, dtype=np.float64), 1.0)
    if hpf_hz is not None and float(hpf_hz) > 10.0:
        r_hp = freqs / float(hpf_hz)
        mag_hp = (r_hp**4) / (1.0 + (r_hp**4))
        base = base + 20.0 * np.log10(np.maximum(mag_hp, 1e-9))
    if lpf_hz is not None and float(lpf_hz) > 10.0:
        r_lp = float(lpf_hz) / freqs
        mag_lp = (r_lp**4) / (1.0 + (r_lp**4))
        base = base + 20.0 * np.log10(np.maximum(mag_lp, 1e-9))
    base = np.maximum(-40.0, base)
    return np.round(base, 2).tolist()
