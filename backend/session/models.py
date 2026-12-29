"""Pydantic models for car audio tuning sessions, channels, and trace versioning."""

from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
from typing import Any, Optional
import uuid

from pydantic import BaseModel, Field

from backend.config import DriverSafetyLimits


class DriverType(str, Enum):
    TWEETER = "tweeter"
    MIDRANGE = "midrange"
    MIDBASS = "midbass"
    SUBWOOFER = "subwoofer"
    FULL_RANGE = "full_range"


class SpeakerSide(str, Enum):
    LEFT = "left"
    RIGHT = "right"
    CENTER = "center"
    MONO = "mono"


class DspMode(str, Enum):
    MANUAL = "manual"
    HELIX = "helix"
    MINIDSP = "minidsp"


class TuningMode(str, Enum):
    FRESH = "fresh"
    ITERATE = "iterate"
    EQ_ONLY = "eq_only"


def default_max_peq_bands(dsp_mode: DspMode, tuning_mode: TuningMode) -> int:
    """Default per-channel PEQ band limit based on target processor / workflow mode."""
    if tuning_mode == TuningMode.EQ_ONLY or dsp_mode == DspMode.HELIX:
        return 15
    return 10


class PresetSnapshotRecord(BaseModel):
    """Metadata record for an uploaded hardware DSP preset file stored in the session vault."""

    snapshot_id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    session_id: str
    title: str
    step_tag: str = "manual"
    original_filename: str
    size_bytes: int = 0
    starred: bool = False
    notes: str = ""
    created_at: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())


class TraceStage(str, Enum):
    AMBIENT_BASELINE = "ambient_baseline"
    RAW = "raw"
    NEARFIELD_DISTORTION = "nearfield_distortion"
    LEVEL_MATCH = "level_match"
    LP_TA_PASS1 = "lp_ta_pass1"
    LP_TA_PASS2 = "lp_ta_pass2"
    MMM_EQ = "mmm_eq"
    PHASE = "phase"
    FULL_SYSTEM_VERIFY = "full_system_verify"


STAGE_LABELS: dict[TraceStage, str] = {
    TraceStage.AMBIENT_BASELINE: "Ambient",
    TraceStage.RAW: "Raw",
    TraceStage.NEARFIELD_DISTORTION: "NF_Distortion",
    TraceStage.LEVEL_MATCH: "LevelMatch",
    TraceStage.LP_TA_PASS1: "LP_TA",
    TraceStage.LP_TA_PASS2: "LP_TA",
    TraceStage.MMM_EQ: "MMM",
    TraceStage.PHASE: "Phase",
    TraceStage.FULL_SYSTEM_VERIFY: "FullSystem",
}


class DspChannelState(BaseModel):
    """Current DSP settings applied or recommended for one speaker channel."""

    hpf_hz: Optional[float] = None
    hpf_slope_db: Optional[int] = None
    hpf_type: Optional[str] = None
    lpf_hz: Optional[float] = None
    lpf_slope_db: Optional[int] = None
    lpf_type: Optional[str] = None
    delay_ms: float = 0.0
    gain_db: float = 0.0
    inverted: bool = False


class ChannelConfig(BaseModel):
    """Configuration and safety bounds for a single physical driver channel."""

    id: str
    label: str
    driver_type: DriverType
    side: SpeakerSide
    pair_key: str
    min_safe_hz: float
    distance_cm: Optional[float] = None
    dsp_state: DspChannelState = Field(default_factory=DspChannelState)


class CalibrationFileInfo(BaseModel):
    """Metadata for a loaded microphone calibration file (.txt/.cal)."""

    filename: str
    point_count: int
    min_freq_hz: float
    max_freq_hz: float
    sensitivity_offset_db: Optional[float] = None
    cal_orientation: str = "unknown"  # "0deg" | "90deg" | "unknown"
    raw_content: str = ""
    saved_path: Optional[str] = None
    rew_cal_status: str = "unknown"  # "loaded_in_rew" | "not_loaded_in_rew" | "unknown"
    user_confirmed_loaded_in_rew: Optional[bool] = None


class GainStagingState(BaseModel):
    """Step 0: Signal-chain gain staging checklist."""

    head_unit_method: str = "three_quarter_rule"  # "oscilloscope" | "three_quarter_rule"
    head_unit_max_clean_volume: Optional[str] = None
    head_unit_verified: bool = False
    dsp_verified: bool = False
    amp_method: str = "clip_light"  # "oscilloscope" | "clip_light" | "ear"
    amps_verified: bool = False
    notes: str = ""


class LevelCheckResult(BaseModel):
    """Step 4: Pink-noise center image check outcome for a pair or full system."""

    target_key: str
    signal_type: str
    perception: str  # "centered" | "left" | "right"
    recommended_trim_db: float = 0.0
    guidance: str = ""
    timestamp: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())


class EarCheckResult(BaseModel):
    """Step 5: Listening-position impulse TA vs. ear sanity check."""

    pair_key: str
    impulse_delta_ms: float
    perception: str  # "centered" | "left" | "right"
    strong_disagreement: bool = False
    recommend_level_recheck: bool = False
    guidance: str = ""
    timestamp: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())


class TraceRecord(BaseModel):
    """Metadata index for a stored measurement trace (.npz payload on disk)."""

    trace_id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    session_id: str
    channel_id: str
    stage: TraceStage
    pass_number: int = 1
    label: str
    rew_measurement_id: Optional[str] = None
    trigger_method: str = "mock"
    has_fr: bool = False
    has_impulse: bool = False
    has_distortion: bool = False
    peak_time_ms: Optional[float] = None
    current_hpf_hz: Optional[float] = None
    crossover_thd_pct: Optional[float] = None
    snr_passed: Optional[bool] = None
    snr_margin_db: Optional[float] = None
    snr_warning: Optional[str] = None
    tuning_mode: Optional[str] = None
    created_at: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())


def _safe_floor(driver_type: DriverType, limits: DriverSafetyLimits) -> float:
    return {
        DriverType.TWEETER: limits.tweeter_min_hz,
        DriverType.MIDRANGE: limits.midrange_min_hz,
        DriverType.MIDBASS: limits.midbass_min_hz,
        DriverType.SUBWOOFER: limits.subwoofer_min_hz,
        DriverType.FULL_RANGE: limits.full_range_min_hz,
    }[driver_type]


def build_topology_channels(
    preset: str,
    limits: Optional[DriverSafetyLimits] = None,
) -> list[ChannelConfig]:
    """Build standard car audio driver channels with pre-populated safety floors."""
    safety = limits or DriverSafetyLimits()

    def ch(
        cid: str,
        label: str,
        dtype: DriverType,
        side: SpeakerSide,
        pair_key: str,
    ) -> ChannelConfig:
        return ChannelConfig(
            id=cid,
            label=label,
            driver_type=dtype,
            side=side,
            pair_key=pair_key,
            min_safe_hz=_safe_floor(dtype, safety),
        )

    tweeters = [
        ch("FL_Tweeter", "Front Left Tweeter", DriverType.TWEETER, SpeakerSide.LEFT, "tweeter"),
        ch("FR_Tweeter", "Front Right Tweeter", DriverType.TWEETER, SpeakerSide.RIGHT, "tweeter"),
    ]
    midranges = [
        ch("FL_Midrange", "Front Left Midrange", DriverType.MIDRANGE, SpeakerSide.LEFT, "midrange"),
        ch("FR_Midrange", "Front Right Midrange", DriverType.MIDRANGE, SpeakerSide.RIGHT, "midrange"),
    ]
    midbasses = [
        ch("FL_Midbass", "Front Left Midbass", DriverType.MIDBASS, SpeakerSide.LEFT, "midbass"),
        ch("FR_Midbass", "Front Right Midbass", DriverType.MIDBASS, SpeakerSide.RIGHT, "midbass"),
    ]
    sub = [
        ch("Subwoofer", "Subwoofer", DriverType.SUBWOOFER, SpeakerSide.MONO, "subwoofer"),
    ]
    mains = [
        ch("FL_Main", "Left Main Speaker", DriverType.FULL_RANGE, SpeakerSide.LEFT, "main"),
        ch("FR_Main", "Right Main Speaker", DriverType.FULL_RANGE, SpeakerSide.RIGHT, "main"),
    ]

    if preset == "3way_front_sub":
        return tweeters + midranges + midbasses + sub
    if preset == "2way_front":
        return tweeters + midbasses
    if preset == "stereo_2_0":
        return mains
    if preset == "stereo_2_1":
        return mains + sub
    if preset == "custom":
        return []
    # Default: "2way_front_sub"
    return tweeters + midbasses + sub


class TuningSession(BaseModel):
    """Complete stateful tuning project persisted per vehicle."""

    session_id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    name: str
    vehicle: str = ""
    topology_preset: str = "2way_front_sub"
    dsp_mode: DspMode = DspMode.MANUAL
    tuning_mode: TuningMode = TuningMode.FRESH
    eq_only_submode: str = "fresh"  # "fresh" | "iterate"
    iterate_eq_strategy: str = "bypass"  # "bypass" | "subtract_imported"
    imported_peq_by_channel: dict[str, list[dict[str, Any]]] = Field(default_factory=dict)
    input_device: Optional[str] = None
    output_device: Optional[str] = None
    calibration_file: Optional[CalibrationFileInfo] = None
    current_step: int = 0
    completed_steps: list[int] = Field(default_factory=list)
    dirty_steps: list[int] = Field(default_factory=list)
    gain_staging: GainStagingState = Field(default_factory=GainStagingState)
    channels: list[ChannelConfig] = Field(default_factory=lambda: build_topology_channels("2way_front_sub"))
    ambient_baseline_trace_id: Optional[str] = None
    ambient_noise_floor_db: Optional[float] = None
    timing_ref_channel_id: Optional[str] = None
    mic_clipped_backoff_pairs: dict[str, bool] = Field(default_factory=dict)
    custom_target_curve: Optional[dict[str, Any]] = None
    level_checks: list[LevelCheckResult] = Field(default_factory=list)
    ear_checks: list[EarCheckResult] = Field(default_factory=list)
    selected_target_curve_id: str = "audiofrog_wehmeyer"
    max_boost_db: float = 4.5
    target_level_offset_db: Optional[float] = None
    cut_only: bool = False
    rolloff_protection: bool = True
    protective_hpf_enabled: bool = True
    protective_hpf_hz: Optional[float] = None
    protective_hpf_slope_db: int = 12
    detected_lf_rolloff_by_channel: dict[str, float] = Field(default_factory=dict)
    detected_hf_rolloff_by_channel: dict[str, float] = Field(default_factory=dict)
    protective_hpf_by_channel: dict[str, dict[str, Any]] = Field(default_factory=dict)
    protective_hpf_applied_during_trace_by_channel: dict[str, dict[str, Any]] = Field(default_factory=dict)
    applied_headroom_trim_db: float = 0.0
    max_peq_bands_per_channel: Optional[int] = Field(default=None, ge=1, le=31)
    peq_bands_by_channel: dict[str, list[dict[str, Any]]] = Field(default_factory=dict)
    peq_solved_trace_sig_by_channel: dict[str, str] = Field(default_factory=dict)
    peq_applied_during_trace_by_channel: dict[str, list[dict[str, Any]]] = Field(default_factory=dict)
    change_log: list[dict[str, str]] = Field(default_factory=list)
    apf_recommendations: list[dict[str, Any]] = Field(default_factory=list)
    last_ta_solve_sig: dict[str, str] = Field(default_factory=dict)
    last_phase_solve_sig: Optional[str] = None
    lr_dip_offers_by_pair: dict[str, dict[str, Any]] = Field(default_factory=dict)
    lr_dip_resolution_by_pair: dict[str, dict[str, Any]] = Field(default_factory=dict)
    mode_snapshots: dict[str, dict[str, Any]] = Field(default_factory=dict)
    notes: str = ""
    created_at: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    updated_at: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
