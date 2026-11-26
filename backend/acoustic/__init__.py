"""Acoustic analysis and DSP solvers for Steps 2-8."""

from backend.acoustic.crossovers import (
    CrossoverPlotData,
    LowerCrossoverRecommendation,
    UpperCrossoverRecommendation,
    build_crossover_plot,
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
    WeakestSpeakerTargetPlan,
    average_fr_traces,
    compute_weakest_speaker_target_shift,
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
from backend.acoustic.safety import SafetyViolationError, validate_pink_noise_hpf, validate_sweep_range
from backend.acoustic.snr import SnrCheckResult, evaluate_snr
from backend.acoustic.targets import (
    TargetCurveSpec,
    evaluate_target_curve,
    get_target_curve,
    list_target_curves,
    parse_rew_house_curve_txt,
)
from backend.acoustic.time_align import (
    assess_impulse_clarity,
    compute_impulse_ta_pass,
    compute_ruler_delays,
    evaluate_ear_check,
)

__all__ = [
    "ApfRecommendation",
    "CrossoverPlotData",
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
    "SnrCheckResult",
    "TargetCurveSpec",
    "UpperCrossoverRecommendation",
    "WeakestSpeakerTargetPlan",
    "analyze_nearfield_distortion",
    "assess_impulse_clarity",
    "average_fr_traces",
    "build_crossover_plot",
    "compute_impulse_ta_pass",
    "compute_ruler_delays",
    "compute_weakest_speaker_target_shift",
    "estimate_natural_hf_rolloff_db_per_oct",
    "estimate_natural_rolloff_db_per_oct",
    "evaluate_ear_check",
    "evaluate_snr",
    "evaluate_target_curve",
    "get_target_curve",
    "list_target_curves",
    "optimize_lr_apf",
    "parse_rew_house_curve_txt",
    "run_unsmoothed_eq_engine",
    "solve_inter_pair_phase",
    "solve_intra_pair_phase",
    "solve_lower_crossover",
    "solve_upper_crossover",
    "validate_pink_noise_hpf",
    "validate_sweep_range",
]
