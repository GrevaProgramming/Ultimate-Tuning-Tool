"""Acoustic analysis and DSP solvers for Steps 2-8."""

from backend.acoustic.crossovers import (
    LowerCrossoverRecommendation,
    UpperCrossoverRecommendation,
    estimate_natural_hf_rolloff_db_per_oct,
    estimate_natural_rolloff_db_per_oct,
    solve_lower_crossover,
    solve_upper_crossover,
)
from backend.acoustic.distortion import DistortionFloorResult, analyze_nearfield_distortion
from backend.acoustic.eq_engine import (
    EqEngineResult,
    NullMaskZone,
    PeqBand,
    ReflectionSpikeMarker,
    run_unsmoothed_eq_engine,
)
from backend.acoustic.phase import (
    ApfRecommendation,
    InterPairPhaseResult,
    IntraPairPhaseResult,
    PhaseAlignmentReport,
    optimize_lr_apf,
    solve_inter_pair_phase,
    solve_intra_pair_phase,
)
from backend.acoustic.safety import SafetyViolationError, validate_sweep_range
from backend.acoustic.targets import (
    TargetCurveSpec,
    evaluate_target_curve,
    get_target_curve,
    list_target_curves,
)
from backend.acoustic.time_align import (
    compute_impulse_ta_pass,
    compute_ruler_delays,
    evaluate_ear_check,
)

__all__ = [
    "ApfRecommendation",
    "DistortionFloorResult",
    "EqEngineResult",
    "InterPairPhaseResult",
    "IntraPairPhaseResult",
    "LowerCrossoverRecommendation",
    "NullMaskZone",
    "PeqBand",
    "PhaseAlignmentReport",
    "ReflectionSpikeMarker",
    "SafetyViolationError",
    "TargetCurveSpec",
    "UpperCrossoverRecommendation",
    "analyze_nearfield_distortion",
    "compute_impulse_ta_pass",
    "compute_ruler_delays",
    "estimate_natural_hf_rolloff_db_per_oct",
    "estimate_natural_rolloff_db_per_oct",
    "evaluate_ear_check",
    "evaluate_target_curve",
    "get_target_curve",
    "list_target_curves",
    "optimize_lr_apf",
    "run_unsmoothed_eq_engine",
    "solve_inter_pair_phase",
    "solve_intra_pair_phase",
    "solve_lower_crossover",
    "solve_upper_crossover",
    "validate_sweep_range",
]
