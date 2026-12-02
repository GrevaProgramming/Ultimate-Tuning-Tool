"""Phase 2 FastAPI routes for Steps 0-5, audio I/O, session management, and trace plotting."""

from __future__ import annotations

from dataclasses import asdict
import math
from pathlib import Path
from typing import Any, Optional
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
from backend.acoustic.distortion import analyze_nearfield_distortion
from backend.acoustic.safety import (
    STARTER_HPF_HZ,
    SafetyViolationError,
    detect_sweep_safety_issues,
    validate_pink_noise_hpf,
    validate_sweep_range,
)
from backend.acoustic.snr import SnrCheckResult, evaluate_snr
from backend.acoustic.time_align import (
    assess_impulse_clarity,
    compute_impulse_ta_pass,
    compute_ruler_delays,
    evaluate_ear_check,
)
from backend.audio.devices import (
    apply_calibration_correction,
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
    evaluate_peak_clipping,
)
from backend.config import AppConfig
from backend.diagnostics import record_event
from backend.dsp_targets.base import DspInstructionCard
from backend.dsp_targets.manual_dsp import ManualDspAdapter
from backend.paths import get_user_data_dir
from backend.rew_bridge.automation import (
    MmmCoordinator,
    SweepCoordinator,
    SweepTriggerBackend,
)
from backend.rew_bridge.client import RewApiClient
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


class UpdateSessionRequest(BaseModel):
    name: Optional[str] = None
    vehicle: Optional[str] = None
    current_step: Optional[int] = None
    completed_steps: Optional[list[int]] = None
    timing_ref_channel_id: Optional[str] = None
    tuning_mode: Optional[TuningMode] = None
    iterate_eq_strategy: Optional[str] = None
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
    clear_lpf: bool = False


class TopologyUpdateRequest(BaseModel):
    topology_preset: str
    dsp_mode: DspMode = DspMode.MANUAL
    input_device: Optional[str] = None
    output_device: Optional[str] = None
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
    rew_free_manual_rta_required: bool = False
    rew_free_rta_checklist: Optional[str] = None


class SolveLowerCrossoversRequest(BaseModel):
    channel_ids: Optional[list[str]] = None
    mic_clipped_by_pair: dict[str, bool] = Field(default_factory=dict)
    override_safety_warnings: bool = False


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


def _snr_band_for_channel(channel: Optional[ChannelConfig]) -> tuple[float, float]:
    if channel is None:
        return (80.0, 12000.0)
    if channel.driver_type == DriverType.SUBWOOFER:
        return (25.0, 140.0)
    if channel.driver_type == DriverType.MIDBASS:
        return (60.0, 600.0)
    if channel.driver_type == DriverType.MIDRANGE:
        return (250.0, 4000.0)
    if channel.driver_type == DriverType.TWEETER:
        return (1500.0, 14000.0)
    return (80.0, 12000.0)


def _maybe_apply_software_cal(session: TuningSession, bundle: MeasurementBundle) -> None:
    """Apply mic .cal curve in Python ONLY when confirmed REW did not already apply it."""
    if bundle.frequency_response and should_apply_software_cal(session.calibration_file):
        assert session.calibration_file is not None
        bundle.frequency_response.magnitude_db = apply_calibration_correction(
            bundle.frequency_response.frequencies_hz,
            bundle.frequency_response.magnitude_db,
            session.calibration_file.raw_content,
        )


def _check_trace_snr(
    store: SessionStore,
    session: TuningSession,
    bundle: MeasurementBundle,
    channel: Optional[ChannelConfig] = None,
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
    return evaluate_snr(
        signal_freqs_hz=bundle.frequency_response.frequencies_hz,
        signal_spl_db=bundle.frequency_response.magnitude_db,
        ambient_freqs_hz=amb["fr_freqs"].tolist(),
        ambient_spl_db=amb["fr_mag"].tolist(),
        band_hz=_snr_band_for_channel(channel),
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

    trace_label = store.format_trace_label(channel.id, stage, pass_num)

    clip_check: Optional[MicClipCheckResult] = None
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
                    start_freq_hz=req.start_freq_hz,
                    end_freq_hz=req.end_freq_hz,
                    level_dbfs=req.level_dbfs,
                    use_acoustic_timing_ref=req.use_acoustic_timing_ref,
                )
            )
        bundle = _synthesize_driver_mock_bundle(channel, trace_label, pass_number=pass_num)
        if (
            stage == TraceStage.NEARFIELD_DISTORTION
            and not req.simulate_missing_hpf
            and bundle.frequency_response is not None
        ):
            starter_hz = STARTER_HPF_HZ.get(channel.driver_type, 80.0)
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
        has_sim = _has_sim_rew(request)
        skip_local_monitor = has_sim or is_wasapi_exclusive_device(session.input_device)
        monitor = (
            MicPeakMonitor(input_device=session.input_device)
            if (stage == TraceStage.NEARFIELD_DISTORTION and not skip_local_monitor)
            else None
        )
        if monitor is not None:
            monitor.start()
        rew_input_levels: Optional[dict[str, Any]] = None
        try:
            async with _make_rew_client(request) as client:
                coord = SweepCoordinator(
                    client=client,
                    config=request.app.state.config,
                    uia_trigger=_get_uia_trigger(request),
                    poll_interval_s=0.02 if has_sim else 0.5,
                )
                result, bundle = await coord.capture_sweep(
                    SweepRequest(
                        label=trace_label,
                        start_freq_hz=req.start_freq_hz,
                        end_freq_hz=req.end_freq_hz,
                        level_dbfs=req.level_dbfs,
                        use_acoustic_timing_ref=req.use_acoustic_timing_ref,
                    )
                )
                if stage == TraceStage.NEARFIELD_DISTORTION:
                    rew_input_levels = await client.get_input_levels()
            trigger_method = result.trigger_method
        except Exception as exc:
            if monitor is not None:
                monitor.stop()
            raise HTTPException(status_code=502, detail=f"REW capture failed: {exc}") from exc
        if monitor is not None:
            monitor.stop()
            local_clip_check = monitor.result()
        else:
            local_clip_check = None

        if stage == TraceStage.NEARFIELD_DISTORTION:
            if req.simulate_clip:
                clip_check = evaluate_peak_clipping(-0.1, monitored=True)
            else:
                # Prefer REW's own measurement peak/headroom telemetry (avoids WASAPI Exclusive collision)
                raw_meta = bundle.summary.raw_metadata or {}
                headroom = raw_meta.get("headroom_db") or raw_meta.get("inputHeadroomDb")
                rew_clipped = raw_meta.get("clipped")
                if rew_clipped is None and rew_input_levels:
                    rew_clipped = rew_input_levels.get("clipped")
                    if headroom is None:
                        headroom = rew_input_levels.get("headroomDb") or rew_input_levels.get("headroom_db")

                if rew_clipped is True:
                    clip_check = evaluate_peak_clipping(0.0, monitored=True)
                elif isinstance(headroom, (int, float)) and float(headroom) <= abs(CLIP_THRESHOLD_DBFS):
                    clip_check = evaluate_peak_clipping(-float(headroom), monitored=True)
                elif isinstance(headroom, (int, float)):
                    clip_check = evaluate_peak_clipping(-float(headroom), monitored=True)
                elif rew_input_levels and isinstance(rew_input_levels.get("inputPeakDbfs"), (int, float)):
                    clip_check = evaluate_peak_clipping(float(rew_input_levels["inputPeakDbfs"]), monitored=True)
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
    )
    snr_check = _check_trace_snr(store, session, bundle, channel)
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
        safety_warnings=list(safety_rep.warnings) if safety_rep else [],
    )


# ---- Session CRUD ----

@router.get("/sessions", response_model=list[TuningSession])
async def list_sessions(request: Request) -> list[TuningSession]:
    return _get_store(request).list_sessions()


@router.post("/sessions", response_model=TuningSession)
async def create_session(request: Request, payload: CreateSessionRequest) -> TuningSession:
    return _get_store(request).create_session(
        name=payload.name,
        vehicle=payload.vehicle,
        topology_preset=payload.topology_preset,
        dsp_mode=payload.dsp_mode,
        tuning_mode=payload.tuning_mode,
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
    if payload.tuning_mode is not None:
        session.tuning_mode = payload.tuning_mode
    if payload.iterate_eq_strategy is not None:
        if payload.iterate_eq_strategy not in ("bypass", "subtract_imported"):
            raise HTTPException(
                status_code=422,
                detail="iterate_eq_strategy must be 'bypass' or 'subtract_imported'.",
            )
        session.iterate_eq_strategy = payload.iterate_eq_strategy
    if payload.notes is not None:
        session.notes = payload.notes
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
        if item.hpf_hz is not None:
            if item.hpf_hz < ch.min_safe_hz or item.hpf_hz > 18000.0:
                raise HTTPException(
                    status_code=422,
                    detail=f"HPF {item.hpf_hz} Hz is outside safe range [{ch.min_safe_hz}, 18000] Hz for {ch.label}.",
                )
            ch.dsp_state.hpf_hz = float(item.hpf_hz)
            ch.dsp_state.hpf_slope_db = int(item.hpf_slope_db or ch.dsp_state.hpf_slope_db or 24)
            ch.dsp_state.hpf_type = item.hpf_type or ch.dsp_state.hpf_type or "Linkwitz-Riley"
        if item.lpf_hz is not None:
            if item.lpf_hz < 25.0 or item.lpf_hz > 20000.0:
                raise HTTPException(status_code=422, detail=f"LPF {item.lpf_hz} Hz is out of range for {ch.label}.")
            ch.dsp_state.lpf_hz = float(item.lpf_hz)
            ch.dsp_state.lpf_slope_db = int(item.lpf_slope_db or ch.dsp_state.lpf_slope_db or 24)
            ch.dsp_state.lpf_type = item.lpf_type or ch.dsp_state.lpf_type or "Linkwitz-Riley"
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


@router.delete("/sessions/{session_id}")
async def delete_session(request: Request, session_id: str) -> dict[str, bool]:
    deleted = _get_store(request).delete_session(session_id)
    if not deleted:
        raise HTTPException(status_code=404, detail=f"Session '{session_id}' not found.")
    return {"deleted": True}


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
async def get_audio_devices() -> dict[str, Any]:
    return list_audio_devices()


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

    next_hpf = float(payload.hpf_hz) if payload.hpf_hz is not None else st.hpf_hz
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
    prev_preset = session.topology_preset
    session.topology_preset = payload.topology_preset
    session.dsp_mode = payload.dsp_mode
    session.input_device = payload.input_device
    session.output_device = payload.output_device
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
                await client.set_active_audio_devices(
                    input_device=payload.input_device,
                    output_device=payload.output_device,
                )
        except Exception:
            pass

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
            raise HTTPException(status_code=502, detail=f"REW Ambient RTA capture failed: {exc}") from exc

    _maybe_apply_software_cal(session, bundle)
    trace = store.save_trace(
        session_id=session_id,
        channel_id="cabin_ambient",
        stage=TraceStage.AMBIENT_BASELINE,
        bundle=bundle,
        trigger_method=trigger_method,
        pass_number=pass_num,
    )
    if bundle.frequency_response and bundle.frequency_response.magnitude_db:
        session.ambient_noise_floor_db = round(float(np.median(bundle.frequency_response.magnitude_db)), 2)
    session.ambient_baseline_trace_id = trace.trace_id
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
            raise HTTPException(status_code=502, detail=f"REW Raw MMM capture failed: {exc}") from exc

    _maybe_apply_software_cal(session, bundle)
    trace = store.save_trace(
        session_id=session.session_id,
        channel_id=channel.id,
        stage=TraceStage.RAW,
        bundle=bundle,
        trigger_method=trigger_method,
        pass_number=pass_num,
    )
    snr_check = _check_trace_snr(store, session, bundle, channel)
    safety_rep = (
        detect_sweep_safety_issues(
            channel=channel,
            frequencies_hz=bundle.frequency_response.frequencies_hz,
            magnitude_db=bundle.frequency_response.magnitude_db,
            check_starter_hpf=False,
        )
        if bundle.frequency_response is not None
        else None
    )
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
        safety_warnings=list(safety_rep.warnings) if safety_rep else [],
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
        )
        slopes_ok = False
        status_msg: Optional[str] = None
        existing_hpf = rep.dsp_state.hpf_hz
        if (
            session.tuning_mode == TuningMode.ITERATE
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


def _compute_passband_spl(freqs_hz: list[float], mag_db: list[float], channel: ChannelConfig) -> float:
    """Compute energy-average passband SPL (dB) for a driver within its usable acoustic band."""
    f = np.asarray(freqs_hz, dtype=np.float64)
    m = np.asarray(mag_db, dtype=np.float64)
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
    mask = (f >= lo) & (f <= max(lo * 1.25, hi)) & np.isfinite(m)
    if not np.any(mask):
        mask = np.isfinite(m)
    vals = m[mask]
    return round(float(np.median(vals)), 2)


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
            raise HTTPException(status_code=502, detail=f"REW level capture failed: {exc}") from exc

    _maybe_apply_software_cal(session, bundle)
    trace = store.save_trace(
        session_id=session_id,
        channel_id=channel.id,
        stage=TraceStage.LEVEL_MATCH,
        bundle=bundle,
        trigger_method=trigger_method,
        pass_number=pass_num,
    )
    snr_check = _check_trace_snr(store, session, bundle, channel)
    spl_db = (
        _compute_passband_spl(
            bundle.frequency_response.frequencies_hz,
            bundle.frequency_response.magnitude_db,
            channel,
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
    _require_session(store, session_id)
    return store.list_traces(session_id)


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
        result["distortion"] = {
            "frequencies_hz": np.round(arrays["dist_freqs"], 2).tolist(),
            "thd_percent": np.round(arrays["dist_thd_pct"], 3).tolist(),
        }
    if "ir_samples" in arrays:
        samples = arrays["ir_samples"]
        meta = arrays.get("ir_meta", np.array([1.0 / 48000.0, 0.0, 0.0, 0.0]))
        dt_ms = float(meta[0]) * 1000.0
        start_ms = float(meta[1]) * 1000.0
        peak_idx = int(np.argmax(np.abs(samples))) if len(samples) > 0 else 0
        lo = max(0, peak_idx - 120)
        hi = min(len(samples), peak_idx + 240)
        times_ms = (start_ms + np.arange(lo, hi) * dt_ms).tolist()
        result["impulse"] = {
            "times_ms": [round(t, 3) for t in times_ms],
            "samples": np.round(samples[lo:hi], 3).tolist(),
            "peak_time_ms": round(float(meta[2]), 3),
        }
    return result
