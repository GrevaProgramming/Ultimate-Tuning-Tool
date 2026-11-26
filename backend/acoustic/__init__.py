"""Acoustic analysis and DSP solvers for Steps 2-5."""

from backend.acoustic.crossovers import (
    LowerCrossoverRecommendation,
    estimate_natural_rolloff_db_per_oct,
    solve_lower_crossover,
)
from backend.acoustic.distortion import DistortionFloorResult, analyze_nearfield_distortion
from backend.acoustic.safety import SafetyViolationError, validate_sweep_range
from backend.acoustic.time_align import (
    compute_impulse_ta_pass,
    compute_ruler_delays,
    evaluate_ear_check,
)

__all__ = [
    "DistortionFloorResult",
    "LowerCrossoverRecommendation",
    "SafetyViolationError",
    "analyze_nearfield_distortion",
    "compute_impulse_ta_pass",
    "compute_ruler_delays",
    "estimate_natural_rolloff_db_per_oct",
    "evaluate_ear_check",
    "solve_lower_crossover",
    "validate_sweep_range",
]
