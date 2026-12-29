"""Phase 2 FastAPI routes for Steps 0-5, audio I/O, session management, and trace plotting."""

from __future__ import annotations

import asyncio
from contextlib import nullcontext
from dataclasses import asdict
import math
from pathlib import Path
from typing import Any, NoReturn, Optional
import uuid

from fastapi import APIRouter, HTTPException, Request
import httpx
import numpy as np
from pydantic import BaseModel, Field

from backend.acoustic.crossovers import (
    assess_existing_slope_fit,
    build_crossover_plot,
    solve_lower_crossover,
)
from backend.acoustic.distortion import (
    analyze_nearfield_distortion,
    compute_nearfield_sweep_start_hz,
    detect_forgotten_dsp_hpf_change,
)
from backend.acoustic.safety import (
    STARTER_HPF_HZ,
    SafetyViolationError,
    detect_sweep_safety_issues,
    evaluate_sweep_snr_and_headroom,
    validate_pink_noise_hpf,
    validate_sweep_range,
)
from backend.acoustic.snr import SnrCheckResult, evaluate_snr
from backend.acoustic.targets import compute_k_weighted_energy_spl
from backend.acoustic.time_align import (
    assess_impulse_clarity,
    compute_impulse_ta_pass,
    compute_ruler_delays,
    evaluate_ear_check,
)
from backend.audio.devices import (
    apply_calibration_correction,
    audio_devices_changed,
    is_wasapi_exclusive_device,
    list_audio_devices,
    parse_calibration_file,
    should_apply_software_cal,
)
from backend.audio.generator import (
    SignalType,
    TestSignalPlayer,
    get_channel_id_pink_params,
    get_driver_pink_noise_hpf,
)
from backend.audio.monitor import (
    CLIP_THRESHOLD_DBFS,
    MicClipCheckResult,
    MicPeakMonitor,
    MicSelfTestResult,
    evaluate_mic_self_test,
    evaluate_peak_clipping,
    run_mic_self_test,
)
from backend.config import AppConfig
from backend.diagnostics import record_event
from backend.dsp_targets.base import DspInstructionCard
from backend.dsp_targets.manual_dsp import ManualDspAdapter
from backend.paths import get_user_data_dir
from backend.rew_bridge.automation import (
    MmmCoordinator,
    RewBusyError,
    SweepCoordinator,
    SweepTriggerBackend,
)
from backend.rew_bridge.client import RewApiClient, RewOfflineError, is_rew_offline_error
from backend.rew_bridge.mock_rew import create_mock_rew_app
from backend.rew_bridge.models import (
    DistortionData,
    FrequencyResponseData,
    ImpulseResponseData,
    MeasurementBundle,
    MeasurementSummary,
    SweepRequest,
)
from backend.session.models import (
    CalibrationFileInfo,
    ChannelConfig,
    DriverType,
    DspMode,
    EarCheckResult,
    GainStagingState,
    LevelCheckResult,
    SpeakerSide,
    TraceRecord,
    TraceStage,
    TuningMode,
    TuningSession,
    _safe_floor,
    build_topology_channels,
)
from backend.session.dependencies import record_change_and_flag_downstream
from backend.session.store import SessionStore

router = APIRouter(prefix="/api", tags=["phase2"])


class CreateSessionRequest(BaseModel):
    name: str = "My Car Audio Tune"
    vehicle: str = ""
    topology_preset: str = "2way_front_sub"
    dsp_mode: DspMode = DspMode.MANUAL
    tuning_mode: TuningMode = TuningMode.FRESH
    eq_only_submode: str = "fresh"


class UpdateSessionRequest(BaseModel):
    name: Optional[str] = None
    vehicle: Optional[str] = None
    current_step: Optional[int] = None
    completed_steps: Optional[list[int]] = None
    timing_ref_channel_id: Optional[str] = None
    tuning_mode: Optional[TuningMode] = None
    eq_only_submode: Optional[str] = None
    iterate_eq_strategy: Optional[str] = None
    max_peq_bands_per_channel: Optional[int] = Field(default=None, ge=1, le=31)
    target_level_offset_db: Optional[float] = Field(default=None, ge=-15.0, le=15.0)
    cut_only: Optional[bool] = None
    rolloff_protection: Optional[bool] = None
    protective_hpf_enabled: Optional[bool] = None
    protective_hpf_hz: Optional[float] = Field(default=None, ge=20.0, le=500.0)
    protective_hpf_slope_db: Optional[int] = Field(default=None, ge=12, le=24)
    notes: Optional[str] = None


class BaselineDspChannelItem(BaseModel):
    channel_id: str
    hpf_hz: Optional[float] = None
    hpf_slope_db: Optional[int] = None
    hpf_type: Optional[str] = None
    lpf_hz: Optional[float] = None
    lpf_slope_db: Optional[int] = None
    lpf_type: Optional[str] = None
    delay_ms: Optional[float] = None
    gain_db: Optional[float] = None
    inverted: Optional[bool] = None


class BaselineDspUpdateRequest(BaseModel):
    channels: list[BaselineDspChannelItem]
    set_iterate_mode: bool = True


class CalibrationUploadRequest(BaseModel):
    filename: str = "mic.cal"
    content: str


class CalibrationRewStatusRequest(BaseModel):
    user_confirmed_loaded_in_rew: bool


class ChannelDspOverrideRequest(BaseModel):
    hpf_hz: Optional[float] = None
    hpf_slope_db: Optional[int] = None
    hpf_type: Optional[str] = None
    lpf_hz: Optional[float] = None
    lpf_slope_db: Optional[int] = None
    lpf_type: Optional[str] = None
    delay_ms: Optional[float] = None
    gain_db: Optional[float] = None
    inverted: Optional[bool] = None
    clear_hpf: bool = False
    clear_lpf: bool = False


class TopologyUpdateRequest(BaseModel):
    topology_preset: str
    dsp_mode: DspMode = DspMode.MANUAL
    input_device: Optional[str] = None
    output_device: Optional[str] = None
    max_peq_bands_per_channel: Optional[int] = Field(default=None, ge=1, le=31)
    channels: Optional[list[ChannelConfig]] = None


class ChannelMeasureRequest(BaseModel):
    channel_id: str
    start_freq_hz: float
    end_freq_hz: float
    level_dbfs: float = -25.0
    crossovers_active: bool = False
    pass_number: Optional[int] = None
    use_mock: bool = False
    use_acoustic_timing_ref: bool = False
    simulate_clip: bool = False
    simulate_missing_hpf: bool = False
    current_hpf_hz: Optional[float] = None


class AmbientMeasureRequest(BaseModel):
    duration_s: float = 4.0
    averages: int = 16
    use_mock: bool = False


class RawMmmMeasureRequest(BaseModel):
    channel_id: str
    highpass_hz: Optional[float] = None
    start_freq_hz: Optional[float] = None
    end_freq_hz: Optional[float] = None
    duration_s: float = 6.0
    averages: int = 30
    level_dbfs: float = -20.0
    play_pink_noise: bool = True
    crossovers_active: bool = False
    pass_number: Optional[int] = None
    use_mock: bool = False


class MeasureResponse(BaseModel):
    trace: Optional[TraceRecord] = None
    saved: bool = True
    measurement_title: str
    trigger_method: str
    fr_points: int
    peak_time_ms: Optional[float] = None
    snr_check: Optional[SnrCheckResult] = None
    clip_check: Optional[MicClipCheckResult] = None
    impulse_blurred: bool = False
    missing_starter_hpf: bool = False
    wrong_speaker_suspected: bool = False
    safety_warnings: list[str] = Field(default_factory=list)
    sweep_level_warning: Optional[str] = None
    recommended_volume_action: Optional[str] = None  # "turn_up" | "turn_down" | None
    rew_free_manual_rta_required: bool = False
    rew_free_rta_checklist: Optional[str] = None
    nearfield_hpf_guidance: Optional[dict[str, Any]] = None
    forgotten_hpf_warning: Optional[str] = None


class SolveLowerCrossoversRequest(BaseModel):
    channel_ids: Optional[list[str]] = None
    mic_clipped_by_pair: dict[str, bool] = Field(default_factory=dict)
    override_safety_warnings: bool = False


class RecalculateHpfSlopeRequest(BaseModel):
    channel_id: str
    hpf_hz: float


class RecalculateHpfSlopeResponse(BaseModel):
    channel_id: str
    hpf_hz: float
    electrical_slope_db: int
    electrical_type: str
    natural_rolloff_db_per_oct: float
    notes: str


class CrossoverPlotDto(BaseModel):
    frequencies_hz: list[float]
    raw_db: list[float]
    electrical_filter_db: list[float]
    combined_acoustic_db: list[float]
    target_lr24_db: list[float]
    corner_hz: float
    slope_db: int
    kind: str


class PairCrossoverAnalysis(BaseModel):
    pair_key: str
    measured_channel_id: str
    distortion_spike_hz: float
    passband_thd_pct: float
    natural_rolloff_db_per_oct: float
    electrical_hpf_hz: float
    electrical_slope_db: int
    electrical_type: str
    rationale: str
    mic_clipped_backoff: bool = False
    slopes_look_good: bool = False
    status_message: Optional[str] = None
    plot: Optional[CrossoverPlotDto] = None


class SolveLowerCrossoversResponse(BaseModel):
    analyses: list[PairCrossoverAnalysis]
    dsp_card: DspInstructionCard
    session: TuningSession
    warnings: list[str] = Field(default_factory=list)


class RulerTaRequest(BaseModel):
    distances_cm: dict[str, float]
    speed_of_sound_mps: float = 343.0


class RulerTaResponse(BaseModel):
    delays_ms: dict[str, float]
    dsp_card: DspInstructionCard
    session: TuningSession
    warnings: list[str] = Field(default_factory=list)


class SignalStartRequest(BaseModel):
    signal_type: SignalType
    level_dbfs: float = -20.0
    output_device: Optional[int | str] = None
    highpass_hz: Optional[float] = None
    allow_full_scale: bool = False


class ChannelIdPinkRequest(BaseModel):
    channel_id: Optional[str] = None
    pair_key: Optional[str] = None
    level_dbfs: float = -26.0
    dry_run: bool = False


class LevelCheckRequest(BaseModel):
    target_key: str
    signal_type: str = "uncorrelated_pink"
    perception: str  # "centered" | "left" | "right"


class MeasureLevelRequest(BaseModel):
    channel_id: str
    duration_s: float = 4.0
    averages: int = 16
    level_dbfs: float = -20.0
    play_pink_noise: bool = True
    use_mock: bool = False


class MeasureLevelResponse(BaseModel):
    trace: TraceRecord
    channel_id: str
    passband_spl_db: float
    snr_check: Optional[SnrCheckResult] = None


class MicLevelPairTrimDto(BaseModel):
    pair_key: str
    label: str
    left_channel_id: Optional[str] = None
    left_label: Optional[str] = None
    left_spl_db: Optional[float] = None
    right_channel_id: Optional[str] = None
    right_label: Optional[str] = None
    right_spl_db: Optional[float] = None
    cut_channel_id: Optional[str] = None
    cut_channel_label: Optional[str] = None
    cut_db: float = 0.0
    already_balanced: bool = False
    guidance: str


class SolveMicLevelsResponse(BaseModel):
    channel_spl_db: dict[str, float]
    pairs: list[MicLevelPairTrimDto]
    dsp_card: DspInstructionCard
    warnings: list[str] = Field(default_factory=list)
    session: TuningSession


class SolveImpulseTaRequest(BaseModel):
    pass_number: int = 1
    measured_peaks_ms: Optional[dict[str, float]] = None
    include_midbass: bool = True


class SolveImpulseTaResponse(BaseModel):
    pass_number: int
    delays_ms: dict[str, float]
    delay_deltas: dict[str, dict[str, float]] = Field(default_factory=dict)
    dsp_card: DspInstructionCard
    session: TuningSession
    warnings: list[str] = Field(default_factory=list)


class EarCheckRequest(BaseModel):
    pair_key: str
    perception: str  # "centered" | "left" | "right"


def _get_store(request: Request) -> SessionStore:
    store = getattr(request.app.state, "store", None)
    if store is None:
        store = SessionStore()
        request.app.state.store = store
    return store


def _get_player(request: Request) -> TestSignalPlayer:
    player = getattr(request.app.state, "signal_player", None)
    if player is None:
        player = TestSignalPlayer()
        request.app.state.signal_player = player
    return player


def _has_sim_rew(request: Request) -> bool:
    """Return True when a dev-simulator REW transport is attached to app.state."""
    return getattr(request.app.state, "rew_transport", None) is not None


def _make_rew_client(request: Request, timeout: float = 10.0) -> RewApiClient:
    """Build a RewApiClient using the dev-sim ASGI transport if attached, else live HTTP."""
    transport = getattr(request.app.state, "rew_transport", None)
    if transport is not None:
        return RewApiClient(base_url="http://rew.sim", timeout=timeout, transport=transport)
    return RewApiClient(base_url=request.app.state.config.rew_base_url, timeout=timeout)


def _get_uia_trigger(request: Request) -> Optional[SweepTriggerBackend]:
    """Return any custom SweepTriggerBackend attached to app.state (e.g. dev simulator)."""
    return getattr(request.app.state, "rew_uia_trigger", None)


def raise_rew_http_error(exc: BaseException, fallback_prefix: str) -> NoReturn:
    """Convert REW offline errors into structured 503 responses and other errors into 502."""
    if is_rew_offline_error(exc):
        raise RewOfflineError() from exc
    if isinstance(exc, RewBusyError):
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    raise HTTPException(status_code=502, detail=f"{fallback_prefix}: {exc}") from exc


async def _cleanup_rew_measurement(request: Request, measurement_id: Optional[str]) -> bool:
    """Delete temporary measurement from REW strictly after local .npz + SQLite persistence."""
    mid = (measurement_id or "").strip()
    if not mid or mid.startswith("rta_"):
        return False
    try:
        async with _make_rew_client(request, timeout=3.0) as client:
            return await client.delete_measurement(mid)
    except Exception:
        return False


def _require_session(store: SessionStore, session_id: str) -> TuningSession:
    session = store.get_session(session_id)
    if session is None:
        raise HTTPException(status_code=404, detail=f"Session '{session_id}' not found.")
    return session


def _require_channel(session: TuningSession, channel_id: str) -> ChannelConfig:
    for ch in session.channels:
        if ch.id == channel_id:
            return ch
    raise HTTPException(status_code=404, detail=f"Channel '{channel_id}' not found in session.")


class _MockTrigger(SweepTriggerBackend):
    def __init__(self, mock_app: Any, title: str) -> None:
        self.mock_app = mock_app
        self.title = title

    def dismiss_blocking_dialogs(self) -> int:
        return 0

    def trigger_rew_measure(self) -> None:
        self.mock_app.state.add_synthetic_measurement(title=self.title)

    def trigger_rew_rta(self, action: str = "toggle") -> None:
        if action == "start":
            self.mock_app.state.rta_state["running"] = True
            self.mock_app.state.rta_state["has_data"] = True
        elif action == "stop":
            self.mock_app.state.rta_state["running"] = False


def _snr_band_for_channel(
    channel: Optional[ChannelConfig],
    highpass_hz: Optional[float] = None,
    lowpass_hz: Optional[float] = None,
) -> tuple[float, float]:
    if channel is None:
        lo, hi = 80.0, 12000.0
    elif channel.driver_type == DriverType.SUBWOOFER:
        lo, hi = 25.0, 140.0
    elif channel.driver_type == DriverType.MIDBASS:
        lo, hi = 60.0, 600.0
    elif channel.driver_type == DriverType.MIDRANGE:
        lo, hi = 250.0, 4000.0
    elif channel.driver_type == DriverType.TWEETER:
        lo, hi = 1500.0, 14000.0
    else:
        lo, hi = 80.0, 12000.0
    eff_hp = highpass_hz if highpass_hz is not None else (channel.dsp_state.hpf_hz if channel is not None else None)
    eff_lp = lowpass_hz if lowpass_hz is not None else (channel.dsp_state.lpf_hz if channel is not None else None)
    if eff_hp is not None and float(eff_hp) > 0.0:
        lo = max(lo, float(eff_hp))
    if eff_lp is not None and float(eff_lp) > 0.0:
        hi = min(hi, float(eff_lp))
    if lo >= hi:
        hi = max(lo * 1.5, 14000.0)
    return (round(lo, 1), round(hi, 1))


def _suspend_mic_meter(request: Request) -> Any:
    """Return LiveMicMeter.suspended() context manager when initialized on app.state."""
    meter = getattr(request.app.state, "mic_meter", None)
    return meter.suspended() if meter is not None else nullcontext()


def _maybe_apply_software_cal(session: TuningSession, bundle: MeasurementBundle) -> None:
    """Apply mic .cal curve in Python ONLY when confirmed REW did not already apply it."""
    if bundle.frequency_response and should_apply_software_cal(session.calibration_file):
        assert session.calibration_file is not None
        bundle.frequency_response.magnitude_db = apply_calibration_correction(
            bundle.frequency_response.frequencies_hz,
            bundle.frequency_response.magnitude_db,
            session.calibration_file.raw_content,
        )


def _finalize_sweep_snr_and_warnings(
    store: SessionStore,
    session: TuningSession,
    bundle: MeasurementBundle,
    channel: Optional[ChannelConfig],
    safety_warnings: list[str],
    *,
    sweep_result: Any = None,
    input_peak_dbfs: Optional[float] = None,
    input_headroom_db: Optional[float] = None,
    input_clipped: Optional[bool] = None,
    highpass_hz: Optional[float] = None,
    lowpass_hz: Optional[float] = None,
) -> tuple[Optional[SnrCheckResult], list[str], Optional[str], Optional[str]]:
    """Evaluate baseline SNR + standalone IR SNR/peak/headroom + REW warnings on any capture."""
    snr_check = _check_trace_snr(store, session, bundle, channel, highpass_hz=highpass_hz, lowpass_hz=lowpass_hz)
    eff_peak = input_peak_dbfs if input_peak_dbfs is not None else getattr(sweep_result, "input_peak_dbfs", None)
    eff_headroom = input_headroom_db if input_headroom_db is not None else getattr(sweep_result, "input_headroom_db", None)
    eff_clipped = input_clipped if input_clipped is not None else getattr(sweep_result, "input_clipped", None)
    rew_warns = list(getattr(sweep_result, "rew_warnings", []) or [])

    lvl_rep = evaluate_sweep_snr_and_headroom(
        channel_label=channel.label if channel is not None else "System",
        impulse_samples=bundle.impulse_response.samples if bundle.impulse_response else None,
        peak_dbfs=eff_peak,
        headroom_db=eff_headroom,
        clipped=eff_clipped,
        rew_warnings=rew_warns,
    )
    # Keep sweep SNR/headroom alerts strictly on sweep_level_warning so UI renders one banner.
    merged_warnings = list(safety_warnings)

    # For RTA/MMM captures where in-band spectrum vs. silent ambient baseline already passed cleanly
    # and neither an impulse SNR failure nor REW warning fired, do not let an uncalibrated quiet-dBFS
    # peak reading override the verified passband SNR.
    verified_rta_baseline_pass = (
        snr_check is not None
        and snr_check.baseline_available
        and snr_check.passed
        and bundle.impulse_response is None
        and lvl_rep.ir_snr_db is None
        and not rew_warns
    )
    suppress_peak_only_low_snr = verified_rta_baseline_pass and lvl_rep.low_snr and not lvl_rep.low_headroom_or_clipped

    if snr_check is None and (lvl_rep.low_snr or lvl_rep.ir_snr_db is not None):
        band = _snr_band_for_channel(channel, highpass_hz=highpass_hz, lowpass_hz=lowpass_hz)
        snr_check = SnrCheckResult(
            baseline_available=False,
            passed=not lvl_rep.low_snr,
            signal_median_db=0.0,
            ambient_median_db=None,
            snr_margin_db=lvl_rep.ir_snr_db,
            min_required_margin_db=25.0,
            eval_band_hz=band,
            warning=lvl_rep.warnings[0] if lvl_rep.low_snr and lvl_rep.warnings else None,
        )
    elif snr_check is not None and lvl_rep.low_snr and snr_check.passed and not suppress_peak_only_low_snr:
        snr_check.passed = False
        if not snr_check.warning and lvl_rep.warnings:
            snr_check.warning = lvl_rep.warnings[0]

    if lvl_rep.warnings and not suppress_peak_only_low_snr:
        sweep_warn = lvl_rep.warnings[0]
        vol_action = lvl_rep.recommended_action
    elif snr_check is not None and not snr_check.passed and snr_check.warning:
        sweep_warn = snr_check.warning
        vol_action = "turn_up"
    else:
        sweep_warn = None
        vol_action = None
    return snr_check, merged_warnings, sweep_warn, vol_action


_NORMAL_ONLY_STAGES = frozenset({
    TraceStage.RAW,
    TraceStage.NEARFIELD_DISTORTION,
    TraceStage.LEVEL_MATCH,
    TraceStage.LP_TA_PASS1,
    TraceStage.LP_TA_PASS2,
    TraceStage.PHASE,
})


def _filter_traces_for_mode(session: TuningSession, traces: list[TraceRecord]) -> list[TraceRecord]:
    """Keep traces isolated between Normal (fresh/iterate) and EQ Only workflows."""
    if session.tuning_mode == TuningMode.EQ_ONLY:
        allowed_ids = {c.id for c in session.channels} | {"cabin_ambient", "ambient", "full_system"}
        filtered: list[TraceRecord] = []
        for t in traces:
            t_mode = getattr(t, "tuning_mode", None)
            if t_mode in ("fresh", "iterate"):
                continue
            if t_mode is None and (t.stage in _NORMAL_ONLY_STAGES or t.channel_id not in allowed_ids):
                continue
            filtered.append(t)
        return filtered
    active_ids = {c.id for c in session.channels}
    return [
        t
        for t in traces
        if getattr(t, "tuning_mode", None) != "eq_only"
        and not (t.channel_id in ("FL_Main", "FR_Main") and t.channel_id not in active_ids)
    ]


def _maybe_mark_step2_complete(store: SessionStore, session: TuningSession) -> None:
    """Mark Step 2 done once the ambient baseline and all active channels have raw captures."""
    if not session.ambient_baseline_trace_id or not session.channels:
        return
    raw_traces = _filter_traces_for_mode(
        session,
        store.list_traces(session.session_id, stage=TraceStage.RAW),
    )
    raw_ch_ids = {t.channel_id for t in raw_traces}
    if all(ch.id in raw_ch_ids for ch in session.channels):
        if 2 not in session.completed_steps:
            session.completed_steps.append(2)
        if 2 in session.dirty_steps:
            session.dirty_steps = [s for s in session.dirty_steps if s != 2]


def _load_ambient_arrays(store: Any, session: TuningSession) -> tuple[Optional[list[float]], Optional[list[float]]]:
    """Load saved cabin ambient baseline frequency & SPL arrays if present."""
    if not session.ambient_baseline_trace_id:
        return None, None
    try:
        amb = store.load_trace_arrays(session.ambient_baseline_trace_id)
    except Exception:
        return None, None
    if "fr_freqs" not in amb or "fr_mag" not in amb:
        return None, None
    return amb["fr_freqs"].tolist(), amb["fr_mag"].tolist()


def _check_trace_snr(
    store: SessionStore,
    session: TuningSession,
    bundle: MeasurementBundle,
    channel: Optional[ChannelConfig] = None,
    *,
    highpass_hz: Optional[float] = None,
    lowpass_hz: Optional[float] = None,
) -> Optional[SnrCheckResult]:
    """Check measurement FR against silent-cabin ambient baseline if available."""
    if not session.ambient_baseline_trace_id or not bundle.frequency_response:
        return None
    try:
        amb = store.load_trace_arrays(session.ambient_baseline_trace_id)
    except Exception:
        return None
    if "fr_freqs" not in amb or "fr_mag" not in amb:
        return None
    eff_hp = highpass_hz if highpass_hz is not None else (channel.dsp_state.hpf_hz if channel is not None else None)
    eff_lp = lowpass_hz if lowpass_hz is not None else (channel.dsp_state.lpf_hz if channel is not None else None)
    return evaluate_snr(
        signal_freqs_hz=bundle.frequency_response.frequencies_hz,
        signal_spl_db=bundle.frequency_response.magnitude_db,
        ambient_freqs_hz=amb["fr_freqs"].tolist(),
        ambient_spl_db=amb["fr_mag"].tolist(),
        band_hz=_snr_band_for_channel(channel, highpass_hz=eff_hp, lowpass_hz=eff_lp),
        highpass_hz=eff_hp,
        lowpass_hz=eff_lp,
    )


def _synthesize_ambient_mock_bundle(label: str) -> MeasurementBundle:
    """Create a realistic silent cabin noise floor spectrum (low-end cabin rumble sloping down)."""
    freqs = 20.0 * np.power(2.0, np.arange(480, dtype=np.float64) / 48.0)
    rng = np.random.default_rng(101)
    # Typical idle car cabin noise floor: ~40 dB @ 30 Hz dropping to ~24 dB @ 10 kHz
    noise_db = 38.0 - 4.2 * np.log2(np.maximum(freqs / 40.0, 0.5)) + rng.normal(0.0, 0.8, size=len(freqs))
    return MeasurementBundle(
        summary=MeasurementSummary(id=str(uuid.uuid4()), title=label),
        frequency_response=FrequencyResponseData(
            frequencies_hz=np.round(freqs, 2).tolist(),
            magnitude_db=np.round(noise_db, 2).tolist(),
            phase_deg=[0.0] * len(freqs),
            start_freq_hz=20.0,
            ppo=48,
            smoothing="None",
            unit="SPL",
        ),
    )


def _synthesize_driver_mock_bundle(
    channel: ChannelConfig,
    label: str,
    pass_number: int = 1,
) -> MeasurementBundle:
    """Create driver-realistic synthetic measurements for offline/demo runs."""
    ppo = 48
    start_freq = 20.0
    point_count = 480
    freqs = start_freq * np.power(2.0, np.arange(point_count, dtype=np.float64) / float(ppo))

    if channel.driver_type == DriverType.TWEETER:
        f_lo, f_hi, peak_ms = 1400.0, 19500.0, 2.10
    elif channel.driver_type == DriverType.MIDRANGE:
        f_lo, f_hi, peak_ms = 240.0, 6500.0, 2.65
    elif channel.driver_type == DriverType.SUBWOOFER:
        f_lo, f_hi, peak_ms = 26.0, 140.0, 5.80
    else:
        f_lo, f_hi, peak_ms = 68.0, 3400.0, 3.20

    # Left/right slight arrival difference so Impulse TA produces realistic alignment
    if channel.side == SpeakerSide.LEFT:
        peak_ms -= 0.35
    elif channel.side == SpeakerSide.RIGHT:
        peak_ms += 0.20

    if pass_number >= 2 and channel.dsp_state.delay_ms > 0:
        peak_ms = 3.55 + (0.04 if channel.side == SpeakerSide.LEFT else -0.02)

    lf_rolloff = -12.0 * np.maximum(0.0, np.log2(f_lo / np.maximum(freqs, 10.0)))
    hf_rolloff = -12.0 * np.maximum(0.0, np.log2(np.maximum(freqs, 10.0) / f_hi))
    null_dip = -13.0 * np.exp(-0.5 * ((freqs - max(f_lo * 2.2, 185.0)) / max(f_lo * 0.06, 5.5)) ** 2)
    spike_peak = 8.0 * np.exp(-0.5 * ((freqs - min(f_hi * 0.45, 620.0)) / 18.0) ** 2)

    mags = (80.0 + lf_rolloff + hf_rolloff + null_dip + spike_peak).tolist()
    phases = (-180.0 * np.sin(np.log2(freqs / 100.0) * 1.4)).tolist()

    sr = 48000
    n_samples = 2048
    peak_idx = int((peak_ms / 1000.0) * sr)
    t_rel = np.arange(n_samples) - peak_idx
    impulse = np.where(
        t_rel >= 0,
        95.0 * np.exp(-t_rel / 18.0) * np.cos(t_rel * 0.45),
        0.05 * np.sin(t_rel),
    ).tolist()

    dist_freqs: list[float] = []
    thd_pct: list[float] = []
    fund_db: list[float] = []
    for k in range(110):
        f = 20.0 * (2.0 ** (k / 12.0))
        if f > 20000.0:
            break
        dist_freqs.append(round(f, 2))
        thd = 0.35 + (14.0 / (1.0 + (f / f_lo) ** 4))
        thd_pct.append(round(thd, 3))
        fund_db.append(round(80.0 - max(0.0, f_lo - f) * 0.15, 2))

    return MeasurementBundle(
        summary=MeasurementSummary(id=str(uuid.uuid4()), title=label),
        frequency_response=FrequencyResponseData(
            frequencies_hz=freqs.tolist(),
            magnitude_db=mags,
            phase_deg=phases,
            start_freq_hz=start_freq,
            ppo=ppo,
            smoothing="None",
            unit="SPL",
        ),
        impulse_response=ImpulseResponseData(
            samples=impulse,
            sample_interval_s=1.0 / sr,
            start_time_s=0.0,
            sample_rate_hz=sr,
            peak_time_ms=peak_ms,
            unit="percent",
        ),
        distortion=DistortionData(
            frequencies_hz=dist_freqs,
            fundamental_db=fund_db,
            thd_percent=thd_pct,
            headers=["Frequency", "Fundamental (dB)", "THD (%)"],
        ),
    )


async def _capture_channel_measurement(
    request: Request,
    session: TuningSession,
    channel: ChannelConfig,
    stage: TraceStage,
    req: ChannelMeasureRequest,
) -> MeasureResponse:
    store = _get_store(request)
    try:
        validate_sweep_range(
            channel=channel,
            start_freq_hz=req.start_freq_hz,
            end_freq_hz=req.end_freq_hz,
            crossovers_active=req.crossovers_active,
        )
    except SafetyViolationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    pass_num = req.pass_number
    if pass_num is None:
        if stage == TraceStage.LP_TA_PASS2:
            pass_num = 2
        elif stage == TraceStage.LP_TA_PASS1:
            pass_num = 1
        else:
            pass_num = store.next_pass_number(session.session_id, channel.id, stage)

    eff_start_hz = float(req.start_freq_hz)
    prev_nf_trace: Optional[TraceRecord] = None
    if stage == TraceStage.NEARFIELD_DISTORTION:
        eff_start_hz = max(
            eff_start_hz,
            compute_nearfield_sweep_start_hz(channel.driver_type, channel.min_safe_hz, req.current_hpf_hz),
        )
        prior_nf = [
            t
            for t in store.list_traces(session.session_id, channel_id=channel.id, stage=TraceStage.NEARFIELD_DISTORTION)
            if t.current_hpf_hz is not None
        ]
        if prior_nf:
            prev_nf_trace = prior_nf[-1]

    trace_label = store.format_trace_label(channel.id, stage, pass_num)

    clip_check: Optional[MicClipCheckResult] = None
    sweep_res: Any = None
    eff_peak: Optional[float] = None
    eff_headroom: Optional[float] = None
    eff_clipped: Optional[bool] = None
    if req.use_mock:
        mock_app = create_mock_rew_app(pro_licensed=False)
        transport = httpx.ASGITransport(app=mock_app)
        async with RewApiClient(base_url="http://rew.mock", transport=transport) as client:
            coord = SweepCoordinator(
                client=client,
                config=request.app.state.config,
                uia_trigger=_MockTrigger(mock_app, title=trace_label),
                poll_interval_s=0.01,
            )
            result, _ = await coord.capture_sweep(
                SweepRequest(
                    label=trace_label,
                    start_freq_hz=eff_start_hz,
                    end_freq_hz=req.end_freq_hz,
                    level_dbfs=req.level_dbfs,
                    use_acoustic_timing_ref=req.use_acoustic_timing_ref,
                )
            )
        sweep_res = result
        bundle = _synthesize_driver_mock_bundle(channel, trace_label, pass_number=pass_num)
        if (
            stage == TraceStage.NEARFIELD_DISTORTION
            and not req.simulate_missing_hpf
            and bundle.frequency_response is not None
        ):
            starter_hz = float(req.current_hpf_hz) if req.current_hpf_hz else STARTER_HPF_HZ.get(channel.driver_type, 80.0)
            f_arr = np.asarray(bundle.frequency_response.frequencies_hz, dtype=np.float64)
            m_arr = np.asarray(bundle.frequency_response.magnitude_db, dtype=np.float64)
            ratio = np.maximum(f_arr, 1.0) / starter_hz
            lr4 = (ratio**4) / (1.0 + (ratio**4))
            m_arr = m_arr + np.maximum(-36.0, 20.0 * np.log10(np.maximum(lr4, 1e-6)))
            bundle.frequency_response.magnitude_db = np.round(m_arr, 2).tolist()
        trigger_method = result.trigger_method
        if stage == TraceStage.NEARFIELD_DISTORTION:
            clip_check = evaluate_peak_clipping(-0.1 if req.simulate_clip else -6.5, monitored=True)
    else:
        with _suspend_mic_meter(request):
            has_sim = _has_sim_rew(request)
            skip_local_monitor = has_sim or is_wasapi_exclusive_device(session.input_device)
            monitor = (
                MicPeakMonitor(input_device=session.input_device)
                if (stage == TraceStage.NEARFIELD_DISTORTION and not skip_local_monitor)
                else None
            )
            if monitor is not None:
                monitor.start()
            try:
                async with _make_rew_client(request) as client:
                    coord = SweepCoordinator(
                        client=client,
                        config=request.app.state.config,
                        uia_trigger=_get_uia_trigger(request),
                        poll_interval_s=0.02 if has_sim else 0.25,
                    )
                    result, bundle = await coord.capture_sweep(
                        SweepRequest(
                            label=trace_label,
                            start_freq_hz=eff_start_hz,
                            end_freq_hz=req.end_freq_hz,
                            level_dbfs=req.level_dbfs,
                            use_acoustic_timing_ref=req.use_acoustic_timing_ref,
                        )
                    )
                sweep_res = result
                eff_peak = result.input_peak_dbfs
                eff_headroom = result.input_headroom_db
                eff_clipped = result.input_clipped
                trigger_method = result.trigger_method
            except Exception as exc:
                if monitor is not None:
                    monitor.stop()
                raise_rew_http_error(exc, "REW capture failed")
            if monitor is not None:
                monitor.stop()
                local_clip_check = monitor.result()
            else:
                local_clip_check = None

        if stage == TraceStage.NEARFIELD_DISTORTION:
            if req.simulate_clip:
                clip_check = evaluate_peak_clipping(-0.1, monitored=True)
            else:
                if eff_clipped is True:
                    clip_check = evaluate_peak_clipping(0.0, monitored=True)
                elif isinstance(eff_headroom, (int, float)):
                    clip_check = evaluate_peak_clipping(-float(eff_headroom), monitored=True)
                elif isinstance(eff_peak, (int, float)):
                    clip_check = evaluate_peak_clipping(float(eff_peak), monitored=True)
                elif local_clip_check is not None:
                    clip_check = local_clip_check
                elif has_sim:
                    clip_check = evaluate_peak_clipping(-6.5, monitored=True)
                else:
                    clip_check = evaluate_peak_clipping(
                        None,
                        monitored=False,
                        warning=(
                            "Skipped concurrent local mic monitor to avoid WASAPI Exclusive collision — "
                            "confirm REW showed no input clipping."
                        ),
                    )

    # Automatic rejection + backoff persistence if near-field sweep clipped the microphone
    if stage == TraceStage.NEARFIELD_DISTORTION and clip_check is not None and clip_check.clipped:
        session.mic_clipped_backoff_pairs[channel.pair_key] = True
        store.save_session(session)
        record_event(
            "measure",
            "nearfield_clipped",
            {
                "session_id": session.session_id,
                "channel_id": channel.id,
                "peak_dbfs": clip_check.peak_dbfs,
            },
            level="WARN",
        )
        return MeasureResponse(
            trace=None,
            saved=False,
            measurement_title=bundle.summary.title or trace_label,
            trigger_method=trigger_method,
            fr_points=0,
            peak_time_ms=None,
            snr_check=None,
            clip_check=clip_check,
            impulse_blurred=False,
        )

    _maybe_apply_software_cal(session, bundle)
    trace = store.save_trace(
        session_id=session.session_id,
        channel_id=channel.id,
        stage=stage,
        bundle=bundle,
        trigger_method=trigger_method,
        pass_number=pass_num,
        current_hpf_hz=req.current_hpf_hz if stage == TraceStage.NEARFIELD_DISTORTION else None,
    )
    if not req.use_mock:
        await _cleanup_rew_measurement(request, trace.rew_measurement_id)
    safety_rep = (
        detect_sweep_safety_issues(
            channel=channel,
            frequencies_hz=bundle.frequency_response.frequencies_hz,
            magnitude_db=bundle.frequency_response.magnitude_db,
            thd_freqs_hz=bundle.distortion.frequencies_hz if bundle.distortion else None,
            thd_percent=bundle.distortion.thd_percent if bundle.distortion else None,
            check_starter_hpf=(stage == TraceStage.NEARFIELD_DISTORTION),
            ambient_noise_floor_db=session.ambient_noise_floor_db,
        )
        if bundle.frequency_response is not None
        else None
    )
    snr_check, merged_warnings, sweep_warn, vol_action = _finalize_sweep_snr_and_warnings(
        store,
        session,
        bundle,
        channel,
        list(safety_rep.warnings) if safety_rep else [],
        sweep_result=None if req.use_mock else sweep_res,
        input_peak_dbfs=eff_peak,
        input_headroom_db=eff_headroom,
        input_clipped=eff_clipped,
        highpass_hz=req.current_hpf_hz if stage == TraceStage.NEARFIELD_DISTORTION else None,
    )
    nf_guidance: Optional[dict[str, Any]] = None
    forgotten_warn: Optional[str] = None
    nf_thd_pct: Optional[float] = None
    if stage == TraceStage.NEARFIELD_DISTORTION:
        mic_clipped_pair = bool(session.mic_clipped_backoff_pairs.get(channel.pair_key, False))
        dist_res = analyze_nearfield_distortion(
            frequencies_hz=bundle.distortion.frequencies_hz if bundle.distortion else [],
            thd_percent=bundle.distortion.thd_percent if bundle.distortion else [],
            driver_type=channel.driver_type,
            min_safe_hz=channel.min_safe_hz,
            mic_clipped_backoff=mic_clipped_pair,
            current_hpf_hz=req.current_hpf_hz,
        )
        nf_thd_pct = dist_res.crossover_thd_pct
        raw_traces = store.list_traces(session.session_id, channel_id=channel.id, stage=TraceStage.RAW)
        raw_f: list[float] = []
        raw_m: list[float] = []
        if raw_traces:
            try:
                raw_arrs = store.load_trace_arrays(raw_traces[-1].trace_id)
                raw_f = raw_arrs.get("fr_freqs", np.array([])).tolist()
                raw_m = raw_arrs.get("fr_mag", np.array([])).tolist()
            except Exception:
                pass
        amb_freqs, amb_mag = _load_ambient_arrays(store, session)
        slope_rec = solve_lower_crossover(
            channel=channel,
            raw_frequencies_hz=raw_f,
            raw_magnitude_db=raw_m,
            target_hpf_hz=dist_res.recommended_hpf_hz,
            ambient_freqs_hz=amb_freqs,
            ambient_mag_db=amb_mag,
        )
        nf_guidance = {
            "current_hpf_hz": dist_res.current_hpf_hz,
            "recommended_hpf_hz": dist_res.recommended_hpf_hz,
            "action": dist_res.action,
            "action_summary": dist_res.action_summary,
            "distortion_spike_hz": dist_res.distortion_spike_hz,
            "crossover_thd_pct": dist_res.crossover_thd_pct,
            "eval_window_hz": list(dist_res.eval_window_hz) if dist_res.eval_window_hz else None,
            "recommended_slope_db": slope_rec.electrical_slope_db,
            "recommended_filter_type": slope_rec.electrical_type,
            "natural_rolloff_db_per_oct": slope_rec.natural_rolloff_db_per_oct,
            "rationale": dist_res.rationale,
        }
        if prev_nf_trace is not None and req.current_hpf_hz is not None and bundle.frequency_response is not None:
            try:
                prev_arrs = store.load_trace_arrays(prev_nf_trace.trace_id)
                if "fr_freqs" in prev_arrs and "fr_mag" in prev_arrs:
                    forgotten_warn = detect_forgotten_dsp_hpf_change(
                        prev_nf_trace.current_hpf_hz,
                        req.current_hpf_hz,
                        prev_arrs["fr_freqs"].tolist(),
                        prev_arrs["fr_mag"].tolist(),
                        bundle.frequency_response.frequencies_hz,
                        bundle.frequency_response.magnitude_db,
                    )
                    if forgotten_warn:
                        merged_warnings.insert(0, forgotten_warn)
            except Exception:
                pass

    if snr_check is not None or sweep_warn or nf_thd_pct is not None:
        trace = (
            store.update_trace_metadata(
                trace.trace_id,
                current_hpf_hz=req.current_hpf_hz if stage == TraceStage.NEARFIELD_DISTORTION else None,
                crossover_thd_pct=nf_thd_pct,
                snr_passed=(
                    snr_check.passed if snr_check is not None else (False if sweep_warn else trace.snr_passed)
                ),
                snr_margin_db=snr_check.snr_margin_db if snr_check is not None else trace.snr_margin_db,
                snr_warning=sweep_warn or (snr_check.warning if snr_check is not None else trace.snr_warning),
            )
            or trace
        )

    blurred = False
    if bundle.impulse_response and bundle.impulse_response.samples:
        blurred, _ = assess_impulse_clarity(
            bundle.impulse_response.samples,
            bundle.impulse_response.sample_rate_hz or 48000.0,
        )
    record_event(
        "measure",
        f"capture_{stage.value}",
        {
            "session_id": session.session_id,
            "channel_id": channel.id,
            "pass_number": pass_num,
            "trigger_method": trigger_method,
            "peak_time_ms": trace.peak_time_ms,
            "impulse_blurred": blurred,
            "missing_starter_hpf": safety_rep.missing_starter_hpf if safety_rep else False,
            "wrong_speaker_suspected": safety_rep.wrong_speaker_suspected if safety_rep else False,
            "snr_passed": snr_check.passed if snr_check else None,
            "snr_margin_db": snr_check.snr_margin_db if snr_check else None,
            "sweep_level_warning": sweep_warn,
            "recommended_volume_action": vol_action,
            "current_hpf_hz": req.current_hpf_hz,
            "forgotten_hpf_warning": forgotten_warn,
        },
    )
    return MeasureResponse(
        trace=trace,
        saved=True,
        measurement_title=bundle.summary.title or trace.label,
        trigger_method=trigger_method,
        fr_points=len(bundle.frequency_response.frequencies_hz) if bundle.frequency_response else 0,
        peak_time_ms=trace.peak_time_ms,
        snr_check=snr_check,
        clip_check=clip_check,
        impulse_blurred=blurred,
        missing_starter_hpf=safety_rep.missing_starter_hpf if safety_rep else False,
        wrong_speaker_suspected=safety_rep.wrong_speaker_suspected if safety_rep else False,
        safety_warnings=merged_warnings,
        sweep_level_warning=sweep_warn,
        recommended_volume_action=vol_action,
        nearfield_hpf_guidance=nf_guidance,
        forgotten_hpf_warning=forgotten_warn,
    )


# ---- Session CRUD ----

@router.get("/sessions", response_model=list[TuningSession])
async def list_sessions(request: Request) -> list[TuningSession]:
    return _get_store(request).list_sessions()


@router.post("/sessions", response_model=TuningSession)
async def create_session(request: Request, payload: CreateSessionRequest) -> TuningSession:
    if payload.eq_only_submode not in ("fresh", "iterate"):
        raise HTTPException(status_code=422, detail="eq_only_submode must be 'fresh' or 'iterate'.")
    return _get_store(request).create_session(
        name=payload.name,
        vehicle=payload.vehicle,
        topology_preset=payload.topology_preset,
        dsp_mode=payload.dsp_mode,
        tuning_mode=payload.tuning_mode,
        eq_only_submode=payload.eq_only_submode,
    )


@router.get("/sessions/{session_id}", response_model=TuningSession)
async def get_session(request: Request, session_id: str) -> TuningSession:
    return _require_session(_get_store(request), session_id)


@router.patch("/sessions/{session_id}", response_model=TuningSession)
async def update_session(
    request: Request,
    session_id: str,
    payload: UpdateSessionRequest,
) -> TuningSession:
    store = _get_store(request)
    session = _require_session(store, session_id)
    if payload.name is not None:
        session.name = payload.name
    if payload.vehicle is not None:
        session.vehicle = payload.vehicle
    if payload.tuning_mode is not None and payload.tuning_mode != session.tuning_mode:
        old_bucket = "eq_only" if session.tuning_mode == TuningMode.EQ_ONLY else "normal"
        new_bucket = "eq_only" if payload.tuning_mode == TuningMode.EQ_ONLY else "normal"
        if old_bucket != new_bucket:
            session.mode_snapshots[old_bucket] = {
                "topology_preset": session.topology_preset,
                "dsp_mode": session.dsp_mode.value,
                "eq_only_submode": session.eq_only_submode,
                "iterate_eq_strategy": session.iterate_eq_strategy,
                "channels": [c.model_dump(mode="json") for c in session.channels],
                "peq_bands_by_channel": {k: [dict(b) for b in v] for k, v in session.peq_bands_by_channel.items()},
                "peq_solved_trace_sig_by_channel": dict(session.peq_solved_trace_sig_by_channel),
                "peq_applied_during_trace_by_channel": {
                    k: [dict(b) for b in v] for k, v in session.peq_applied_during_trace_by_channel.items()
                },
                "imported_peq_by_channel": {
                    k: [dict(b) for b in v] for k, v in session.imported_peq_by_channel.items()
                },
                "max_peq_bands_per_channel": session.max_peq_bands_per_channel,
                "applied_headroom_trim_db": session.applied_headroom_trim_db,
                "cut_only": session.cut_only,
                "max_boost_db": session.max_boost_db,
                "target_level_offset_db": session.target_level_offset_db,
                "rolloff_protection": session.rolloff_protection,
                "protective_hpf_enabled": session.protective_hpf_enabled,
                "protective_hpf_hz": session.protective_hpf_hz,
                "protective_hpf_slope_db": session.protective_hpf_slope_db,
                "detected_lf_rolloff_by_channel": dict(session.detected_lf_rolloff_by_channel),
                "detected_hf_rolloff_by_channel": dict(session.detected_hf_rolloff_by_channel),
                "protective_hpf_by_channel": {k: dict(v) for k, v in session.protective_hpf_by_channel.items()},
                "protective_hpf_applied_during_trace_by_channel": {
                    k: dict(v) for k, v in session.protective_hpf_applied_during_trace_by_channel.items()
                },
                "apf_recommendations": [dict(r) for r in session.apf_recommendations],
                "lr_dip_offers_by_pair": {k: dict(v) for k, v in session.lr_dip_offers_by_pair.items()},
                "lr_dip_resolution_by_pair": {k: dict(v) for k, v in session.lr_dip_resolution_by_pair.items()},
                "ambient_baseline_trace_id": session.ambient_baseline_trace_id,
                "ambient_noise_floor_db": session.ambient_noise_floor_db,
                "last_ta_solve_sig": dict(session.last_ta_solve_sig),
                "last_phase_solve_sig": session.last_phase_solve_sig,
                "timing_ref_channel_id": session.timing_ref_channel_id,
                "custom_target_curve": (
                    dict(session.custom_target_curve)
                    if isinstance(session.custom_target_curve, dict)
                    else None
                ),
                "selected_target_curve_id": session.selected_target_curve_id,
                "current_step": session.current_step,
                "completed_steps": list(session.completed_steps),
                "dirty_steps": list(session.dirty_steps),
            }
            restored = session.mode_snapshots.get(new_bucket)
            if isinstance(restored, dict) and restored.get("channels"):
                session.topology_preset = str(restored.get("topology_preset") or session.topology_preset)
                if restored.get("dsp_mode"):
                    session.dsp_mode = DspMode(str(restored["dsp_mode"]))
                session.eq_only_submode = str(restored.get("eq_only_submode") or "fresh")
                session.iterate_eq_strategy = str(restored.get("iterate_eq_strategy") or "bypass")
                session.channels = [ChannelConfig.model_validate(c) for c in restored["channels"]]
                session.peq_bands_by_channel = {
                    str(k): [dict(b) for b in v] for k, v in (restored.get("peq_bands_by_channel") or {}).items()
                }
                session.peq_solved_trace_sig_by_channel = {
                    str(k): str(v) for k, v in (restored.get("peq_solved_trace_sig_by_channel") or {}).items()
                }
                session.peq_applied_during_trace_by_channel = {
                    str(k): [dict(b) for b in v]
                    for k, v in (restored.get("peq_applied_during_trace_by_channel") or {}).items()
                }
                session.imported_peq_by_channel = {
                    str(k): [dict(b) for b in v] for k, v in (restored.get("imported_peq_by_channel") or {}).items()
                }
                session.max_peq_bands_per_channel = restored.get("max_peq_bands_per_channel")
                session.applied_headroom_trim_db = float(restored.get("applied_headroom_trim_db") or 0.0)
                session.cut_only = bool(restored.get("cut_only", False))
                session.max_boost_db = (
                    float(restored["max_boost_db"])
                    if restored.get("max_boost_db") is not None
                    else 4.5
                )
                session.target_level_offset_db = restored.get("target_level_offset_db")
                session.rolloff_protection = bool(restored.get("rolloff_protection", True))
                session.protective_hpf_enabled = bool(restored.get("protective_hpf_enabled", True))
                session.protective_hpf_hz = restored.get("protective_hpf_hz")
                session.protective_hpf_slope_db = int(restored.get("protective_hpf_slope_db") or 12)
                session.detected_lf_rolloff_by_channel = {
                    str(k): float(v) for k, v in (restored.get("detected_lf_rolloff_by_channel") or {}).items()
                }
                session.detected_hf_rolloff_by_channel = {
                    str(k): float(v) for k, v in (restored.get("detected_hf_rolloff_by_channel") or {}).items()
                }
                session.protective_hpf_by_channel = {
                    str(k): dict(v) for k, v in (restored.get("protective_hpf_by_channel") or {}).items()
                }
                session.protective_hpf_applied_during_trace_by_channel = {
                    str(k): dict(v)
                    for k, v in (restored.get("protective_hpf_applied_during_trace_by_channel") or {}).items()
                }
                session.apf_recommendations = [dict(r) for r in (restored.get("apf_recommendations") or [])]
                session.lr_dip_offers_by_pair = {
                    str(k): dict(v) for k, v in (restored.get("lr_dip_offers_by_pair") or {}).items()
                }
                session.lr_dip_resolution_by_pair = {
                    str(k): dict(v) for k, v in (restored.get("lr_dip_resolution_by_pair") or {}).items()
                }
                session.ambient_baseline_trace_id = restored.get("ambient_baseline_trace_id")
                session.ambient_noise_floor_db = restored.get("ambient_noise_floor_db")
                session.last_ta_solve_sig = {
                    str(k): str(v) for k, v in (restored.get("last_ta_solve_sig") or {}).items()
                }
                session.last_phase_solve_sig = restored.get("last_phase_solve_sig")
                session.timing_ref_channel_id = restored.get("timing_ref_channel_id")
                restored_custom = restored.get("custom_target_curve")
                session.custom_target_curve = dict(restored_custom) if isinstance(restored_custom, dict) else None
                if restored.get("selected_target_curve_id"):
                    session.selected_target_curve_id = str(restored["selected_target_curve_id"])
                if payload.current_step is None and restored.get("current_step") is not None:
                    session.current_step = int(restored["current_step"])
                if payload.completed_steps is None and restored.get("completed_steps") is not None:
                    session.completed_steps = [int(s) for s in restored["completed_steps"]]
                if restored.get("dirty_steps") is not None:
                    session.dirty_steps = [int(s) for s in restored["dirty_steps"]]
            elif new_bucket == "eq_only":
                session.topology_preset = "stereo_2_0"
                session.dsp_mode = DspMode.MANUAL
                session.eq_only_submode = "fresh"
                session.iterate_eq_strategy = "bypass"
                session.channels = build_topology_channels("stereo_2_0")
                session.peq_bands_by_channel = {}
                session.peq_solved_trace_sig_by_channel = {}
                session.peq_applied_during_trace_by_channel = {}
                session.imported_peq_by_channel = {}
                session.max_peq_bands_per_channel = None
                session.applied_headroom_trim_db = 0.0
                session.cut_only = False
                session.max_boost_db = 4.5
                session.target_level_offset_db = None
                session.rolloff_protection = True
                session.protective_hpf_enabled = True
                session.protective_hpf_hz = None
                session.protective_hpf_slope_db = 12
                session.detected_lf_rolloff_by_channel = {}
                session.detected_hf_rolloff_by_channel = {}
                session.protective_hpf_by_channel = {}
                session.protective_hpf_applied_during_trace_by_channel = {}
                session.apf_recommendations = []
                session.lr_dip_offers_by_pair = {}
                session.lr_dip_resolution_by_pair = {}
                session.ambient_baseline_trace_id = None
                session.ambient_noise_floor_db = None
                session.last_ta_solve_sig = {}
                session.last_phase_solve_sig = None
                session.timing_ref_channel_id = None
                session.custom_target_curve = None
                session.selected_target_curve_id = "flat_studio"
                if payload.current_step is None:
                    session.current_step = 0
                if payload.completed_steps is None:
                    session.completed_steps = []
                session.dirty_steps = []
            elif new_bucket == "normal":
                if session.topology_preset in ("stereo_2_0", "stereo_2_1"):
                    session.topology_preset = "2way_front_sub"
                    session.channels = build_topology_channels("2way_front_sub")
                session.dsp_mode = DspMode.MANUAL
                session.eq_only_submode = "fresh"
                session.iterate_eq_strategy = "bypass"
                session.peq_bands_by_channel = {}
                session.peq_solved_trace_sig_by_channel = {}
                session.peq_applied_during_trace_by_channel = {}
                session.imported_peq_by_channel = {}
                session.max_peq_bands_per_channel = None
                session.applied_headroom_trim_db = 0.0
                session.cut_only = False
                session.max_boost_db = 4.5
                session.target_level_offset_db = None
                session.rolloff_protection = True
                session.protective_hpf_enabled = True
                session.protective_hpf_hz = None
                session.protective_hpf_slope_db = 12
                session.detected_lf_rolloff_by_channel = {}
                session.detected_hf_rolloff_by_channel = {}
                session.protective_hpf_by_channel = {}
                session.protective_hpf_applied_during_trace_by_channel = {}
                session.apf_recommendations = []
                session.lr_dip_offers_by_pair = {}
                session.lr_dip_resolution_by_pair = {}
                session.ambient_baseline_trace_id = None
                session.ambient_noise_floor_db = None
                session.last_ta_solve_sig = {}
                session.last_phase_solve_sig = None
                session.timing_ref_channel_id = None
                session.custom_target_curve = None
                session.selected_target_curve_id = "audiofrog_wehmeyer"
                if payload.current_step is None:
                    session.current_step = 0
                if payload.completed_steps is None:
                    session.completed_steps = []
                session.dirty_steps = []
        session.tuning_mode = payload.tuning_mode
    elif payload.tuning_mode is not None:
        session.tuning_mode = payload.tuning_mode
    if payload.current_step is not None:
        session.current_step = payload.current_step
    if payload.completed_steps is not None:
        session.completed_steps = payload.completed_steps
    if payload.timing_ref_channel_id is not None:
        if payload.timing_ref_channel_id != "loopback":
            ref_ch = next(
                (c for c in session.channels if c.id == payload.timing_ref_channel_id),
                None,
            )
            if ref_ch is None:
                raise HTTPException(
                    status_code=422,
                    detail=f"Timing reference channel '{payload.timing_ref_channel_id}' not found in session.",
                )
            if ref_ch.driver_type in (DriverType.SUBWOOFER, DriverType.MIDBASS):
                raise HTTPException(
                    status_code=422,
                    detail="Timing reference must be a tweeter (recommended) or midrange — subwoofers and midbass drivers are not valid acoustic timing references.",
                )
        session.timing_ref_channel_id = payload.timing_ref_channel_id
    if payload.eq_only_submode is not None:
        if payload.eq_only_submode not in ("fresh", "iterate"):
            raise HTTPException(status_code=422, detail="eq_only_submode must be 'fresh' or 'iterate'.")
        session.eq_only_submode = payload.eq_only_submode
    if payload.iterate_eq_strategy is not None:
        if payload.iterate_eq_strategy not in ("bypass", "subtract_imported"):
            raise HTTPException(
                status_code=422,
                detail="iterate_eq_strategy must be 'bypass' or 'subtract_imported'.",
            )
        session.iterate_eq_strategy = payload.iterate_eq_strategy
    if payload.notes is not None:
        session.notes = payload.notes
    if payload.max_peq_bands_per_channel is not None:
        session.max_peq_bands_per_channel = int(payload.max_peq_bands_per_channel)
    if "target_level_offset_db" in payload.model_fields_set:
        session.target_level_offset_db = (
            None
            if payload.target_level_offset_db is None
            else round(float(payload.target_level_offset_db), 2)
        )
    if payload.cut_only is not None:
        session.cut_only = bool(payload.cut_only)
    if payload.rolloff_protection is not None:
        session.rolloff_protection = bool(payload.rolloff_protection)
    if payload.protective_hpf_enabled is not None:
        session.protective_hpf_enabled = bool(payload.protective_hpf_enabled)
    if "protective_hpf_hz" in payload.model_fields_set:
        session.protective_hpf_hz = (
            round(float(payload.protective_hpf_hz), 1)
            if payload.protective_hpf_hz is not None
            else None
        )
    if payload.protective_hpf_slope_db is not None:
        session.protective_hpf_slope_db = 12 if int(payload.protective_hpf_slope_db) <= 12 else 24
    return store.save_session(session)


@router.delete("/sessions/{session_id}")
async def delete_session(request: Request, session_id: str) -> dict[str, Any]:
    deleted = _get_store(request).delete_session(session_id)
    if not deleted:
        raise HTTPException(status_code=404, detail=f"Session '{session_id}' not found.")
    return {"deleted": True, "session_id": session_id}


@router.post("/sessions/{session_id}/baseline-dsp", response_model=TuningSession)
async def save_baseline_dsp(
    request: Request,
    session_id: str,
    payload: BaselineDspUpdateRequest,
) -> TuningSession:
    """Import existing hardware DSP values (HPF, LPF, delay, gain, polarity) for Iterate Mode."""
    store = _get_store(request)
    session = _require_session(store, session_id)
    ch_map = {ch.id: ch for ch in session.channels}
    for item in payload.channels:
        ch = ch_map.get(item.channel_id)
        if ch is None:
            continue
        if item.hpf_slope_db == 0:
            ch.dsp_state.hpf_hz = None
            ch.dsp_state.hpf_slope_db = 0
            ch.dsp_state.hpf_type = None
        else:
            if item.hpf_hz is not None:
                if item.hpf_hz < ch.min_safe_hz or item.hpf_hz > 18000.0:
                    raise HTTPException(
                        status_code=422,
                        detail=f"HPF {item.hpf_hz} Hz is outside safe range [{ch.min_safe_hz}, 18000] Hz for {ch.label}.",
                    )
                ch.dsp_state.hpf_hz = float(item.hpf_hz)
                ch.dsp_state.hpf_slope_db = int(
                    item.hpf_slope_db if item.hpf_slope_db is not None else (ch.dsp_state.hpf_slope_db or 24)
                )
                ch.dsp_state.hpf_type = item.hpf_type or ch.dsp_state.hpf_type or "Linkwitz-Riley"
            else:
                if item.hpf_slope_db is not None:
                    ch.dsp_state.hpf_slope_db = int(item.hpf_slope_db)
                if item.hpf_type is not None:
                    ch.dsp_state.hpf_type = item.hpf_type

        if item.lpf_slope_db == 0:
            ch.dsp_state.lpf_hz = None
            ch.dsp_state.lpf_slope_db = 0
            ch.dsp_state.lpf_type = None
        else:
            if item.lpf_hz is not None:
                if item.lpf_hz < 25.0 or item.lpf_hz > 20000.0:
                    raise HTTPException(status_code=422, detail=f"LPF {item.lpf_hz} Hz is out of range for {ch.label}.")
                ch.dsp_state.lpf_hz = float(item.lpf_hz)
                ch.dsp_state.lpf_slope_db = int(
                    item.lpf_slope_db if item.lpf_slope_db is not None else (ch.dsp_state.lpf_slope_db or 24)
                )
                ch.dsp_state.lpf_type = item.lpf_type or ch.dsp_state.lpf_type or "Linkwitz-Riley"
            else:
                if item.lpf_slope_db is not None:
                    ch.dsp_state.lpf_slope_db = int(item.lpf_slope_db)
                if item.lpf_type is not None:
                    ch.dsp_state.lpf_type = item.lpf_type
        if item.delay_ms is not None:
            if item.delay_ms < 0.0 or item.delay_ms > 50.0:
                raise HTTPException(status_code=422, detail=f"Delay {item.delay_ms} ms must be 0..50 ms.")
            ch.dsp_state.delay_ms = round(float(item.delay_ms), 2)
        if item.gain_db is not None:
            if item.gain_db < -30.0 or item.gain_db > 12.0:
                raise HTTPException(status_code=422, detail=f"Gain {item.gain_db} dB must be -30..+12 dB.")
            ch.dsp_state.gain_db = round(float(item.gain_db), 2)
        if item.inverted is not None:
            ch.dsp_state.inverted = bool(item.inverted)
        if (
            ch.dsp_state.hpf_hz is not None
            and ch.dsp_state.lpf_hz is not None
            and ch.dsp_state.lpf_hz <= ch.dsp_state.hpf_hz
        ):
            raise HTTPException(
                status_code=422,
                detail=(
                    f"Invalid crossover on '{ch.label}': LPF ({ch.dsp_state.lpf_hz:.0f} Hz) "
                    f"must be higher than HPF ({ch.dsp_state.hpf_hz:.0f} Hz)."
                ),
            )

    if payload.set_iterate_mode:
        session.tuning_mode = TuningMode.ITERATE
    session.change_log.append(
        {
            "timestamp": session.updated_at,
            "change_key": "baseline_dsp_import",
            "summary": f"Imported existing DSP baseline across {len(payload.channels)} channel(s).",
        }
    )
    return store.save_session(session)


# ---- Step 0: Gain Staging ----

@router.patch("/sessions/{session_id}/gain-staging", response_model=TuningSession)
async def update_gain_staging(
    request: Request,
    session_id: str,
    payload: GainStagingState,
) -> TuningSession:
    store = _get_store(request)
    session = _require_session(store, session_id)
    session.gain_staging = payload
    if payload.head_unit_verified and payload.dsp_verified and payload.amps_verified:
        if 0 not in session.completed_steps:
            session.completed_steps.append(0)
        session.current_step = max(session.current_step, 1)
    return store.save_session(session)


# ---- Step 1: Hardware, Mic Cal & Topology ----

@router.get("/audio/devices")
async def get_audio_devices(request: Request, refresh: bool = False) -> dict[str, Any]:
    needs_refresh = bool(refresh or audio_devices_changed())
    if _has_sim_rew(request) or _get_player(request).is_playing:
        needs_refresh = False
    if needs_refresh:
        with _suspend_mic_meter(request):
            res = await asyncio.to_thread(list_audio_devices, True)
    else:
        res = await asyncio.to_thread(list_audio_devices, False)
    store = _get_store(request)
    out = dict(res)
    out["saved_input_device"] = store.get_setting("last_input_device")
    out["saved_output_device"] = store.get_setting("last_output_device")
    return out


class AudioDevicePreferencesRequest(BaseModel):
    input_device: Optional[str] = None
    output_device: Optional[str] = None


@router.post("/audio/device-preferences")
async def save_audio_device_preferences(
    request: Request,
    payload: AudioDevicePreferencesRequest,
) -> dict[str, Optional[str]]:
    """Persist the user's last chosen input/output audio devices across sessions & restarts."""
    store = _get_store(request)
    if "input_device" in payload.model_fields_set and payload.input_device and payload.input_device.strip():
        store.set_setting("last_input_device", payload.input_device)
    if "output_device" in payload.model_fields_set and payload.output_device and payload.output_device.strip():
        store.set_setting("last_output_device", payload.output_device)
    return {
        "saved_input_device": store.get_setting("last_input_device"),
        "saved_output_device": store.get_setting("last_output_device"),
    }


@router.get("/audio/mic-meter")
async def get_audio_mic_meter(request: Request, device: Optional[str] = None) -> dict[str, Any]:
    meter = getattr(request.app.state, "mic_meter", None)
    if meter is not None:
        reading = meter.read(device)
        if reading.get("active") or reading.get("source") == "suspended":
            return reading
    # Graceful fallback to REW's input-levels endpoint (read-only, no /command trigger)
    transport = getattr(request.app.state, "rew_transport", None)
    base_url = "http://rew.sim" if transport is not None else request.app.state.config.rew_base_url
    try:
        async with RewApiClient(base_url=base_url, timeout=0.35, transport=transport) as client:
            lvls = await client.get_input_levels()
            rms_db, peak_db = RewApiClient._parse_input_levels_dbfs(lvls)
            if rms_db is not None or peak_db is not None:
                eff_pk = peak_db if peak_db is not None else rms_db
                return {
                    "active": True,
                    "device": device,
                    "rms_dbfs": rms_db,
                    "peak_dbfs": eff_pk,
                    "clipped": bool(eff_pk is not None and eff_pk >= -0.5),
                    "source": "rew_api",
                }
    except Exception:
        pass
    return {
        "active": False,
        "device": device,
        "rms_dbfs": None,
        "peak_dbfs": None,
        "clipped": False,
        "source": "unavailable",
    }


@router.post("/audio/mic-meter/stop")
async def stop_audio_mic_meter(request: Request) -> dict[str, bool]:
    meter = getattr(request.app.state, "mic_meter", None)
    if meter is not None:
        meter.stop()
    return {"stopped": True}


class MicSelfTestRequest(BaseModel):
    input_device: Optional[str] = None
    output_device: Optional[str] = None
    level_dbfs: float = -20.0


@router.post("/audio/mic-self-test", response_model=MicSelfTestResult)
async def post_audio_mic_self_test(request: Request, payload: MicSelfTestRequest) -> MicSelfTestResult:
    """Run a quick ~4s ambient / 1 kHz tone / pink-noise mic check (detects Windows AEC suppression)."""
    with _suspend_mic_meter(request):
        if _has_sim_rew(request):
            return evaluate_mic_self_test(-62.0, -34.0, -36.0)
        return await asyncio.to_thread(
            run_mic_self_test,
            _get_player(request),
            payload.input_device,
            payload.output_device,
            payload.level_dbfs,
        )


@router.post("/sessions/{session_id}/calibration", response_model=CalibrationFileInfo)
async def upload_calibration(
    request: Request,
    session_id: str,
    payload: CalibrationUploadRequest,
) -> CalibrationFileInfo:
    store = _get_store(request)
    session = _require_session(store, session_id)
    try:
        cal_info = parse_calibration_file(payload.content, filename=payload.filename)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    cal_dir = get_user_data_dir() / "calibrations"
    cal_dir.mkdir(parents=True, exist_ok=True)
    safe_name = "".join(c if c.isalnum() or c in "._-" else "_" for c in Path(payload.filename).name) or "mic.cal"
    cal_path = cal_dir / f"{session_id}_{safe_name}"
    cal_path.write_text(payload.content, encoding="utf-8")
    cal_info.saved_path = str(cal_path)

    rew_status = "unknown"
    try:
        async with _make_rew_client(request, timeout=1.5) as client:
            rew_status = await client.push_input_calibration(str(cal_path))
    except Exception:
        rew_status = "unknown"
    cal_info.rew_cal_status = rew_status

    session.calibration_file = cal_info
    store.save_session(session)
    return cal_info


@router.patch("/sessions/{session_id}/calibration/rew-status", response_model=CalibrationFileInfo)
async def set_calibration_rew_status(
    request: Request,
    session_id: str,
    payload: CalibrationRewStatusRequest,
) -> CalibrationFileInfo:
    store = _get_store(request)
    session = _require_session(store, session_id)
    if session.calibration_file is None:
        raise HTTPException(status_code=400, detail="Upload a calibration file first.")
    session.calibration_file.user_confirmed_loaded_in_rew = payload.user_confirmed_loaded_in_rew
    store.save_session(session)
    return session.calibration_file


@router.patch("/sessions/{session_id}/channels/{channel_id}/dsp", response_model=TuningSession)
async def override_channel_dsp(
    request: Request,
    session_id: str,
    channel_id: str,
    payload: ChannelDspOverrideRequest,
) -> TuningSession:
    """Allow manual entry of the actual DSP HPF/LPF/delay/gain/polarity values."""
    store = _get_store(request)
    session = _require_session(store, session_id)
    ch = _require_channel(session, channel_id)

    st = ch.dsp_state
    for val_name, val in (
        ("hpf_hz", payload.hpf_hz),
        ("lpf_hz", payload.lpf_hz),
        ("delay_ms", payload.delay_ms),
        ("gain_db", payload.gain_db),
    ):
        if val is not None and not math.isfinite(float(val)):
            raise HTTPException(status_code=422, detail=f"Invalid non-finite value for {val_name}.")

    next_hpf = (
        None
        if payload.clear_hpf
        else (float(payload.hpf_hz) if payload.hpf_hz is not None else st.hpf_hz)
    )
    next_lpf = (
        None
        if payload.clear_lpf
        else (float(payload.lpf_hz) if payload.lpf_hz is not None else st.lpf_hz)
    )
    if next_hpf is not None:
        if next_hpf <= 0.0 or next_hpf > 20000.0:
            raise HTTPException(status_code=422, detail="HPF frequency must be between 1 and 20,000 Hz.")
        if next_hpf < ch.min_safe_hz:
            raise HTTPException(
                status_code=422,
                detail=f"Driver safety lock: '{ch.label}' HPF ({next_hpf:.0f} Hz) cannot be set below {ch.min_safe_hz:.0f} Hz.",
            )
    if next_lpf is not None and (next_lpf <= 0.0 or next_lpf > 22000.0):
        raise HTTPException(status_code=422, detail="LPF frequency must be between 1 and 22,000 Hz.")
    if next_hpf is not None and next_lpf is not None and next_lpf <= next_hpf:
        raise HTTPException(
            status_code=422,
            detail=f"Invalid crossover on '{ch.label}': LPF ({next_lpf:.0f} Hz) must be higher than HPF ({next_hpf:.0f} Hz).",
        )
    if payload.delay_ms is not None and (float(payload.delay_ms) < 0.0 or float(payload.delay_ms) > 50.0):
        raise HTTPException(status_code=422, detail="Delay must be between 0.00 and 50.00 ms.")
    if payload.gain_db is not None and (float(payload.gain_db) < -24.0 or float(payload.gain_db) > 12.0):
        raise HTTPException(status_code=422, detail="Channel gain must be between -24.0 and +12.0 dB.")

    xover_changed = False
    ta_changed = False

    if payload.clear_hpf:
        st.hpf_hz = None
        st.hpf_slope_db = None
        st.hpf_type = None
        xover_changed = True
    else:
        if payload.hpf_hz is not None:
            st.hpf_hz = float(payload.hpf_hz)
            xover_changed = True
        if payload.hpf_slope_db is not None:
            st.hpf_slope_db = int(payload.hpf_slope_db)
            xover_changed = True
        if payload.hpf_type is not None:
            st.hpf_type = payload.hpf_type
    if payload.clear_lpf:
        st.lpf_hz = None
        st.lpf_slope_db = None
        st.lpf_type = None
        xover_changed = True
    else:
        if payload.lpf_hz is not None:
            st.lpf_hz = float(payload.lpf_hz)
            xover_changed = True
        if payload.lpf_slope_db is not None:
            st.lpf_slope_db = int(payload.lpf_slope_db)
            xover_changed = True
        if payload.lpf_type is not None:
            st.lpf_type = payload.lpf_type
    if payload.delay_ms is not None:
        st.delay_ms = max(0.0, round(float(payload.delay_ms), 2))
        ta_changed = True
    if payload.gain_db is not None:
        st.gain_db = round(float(payload.gain_db), 2)
    if payload.inverted is not None:
        st.inverted = bool(payload.inverted)

    if xover_changed:
        record_change_and_flag_downstream(session, "upper_crossovers", detail=f"Manual override on {ch.id}")
    elif ta_changed:
        record_change_and_flag_downstream(session, "impulse_ta", detail=f"Manual delay override on {ch.id}")
    return store.save_session(session)


@router.patch("/sessions/{session_id}/topology", response_model=TuningSession)
async def update_topology(
    request: Request,
    session_id: str,
    payload: TopologyUpdateRequest,
) -> TuningSession:
    store = _get_store(request)
    session = _require_session(store, session_id)
    if payload.channels is not None:
        seen_ids: set[str] = set()
        safety_limits = request.app.state.config.safety_limits
        for ch in payload.channels:
            if ch.id in seen_ids:
                raise HTTPException(
                    status_code=422,
                    detail=f"Duplicate channel ID '{ch.id}' in topology channels.",
                )
            seen_ids.add(ch.id)
            min_floor = _safe_floor(ch.driver_type, safety_limits)
            if not math.isfinite(float(ch.min_safe_hz)) or float(ch.min_safe_hz) < min_floor:
                raise HTTPException(
                    status_code=422,
                    detail=(
                        f"Driver safety lock: '{ch.label}' min_safe_hz ({ch.min_safe_hz:.1f} Hz) "
                        f"cannot be below {min_floor:.1f} Hz for {ch.driver_type.value}."
                    ),
                )
    prev_preset = session.topology_preset
    session.topology_preset = payload.topology_preset
    session.dsp_mode = payload.dsp_mode
    session.input_device = payload.input_device
    session.output_device = payload.output_device
    if payload.input_device and payload.input_device.strip():
        store.set_setting("last_input_device", payload.input_device)
    if payload.output_device and payload.output_device.strip():
        store.set_setting("last_output_device", payload.output_device)
    if payload.max_peq_bands_per_channel is not None:
        session.max_peq_bands_per_channel = int(payload.max_peq_bands_per_channel)
    if payload.channels is not None:
        session.channels = payload.channels
    elif payload.topology_preset != prev_preset or len(session.channels) == 0:
        session.channels = build_topology_channels(
            payload.topology_preset,
            limits=request.app.state.config.safety_limits,
        )
        session.last_ta_solve_sig = {}
        session.last_phase_solve_sig = None
        ch_ids = {c.id for c in session.channels}
        if session.timing_ref_channel_id and session.timing_ref_channel_id != "loopback" and session.timing_ref_channel_id not in ch_ids:
            session.timing_ref_channel_id = None
        record_change_and_flag_downstream(
            session, "lower_crossovers", detail=f"Topology changed to {payload.topology_preset}"
        )
    if payload.input_device or payload.output_device:
        try:
            async with _make_rew_client(request, timeout=2.5) as client:
                await client.sync_audio_devices(
                    input_device=payload.input_device,
                    output_device=payload.output_device,
                )
        except Exception:
            pass

    if session.tuning_mode == TuningMode.EQ_ONLY:
        if payload.channels is not None:
            if 0 not in session.completed_steps:
                session.completed_steps.append(0)
            session.current_step = max(session.current_step, 1)
    else:
        if 1 not in session.completed_steps:
            session.completed_steps.append(1)
        session.current_step = max(session.current_step, 2)
    return store.save_session(session)


# ---- Step 2: Ambient Baseline & Raw Band-Limited MMM Driver Captures ----

@router.post("/sessions/{session_id}/measure/ambient", response_model=MeasureResponse)
async def measure_ambient_baseline(
    request: Request,
    session_id: str,
    payload: AmbientMeasureRequest,
) -> MeasureResponse:
    """Capture silent-cabin ambient noise floor via REW RTA for automatic SNR validation."""
    store = _get_store(request)
    session = _require_session(store, session_id)
    pass_num = store.next_pass_number(session_id, "cabin_ambient", TraceStage.AMBIENT_BASELINE)
    label = f"Cabin_Ambient_Baseline_Pass{pass_num}"

    if payload.use_mock:
        mock_app = create_mock_rew_app(pro_licensed=False)
        transport = httpx.ASGITransport(app=mock_app)
        async with RewApiClient(base_url="http://rew.mock", transport=transport) as client:
            coord = MmmCoordinator(
                client=client,
                config=request.app.state.config,
                signal_player=None,
                uia_trigger=_MockTrigger(mock_app, title=label),
            )
            result, _ = await coord.capture_mmm(
                label=label,
                duration_s=0.05,
                averages=payload.averages,
                play_pink_noise=False,
            )
        bundle = _synthesize_ambient_mock_bundle(label)
        trigger_method = result.trigger_method
    else:
        with _suspend_mic_meter(request):
            try:
                async with _make_rew_client(request) as client:
                    coord = MmmCoordinator(
                        client=client,
                        config=request.app.state.config,
                        signal_player=None,
                        uia_trigger=_get_uia_trigger(request),
                    )
                    result, bundle = await coord.capture_mmm(
                        label=label,
                        duration_s=payload.duration_s,
                        averages=payload.averages,
                        play_pink_noise=False,
                    )
                trigger_method = result.trigger_method
            except Exception as exc:
                raise_rew_http_error(exc, "REW Ambient RTA capture failed")

    _maybe_apply_software_cal(session, bundle)
    trace = store.save_trace(
        session_id=session_id,
        channel_id="cabin_ambient",
        stage=TraceStage.AMBIENT_BASELINE,
        bundle=bundle,
        trigger_method=trigger_method,
        pass_number=pass_num,
    )
    if not payload.use_mock:
        await _cleanup_rew_measurement(request, trace.rew_measurement_id)
    if bundle.frequency_response and bundle.frequency_response.magnitude_db:
        session.ambient_noise_floor_db = round(float(np.median(bundle.frequency_response.magnitude_db)), 2)
    session.ambient_baseline_trace_id = trace.trace_id
    _maybe_mark_step2_complete(store, session)
    store.save_session(session)

    return MeasureResponse(
        trace=trace,
        measurement_title=label,
        trigger_method=trigger_method,
        fr_points=len(bundle.frequency_response.frequencies_hz) if bundle.frequency_response else 0,
        peak_time_ms=None,
        snr_check=None,
        rew_free_manual_rta_required=False if payload.use_mock else result.rew_free_manual_rta_required,
        rew_free_rta_checklist=None if payload.use_mock else result.rew_free_rta_checklist,
    )


@router.post("/sessions/{session_id}/measure/raw", response_model=MeasureResponse)
async def measure_raw_driver(
    request: Request,
    session_id: str,
    payload: RawMmmMeasureRequest,
) -> MeasureResponse:
    """Step 2: Capture driver response using band-limited pink noise + MMM RTA (~30 averages)."""
    store = _get_store(request)
    session = _require_session(store, session_id)
    channel = _require_channel(session, payload.channel_id)

    requested_hpf = payload.highpass_hz if payload.highpass_hz is not None else payload.start_freq_hz
    try:
        effective_hpf = validate_pink_noise_hpf(
            channel=channel,
            highpass_hz=requested_hpf,
            crossovers_active=payload.crossovers_active,
        )
    except SafetyViolationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    pass_num = payload.pass_number or store.next_pass_number(session_id, channel.id, TraceStage.RAW)
    label = store.format_trace_label(channel.id, TraceStage.RAW, pass_num)
    player = _get_player(request)
    sig_type = (
        SignalType.PINK_LEFT
        if channel.side == SpeakerSide.LEFT
        else (SignalType.PINK_RIGHT if channel.side == SpeakerSide.RIGHT else SignalType.PINK_MONO)
    )

    if payload.use_mock:
        mock_app = create_mock_rew_app(pro_licensed=False)
        transport = httpx.ASGITransport(app=mock_app)
        async with RewApiClient(base_url="http://rew.mock", transport=transport) as client:
            coord = MmmCoordinator(
                client=client,
                config=request.app.state.config,
                signal_player=None,
                uia_trigger=_MockTrigger(mock_app, title=label),
            )
            result, _ = await coord.capture_mmm(
                label=label,
                duration_s=0.05,
                averages=payload.averages,
                play_pink_noise=False,
                highpass_hz=effective_hpf,
            )
        bundle = _synthesize_driver_mock_bundle(channel, label, pass_number=pass_num)
        bundle.impulse_response = None
        bundle.distortion = None
        trigger_method = result.trigger_method
    else:
        with _suspend_mic_meter(request):
            has_sim = _has_sim_rew(request)
            try:
                async with _make_rew_client(request) as client:
                    coord = MmmCoordinator(
                        client=client,
                        config=request.app.state.config,
                        signal_player=None if has_sim else (player if payload.play_pink_noise else None),
                        uia_trigger=_get_uia_trigger(request),
                    )
                    result, bundle = await coord.capture_mmm(
                        label=label,
                        duration_s=payload.duration_s,
                        averages=payload.averages,
                        level_dbfs=payload.level_dbfs,
                        signal_type=sig_type,
                        output_device=session.output_device,
                        play_pink_noise=payload.play_pink_noise and not has_sim,
                        highpass_hz=effective_hpf,
                    )
                trigger_method = result.trigger_method
            except Exception as exc:
                raise_rew_http_error(exc, "REW Raw MMM capture failed")

    _maybe_apply_software_cal(session, bundle)
    trace = store.save_trace(
        session_id=session.session_id,
        channel_id=channel.id,
        stage=TraceStage.RAW,
        bundle=bundle,
        trigger_method=trigger_method,
        pass_number=pass_num,
    )
    if not payload.use_mock:
        await _cleanup_rew_measurement(request, trace.rew_measurement_id)
    safety_rep = (
        detect_sweep_safety_issues(
            channel=channel,
            frequencies_hz=bundle.frequency_response.frequencies_hz,
            magnitude_db=bundle.frequency_response.magnitude_db,
            thd_freqs_hz=bundle.distortion.frequencies_hz if bundle.distortion else None,
            thd_percent=bundle.distortion.thd_percent if bundle.distortion else None,
            check_starter_hpf=False,
            ambient_noise_floor_db=session.ambient_noise_floor_db,
        )
        if bundle.frequency_response is not None
        else None
    )
    snr_check, merged_warnings, sweep_warn, vol_action = _finalize_sweep_snr_and_warnings(
        store,
        session,
        bundle,
        channel,
        list(safety_rep.warnings) if safety_rep else [],
        sweep_result=None if payload.use_mock else result,
        highpass_hz=effective_hpf,
    )
    if snr_check is not None or sweep_warn:
        trace = (
            store.update_trace_metadata(
                trace.trace_id,
                snr_passed=snr_check.passed if snr_check is not None else False,
                snr_margin_db=snr_check.snr_margin_db if snr_check is not None else None,
                snr_warning=sweep_warn or (snr_check.warning if snr_check is not None else None),
            )
            or trace
        )
    _maybe_mark_step2_complete(store, session)
    store.save_session(session)
    record_event(
        "measure",
        "capture_raw_mmm",
        {
            "session_id": session.session_id,
            "channel_id": channel.id,
            "highpass_hz": effective_hpf,
            "trigger_method": trigger_method,
            "wrong_speaker_suspected": safety_rep.wrong_speaker_suspected if safety_rep else False,
            "snr_passed": snr_check.passed if snr_check else None,
            "snr_margin_db": snr_check.snr_margin_db if snr_check else None,
        },
    )
    return MeasureResponse(
        trace=trace,
        measurement_title=label,
        trigger_method=trigger_method,
        fr_points=len(bundle.frequency_response.frequencies_hz) if bundle.frequency_response else 0,
        peak_time_ms=None,
        snr_check=snr_check,
        wrong_speaker_suspected=safety_rep.wrong_speaker_suspected if safety_rep else False,
        safety_warnings=merged_warnings,
        sweep_level_warning=sweep_warn,
        recommended_volume_action=vol_action,
        rew_free_manual_rta_required=False if payload.use_mock else result.rew_free_manual_rta_required,
        rew_free_rta_checklist=None if payload.use_mock else result.rew_free_rta_checklist,
    )


# ---- Step 3: Near-Field Distortion & Lower Crossover Solver ----

@router.post("/sessions/{session_id}/measure/nearfield", response_model=MeasureResponse)
async def measure_nearfield(
    request: Request,
    session_id: str,
    payload: ChannelMeasureRequest,
) -> MeasureResponse:
    store = _get_store(request)
    session = _require_session(store, session_id)
    channel = _require_channel(session, payload.channel_id)
    return await _capture_channel_measurement(
        request,
        session,
        channel,
        TraceStage.NEARFIELD_DISTORTION,
        payload,
    )


@router.post("/sessions/{session_id}/solve/lower-crossovers", response_model=SolveLowerCrossoversResponse)
async def solve_lower_crossovers(
    request: Request,
    session_id: str,
    payload: SolveLowerCrossoversRequest,
) -> SolveLowerCrossoversResponse:
    store = _get_store(request)
    session = _require_session(store, session_id)

    amb_freqs, amb_mag = _load_ambient_arrays(store, session)
    traces = store.list_traces(session_id)
    raw_by_ch = {t.channel_id: t for t in traces if t.stage == TraceStage.RAW}
    nf_by_ch = {t.channel_id: t for t in traces if t.stage == TraceStage.NEARFIELD_DISTORTION}

    # Group channels by pair_key (defaulting to Left/Driver's side when both exist)
    pairs: dict[str, list[ChannelConfig]] = {}
    for ch in session.channels:
        if payload.channel_ids and ch.id not in payload.channel_ids:
            continue
        pairs.setdefault(ch.pair_key, []).append(ch)

    analyses: list[PairCrossoverAnalysis] = []
    notes_by_id: dict[str, str] = {}
    warnings: list[str] = []
    unmeasured_pairs: list[str] = []

    for pair_key, pair_channels in pairs.items():
        if not any(c.id in nf_by_ch for c in pair_channels):
            unmeasured_pairs.append(pair_key)
        # Prefer channel with an NF trace, else Left/driver side, else first in pair
        rep = next((c for c in pair_channels if c.id in nf_by_ch), None)
        if rep is None:
            rep = next((c for c in pair_channels if c.side == SpeakerSide.LEFT), pair_channels[0])

        dist_freqs: list[float] = []
        dist_thd: list[float] = []
        if rep.id in nf_by_ch:
            arrs = store.load_trace_arrays(nf_by_ch[rep.id].trace_id)
            dist_freqs = arrs.get("dist_freqs", np.array([])).tolist()
            dist_thd = arrs.get("dist_thd_pct", np.array([])).tolist()
            nf_freqs = arrs.get("fr_freqs", np.array([])).tolist()
            nf_mags = arrs.get("fr_mag", np.array([])).tolist()
            if nf_freqs and not payload.override_safety_warnings:
                nf_safety = detect_sweep_safety_issues(
                    channel=rep,
                    frequencies_hz=nf_freqs,
                    magnitude_db=nf_mags,
                    thd_freqs_hz=dist_freqs,
                    thd_percent=dist_thd,
                    check_starter_hpf=True,
                    ambient_noise_floor_db=session.ambient_noise_floor_db,
                )
                if nf_safety.missing_starter_hpf:
                    raise HTTPException(
                        status_code=422,
                        detail=nf_safety.warnings[0]
                        if nf_safety.warnings
                        else f"STOP — Starter HPF looks OFF on {rep.label}! Go set your conservative starter HPF in your DSP before continuing.",
                    )

        mic_clipped = bool(
            session.mic_clipped_backoff_pairs.get(pair_key, False)
            or payload.mic_clipped_by_pair.get(pair_key, False)
        )
        floor_res = analyze_nearfield_distortion(
            frequencies_hz=dist_freqs,
            thd_percent=dist_thd,
            driver_type=rep.driver_type,
            min_safe_hz=rep.min_safe_hz,
            mic_clipped_backoff=mic_clipped,
            current_hpf_hz=nf_by_ch[rep.id].current_hpf_hz if rep.id in nf_by_ch else None,
        )

        raw_freqs: list[float] = []
        raw_mag: list[float] = []
        raw_rec = raw_by_ch.get(rep.id) or next((raw_by_ch[c.id] for c in pair_channels if c.id in raw_by_ch), None)
        if raw_rec is not None:
            raw_arrs = store.load_trace_arrays(raw_rec.trace_id)
            raw_freqs = raw_arrs.get("fr_freqs", np.array([])).tolist()
            raw_mag = raw_arrs.get("fr_mag", np.array([])).tolist()

        xover = solve_lower_crossover(
            channel=rep,
            raw_frequencies_hz=raw_freqs,
            raw_magnitude_db=raw_mag,
            target_hpf_hz=floor_res.recommended_hpf_hz,
            ambient_freqs_hz=amb_freqs,
            ambient_mag_db=amb_mag,
        )
        slopes_ok = False
        status_msg: Optional[str] = None
        existing_hpf = rep.dsp_state.hpf_hz
        latest_nf_hpf = nf_by_ch[rep.id].current_hpf_hz if rep.id in nf_by_ch else None
        hpf_changed_from_baseline = (
            existing_hpf is not None
            and latest_nf_hpf is not None
            and abs(float(latest_nf_hpf) - float(existing_hpf)) / max(float(existing_hpf), 1.0) > 0.02
        )
        if (
            session.tuning_mode == TuningMode.ITERATE
            and not hpf_changed_from_baseline
            and not floor_res.mic_clipped_backoff
            and existing_hpf is not None
            and existing_hpf >= max(rep.min_safe_hz, floor_res.recommended_hpf_hz * 0.85)
            and raw_freqs
        ):
            fit_ok, meas_slope = assess_existing_slope_fit(raw_freqs, raw_mag, existing_hpf, kind="hpf")
            if fit_ok:
                slopes_ok = True
                status_msg = "Slopes look good — no change needed"
                xover.electrical_hpf_hz = float(existing_hpf)
                xover.electrical_slope_db = int(rep.dsp_state.hpf_slope_db or xover.electrical_slope_db)
                xover.electrical_type = rep.dsp_state.hpf_type or xover.electrical_type
                xover.notes = (
                    f"{status_msg} (measured ~{meas_slope:.1f} dB/oct matches 24 dB/oct LR target at {existing_hpf:.0f} Hz)."
                )

        plot_data = build_crossover_plot(
            raw_frequencies_hz=raw_freqs,
            raw_magnitude_db=raw_mag,
            corner_hz=xover.electrical_hpf_hz,
            electrical_slope_db=xover.electrical_slope_db,
            electrical_type=xover.electrical_type,
            kind="hpf",
            target_corner_hz=floor_res.recommended_hpf_hz,
        )

        # Apply identical lower HPF to all drivers in the pair; keep LPF OFF until Step 6 (unless Iterate already has LPF)
        for ch in pair_channels:
            ch.dsp_state.hpf_hz = xover.electrical_hpf_hz
            ch.dsp_state.hpf_slope_db = xover.electrical_slope_db
            ch.dsp_state.hpf_type = xover.electrical_type
            if session.tuning_mode != TuningMode.ITERATE:
                ch.dsp_state.lpf_hz = None
                ch.dsp_state.lpf_slope_db = None
                ch.dsp_state.lpf_type = None
            notes_by_id[ch.id] = xover.notes

        analyses.append(
            PairCrossoverAnalysis(
                pair_key=pair_key,
                measured_channel_id=rep.id,
                distortion_spike_hz=floor_res.distortion_spike_hz,
                passband_thd_pct=floor_res.passband_thd_pct,
                natural_rolloff_db_per_oct=xover.natural_rolloff_db_per_oct,
                electrical_hpf_hz=xover.electrical_hpf_hz,
                electrical_slope_db=xover.electrical_slope_db,
                electrical_type=xover.electrical_type,
                rationale=floor_res.rationale,
                mic_clipped_backoff=floor_res.mic_clipped_backoff,
                slopes_look_good=slopes_ok,
                status_message=status_msg,
                plot=CrossoverPlotDto(**asdict(plot_data)) if plot_data is not None else None,
            )
        )

    if unmeasured_pairs:
        warnings.append(
            f"No near-field sweep captured for: {', '.join(unmeasured_pairs)} — conservative safety defaults were used."
        )

    if 3 not in session.completed_steps:
        session.completed_steps.append(3)
    session.current_step = max(session.current_step, 4)
    record_change_and_flag_downstream(session, "lower_crossovers")
    store.save_session(session)

    adapter = ManualDspAdapter()
    card = adapter.format_lower_crossovers(session.channels, notes_by_id)
    hpf_margins = [
        round(a.electrical_hpf_hz - next((c.min_safe_hz for c in session.channels if c.id == a.measured_channel_id), 0.0), 1)
        for a in analyses
    ]
    any_below_min_safe = any(
        a.electrical_hpf_hz < c.min_safe_hz
        for a in analyses
        for c in session.channels
        if c.pair_key == a.pair_key
    )
    record_event(
        "solver",
        "lower_crossovers",
        {
            "session_id": session_id,
            "pairs": [a.pair_key for a in analyses],
            "pair_hpfs": {a.pair_key: a.electrical_hpf_hz for a in analyses},
            "min_hpf_margin_hz": min(hpf_margins) if hpf_margins else None,
            "any_below_min_safe": any_below_min_safe,
            "warnings_count": len(warnings),
            "warnings": warnings,
        },
    )
    return SolveLowerCrossoversResponse(analyses=analyses, dsp_card=card, session=session, warnings=warnings)


@router.post("/sessions/{session_id}/recalculate-hpf-slope", response_model=RecalculateHpfSlopeResponse)
async def recalculate_hpf_slope(
    request: Request,
    session_id: str,
    payload: RecalculateHpfSlopeRequest,
) -> RecalculateHpfSlopeResponse:
    """Recalculate electrical HPF slope/type when the user adjusts HPF frequency against raw MMM roll-off."""
    store = _get_store(request)
    session = _require_session(store, session_id)
    channel = _require_channel(session, payload.channel_id)
    if not math.isfinite(float(payload.hpf_hz)) or float(payload.hpf_hz) < channel.min_safe_hz:
        raise HTTPException(
            status_code=422,
            detail=f"HPF must be >= {channel.min_safe_hz:.0f} Hz for {channel.label}.",
        )
    raw_traces = store.list_traces(session_id, channel_id=channel.id, stage=TraceStage.RAW)
    raw_freqs: list[float] = []
    raw_mag: list[float] = []
    if raw_traces:
        try:
            raw_arrs = store.load_trace_arrays(raw_traces[-1].trace_id)
            raw_freqs = raw_arrs.get("fr_freqs", np.array([])).tolist()
            raw_mag = raw_arrs.get("fr_mag", np.array([])).tolist()
        except Exception:
            pass
    amb_freqs, amb_mag = _load_ambient_arrays(store, session)
    rec = solve_lower_crossover(
        channel=channel,
        raw_frequencies_hz=raw_freqs,
        raw_magnitude_db=raw_mag,
        target_hpf_hz=float(payload.hpf_hz),
        ambient_freqs_hz=amb_freqs,
        ambient_mag_db=amb_mag,
    )
    return RecalculateHpfSlopeResponse(
        channel_id=channel.id,
        hpf_hz=rec.electrical_hpf_hz,
        electrical_slope_db=rec.electrical_slope_db,
        electrical_type=rec.electrical_type,
        natural_rolloff_db_per_oct=rec.natural_rolloff_db_per_oct,
        notes=rec.notes,
    )


# ---- Step 4: Ruler Baseline TA & Level Matching ----

@router.post("/sessions/{session_id}/ruler-ta", response_model=RulerTaResponse)
async def solve_ruler_ta(
    request: Request,
    session_id: str,
    payload: RulerTaRequest,
) -> RulerTaResponse:
    store = _get_store(request)
    session = _require_session(store, session_id)
    ch_ids = {ch.id for ch in session.channels}
    provided = {cid: d for cid, d in payload.distances_cm.items() if cid in ch_ids}
    if not provided:
        raise HTTPException(status_code=422, detail="Enter distances for at least one channel before calculating delays.")
    for cid, dist_cm in provided.items():
        if not math.isfinite(float(dist_cm)) or float(dist_cm) <= 0.0 or float(dist_cm) > 600.0:
            raise HTTPException(
                status_code=422,
                detail=f"Distance for '{cid}' must be between 1 and 600 cm.",
            )

    delays = compute_ruler_delays(
        distances_cm=provided,
        channels=session.channels,
        speed_of_sound_mps=payload.speed_of_sound_mps,
    )
    warnings: list[str] = []
    vals = [float(v) for v in provided.values()]
    if any(v < 25.0 for v in vals):
        warnings.append(
            "One or more distances are under 25 cm — double-check you didn't enter inches while cm was selected."
        )
    if len(vals) >= 2 and (max(vals) - min(vals)) <= 1.0:
        warnings.append(
            "All speaker distances are nearly identical (0.00 ms delay) — verify tape measurements from the headrest."
        )
    if delays and max(delays.values()) > 12.0:
        warnings.append(
            "Calculated baseline delay exceeds 12 ms (~4 m path difference) — double-check your distance units."
        )

    notes: dict[str, str] = {}
    for ch in session.channels:
        if ch.id in provided:
            ch.distance_cm = float(provided[ch.id])
        if ch.id in delays:
            ch.dsp_state.delay_ms = delays[ch.id]
            notes[ch.id] = f"Measured distance {ch.distance_cm:.1f} cm"
    store.save_session(session)

    card = ManualDspAdapter().format_delays(
        title="Manual DSP: Enter Baseline Ruler Time Alignment",
        subtitle="Enter these rough distance-derived delays as a starting point before Step 5 Impulse TA.",
        channels=[c for c in session.channels if c.id in delays],
        notes_by_id=notes,
    )
    record_event(
        "solver",
        "ruler_ta",
        {"session_id": session_id, "delays_ms": delays, "warnings": warnings},
    )
    return RulerTaResponse(delays_ms=delays, dsp_card=card, session=session, warnings=warnings)


@router.post("/audio/signal/start")
async def start_test_signal(request: Request, payload: SignalStartRequest) -> dict[str, Any]:
    player = _get_player(request)
    try:
        return player.start(
            signal_type=payload.signal_type,
            level_dbfs=payload.level_dbfs,
            output_device=payload.output_device,
            highpass_hz=payload.highpass_hz,
            allow_full_scale=payload.allow_full_scale,
        )
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@router.get("/audio/signal/status")
async def get_test_signal_status(request: Request) -> dict[str, Any]:
    return _get_player(request).status()


@router.post("/audio/signal/stop")
async def stop_test_signal(request: Request) -> dict[str, Any]:
    return _get_player(request).stop()


@router.post("/sessions/{session_id}/audio/channel-id")
async def start_channel_id_pink_noise(
    request: Request,
    session_id: str,
    payload: ChannelIdPinkRequest,
) -> dict[str, Any]:
    """Play quiet band-limited pink noise to help the user confirm the correct speaker is unmuted."""
    store = _get_store(request)
    session = _require_session(store, session_id)
    if not payload.channel_id and not payload.pair_key:
        raise HTTPException(status_code=422, detail="Provide channel_id or pair_key for channel verification.")

    if payload.channel_id:
        ch = _require_channel(session, payload.channel_id)
        sig_type, safe_hpf, default_lvl = get_channel_id_pink_params(
            ch.driver_type,
            side=ch.side,
            active_hpf_hz=ch.dsp_state.hpf_hz,
        )
        target_label = ch.label
    else:
        pk = payload.pair_key or ""
        if pk == "full_system":
            sig_type = SignalType.UNCORRELATED_PINK
            safe_hpf = 20.0
            default_lvl = -26.0
            target_label = "Full System"
        else:
            pchs = [c for c in session.channels if c.pair_key == pk]
            if not pchs:
                raise HTTPException(status_code=404, detail=f"Pair '{pk}' not found in session.")
            hpfs = [
                get_channel_id_pink_params(c.driver_type, side=None, active_hpf_hz=c.dsp_state.hpf_hz)[1]
                for c in pchs
            ]
            safe_hpf = max(hpfs)
            default_lvl = -26.0
            sig_type = SignalType.PINK_MONO if len(pchs) == 1 else SignalType.UNCORRELATED_PINK
            target_label = pk.title()

    quiet_lvl = min(-18.0, float(payload.level_dbfs or default_lvl))
    if payload.dry_run:
        return {
            "playing": False,
            "target_label": target_label,
            "signal_type": sig_type.value,
            "level_dbfs": quiet_lvl,
            "highpass_hz": safe_hpf,
        }

    player = _get_player(request)
    try:
        res = player.start(
            signal_type=sig_type,
            level_dbfs=quiet_lvl,
            output_device=session.output_device,
            highpass_hz=safe_hpf,
        )
        res["target_label"] = target_label
        return res
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


def _compute_passband_spl(
    freqs_hz: list[float],
    mag_db: list[float],
    channel: ChannelConfig,
    ambient_freqs_hz: Optional[list[float]] = None,
    ambient_mag_db: Optional[list[float]] = None,
) -> float:
    """Compute K-weighted energy-average passband SPL (dB) within the driver's usable band."""
    if channel.driver_type == DriverType.SUBWOOFER:
        lo = float(channel.dsp_state.hpf_hz or 30.0)
        hi = float(channel.dsp_state.lpf_hz or 95.0)
    elif channel.driver_type == DriverType.TWEETER:
        lo = max(2500.0, float(channel.dsp_state.hpf_hz or channel.min_safe_hz) * 1.15)
        hi = 14000.0
    elif channel.driver_type == DriverType.MIDRANGE:
        lo = max(250.0, float(channel.dsp_state.hpf_hz or channel.min_safe_hz) * 1.15)
        hi = min(5000.0, float(channel.dsp_state.lpf_hz or 4500.0) * 0.85)
    else:
        lo = max(80.0, float(channel.dsp_state.hpf_hz or channel.min_safe_hz) * 1.15)
        hi = min(3500.0, float(channel.dsp_state.lpf_hz or 2500.0) * 0.85)
    return compute_k_weighted_energy_spl(
        freqs_hz,
        mag_db,
        lo,
        max(lo * 1.25, hi),
        use_k_weighting=(channel.driver_type != DriverType.SUBWOOFER),
        ambient_freqs_hz=ambient_freqs_hz,
        ambient_mag_db=ambient_mag_db,
        min_snr_db=8.0,
    )


@router.post("/sessions/{session_id}/measure/level", response_model=MeasureLevelResponse)
async def measure_channel_level(
    request: Request,
    session_id: str,
    payload: MeasureLevelRequest,
) -> MeasureLevelResponse:
    """Capture a band-limited MMM/RTA trace for Step 4 automated microphone level matching."""
    store = _get_store(request)
    session = _require_session(store, session_id)
    channel = _require_channel(session, payload.channel_id)
    pass_num = store.next_pass_number(session_id, channel.id, TraceStage.LEVEL_MATCH)
    label = store.format_trace_label(channel.id, TraceStage.LEVEL_MATCH, pass_num)
    player = _get_player(request)
    safe_hpf = max(get_driver_pink_noise_hpf(channel.driver_type), float(channel.dsp_state.hpf_hz or 0.0))
    sig_type = (
        SignalType.PINK_LEFT
        if channel.side == SpeakerSide.LEFT
        else (SignalType.PINK_RIGHT if channel.side == SpeakerSide.RIGHT else SignalType.PINK_MONO)
    )

    if payload.use_mock:
        mock_app = create_mock_rew_app(pro_licensed=False)
        transport = httpx.ASGITransport(app=mock_app)
        async with RewApiClient(base_url="http://rew.mock", transport=transport) as client:
            coord = MmmCoordinator(
                client=client,
                config=request.app.state.config,
                signal_player=None,
                uia_trigger=_MockTrigger(mock_app, title=label),
            )
            result, _ = await coord.capture_mmm(
                label=label,
                duration_s=0.05,
                averages=payload.averages,
                play_pink_noise=False,
                highpass_hz=safe_hpf,
            )
        bundle = _synthesize_driver_mock_bundle(channel, label, pass_number=pass_num)
        if bundle.frequency_response is not None:
            # Realistic left-side door proximity gain (+1.6 dB before trim, reflecting saved DSP gain_db)
            sim_offset = (1.6 if channel.side == SpeakerSide.LEFT else 0.0) + float(channel.dsp_state.gain_db)
            bundle.frequency_response.magnitude_db = [
                round(v + sim_offset, 2) for v in bundle.frequency_response.magnitude_db
            ]
        bundle.impulse_response = None
        bundle.distortion = None
        trigger_method = result.trigger_method
    else:
        with _suspend_mic_meter(request):
            has_sim = _has_sim_rew(request)
            try:
                async with _make_rew_client(request) as client:
                    coord = MmmCoordinator(
                        client=client,
                        config=request.app.state.config,
                        signal_player=None if has_sim else (player if payload.play_pink_noise else None),
                        uia_trigger=_get_uia_trigger(request),
                    )
                    result, bundle = await coord.capture_mmm(
                        label=label,
                        duration_s=payload.duration_s,
                        averages=payload.averages,
                        level_dbfs=payload.level_dbfs,
                        signal_type=sig_type,
                        output_device=session.output_device,
                        play_pink_noise=payload.play_pink_noise and not has_sim,
                        highpass_hz=safe_hpf,
                    )
                trigger_method = result.trigger_method
            except Exception as exc:
                raise_rew_http_error(exc, "REW level capture failed")

    _maybe_apply_software_cal(session, bundle)
    trace = store.save_trace(
        session_id=session_id,
        channel_id=channel.id,
        stage=TraceStage.LEVEL_MATCH,
        bundle=bundle,
        trigger_method=trigger_method,
        pass_number=pass_num,
    )
    if not payload.use_mock:
        await _cleanup_rew_measurement(request, trace.rew_measurement_id)
    snr_check = _check_trace_snr(store, session, bundle, channel)
    amb_freqs, amb_mag = _load_ambient_arrays(store, session)
    spl_db = (
        _compute_passband_spl(
            bundle.frequency_response.frequencies_hz,
            bundle.frequency_response.magnitude_db,
            channel,
            ambient_freqs_hz=amb_freqs,
            ambient_mag_db=amb_mag,
        )
        if bundle.frequency_response is not None
        else 0.0
    )
    return MeasureLevelResponse(trace=trace, channel_id=channel.id, passband_spl_db=spl_db, snr_check=snr_check)


@router.post("/sessions/{session_id}/solve/mic-levels", response_model=SolveMicLevelsResponse)
async def solve_mic_levels(
    request: Request,
    session_id: str,
) -> SolveMicLevelsResponse:
    """Compute exact cut-only (-dB) trim on louder channels from Step 4 mic measurements."""
    store = _get_store(request)
    session = _require_session(store, session_id)
    all_traces = store.list_traces(session_id)
    amb_freqs, amb_mag = _load_ambient_arrays(store, session)

    channel_spl_db: dict[str, float] = {}
    warnings: list[str] = []
    for ch in session.channels:
        ch_traces = [t for t in all_traces if t.channel_id == ch.id and t.has_fr]
        chosen = next((t for t in reversed(ch_traces) if t.stage == TraceStage.LEVEL_MATCH), None)
        if chosen is None:
            chosen = next((t for t in reversed(ch_traces) if t.stage == TraceStage.RAW), None)
        if chosen is None:
            continue
        arrs = store.load_trace_arrays(chosen.trace_id)
        if "fr_freqs" in arrs and "fr_mag" in arrs:
            channel_spl_db[ch.id] = _compute_passband_spl(
                arrs["fr_freqs"].tolist(),
                arrs["fr_mag"].tolist(),
                ch,
                ambient_freqs_hz=amb_freqs,
                ambient_mag_db=amb_mag,
            )

    if len(channel_spl_db) < 2:
        raise HTTPException(
            status_code=400,
            detail="Measure at least one stereo pair (L & R) with the mic before calculating level trims.",
        )

    from backend.dsp_targets.base import DspInstructionRow

    pairs: list[MicLevelPairTrimDto] = []
    rows: list[DspInstructionRow] = []
    seen_pairs: list[str] = []
    for ch in session.channels:
        if ch.pair_key not in seen_pairs:
            seen_pairs.append(ch.pair_key)

    for pk in seen_pairs:
        pchs = [c for c in session.channels if c.pair_key == pk]
        if len(pchs) < 2:
            mono = pchs[0]
            mono_spl = channel_spl_db.get(mono.id)
            if mono_spl is not None:
                pairs.append(
                    MicLevelPairTrimDto(
                        pair_key=pk,
                        label=mono.label,
                        left_channel_id=mono.id,
                        left_label=mono.label,
                        left_spl_db=mono_spl,
                        cut_db=0.0,
                        already_balanced=True,
                        guidance=f"{mono.label} measured {mono_spl:.1f} dB SPL (mono channel — cut gain only if overpowering in ear check).",
                    )
                )
            continue

        left_ch = next((c for c in pchs if c.side == SpeakerSide.LEFT), pchs[0])
        right_ch = next((c for c in pchs if c.side == SpeakerSide.RIGHT), pchs[1])
        l_spl = channel_spl_db.get(left_ch.id)
        r_spl = channel_spl_db.get(right_ch.id)
        if l_spl is None or r_spl is None:
            warnings.append(f"'{pk}' is missing a mic measurement on {'Left' if l_spl is None else 'Right'} — skipped.")
            continue

        diff = l_spl - r_spl
        cut_db = round(abs(diff), 1)
        if cut_db < 0.3:
            pairs.append(
                MicLevelPairTrimDto(
                    pair_key=pk,
                    label=pk.title(),
                    left_channel_id=left_ch.id,
                    left_label=left_ch.label,
                    left_spl_db=l_spl,
                    right_channel_id=right_ch.id,
                    right_label=right_ch.label,
                    right_spl_db=r_spl,
                    cut_db=0.0,
                    already_balanced=True,
                    guidance=f"Balanced within {cut_db:.1f} dB ({left_ch.label} {l_spl:.1f} dB vs {right_ch.label} {r_spl:.1f} dB). No cut needed.",
                )
            )
            continue

        louder = left_ch if diff > 0 else right_ch
        quieter = right_ch if diff > 0 else left_ch
        louder.dsp_state.gain_db = round(float(louder.dsp_state.gain_db) - cut_db, 1)
        guidance = (
            f"Cut {louder.label} by -{cut_db:.1f} dB (new DSP gain: {louder.dsp_state.gain_db:+.1f} dB) "
            f"to match {quieter.label} ({max(l_spl, r_spl):.1f} vs {min(l_spl, r_spl):.1f} dB SPL)."
        )
        pairs.append(
            MicLevelPairTrimDto(
                pair_key=pk,
                label=pk.title(),
                left_channel_id=left_ch.id,
                left_label=left_ch.label,
                left_spl_db=l_spl,
                right_channel_id=right_ch.id,
                right_label=right_ch.label,
                right_spl_db=r_spl,
                cut_channel_id=louder.id,
                cut_channel_label=louder.label,
                cut_db=cut_db,
                already_balanced=False,
                guidance=guidance,
            )
        )
        rows.append(
            DspInstructionRow(
                id=f"lvl_{louder.id}",
                channel_id=louder.id,
                channel_label=louder.label,
                setting="Channel Gain (Cut-Only)",
                value=f"-{cut_db:.1f} dB trim (Total {louder.dsp_state.gain_db:+.1f} dB)",
                notes=guidance,
            )
        )

    if 4 not in session.completed_steps:
        session.completed_steps.append(4)
    session.current_step = max(session.current_step, 5)
    record_change_and_flag_downstream(session, "levels", detail="Mic-measured cut-only trims")
    store.save_session(session)

    copy_lines = ["Channel\tSetting\tValue\tNotes"] + [
        f"{r.channel_label}\t{r.setting}\t{r.value}\t{r.notes}" for r in rows
    ]
    card = DspInstructionCard(
        title="Manual DSP: Enter Mic-Measured Cut-Only Level Trims",
        subtitle="Attenuate only the louder channel in each stereo pair so L and R match before Impulse TA.",
        mode="manual",
        warning_banner="Keep master head-unit volume locked — never change volume or boost gains during level matching.",
        rows=rows,
        copy_text="\n".join(copy_lines),
    )
    record_event(
        "solver",
        "mic_levels",
        {"session_id": session_id, "channel_spl_db": channel_spl_db, "pairs_count": len(pairs)},
    )
    return SolveMicLevelsResponse(
        channel_spl_db=channel_spl_db,
        pairs=pairs,
        dsp_card=card,
        warnings=warnings,
        session=session,
    )


@router.post("/sessions/{session_id}/level-check", response_model=TuningSession)
async def record_level_check(
    request: Request,
    session_id: str,
    payload: LevelCheckRequest,
) -> TuningSession:
    store = _get_store(request)
    session = _require_session(store, session_id)
    perc = payload.perception.strip().lower()

    if perc == "centered":
        trim_db = 0.0
        guidance = f"'{payload.target_key}' sounds centered. Proceed to the next pair or Step 5."
    elif perc == "left":
        trim_db = -0.5
        guidance = f"'{payload.target_key}' pulls Left — reduce Left channel gain by 0.5–1.0 dB in DSP and re-check."
    else:
        trim_db = -0.5
        guidance = f"'{payload.target_key}' pulls Right — reduce Right channel gain by 0.5–1.0 dB in DSP and re-check."

    session.level_checks.append(
        LevelCheckResult(
            target_key=payload.target_key,
            signal_type=payload.signal_type,
            perception=perc,
            recommended_trim_db=trim_db,
            guidance=guidance,
        )
    )
    if perc == "centered" and 4 not in session.completed_steps:
        session.completed_steps.append(4)
        session.current_step = max(session.current_step, 5)
    record_change_and_flag_downstream(session, "levels", detail=f"{payload.target_key}: {perc}")
    return store.save_session(session)


# ---- Step 5: Listening-Position Sweeps, 2-Pass Impulse TA & Ear-Check ----

@router.post("/sessions/{session_id}/measure/listening-position", response_model=MeasureResponse)
async def measure_listening_position(
    request: Request,
    session_id: str,
    payload: ChannelMeasureRequest,
) -> MeasureResponse:
    store = _get_store(request)
    session = _require_session(store, session_id)
    channel = _require_channel(session, payload.channel_id)
    stage = TraceStage.LP_TA_PASS2 if payload.pass_number == 2 else TraceStage.LP_TA_PASS1
    return await _capture_channel_measurement(request, session, channel, stage, payload)


@router.post("/sessions/{session_id}/solve/impulse-ta", response_model=SolveImpulseTaResponse)
async def solve_impulse_ta(
    request: Request,
    session_id: str,
    payload: SolveImpulseTaRequest,
) -> SolveImpulseTaResponse:
    store = _get_store(request)
    session = _require_session(store, session_id)

    # Pass 2 Lock: require Pass 1 Impulse TA before Pass 2 trace refinement
    if payload.pass_number >= 2 and "1" not in session.last_ta_solve_sig and not payload.measured_peaks_ms:
        raise HTTPException(
            status_code=422,
            detail="Complete Pass 1 Impulse TA before running Pass 2 (Refine).",
        )

    # Subwoofer is never time-aligned via Step 5 Impulse TA (stays on Step 4 ruler baseline
    # until Step 8 Crossover Summation); Midbass can also stay on ruler baseline if skipped.
    excluded_ids = {
        c.id
        for c in session.channels
        if c.driver_type == DriverType.SUBWOOFER
        or (not payload.include_midbass and c.driver_type == DriverType.MIDBASS)
    }

    peaks: dict[str, float] = {
        cid: val for cid, val in (payload.measured_peaks_ms or {}).items() if cid not in excluded_ids
    }
    trace_sig_parts: list[str] = []
    if not peaks:
        stage = TraceStage.LP_TA_PASS2 if payload.pass_number >= 2 else TraceStage.LP_TA_PASS1
        traces = store.list_traces(session_id, stage=stage)
        latest_tr_by_ch: dict[str, TraceRecord] = {}
        for tr in traces:
            if tr.channel_id not in excluded_ids and tr.peak_time_ms is not None:
                peaks[tr.channel_id] = tr.peak_time_ms
                latest_tr_by_ch[tr.channel_id] = tr
        trace_sig_parts = [f"{cid}:{tr.trace_id}" for cid, tr in sorted(latest_tr_by_ch.items())]

    if not peaks:
        raise HTTPException(
            status_code=400,
            detail="No Pass {} listening-position impulse measurements found for Tweeters/Midranges/Midbass.".format(
                payload.pass_number
            ),
        )

    solve_sig = (
        f"p{payload.pass_number}|mb={payload.include_midbass}|"
        + ",".join(f"{k}:{round(v, 3)}" for k, v in sorted(peaks.items()))
        + ("|" + ",".join(trace_sig_parts) if trace_sig_parts else "")
    )
    warnings: list[str] = []
    already_applied = session.last_ta_solve_sig.get(str(payload.pass_number)) == solve_sig

    before_delays = {ch.id: float(ch.dsp_state.delay_ms) for ch in session.channels}
    delay_deltas: dict[str, dict[str, float]] = {}

    if already_applied:
        updated_delays = {
            ch.id: ch.dsp_state.delay_ms
            for ch in session.channels
            if ch.id in peaks and ch.id not in excluded_ids
        }
        notes = {
            cid: f"Pass {payload.pass_number} already applied -> {val:.2f} ms (update DSP and re-sweep before solving again)."
            for cid, val in updated_delays.items()
        }
        for cid, val in updated_delays.items():
            delay_deltas[cid] = {"before_ms": round(val, 2), "delta_ms": 0.0, "after_ms": round(val, 2)}
        warnings.append(
            f"Pass {payload.pass_number} delays were already applied for these exact sweeps — update your DSP and re-sweep before solving again."
        )
    else:
        updated_delays, notes = compute_impulse_ta_pass(
            channels=session.channels,
            measured_peaks_ms=peaks,
            pass_number=payload.pass_number,
        )
        # Preserve ruler baseline delays for excluded bands (Subwoofer + skipped Midbass)
        updated_delays = {cid: d for cid, d in updated_delays.items() if cid not in excluded_ids}
        for ch in session.channels:
            if ch.id in updated_delays:
                bef = before_delays.get(ch.id, 0.0)
                aft = float(updated_delays[ch.id])
                delta = round(aft - bef, 2)
                ch.dsp_state.delay_ms = aft
                delay_deltas[ch.id] = {"before_ms": round(bef, 2), "delta_ms": delta, "after_ms": round(aft, 2)}
                if session.tuning_mode == TuningMode.ITERATE or bef > 0.0:
                    notes[ch.id] = f"Current {bef:.2f} ms → {delta:+.2f} ms → New Total {aft:.2f} ms. {notes.get(ch.id, '')}"
            elif ch.driver_type == DriverType.SUBWOOFER:
                notes[ch.id] = "Subwoofer kept on Step 4 ruler baseline delay; fine-tuned via Step 8 crossover summation."
            elif not payload.include_midbass and ch.driver_type == DriverType.MIDBASS:
                notes[ch.id] = "Midbass kept on Step 4 ruler baseline delay (user skipped blurred cabin impulse)."

        session.last_ta_solve_sig[str(payload.pass_number)] = solve_sig
        if payload.pass_number >= 2 and 5 not in session.completed_steps:
            session.completed_steps.append(5)
        record_change_and_flag_downstream(session, "impulse_ta", detail=f"Pass {payload.pass_number}")
        store.save_session(session)

    if any(d > 25.0 for d in updated_delays.values()):
        warnings.append(
            "Delay exceeds 25 ms — verify your Acoustic Timing Reference speaker stayed unmuted during sweeps."
        )

    card = ManualDspAdapter().format_delays(
        title=f"Manual DSP: Impulse Time Alignment (Pass {payload.pass_number})",
        subtitle=(
            "Enter these refined delays into your DSP, then run Pass 2 verification."
            if payload.pass_number == 1
            else "Pass 2 micro-refined delays applied. Perform the Ear-Check Sanity Loop below."
        ),
        channels=[c for c in session.channels if c.id in updated_delays],
        notes_by_id=notes,
        warning_banner=(
            "CRITICAL: Do NOT perform Phase Alignment yet! Step 6 EQ alters phase response — "
            "phase alignment happens in Step 8 after rough EQ."
        ),
    )
    record_event(
        "solver",
        "impulse_ta",
        {
            "session_id": session_id,
            "pass_number": payload.pass_number,
            "already_applied": already_applied,
            "delays_ms": updated_delays,
            "warnings": warnings,
        },
    )
    return SolveImpulseTaResponse(
        pass_number=payload.pass_number,
        delays_ms=updated_delays,
        delay_deltas=delay_deltas,
        dsp_card=card,
        session=session,
        warnings=warnings,
    )


@router.post("/sessions/{session_id}/ear-check", response_model=EarCheckResult)
async def submit_ear_check(
    request: Request,
    session_id: str,
    payload: EarCheckRequest,
) -> EarCheckResult:
    store = _get_store(request)
    session = _require_session(store, session_id)

    left = next(
        (c for c in session.channels if c.pair_key == payload.pair_key and c.side == SpeakerSide.LEFT),
        None,
    )
    right = next(
        (c for c in session.channels if c.pair_key == payload.pair_key and c.side == SpeakerSide.RIGHT),
        None,
    )
    res = evaluate_ear_check(
        pair_key=payload.pair_key,
        left_delay_ms=left.dsp_state.delay_ms if left else 0.0,
        right_delay_ms=right.dsp_state.delay_ms if right else 0.0,
        perception=payload.perception,
    )
    session.ear_checks.append(res)
    if res.recommend_level_recheck and 4 not in session.dirty_steps:
        session.dirty_steps.append(4)
    store.save_session(session)
    return res


# ---- Trace Listing & Plotting ----

@router.get("/sessions/{session_id}/traces", response_model=list[TraceRecord])
async def list_session_traces(request: Request, session_id: str) -> list[TraceRecord]:
    store = _get_store(request)
    session = _require_session(store, session_id)
    return _filter_traces_for_mode(session, store.list_traces(session_id))


@router.get("/sessions/{session_id}/traces/{trace_id}/plot")
async def get_trace_plot(request: Request, session_id: str, trace_id: str) -> dict[str, Any]:
    store = _get_store(request)
    _require_session(store, session_id)
    try:
        arrays = store.load_trace_arrays(trace_id)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    result: dict[str, Any] = {"trace_id": trace_id}
    if "fr_freqs" in arrays and "fr_mag" in arrays:
        freqs = arrays["fr_freqs"]
        mags = arrays["fr_mag"]
        # Resample onto 240 log-spaced bins (20 Hz - 20 kHz) for smooth UI charts
        mask = (freqs >= 18.0) & (freqs <= 20500.0) & np.isfinite(mags)
        if np.any(mask):
            grid = np.geomspace(20.0, 20000.0, 240)
            interp_mag = np.interp(grid, freqs[mask], mags[mask])
            fr_obj: dict[str, Any] = {
                "frequencies_hz": np.round(grid, 2).tolist(),
                "magnitude_db": np.round(interp_mag, 2).tolist(),
            }
            if "fr_phase" in arrays and len(arrays["fr_phase"]) == len(freqs):
                phases = arrays["fr_phase"]
                unwrapped = np.unwrap(np.deg2rad(phases[mask]))
                interp_phase = (np.rad2deg(np.interp(grid, freqs[mask], unwrapped)) + 180.0) % 360.0 - 180.0
                fr_obj["phase_deg"] = np.round(interp_phase, 1).tolist()
            result["fr"] = fr_obj
    if "dist_freqs" in arrays and "dist_thd_pct" in arrays:
        dist_obj: dict[str, Any] = {
            "frequencies_hz": np.round(arrays["dist_freqs"], 2).tolist(),
            "thd_percent": np.round(arrays["dist_thd_pct"], 3).tolist(),
        }
        n_dist = len(arrays["dist_freqs"])
        for arr_key, out_key in (("dist_h2_pct", "h2_pct"), ("dist_h3_pct", "h3_pct"), ("dist_h5_pct", "h5_pct")):
            if arr_key in arrays and len(arrays[arr_key]) == n_dist:
                dist_obj[out_key] = np.round(arrays[arr_key], 3).tolist()
        result["distortion"] = dist_obj
    if "ir_samples" in arrays:
        samples = np.asarray(arrays["ir_samples"], dtype=np.float64)
        meta = arrays.get("ir_meta", np.array([1.0 / 48000.0, 0.0, 0.0, 0.0]))
        dt_ms = float(meta[0]) * 1000.0 if float(meta[0]) > 0 else (1000.0 / 48000.0)
        start_ms = float(meta[1]) * 1000.0
        peak_idx = int(np.argmax(np.abs(samples))) if len(samples) > 0 else 0
        lo = max(0, peak_idx - 120)
        hi = min(len(samples), peak_idx + 240)
        times_ms = (start_ms + np.arange(lo, hi) * dt_ms).tolist()

        # Energy-Time Curve (ETC): normalized Hilbert analytic envelope in dB across 0..15 ms post-arrival
        etc_times_ms: list[float] = []
        etc_db: list[float] = []
        early_reflections: list[dict[str, float]] = []
        peak_time_val = round(float(meta[2]), 3)
        polarity = "+" if (len(samples) > 0 and float(samples[peak_idx]) >= 0.0) else "-"
        distance_cm = round(max(0.0, peak_time_val) * 34.3, 1)
        distance_in = round(distance_cm / 2.54, 1)

        if len(samples) > 8:
            win_samples = max(16, int(round(15.0 / max(dt_ms, 1e-4))))
            etc_lo = max(0, peak_idx - max(1, int(round(0.25 / max(dt_ms, 1e-4)))))
            etc_hi = min(len(samples), peak_idx + win_samples)
            seg = samples[etc_lo:etc_hi]
            n_seg = len(seg)
            if n_seg >= 8:
                fft_seg = np.fft.fft(seg)
                h = np.zeros(n_seg, dtype=np.float64)
                h[0] = 1.0
                if n_seg % 2 == 0:
                    h[1 : n_seg // 2] = 2.0
                    h[n_seg // 2] = 1.0
                else:
                    h[1 : (n_seg + 1) // 2] = 2.0
                env = np.abs(np.fft.ifft(fft_seg * h))
                peak_env = float(np.max(env))
                if peak_env > 1e-12:
                    t_rel = (np.arange(etc_lo, etc_hi) - peak_idx) * dt_ms
                    pos_mask = (t_rel >= 0.0) & (t_rel <= 15.0)
                    t_pos = t_rel[pos_mask]
                    db_pos = np.clip(20.0 * np.log10(np.maximum(env[pos_mask] / peak_env, 1e-4)), -40.0, 0.0)

                    # Early reflection peak finder in 0.10..10.0 ms above -15 dB (separated >= 0.15 ms)
                    ref_indices = np.where((t_pos >= 0.10) & (t_pos <= 10.0) & (db_pos > -15.0))[0]
                    cand_peaks: list[tuple[float, float]] = []
                    for r_idx in ref_indices:
                        if 0 < r_idx < len(db_pos) - 1:
                            if db_pos[r_idx] >= db_pos[r_idx - 1] and db_pos[r_idx] >= db_pos[r_idx + 1]:
                                cand_peaks.append((float(db_pos[r_idx]), float(t_pos[r_idx])))
                    cand_peaks.sort(key=lambda item: item[0], reverse=True)
                    kept: list[tuple[float, float]] = []
                    for lvl, tm in cand_peaks:
                        if all(abs(tm - prev_tm) >= 0.15 for _l, prev_tm in kept):
                            kept.append((lvl, tm))
                            if len(kept) >= 5:
                                break
                    kept.sort(key=lambda item: item[1])
                    early_reflections = [
                        {
                            "time_ms": round(tm, 2),
                            "level_db": round(lvl, 1),
                            "distance_delta_cm": round(tm * 34.3, 1),
                            "distance_delta_in": round((tm * 34.3) / 2.54, 1),
                        }
                        for lvl, tm in kept
                    ]

                    if len(t_pos) > 300:
                        bin_edges = np.linspace(0, len(t_pos), 301, dtype=int)
                        binned_t = [float(t_pos[min(len(t_pos) - 1, (a + b) // 2)]) for a, b in zip(bin_edges[:-1], bin_edges[1:]) if b > a]
                        binned_db = [float(np.max(db_pos[a:b])) for a, b in zip(bin_edges[:-1], bin_edges[1:]) if b > a]
                        etc_times_ms = [round(v, 3) for v in binned_t]
                        etc_db = [round(v, 2) for v in binned_db]
                    else:
                        etc_times_ms = [round(float(v), 3) for v in t_pos]
                        etc_db = [round(float(v), 2) for v in db_pos]

        result["impulse"] = {
            "times_ms": [round(t, 3) for t in times_ms],
            "samples": np.round(samples[lo:hi], 3).tolist(),
            "peak_time_ms": peak_time_val,
            "polarity": polarity,
            "distance_cm": distance_cm,
            "distance_in": distance_in,
            "etc_times_ms": etc_times_ms,
            "etc_db": etc_db,
            "early_reflections": early_reflections,
        }
    return result
