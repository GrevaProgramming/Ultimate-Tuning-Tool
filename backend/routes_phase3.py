"""Phase 3 FastAPI routes for Steps 6-8 (Target Curves, MMM/RTA, Unsmoothed EQ, LPF, Phase)."""

from __future__ import annotations

from dataclasses import asdict
import math
from typing import Any, Optional

from fastapi import APIRouter, HTTPException, Request
import httpx
import numpy as np
from pydantic import BaseModel, Field

from backend.acoustic.crossovers import (
    assess_existing_slope_fit,
    build_crossover_plot,
    solve_upper_crossover,
)
from backend.acoustic.eq_engine import (
    EqEngineResult,
    LrDipCompensationOffer,
    PeqBand,
    _detect_nulls_and_spikes,
    apply_lr_mirror_cut,
    apply_peq_cascade,
    average_fr_traces,
    compute_system_headroom_plan,
    compute_weakest_speaker_target_shift,
    detect_lr_dip_compensation_offer,
    enforce_lr_eq_divergence_guardrail,
    evaluate_channel_electrical_peak,
    fractional_octave_smooth,
    parse_rew_peq_txt,
    rbj_hpf_mag_db,
    recompute_predicted_eq_curve,
    recommended_isp_margin_db,
    run_unsmoothed_eq_engine,
)
from backend.acoustic.phase import (
    InterPairPhaseResult,
    IntraPairPhaseResult,
    SubAlignTrial,
    evaluate_sub_midbass_step,
    solve_inter_pair_phase,
    solve_intra_pair_phase,
)
from backend.acoustic.safety import (
    SafetyViolationError,
    detect_sweep_safety_issues,
    validate_sweep_range,
)
from backend.acoustic.targets import (
    compute_pair_target_curve,
    evaluate_target_curve,
    get_target_curve,
    list_target_curves,
    parse_rew_house_curve_txt,
)
from backend.audio.generator import SignalType, get_driver_pink_noise_hpf
from backend.diagnostics import record_event
from backend.dsp_targets.base import DspInstructionCard, DspInstructionRow
from backend.dsp_targets.manual_dsp import ManualDspAdapter
from backend.rew_bridge.automation import MmmCoordinator, SweepCoordinator, SweepTriggerBackend
from backend.rew_bridge.client import RewApiClient
from backend.rew_bridge.mock_rew import create_mock_rew_app
from backend.rew_bridge.models import SweepRequest
from backend.routes_phase2 import (
    ChannelMeasureRequest,
    CrossoverPlotDto,
    MeasureResponse,
    SnrCheckResult,
    _check_trace_snr,
    _cleanup_rew_measurement,
    _filter_traces_for_mode,
    _finalize_sweep_snr_and_warnings,
    _get_player,
    _get_store,
    _get_uia_trigger,
    _has_sim_rew,
    _load_ambient_arrays,
    _make_rew_client,
    _maybe_apply_software_cal,
    _require_channel,
    _require_session,
    _suspend_mic_meter,
    _synthesize_driver_mock_bundle,
    raise_rew_http_error,
)
from backend.session.dependencies import record_change_and_flag_downstream
from backend.session.models import (
    ChannelConfig,
    DriverType,
    SpeakerSide,
    TraceRecord,
    TraceStage,
    TuningMode,
    TuningSession,
    default_max_peq_bands,
)

router = APIRouter(prefix="/api", tags=["phase3"])


class TargetCurveResponse(BaseModel):
    id: str
    name: str
    rank: int
    sound_tag: str
    description: str
    preview_freqs_hz: list[float]
    preview_offsets_db: list[float]


class UpdateTargetCurveRequest(BaseModel):
    target_curve_id: str
    max_boost_db: float = 4.5


class ImportTargetCurveRequest(BaseModel):
    filename: str = "house_curve.txt"
    content: str
    name: Optional[str] = None


class ImportTargetCurveResponse(BaseModel):
    curve: TargetCurveResponse
    session: TuningSession


class MmmMeasureRequest(BaseModel):
    channel_id: str
    duration_s: float = 6.0
    averages: int = 30
    level_dbfs: float = -20.0
    play_pink_noise: bool = True
    use_mock: bool = False


class SolveEqRequest(BaseModel):
    channel_id: str
    target_curve_id: Optional[str] = None
    max_boost_db: Optional[float] = None
    max_bands: Optional[int] = Field(default=None, ge=1, le=31)
    target_level_offset_db: Optional[float] = Field(default=None, ge=-15.0, le=15.0)
    cut_only: Optional[bool] = None
    rolloff_protection: Optional[bool] = None
    protective_hpf_enabled: Optional[bool] = None
    protective_hpf_hz: Optional[float] = Field(default=None, ge=20.0, le=500.0)
    protective_hpf_slope_db: Optional[int] = Field(default=None, ge=12, le=24)
    higher_accuracy: Optional[bool] = None
    power_averages: Optional[int] = Field(default=None, ge=1, le=12)
    use_weakest_speaker_leveling: bool = True
    refine_in_place: bool = True
    append_refinement: bool = False


class NullMaskDto(BaseModel):
    center_hz: float
    low_hz: float
    high_hz: float
    depth_db: float
    reason: str


class ReflectionSpikeDto(BaseModel):
    freq_hz: float
    prominence_db: float
    q: float
    cut_db: float
    reason: str


class PeqBandDto(BaseModel):
    freq_hz: float
    gain_db: float
    q: float
    role: str
    notes: str
    pass_number: Optional[int] = None
    band_index: Optional[int] = None
    change_status: Optional[str] = None
    prev_freq_hz: Optional[float] = None
    prev_gain_db: Optional[float] = None
    prev_q: Optional[float] = None


class ChannelHeadroomDto(BaseModel):
    channel_id: str
    channel_label: str
    peq_peak_db: float
    channel_gain_db: float
    net_peak_db: float
    peak_freq_hz: float
    exceeds_zero_dbfs: bool


class SystemHeadroomDto(BaseModel):
    safe: bool
    max_net_peak_db: float
    limiting_channel_id: Optional[str] = None
    limiting_channel_label: Optional[str] = None
    limiting_freq_hz: Optional[float] = None
    recommended_uniform_trim_db: float = 0.0
    channels: list[ChannelHeadroomDto] = Field(default_factory=list)


class LrDipCompensationOfferDto(BaseModel):
    pair_key: str
    weaker_channel_id: str
    weaker_channel_label: str
    stronger_channel_id: str
    stronger_channel_label: str
    center_hz: float
    asymmetry_db: float
    proposed_cut_db: float
    proposed_q: float
    summary: str


class MirrorDipRequest(BaseModel):
    pair_key: str
    apply: bool
    undo: bool = False
    max_bands: int = 10


class MirrorDipResponse(BaseModel):
    pair_key: str
    status: str  # "applied" | "dismissed" | "undone"
    stronger_channel_id: Optional[str] = None
    bands: list[PeqBandDto] = Field(default_factory=list)
    frequencies_hz: list[float] = Field(default_factory=list)
    predicted_db: list[float] = Field(default_factory=list)
    dsp_card: Optional[DspInstructionCard] = None
    headroom: Optional[SystemHeadroomDto] = None
    session: TuningSession


class SolveEqResponse(BaseModel):
    channel_id: str
    target_curve_id: str
    max_boost_db: float
    frequencies_hz: list[float]
    raw_db: list[float]
    smoothed_db: list[float]
    target_db: list[float]
    predicted_db: list[float]
    null_masks: list[NullMaskDto]
    reflection_spikes: list[ReflectionSpikeDto]
    bands: list[PeqBandDto]
    removed_bands: list[PeqBandDto] = Field(default_factory=list)
    dsp_card: DspInstructionCard
    session: TuningSession
    max_bands_budget: int = 10
    rms_before_db: Optional[float] = None
    rms_after_db: Optional[float] = None
    refined_in_place: bool = False
    is_pass2_refinement: bool = False
    traces_averaged: int = 1
    limiting_channel_id: Optional[str] = None
    limiting_channel_label: Optional[str] = None
    target_shift_db: float = 0.0
    low_end_capped: bool = True
    detected_lf_rolloff_hz: Optional[float] = None
    detected_hf_rolloff_hz: Optional[float] = None
    protective_hpf_hz: Optional[float] = None
    protective_hpf_slope_db: int = 12
    protective_hpf_active: bool = False
    electrical_peak_db: float = 0.0
    electrical_peak_freq_hz: float = 1000.0
    used_imported_peq_subtraction: bool = False
    pair_target_db: list[float] = Field(default_factory=list)
    unshifted_target_db: list[float] = Field(default_factory=list)
    headroom: Optional[SystemHeadroomDto] = None
    lr_divergence_warning: Optional[str] = None
    lr_dip_compensation_offer: Optional[LrDipCompensationOfferDto] = None
    warnings: list[str] = Field(default_factory=list)


class PairTargetCurveDto(BaseModel):
    pair_key: str
    label: str
    hpf_hz: Optional[float] = None
    lpf_hz: Optional[float] = None
    offsets_db: list[float] = Field(default_factory=list)


class WeakestSpeakerAlignmentDto(BaseModel):
    limiting_channel_id: str
    limiting_channel_label: str
    system_offset_db: float
    median_offset_db: float
    downward_shift_db: float
    explanation: str


class PairTargetsResponse(BaseModel):
    target_curve_id: str
    frequencies_hz: list[float]
    house_curve_db: list[float]
    pairs: list[PairTargetCurveDto] = Field(default_factory=list)
    system_alignment: Optional[WeakestSpeakerAlignmentDto] = None


class ImportChannelPeqRequest(BaseModel):
    filename: str = "existing_peq.txt"
    content: str


class UpperCrossoverDto(BaseModel):
    channel_id: str
    next_up_channel_id: Optional[str]
    natural_hf_rolloff_db_per_oct: float
    electrical_lpf_hz: Optional[float]
    electrical_slope_db: Optional[int]
    electrical_type: Optional[str]
    notes: str
    slopes_look_good: bool = False
    status_message: Optional[str] = None
    plot: Optional[CrossoverPlotDto] = None


class SolveUpperCrossoversResponse(BaseModel):
    analyses: list[UpperCrossoverDto]
    dsp_card: DspInstructionCard
    session: TuningSession
    warnings: list[str] = Field(default_factory=list)


class IntraPairPhaseDto(BaseModel):
    pair_key: str
    left_channel_id: str
    right_channel_id: str
    mean_phase_error_before_deg: float
    mean_phase_error_after_deg: float
    invert_right_polarity: bool
    recommended_delay_tweak_ms: float
    target_channel_id: str
    guidance: str


class InterPairPhaseDto(BaseModel):
    lower_label: str
    upper_label: str
    crossover_hz: float
    phase_diff_before_deg: float
    phase_diff_after_deg: float
    invert_lower_polarity: bool
    recommended_delay_tweak_ms: float
    target_channel_ids: list[str]
    guidance: str
    sum_freqs_hz: list[float] = Field(default_factory=list)
    sum_before_db: list[float] = Field(default_factory=list)
    sum_after_db: list[float] = Field(default_factory=list)
    driver_a_db: list[float] = Field(default_factory=list)
    driver_b_db: list[float] = Field(default_factory=list)
    sum_gain_at_xo_db: float = 0.0
    geometric_null_detected: bool = False
    geometric_null_freq_hz: Optional[float] = None
    geometric_null_warning: Optional[str] = None


class SolvePhaseResponse(BaseModel):
    intra_pair: list[IntraPairPhaseDto]
    inter_pair: list[InterPairPhaseDto]
    dsp_card: DspInstructionCard
    session: TuningSession
    warnings: list[str] = Field(default_factory=list)


class _MockRtaTrigger(SweepTriggerBackend):
    def __init__(self, mock_app: Any) -> None:
        self.mock_app = mock_app

    def dismiss_blocking_dialogs(self) -> int:
        return 0

    def trigger_rew_measure(self) -> None:
        pass

    def trigger_rew_rta(self, action: str = "toggle") -> None:
        if action == "start":
            self.mock_app.state.rta_state["running"] = True
            self.mock_app.state.rta_state["has_data"] = True
        elif action == "stop":
            self.mock_app.state.rta_state["running"] = False


class _MockPhaseTrigger(SweepTriggerBackend):
    def __init__(self, mock_app: Any, title: str) -> None:
        self.mock_app = mock_app
        self.title = title

    def dismiss_blocking_dialogs(self) -> int:
        return 0

    def trigger_rew_measure(self) -> None:
        self.mock_app.state.add_synthetic_measurement(title=self.title)

    def trigger_rew_rta(self, action: str = "toggle") -> None:
        pass


@router.get("/targets", response_model=list[TargetCurveResponse])
async def get_targets() -> list[TargetCurveResponse]:
    preview_freqs = np.geomspace(20.0, 20000.0, 64).round(1).tolist()
    return [
        TargetCurveResponse(
            id=c.id,
            name=c.name,
            rank=c.rank,
            sound_tag=c.sound_tag,
            description=c.description,
            preview_freqs_hz=preview_freqs,
            preview_offsets_db=[round(v, 2) for v in evaluate_target_curve(c.id, preview_freqs)],
        )
        for c in list_target_curves()
    ]


@router.post("/sessions/{session_id}/channels/{channel_id}/import-peq", response_model=TuningSession)
async def import_channel_existing_peq(
    request: Request,
    session_id: str,
    channel_id: str,
    payload: ImportChannelPeqRequest,
) -> TuningSession:
    """Import an existing REW Generic PEQ .txt file for Iterate Mode subtraction/unification."""
    store = _get_store(request)
    session = _require_session(store, session_id)
    ch = _require_channel(session, channel_id)
    bands = parse_rew_peq_txt(payload.content)
    if not bands:
        raise HTTPException(
            status_code=422,
            detail=f"No valid 'Filter N: ON PK Fc ... Gain ... Q ...' lines found in '{payload.filename}'.",
        )
    session.imported_peq_by_channel[ch.id] = bands
    session.iterate_eq_strategy = "subtract_imported"
    return store.save_session(session)


@router.delete("/sessions/{session_id}/channels/{channel_id}/import-peq", response_model=TuningSession)
async def clear_channel_existing_peq(
    request: Request,
    session_id: str,
    channel_id: str,
) -> TuningSession:
    """Remove imported existing PEQ bands for a channel."""
    store = _get_store(request)
    session = _require_session(store, session_id)
    _require_channel(session, channel_id)
    session.imported_peq_by_channel.pop(channel_id, None)
    if not session.imported_peq_by_channel:
        session.iterate_eq_strategy = "bypass"
    return store.save_session(session)


@router.get("/sessions/{session_id}/pair-targets", response_model=PairTargetsResponse)
async def get_session_pair_targets(request: Request, session_id: str) -> PairTargetsResponse:
    """Return LR24-shaped per-pair target curves and weakest-speaker system alignment."""
    store = _get_store(request)
    session = _require_session(store, session_id)
    curve_id = session.selected_target_curve_id
    freqs = np.geomspace(20.0, 20000.0, 96).round(1).tolist()
    house_db = np.round(
        np.asarray(evaluate_target_curve(curve_id, freqs, custom_curve=session.custom_target_curve), dtype=np.float64),
        2,
    ).tolist()

    # Build one shaped curve per unique pair_key ordered lowest band -> highest band
    pairs_map: dict[str, list[ChannelConfig]] = {}
    for ch in session.channels:
        pairs_map.setdefault(ch.pair_key, []).append(ch)
    ordered_pairs = sorted(pairs_map.items(), key=lambda kv: _BAND_ORDER.get(kv[1][0].driver_type, 1))

    pair_dtos: list[PairTargetCurveDto] = []
    for pk, pchs in ordered_pairs:
        rep = pchs[0]
        hpf = rep.dsp_state.hpf_hz or (rep.min_safe_hz if rep.driver_type != DriverType.SUBWOOFER else None)
        lpf = rep.dsp_state.lpf_hz
        shaped = compute_pair_target_curve(
            curve_id=curve_id,
            frequencies_hz=freqs,
            hpf_hz=hpf,
            lpf_hz=lpf,
            custom_curve=session.custom_target_curve,
        )
        pair_dtos.append(
            PairTargetCurveDto(
                pair_key=pk,
                label=pk.replace("_", " ").title(),
                hpf_hz=hpf,
                lpf_hz=lpf,
                offsets_db=shaped,
            )
        )

    # Compute weakest-speaker alignment across all currently measured channels
    all_traces = _filter_traces_for_mode(session, store.list_traces(session_id))
    specs: list[tuple[str, str, list[float], list[float], Optional[float], Optional[float]]] = []
    for ch in session.channels:
        ch_traces = [t for t in all_traces if t.channel_id == ch.id and t.has_fr]
        chosen = None
        for st in (TraceStage.MMM_EQ, TraceStage.LP_TA_PASS2, TraceStage.LP_TA_PASS1, TraceStage.RAW):
            matches = [t for t in ch_traces if t.stage == st]
            if matches:
                chosen = matches[-1]
                break
        if chosen is not None:
            arrs = store.load_trace_arrays(chosen.trace_id)
            if "fr_freqs" in arrs and "fr_mag" in arrs:
                specs.append((
                    ch.id,
                    ch.label,
                    arrs["fr_freqs"].tolist(),
                    arrs["fr_mag"].tolist(),
                    ch.dsp_state.hpf_hz or ch.min_safe_hz,
                    ch.dsp_state.lpf_hz,
                ))

    sys_align: Optional[WeakestSpeakerAlignmentDto] = None
    if len(specs) >= 2:
        plan = compute_weakest_speaker_target_shift(
            specs,
            target_curve_id=curve_id,
            max_boost_db=session.max_boost_db,
            custom_target_curve=session.custom_target_curve,
        )
        if plan is not None:
            sys_align = WeakestSpeakerAlignmentDto(
                limiting_channel_id=plan.limiting_channel_id,
                limiting_channel_label=plan.limiting_channel_label,
                system_offset_db=plan.system_offset_db,
                median_offset_db=plan.median_offset_db,
                downward_shift_db=plan.downward_shift_db,
                explanation=(
                    f"Lowering the target curve by {plan.downward_shift_db:.1f} dB to match your weakest speaker "
                    f"({plan.limiting_channel_label}) instead of over-boosting it to keep up with the rest."
                ),
            )

    return PairTargetsResponse(
        target_curve_id=curve_id,
        frequencies_hz=freqs,
        house_curve_db=house_db,
        pairs=pair_dtos,
        system_alignment=sys_align,
    )


@router.patch("/sessions/{session_id}/target-curve", response_model=TuningSession)
async def update_target_curve(
    request: Request,
    session_id: str,
    payload: UpdateTargetCurveRequest,
) -> TuningSession:
    store = _get_store(request)
    session = _require_session(store, session_id)
    if payload.target_curve_id == "custom":
        if not session.custom_target_curve:
            raise HTTPException(status_code=400, detail="No custom house curve imported for this session yet.")
    else:
        try:
            spec = get_target_curve(payload.target_curve_id)
            payload_id = spec.id
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        session.selected_target_curve_id = payload_id
        session.max_boost_db = float(np.clip(payload.max_boost_db, 0.0, 6.0))
        return store.save_session(session)
    session.selected_target_curve_id = "custom"
    session.max_boost_db = float(np.clip(payload.max_boost_db, 0.0, 6.0))
    return store.save_session(session)


@router.post("/sessions/{session_id}/target-curve/import", response_model=ImportTargetCurveResponse)
async def import_target_curve(
    request: Request,
    session_id: str,
    payload: ImportTargetCurveRequest,
) -> ImportTargetCurveResponse:
    """Import a custom REW house curve (.txt) into the active tuning session."""
    store = _get_store(request)
    session = _require_session(store, session_id)
    base_name = payload.name or payload.filename.rsplit(".", 1)[0]
    try:
        spec = parse_rew_house_curve_txt(payload.content, name=base_name)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    preview_freqs = np.geomspace(20.0, 20000.0, 64).round(1).tolist()
    preview_offsets = [
        round(v, 2)
        for v in evaluate_target_curve(
            "custom",
            preview_freqs,
            custom_curve={"anchor_freqs_hz": list(spec.anchor_freqs_hz), "anchor_offsets_db": list(spec.anchor_offsets_db)},
        )
    ]
    custom_dict = {
        "id": "custom",
        "name": spec.name,
        "rank": spec.rank,
        "sound_tag": spec.sound_tag,
        "description": spec.description,
        "anchor_freqs_hz": list(spec.anchor_freqs_hz),
        "anchor_offsets_db": list(spec.anchor_offsets_db),
        "preview_freqs_hz": preview_freqs,
        "preview_offsets_db": preview_offsets,
    }
    session.custom_target_curve = custom_dict
    session.selected_target_curve_id = "custom"
    store.save_session(session)

    curve_dto = TargetCurveResponse(
        id=spec.id,
        name=spec.name,
        rank=spec.rank,
        sound_tag=spec.sound_tag,
        description=spec.description,
        preview_freqs_hz=preview_freqs,
        preview_offsets_db=preview_offsets,
    )
    return ImportTargetCurveResponse(curve=curve_dto, session=session)


@router.post("/sessions/{session_id}/measure/mmm", response_model=MeasureResponse)
async def measure_mmm(
    request: Request,
    session_id: str,
    payload: MmmMeasureRequest,
) -> MeasureResponse:
    store = _get_store(request)
    session = _require_session(store, session_id)
    channel = _require_channel(session, payload.channel_id)
    pass_num = store.next_pass_number(session_id, channel.id, TraceStage.MMM_EQ)
    label = store.format_trace_label(channel.id, TraceStage.MMM_EQ, pass_num)
    player = _get_player(request)

    if payload.use_mock:
        mock_app = create_mock_rew_app(pro_licensed=False)
        transport = httpx.ASGITransport(app=mock_app)
        async with RewApiClient(base_url="http://rew.mock", transport=transport) as client:
            coord = MmmCoordinator(
                client=client,
                config=request.app.state.config,
                signal_player=None,
                uia_trigger=_MockRtaTrigger(mock_app),
            )
            result, _ = await coord.capture_mmm(
                label=label,
                duration_s=0.05,
                averages=payload.averages,
                play_pink_noise=False,
            )
        bundle = _synthesize_driver_mock_bundle(channel, label, pass_number=pass_num)
        bundle.impulse_response = None
        bundle.distortion = None
        trigger_method = result.trigger_method
    else:
        with _suspend_mic_meter(request):
            safe_hpf = channel.dsp_state.hpf_hz or get_driver_pink_noise_hpf(channel.driver_type)
            sig_type = (
                SignalType.PINK_LEFT
                if channel.side == SpeakerSide.LEFT
                else (SignalType.PINK_RIGHT if channel.side == SpeakerSide.RIGHT else SignalType.PINK_MONO)
            )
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
                raise_rew_http_error(exc, "REW MMM/RTA capture failed")

    _maybe_apply_software_cal(session, bundle)
    trace = store.save_trace(
        session_id=session_id,
        channel_id=channel.id,
        stage=TraceStage.MMM_EQ,
        bundle=bundle,
        trigger_method=trigger_method,
        pass_number=pass_num,
    )
    if not payload.use_mock:
        await _cleanup_rew_measurement(request, trace.rew_measurement_id)
    if channel.pair_key in session.lr_dip_resolution_by_pair or channel.pair_key in session.lr_dip_offers_by_pair:
        session.lr_dip_resolution_by_pair.pop(channel.pair_key, None)
        session.lr_dip_offers_by_pair.pop(channel.pair_key, None)
        store.save_session(session)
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
    )
    if snr_check is not None or sweep_warn:
        trace = (
            store.update_trace_metadata(
                trace.trace_id,
                snr_passed=(
                    snr_check.passed if snr_check is not None else (False if sweep_warn else trace.snr_passed)
                ),
                snr_margin_db=snr_check.snr_margin_db if snr_check is not None else trace.snr_margin_db,
                snr_warning=sweep_warn or (snr_check.warning if snr_check is not None else trace.snr_warning),
            )
            or trace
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


def _resolve_max_bands(requested: Optional[int], session: TuningSession) -> int:
    if requested is not None:
        return max(1, min(31, int(requested)))
    if session.max_peq_bands_per_channel is not None:
        return max(1, min(31, int(session.max_peq_bands_per_channel)))
    return default_max_peq_bands(session.dsp_mode, session.tuning_mode)


def _peq_band_to_dict(b: PeqBand, pass_number: Optional[int] = None) -> dict[str, Any]:
    d: dict[str, Any] = {
        "freq_hz": b.freq_hz,
        "gain_db": b.gain_db,
        "q": b.q,
        "role": b.role,
        "notes": b.notes,
        "pass_number": int(pass_number if pass_number is not None else (b.pass_number or 1)),
    }
    if b.band_index is not None:
        d["band_index"] = int(b.band_index)
    if b.change_status is not None:
        d["change_status"] = b.change_status
    if b.prev_freq_hz is not None:
        d["prev_freq_hz"] = b.prev_freq_hz
    if b.prev_gain_db is not None:
        d["prev_gain_db"] = b.prev_gain_db
    if b.prev_q is not None:
        d["prev_q"] = b.prev_q
    return d


def _should_refine_in_place(
    *,
    refine_in_place: bool,
    append_refinement: bool,
    prior_bands: list[dict[str, Any]],
    prev_trace_sig: Optional[str],
    chosen_list: list[TraceRecord],
) -> bool:
    """Refine in-place when new post-EQ trace(s) are disjoint from the previously solved trace(s)."""
    if not refine_in_place or append_refinement or not prior_bands:
        return False
    if not prev_trace_sig:
        return False
    prev_ids = {tid for tid in prev_trace_sig.split(",") if tid}
    cur_ids = {t.trace_id for t in chosen_list}
    return bool(prev_ids and cur_ids and prev_ids.isdisjoint(cur_ids))


def _merge_peq_pass_bands(
    existing_bands: list[dict[str, Any]],
    new_bands: list[dict[str, Any]],
    append_refinement: bool,
) -> list[dict[str, Any]]:
    """Preserve earlier PEQ passes as pass blocks when append_refinement=True, else emit Pass 1."""
    if not append_refinement or not existing_bands:
        return [{**b, "pass_number": 1} for b in new_bands]
    prior = [{**b, "pass_number": int(b.get("pass_number") or 1)} for b in existing_bands]
    next_pass = max(int(b.get("pass_number") or 1) for b in prior) + 1
    return prior + [{**b, "pass_number": next_pass} for b in new_bands]


@router.delete("/sessions/{session_id}/channels/{channel_id}/mmm-traces")
async def reset_channel_mmm_traces(
    request: Request,
    session_id: str,
    channel_id: str,
    preserve_peq: bool = False,
) -> dict[str, Any]:
    """Discard saved MMM_EQ traces for one channel; clears PEQ bands unless preserve_peq=True."""
    store = _get_store(request)
    session = _require_session(store, session_id)
    ch = _require_channel(session, channel_id)
    deleted = store.delete_channel_traces(session_id, ch.id, TraceStage.MMM_EQ)
    if not preserve_peq:
        session.peq_bands_by_channel.pop(ch.id, None)
        session.peq_solved_trace_sig_by_channel.pop(ch.id, None)
        session.peq_applied_during_trace_by_channel.pop(ch.id, None)
        session.detected_lf_rolloff_by_channel.pop(ch.id, None)
        session.detected_hf_rolloff_by_channel.pop(ch.id, None)
        session.protective_hpf_by_channel.pop(ch.id, None)
        session.protective_hpf_applied_during_trace_by_channel.pop(ch.id, None)
        any_active_bands = any(
            any(b.get("change_status") != "removed" for b in (bs or []))
            for bs in session.peq_bands_by_channel.values()
        )
        if not any_active_bands or session.tuning_mode == TuningMode.EQ_ONLY:
            _reset_stale_headroom_trim(session, eff_cut_only=True)
    session.lr_dip_resolution_by_pair.pop(ch.pair_key, None)
    session.lr_dip_offers_by_pair.pop(ch.pair_key, None)
    store.save_session(session)
    return {
        "deleted_count": deleted,
        "channel_id": ch.id,
        "headroom": _build_headroom_dto(session),
        "session": session,
    }


def _channel_fr_trace_sig(all_traces: list[TraceRecord], channel_id: str, avg_n: int = 12) -> str:
    for st in (TraceStage.MMM_EQ, TraceStage.LP_TA_PASS2, TraceStage.LP_TA_PASS1, TraceStage.RAW):
        matches = [t for t in all_traces if t.channel_id == channel_id and t.has_fr and t.stage == st]
        if matches:
            return ",".join(t.trace_id for t in matches[-avg_n:])
    return ""


def _pair_trace_sig(all_traces: list[TraceRecord], left_id: str, right_id: str) -> str:
    return f"{_channel_fr_trace_sig(all_traces, left_id)}|{_channel_fr_trace_sig(all_traces, right_id)}"


def _current_pair_trace_sig(store: Any, session: TuningSession, pair_key: str) -> str:
    all_traces = _filter_traces_for_mode(session, store.list_traces(session.session_id))
    pchs = [c for c in session.channels if c.pair_key == pair_key]
    left_ch = next((c for c in pchs if c.side == SpeakerSide.LEFT), None)
    right_ch = next((c for c in pchs if c.side == SpeakerSide.RIGHT), None)
    if left_ch and right_ch:
        return _pair_trace_sig(all_traces, left_ch.id, right_ch.id)
    return ""


def _reset_stale_headroom_trim(session: TuningSession, eff_cut_only: bool) -> None:
    """Clear or unwind stale uniform headroom trims when re-solving or enabling Cut-Only Mode."""
    if session.tuning_mode == TuningMode.EQ_ONLY:
        for ch in session.channels:
            ch.dsp_state.gain_db = 0.0
        session.applied_headroom_trim_db = 0.0
        return
    applied_trim = float(getattr(session, "applied_headroom_trim_db", 0.0))
    if eff_cut_only and applied_trim < -0.01:
        for ch in session.channels:
            ch.dsp_state.gain_db = round(min(0.0, ch.dsp_state.gain_db - applied_trim), 2)
        session.applied_headroom_trim_db = 0.0


def _build_headroom_dto(session: TuningSession) -> SystemHeadroomDto:
    hr_plan = compute_system_headroom_plan(
        session.channels,
        session.peq_bands_by_channel,
        isp_margin_db=recommended_isp_margin_db(
            session.peq_bands_by_channel,
            cut_only=bool(getattr(session, "cut_only", False)),
        ),
        protective_hpf_by_channel=getattr(session, "protective_hpf_by_channel", None),
    )
    return SystemHeadroomDto(
        safe=hr_plan.safe,
        max_net_peak_db=hr_plan.max_net_peak_db,
        limiting_channel_id=hr_plan.limiting_channel_id,
        limiting_channel_label=hr_plan.limiting_channel_label,
        limiting_freq_hz=hr_plan.limiting_freq_hz,
        recommended_uniform_trim_db=hr_plan.recommended_uniform_trim_db,
        channels=[ChannelHeadroomDto(**asdict(a)) for a in hr_plan.channels],
    )


def _recompute_channel_predicted(
    store: Any,
    session: TuningSession,
    ch: ChannelConfig,
    bands: list[PeqBand],
) -> tuple[list[float], list[float]]:
    ch_traces = _filter_traces_for_mode(session, store.list_traces(session.session_id, channel_id=ch.id))
    chosen_list: list[TraceRecord] = []
    for st in (TraceStage.MMM_EQ, TraceStage.LP_TA_PASS2, TraceStage.LP_TA_PASS1, TraceStage.RAW):
        matches = [t for t in ch_traces if t.stage == st and t.has_fr]
        if matches:
            chosen_list = matches[-12:]
            break
    if not chosen_list:
        return [], []
    loaded: list[tuple[list[float], list[float], Optional[list[float]]]] = []
    for tr in chosen_list:
        arrs = store.load_trace_arrays(tr.trace_id)
        f_tr = arrs["fr_freqs"].tolist()
        m_tr = arrs["fr_mag"].tolist()
        p_tr = (
            arrs["fr_phase"].tolist()
            if "fr_phase" in arrs and len(arrs["fr_phase"]) == len(f_tr)
            else None
        )
        loaded.append((f_tr, m_tr, p_tr))
    if len(loaded) >= 2:
        freqs, mags, _avg_p = average_fr_traces(loaded)
    else:
        freqs, mags, _p = loaded[0]
    existing_peq = (
        session.imported_peq_by_channel.get(ch.id)
        if session.tuning_mode == TuningMode.ITERATE and session.iterate_eq_strategy == "subtract_imported"
        else None
    )
    return recompute_predicted_eq_curve(
        freqs,
        mags,
        bands,
        existing_peq_bands=existing_peq,
        protective_hpf=session.protective_hpf_by_channel.get(ch.id),
    )


def _load_ambient_fr(
    store: SessionStore,
    session_id: str,
    traces: Optional[list[TraceRecord]] = None,
    session: Optional[TuningSession] = None,
) -> tuple[Optional[list[float]], Optional[list[float]]]:
    """Load the latest saved ambient noise-floor FR arrays for SNR masking, if available."""
    source_traces = traces if traces is not None else store.list_traces(session_id)
    if session is not None:
        source_traces = _filter_traces_for_mode(session, source_traces)
    amb_matches = [t for t in source_traces if t.stage == TraceStage.AMBIENT_BASELINE and t.has_fr]
    if not amb_matches:
        return None, None
    arrs = store.load_trace_arrays(amb_matches[-1].trace_id)
    if "fr_freqs" not in arrs or "fr_mag" not in arrs:
        return None, None
    return arrs["fr_freqs"].tolist(), arrs["fr_mag"].tolist()


@router.post("/sessions/{session_id}/solve/eq", response_model=SolveEqResponse)
async def solve_unsmoothed_eq(
    request: Request,
    session_id: str,
    payload: SolveEqRequest,
) -> SolveEqResponse:
    store = _get_store(request)
    session = _require_session(store, session_id)
    channel = _require_channel(session, payload.channel_id)

    traces = _filter_traces_for_mode(session, store.list_traces(session_id, channel_id=channel.id))
    if payload.power_averages is not None:
        avg_n = payload.power_averages
    elif payload.higher_accuracy is False:
        avg_n = 1
    else:
        avg_n = 12

    chosen_list: list[TraceRecord] = []
    for st in (TraceStage.MMM_EQ, TraceStage.LP_TA_PASS2, TraceStage.LP_TA_PASS1, TraceStage.RAW):
        matches = [t for t in traces if t.stage == st and t.has_fr]
        if matches:
            chosen_list = matches[-avg_n:]
            break

    if not chosen_list:
        raise HTTPException(
            status_code=400,
            detail=f"No frequency response measurement found for '{channel.label}'. Capture MMM first.",
        )

    loaded_for_avg: list[tuple[list[float], list[float], Optional[list[float]]]] = []
    for tr in chosen_list:
        arrays = store.load_trace_arrays(tr.trace_id)
        f_tr = arrays["fr_freqs"].tolist()
        m_tr = arrays["fr_mag"].tolist()
        p_tr = (
            arrays["fr_phase"].tolist()
            if "fr_phase" in arrays and len(arrays["fr_phase"]) == len(f_tr)
            else None
        )
        loaded_for_avg.append((f_tr, m_tr, p_tr))

    if len(loaded_for_avg) >= 2:
        freqs, mags, avg_phase = average_fr_traces(loaded_for_avg)
        phase: Optional[list[float]] = avg_phase if avg_phase else None
    else:
        freqs, mags, phase = loaded_for_avg[0]

    curve_id = payload.target_curve_id or session.selected_target_curve_id
    max_boost = payload.max_boost_db if payload.max_boost_db is not None else session.max_boost_db
    if "target_level_offset_db" in payload.model_fields_set:
        eff_target_offset_db: Optional[float] = (
            None
            if payload.target_level_offset_db is None
            else round(float(payload.target_level_offset_db), 2)
        )
    else:
        eff_target_offset_db = getattr(session, "target_level_offset_db", None)
    eff_cut_only = (
        bool(payload.cut_only)
        if payload.cut_only is not None
        else bool(getattr(session, "cut_only", False))
    )
    eff_max_boost = 0.0 if eff_cut_only else max_boost
    eff_rolloff_prot = (
        bool(payload.rolloff_protection)
        if payload.rolloff_protection is not None
        else bool(getattr(session, "rolloff_protection", True))
    )
    eff_prot_hpf_enabled = (
        bool(payload.protective_hpf_enabled)
        if payload.protective_hpf_enabled is not None
        else bool(getattr(session, "protective_hpf_enabled", True))
    )
    if "protective_hpf_hz" in payload.model_fields_set:
        eff_prot_hpf_hz = round(float(payload.protective_hpf_hz), 1) if payload.protective_hpf_hz is not None else None
    else:
        eff_prot_hpf_hz = getattr(session, "protective_hpf_hz", None)
    eff_prot_hpf_slope = (
        12
        if int(
            payload.protective_hpf_slope_db
            if payload.protective_hpf_slope_db is not None
            else getattr(session, "protective_hpf_slope_db", 12)
        )
        <= 12
        else 24
    )

    # System-wide weakest-speaker target curve leveling
    limiting_id: Optional[str] = None
    limiting_label: Optional[str] = None
    target_shift_db = 0.0
    forced_offset: Optional[float] = None
    if payload.use_weakest_speaker_leveling:
        all_traces = _filter_traces_for_mode(session, store.list_traces(session_id))
        specs: list[tuple[str, str, list[float], list[float], Optional[float], Optional[float]]] = []
        for sch in session.channels:
            sch_traces = [t for t in all_traces if t.channel_id == sch.id and t.has_fr]
            sch_chosen = None
            for st in (TraceStage.MMM_EQ, TraceStage.LP_TA_PASS2, TraceStage.LP_TA_PASS1, TraceStage.RAW):
                m_st = [t for t in sch_traces if t.stage == st]
                if m_st:
                    sch_chosen = m_st[-1]
                    break
            if sch_chosen is not None:
                if sch.id == channel.id:
                    specs.append((sch.id, sch.label, freqs, mags, sch.dsp_state.hpf_hz or sch.min_safe_hz, sch.dsp_state.lpf_hz))
                else:
                    s_arrs = store.load_trace_arrays(sch_chosen.trace_id)
                    if "fr_freqs" in s_arrs and "fr_mag" in s_arrs:
                        specs.append((
                            sch.id,
                            sch.label,
                            s_arrs["fr_freqs"].tolist(),
                            s_arrs["fr_mag"].tolist(),
                            sch.dsp_state.hpf_hz or sch.min_safe_hz,
                            sch.dsp_state.lpf_hz,
                        ))
        if len(specs) >= 2:
            plan = compute_weakest_speaker_target_shift(
                specs,
                target_curve_id=curve_id,
                max_boost_db=eff_max_boost,
                custom_target_curve=session.custom_target_curve,
                center_anchor=(session.tuning_mode == TuningMode.EQ_ONLY),
            )
            if plan is not None:
                forced_offset = plan.system_offset_db
                limiting_id = plan.limiting_channel_id
                limiting_label = plan.limiting_channel_label
                target_shift_db = plan.downward_shift_db

    existing_peq = (
        session.imported_peq_by_channel.get(channel.id)
        if session.tuning_mode == TuningMode.ITERATE and session.iterate_eq_strategy == "subtract_imported"
        else None
    )
    resolved_max_bands = _resolve_max_bands(payload.max_bands, session)
    prior_bands = session.peq_bands_by_channel.get(channel.id, [])
    current_trace_sig = ",".join(t.trace_id for t in chosen_list)
    prev_trace_sig = session.peq_solved_trace_sig_by_channel.get(channel.id)
    use_in_place = (
        _should_refine_in_place(
            refine_in_place=payload.refine_in_place,
            append_refinement=payload.append_refinement,
            prior_bands=prior_bands,
            prev_trace_sig=prev_trace_sig,
            chosen_list=chosen_list,
        )
        if existing_peq is None
        else False
    )
    if use_in_place:
        applied_during_trace = [b for b in prior_bands if b.get("change_status") != "removed"]
        eff_existing_peq = existing_peq
        prior_prot = session.protective_hpf_by_channel.get(channel.id)
        applied_hpf_during_trace = (
            dict(prior_prot)
            if isinstance(prior_prot, dict) and prior_prot.get("enabled", True) and float(prior_prot.get("freq_hz") or 0.0) > 0.0
            else None
        )
        locked_lf = session.detected_lf_rolloff_by_channel.get(channel.id)
        locked_hf = session.detected_hf_rolloff_by_channel.get(channel.id)
    elif existing_peq is None and current_trace_sig == prev_trace_sig:
        applied_during_trace = list(session.peq_applied_during_trace_by_channel.get(channel.id, []))
        eff_existing_peq = applied_during_trace or None
        applied_hpf_during_trace = session.protective_hpf_applied_during_trace_by_channel.get(channel.id)
        is_pass2_trace = bool(applied_during_trace) or bool(applied_hpf_during_trace)
        locked_lf = session.detected_lf_rolloff_by_channel.get(channel.id) if is_pass2_trace else None
        locked_hf = session.detected_hf_rolloff_by_channel.get(channel.id) if is_pass2_trace else None
    else:
        applied_during_trace = []
        eff_existing_peq = existing_peq
        applied_hpf_during_trace = None
        locked_lf = None
        locked_hf = None
    is_pass2_refinement = bool(use_in_place or applied_during_trace or applied_hpf_during_trace)

    amb_freqs, amb_mags = _load_ambient_fr(store, session_id, session=session)
    eq_res = run_unsmoothed_eq_engine(
        frequencies_hz=freqs,
        magnitude_db=mags,
        target_curve_id=curve_id,
        phase_deg=phase,
        hpf_hz=channel.dsp_state.hpf_hz if (channel.dsp_state.hpf_hz and channel.dsp_state.hpf_hz > 0) else min(35.0, float(channel.min_safe_hz)),
        lpf_hz=channel.dsp_state.lpf_hz,
        max_boost_db=eff_max_boost,
        max_bands=resolved_max_bands,
        forced_target_offset_db=forced_offset,
        custom_target_curve=session.custom_target_curve,
        existing_peq_bands=eff_existing_peq,
        previous_peq_bands=prior_bands if use_in_place else None,
        refine_in_place=use_in_place,
        ambient_freqs_hz=amb_freqs,
        ambient_mag_db=amb_mags,
        target_level_offset_db=eff_target_offset_db,
        rolloff_protection=eff_rolloff_prot,
        protective_hpf_enabled=eff_prot_hpf_enabled,
        protective_hpf_hz=eff_prot_hpf_hz,
        protective_hpf_slope_db=eff_prot_hpf_slope,
        driver_type=channel.driver_type.value,
        locked_lf_rolloff_hz=locked_lf,
        locked_hf_rolloff_hz=locked_hf,
        existing_protective_hpf=applied_hpf_during_trace,
    )

    lr_div_warn: Optional[str] = None
    lr_dip_offer_dto: Optional[LrDipCompensationOfferDto] = None
    if channel.side in (SpeakerSide.LEFT, SpeakerSide.RIGHT):
        peer_ch = next(
            (
                c
                for c in session.channels
                if c.pair_key == channel.pair_key
                and c.id != channel.id
                and c.side in (SpeakerSide.LEFT, SpeakerSide.RIGHT)
            ),
            None,
        )
        if peer_ch is not None:
            all_traces_solo = _filter_traces_for_mode(session, store.list_traces(session_id))
            peer_chosen = None
            for st in (TraceStage.MMM_EQ, TraceStage.LP_TA_PASS2, TraceStage.LP_TA_PASS1, TraceStage.RAW):
                m_st = [t for t in all_traces_solo if t.channel_id == peer_ch.id and t.has_fr and t.stage == st]
                if m_st:
                    peer_chosen = m_st[-1]
                    break
            peer_saved = session.peq_bands_by_channel.get(peer_ch.id)
            if peer_chosen is not None or peer_saved is not None:
                peer_bands = [
                    PeqBand(
                        freq_hz=float(b["freq_hz"]),
                        gain_db=float(b["gain_db"]),
                        q=float(b["q"]),
                        role=str(b.get("role", "tonal_shape")),
                        notes=str(b.get("notes", "")),
                    )
                    for b in (peer_saved or [])
                ]
                if peer_chosen is not None:
                    p_arrs = store.load_trace_arrays(peer_chosen.trace_id)
                    pf = np.asarray(p_arrs["fr_freqs"], dtype=np.float64)
                    pm = np.asarray(p_arrs["fr_mag"], dtype=np.float64)
                    order_p = np.argsort(pf)
                    pf, pm = pf[order_p], pm[order_p]
                    p_grid = np.geomspace(max(20.0, float(pf[0])), min(20000.0, float(pf[-1])), 288)
                    p_raw = np.interp(p_grid, pf, pm)
                    p_smooth = fractional_octave_smooth(p_grid, p_raw, fraction_oct=1.0 / 3.0)
                    p_lo = float(peer_ch.dsp_state.hpf_hz or peer_ch.min_safe_hz)
                    p_hi = float(peer_ch.dsp_state.lpf_hz or 16000.0)
                    p_nulls, _ = _detect_nulls_and_spikes(p_grid, p_raw, p_smooth, None, p_lo, p_hi)
                    p_freqs_list = np.round(p_grid, 2).tolist()
                    p_raw_list = np.round(p_raw, 2).tolist()
                    p_pred_list = np.round(apply_peq_cascade(p_grid, p_raw, peer_bands), 2).tolist()
                else:
                    p_grid = np.asarray(eq_res.frequencies_hz, dtype=np.float64)
                    p_raw = np.asarray(eq_res.target_db, dtype=np.float64)
                    p_nulls = []
                    p_freqs_list = eq_res.frequencies_hz
                    p_raw_list = np.round(p_raw, 2).tolist()
                    p_pred_list = np.round(apply_peq_cascade(p_grid, p_raw, peer_bands), 2).tolist()

                peer_res = EqEngineResult(
                    target_curve_id=curve_id,
                    max_boost_db=max_boost,
                    frequencies_hz=p_freqs_list,
                    raw_db=p_raw_list,
                    smoothed_db=p_raw_list,
                    target_db=p_raw_list,
                    predicted_db=p_pred_list,
                    null_masks=p_nulls,
                    bands=peer_bands,
                )
                lo_shared = max(
                    float(channel.dsp_state.hpf_hz or channel.min_safe_hz),
                    float(peer_ch.dsp_state.hpf_hz or peer_ch.min_safe_hz),
                )
                hi_shared = min(
                    float(channel.dsp_state.lpf_hz or 16000.0),
                    float(peer_ch.dsp_state.lpf_hz or 16000.0),
                )
                left_res, right_res = (eq_res, peer_res) if channel.side == SpeakerSide.LEFT else (peer_res, eq_res)
                lr_div_warn = enforce_lr_eq_divergence_guardrail(
                    left_res,
                    right_res,
                    passband_lo_hz=lo_shared,
                    passband_hi_hz=hi_shared,
                    max_divergence_db=6.0,
                )
                if peer_saved is not None:
                    peer_new_dicts = [
                        {"freq_hz": b.freq_hz, "gain_db": b.gain_db, "q": b.q, "role": b.role, "notes": b.notes}
                        for b in peer_res.bands
                    ]
                    session.peq_bands_by_channel[peer_ch.id] = _merge_peq_pass_bands(
                        session.peq_bands_by_channel.get(peer_ch.id, []),
                        peer_new_dicts,
                        payload.append_refinement,
                    )
                if peer_chosen is not None:
                    left_ch = channel if channel.side == SpeakerSide.LEFT else peer_ch
                    right_ch = peer_ch if channel.side == SpeakerSide.LEFT else channel
                    trace_sig = _pair_trace_sig(all_traces_solo, left_ch.id, right_ch.id)
                    existing_res = session.lr_dip_resolution_by_pair.get(channel.pair_key)
                    is_resolved = (
                        isinstance(existing_res, dict)
                        and existing_res.get("trace_sig") == trace_sig
                        and existing_res.get("status") in ("applied", "dismissed")
                    )
                    if not is_resolved:
                        offer = detect_lr_dip_compensation_offer(
                            pair_key=channel.pair_key,
                            left_channel_id=left_ch.id,
                            left_channel_label=left_ch.label,
                            right_channel_id=right_ch.id,
                            right_channel_label=right_ch.label,
                            left_res=left_res,
                            right_res=right_res,
                            passband_lo_hz=lo_shared,
                            passband_hi_hz=hi_shared,
                        )
                        if offer is not None:
                            session.lr_dip_offers_by_pair[channel.pair_key] = {**asdict(offer), "trace_sig": trace_sig}
                            lr_dip_offer_dto = LrDipCompensationOfferDto(**asdict(offer))
                        else:
                            session.lr_dip_offers_by_pair.pop(channel.pair_key, None)

    raw_band_dicts = [_peq_band_to_dict(b) for b in eq_res.bands]
    removed_band_dicts = [_peq_band_to_dict(b) for b in eq_res.removed_bands]
    band_dicts = _merge_peq_pass_bands(
        prior_bands,
        raw_band_dicts,
        payload.append_refinement,
    )
    session.selected_target_curve_id = curve_id
    if not eff_cut_only:
        session.max_boost_db = eq_res.max_boost_db
    session.target_level_offset_db = eff_target_offset_db
    session.cut_only = eff_cut_only
    session.rolloff_protection = eff_rolloff_prot
    session.protective_hpf_enabled = eff_prot_hpf_enabled
    session.protective_hpf_hz = eff_prot_hpf_hz
    session.protective_hpf_slope_db = eff_prot_hpf_slope
    if eq_res.detected_lf_rolloff_hz is not None:
        session.detected_lf_rolloff_by_channel[channel.id] = eq_res.detected_lf_rolloff_hz
    else:
        session.detected_lf_rolloff_by_channel.pop(channel.id, None)
    if eq_res.detected_hf_rolloff_hz is not None:
        session.detected_hf_rolloff_by_channel[channel.id] = eq_res.detected_hf_rolloff_hz
    else:
        session.detected_hf_rolloff_by_channel.pop(channel.id, None)
    prot_hpf_info: Optional[dict[str, Any]] = None
    if eq_res.protective_hpf_active and eq_res.protective_hpf_hz is not None:
        eff_hpf_fc = float(eq_res.protective_hpf_hz)
        if eff_prot_hpf_hz is None and channel.side in (SpeakerSide.LEFT, SpeakerSide.RIGHT):
            peer_ch_hpf = next(
                (
                    c
                    for c in session.channels
                    if c.pair_key == channel.pair_key
                    and c.id != channel.id
                    and c.side in (SpeakerSide.LEFT, SpeakerSide.RIGHT)
                ),
                None,
            )
            if peer_ch_hpf is not None:
                peer_prot = session.protective_hpf_by_channel.get(peer_ch_hpf.id)
                if isinstance(peer_prot, dict) and peer_prot.get("enabled", True) and float(peer_prot.get("freq_hz") or 0.0) > 0.0:
                    eff_hpf_fc = round(max(eff_hpf_fc, float(peer_prot["freq_hz"])), 1)
                    if eff_hpf_fc != eq_res.protective_hpf_hz:
                        eq_res.protective_hpf_hz = eff_hpf_fc
                        g_hz = np.asarray(eq_res.frequencies_hz, dtype=np.float64)
                        r_vals = np.asarray(eq_res.raw_db, dtype=np.float64)
                        eq_res.predicted_db = np.round(
                            apply_peq_cascade(g_hz, r_vals, eq_res.bands)
                            + rbj_hpf_mag_db(g_hz, eff_hpf_fc, slope_db=eq_res.protective_hpf_slope_db),
                            2,
                        ).tolist()
                    peer_prot["freq_hz"] = eff_hpf_fc
                    peer_prot["slope_db"] = eq_res.protective_hpf_slope_db
        prot_hpf_info = {
            "enabled": True,
            "freq_hz": eff_hpf_fc,
            "slope_db": eq_res.protective_hpf_slope_db,
        }
        session.protective_hpf_by_channel[channel.id] = prot_hpf_info
    else:
        session.protective_hpf_by_channel.pop(channel.id, None)
    if applied_hpf_during_trace:
        session.protective_hpf_applied_during_trace_by_channel[channel.id] = dict(applied_hpf_during_trace)
    else:
        session.protective_hpf_applied_during_trace_by_channel.pop(channel.id, None)
    if payload.max_bands is not None:
        session.max_peq_bands_per_channel = resolved_max_bands
    session.peq_bands_by_channel[channel.id] = band_dicts
    session.peq_solved_trace_sig_by_channel[channel.id] = current_trace_sig
    session.peq_applied_during_trace_by_channel[channel.id] = applied_during_trace
    if 7 not in session.completed_steps:
        session.completed_steps.append(7)
    if eff_cut_only or session.tuning_mode == TuningMode.EQ_ONLY:
        _reset_stale_headroom_trim(session, eff_cut_only)
    record_change_and_flag_downstream(session, "eq", detail=channel.id)
    session.current_step = max(session.current_step, 7)
    store.save_session(session)

    _peq_pk, ch_net_pk, ch_pk_freq = evaluate_channel_electrical_peak(
        band_dicts,
        channel.dsp_state.gain_db,
        protective_hpf=prot_hpf_info,
    )
    hr_plan = compute_system_headroom_plan(
        session.channels,
        session.peq_bands_by_channel,
        isp_margin_db=recommended_isp_margin_db(
            session.peq_bands_by_channel,
            cut_only=bool(getattr(session, "cut_only", False)),
        ),
        protective_hpf_by_channel=session.protective_hpf_by_channel,
    )
    hr_dto = SystemHeadroomDto(
        safe=hr_plan.safe,
        max_net_peak_db=hr_plan.max_net_peak_db,
        limiting_channel_id=hr_plan.limiting_channel_id,
        limiting_channel_label=hr_plan.limiting_channel_label,
        limiting_freq_hz=hr_plan.limiting_freq_hz,
        recommended_uniform_trim_db=hr_plan.recommended_uniform_trim_db,
        channels=[ChannelHeadroomDto(**asdict(a)) for a in hr_plan.channels],
    )

    card = ManualDspAdapter().format_peq_bands(
        channel_label=channel.label,
        channel_id=channel.id,
        bands=band_dicts,
        max_boost_db=eq_res.max_boost_db,
        removed_bands=removed_band_dicts,
        max_bands_budget=resolved_max_bands,
        protective_hpf=prot_hpf_info,
    )
    pos_gains = [b.gain_db for b in eq_res.bands if b.gain_db > 0]
    low_pos = [b.gain_db for b in eq_res.bands if b.gain_db > 0 and b.freq_hz < 60.0]
    null_overlap_count = sum(
        1
        for b in eq_res.bands
        if b.gain_db > 0 and any(n.low_hz <= b.freq_hz <= n.high_hz for n in eq_res.null_masks)
    )
    raw_arr = np.asarray(eq_res.raw_db, dtype=np.float64)
    tgt_arr = np.asarray(eq_res.target_db, dtype=np.float64)
    pred_arr = np.asarray(eq_res.predicted_db, dtype=np.float64)
    grid_arr = np.asarray(eq_res.frequencies_hz, dtype=np.float64)

    rel_house = np.asarray(
        evaluate_target_curve(curve_id, eq_res.frequencies_hz, custom_curve=session.custom_target_curve),
        dtype=np.float64,
    )
    used_offset = float(np.median(tgt_arr - rel_house))
    rel_pair = np.asarray(
        compute_pair_target_curve(
            curve_id,
            eq_res.frequencies_hz,
            hpf_hz=channel.dsp_state.hpf_hz or (channel.min_safe_hz if channel.driver_type != DriverType.SUBWOOFER else None),
            lpf_hz=channel.dsp_state.lpf_hz,
            custom_curve=session.custom_target_curve,
        ),
        dtype=np.float64,
    )
    pair_target_db = np.round(rel_pair + used_offset, 2).tolist()
    unshifted_target_db = (
        np.round(rel_pair + used_offset + target_shift_db, 2).tolist()
        if target_shift_db > 0.1
        else []
    )
    ev_mask = (grid_arr >= float(channel.dsp_state.hpf_hz or channel.min_safe_hz)) & (
        grid_arr <= float(channel.dsp_state.lpf_hz or 16000.0)
    )
    if not np.any(ev_mask):
        ev_mask = np.ones_like(grid_arr, dtype=bool)
    rms_before_db = round(float(np.sqrt(np.mean((raw_arr[ev_mask] - tgt_arr[ev_mask]) ** 2))), 2)
    rms_after_db = round(float(np.sqrt(np.mean((pred_arr[ev_mask] - tgt_arr[ev_mask]) ** 2))), 2)
    xo_rep = detect_sweep_safety_issues(
        channel=channel,
        frequencies_hz=eq_res.frequencies_hz,
        magnitude_db=eq_res.raw_db,
        check_starter_hpf=False,
        check_active_crossovers=True,
        ambient_noise_floor_db=session.ambient_noise_floor_db,
    )
    solo_warnings = list(xo_rep.warnings)
    if lr_div_warn:
        solo_warnings.append(lr_div_warn)
    record_event(
        "solver",
        "solve_eq",
        {
            "session_id": session_id,
            "channel_id": channel.id,
            "band_count": len(band_dicts),
            "max_boost_db": round(max(pos_gains, default=0.0), 2),
            "low_end_max_boost_db": round(max(low_pos, default=0.0), 2),
            "null_overlap_count": null_overlap_count,
            "rms_before_db": rms_before_db,
            "rms_after_db": rms_after_db,
            "rms_improvement_db": round(rms_before_db - rms_after_db, 2),
            "peak_dbfs": ch_net_pk,
            "headroom_safe": hr_dto.safe,
            "warnings": solo_warnings,
        },
    )
    return SolveEqResponse(
        channel_id=channel.id,
        target_curve_id=eq_res.target_curve_id,
        max_boost_db=eq_res.max_boost_db,
        frequencies_hz=eq_res.frequencies_hz,
        raw_db=eq_res.raw_db,
        smoothed_db=eq_res.smoothed_db,
        target_db=eq_res.target_db,
        predicted_db=eq_res.predicted_db,
        null_masks=[
            NullMaskDto(
                center_hz=n.center_hz,
                low_hz=n.low_hz,
                high_hz=n.high_hz,
                depth_db=n.depth_db,
                reason=n.reason,
            )
            for n in eq_res.null_masks
        ],
        reflection_spikes=[
            ReflectionSpikeDto(
                freq_hz=s.freq_hz,
                prominence_db=s.prominence_db,
                q=s.q,
                cut_db=s.cut_db,
                reason=s.reason,
            )
            for s in eq_res.reflection_spikes
        ],
        bands=[PeqBandDto(**bd) for bd in band_dicts],
        removed_bands=[PeqBandDto(**rb) for rb in removed_band_dicts],
        dsp_card=card,
        session=session,
        max_bands_budget=resolved_max_bands,
        rms_before_db=rms_before_db,
        rms_after_db=rms_after_db,
        refined_in_place=eq_res.refined_in_place,
        is_pass2_refinement=is_pass2_refinement,
        traces_averaged=len(chosen_list),
        limiting_channel_id=limiting_id,
        limiting_channel_label=limiting_label,
        target_shift_db=target_shift_db,
        low_end_capped=eq_res.low_end_capped,
        detected_lf_rolloff_hz=eq_res.detected_lf_rolloff_hz,
        detected_hf_rolloff_hz=eq_res.detected_hf_rolloff_hz,
        protective_hpf_hz=eq_res.protective_hpf_hz,
        protective_hpf_slope_db=eq_res.protective_hpf_slope_db,
        protective_hpf_active=eq_res.protective_hpf_active,
        electrical_peak_db=ch_net_pk,
        electrical_peak_freq_hz=ch_pk_freq,
        used_imported_peq_subtraction=bool(existing_peq),
        pair_target_db=pair_target_db,
        unshifted_target_db=unshifted_target_db,
        headroom=hr_dto,
        lr_divergence_warning=lr_div_warn,
        lr_dip_compensation_offer=lr_dip_offer_dto,
        warnings=solo_warnings,
    )


class SolveAllEqRequest(BaseModel):
    target_curve_id: Optional[str] = None
    max_boost_db: Optional[float] = None
    max_bands: Optional[int] = Field(default=None, ge=1, le=31)
    target_level_offset_db: Optional[float] = Field(default=None, ge=-15.0, le=15.0)
    cut_only: Optional[bool] = None
    rolloff_protection: Optional[bool] = None
    protective_hpf_enabled: Optional[bool] = None
    protective_hpf_hz: Optional[float] = Field(default=None, ge=20.0, le=500.0)
    protective_hpf_slope_db: Optional[int] = Field(default=None, ge=12, le=24)
    higher_accuracy: Optional[bool] = None
    power_averages: Optional[int] = Field(default=None, ge=1, le=12)
    use_weakest_speaker_leveling: bool = True
    refine_in_place: bool = True
    append_refinement: bool = False


class SolveAllEqResponse(BaseModel):
    results: list[SolveEqResponse]
    solved_channel_ids: list[str]
    skipped_channel_ids: list[str]
    limiting_channel_id: Optional[str] = None
    limiting_channel_label: Optional[str] = None
    target_shift_db: float = 0.0
    headroom: Optional[SystemHeadroomDto] = None
    lr_divergence_warnings: dict[str, str] = Field(default_factory=dict)
    lr_dip_compensation_offers: dict[str, LrDipCompensationOfferDto] = Field(default_factory=dict)
    warnings: list[str] = Field(default_factory=list)
    session: TuningSession


@router.post("/sessions/{session_id}/solve/eq-all", response_model=SolveAllEqResponse)
async def solve_all_eq(
    request: Request,
    session_id: str,
    payload: SolveAllEqRequest,
) -> SolveAllEqResponse:
    """Solve unsmoothed-aware EQ across every measured channel in one pass."""
    store = _get_store(request)
    session = _require_session(store, session_id)
    all_traces = _filter_traces_for_mode(session, store.list_traces(session_id))

    curve_id = payload.target_curve_id or session.selected_target_curve_id
    max_boost = payload.max_boost_db if payload.max_boost_db is not None else session.max_boost_db
    if "target_level_offset_db" in payload.model_fields_set:
        eff_target_offset_db: Optional[float] = (
            None
            if payload.target_level_offset_db is None
            else round(float(payload.target_level_offset_db), 2)
        )
    else:
        eff_target_offset_db = getattr(session, "target_level_offset_db", None)
    eff_cut_only = (
        bool(payload.cut_only)
        if payload.cut_only is not None
        else bool(getattr(session, "cut_only", False))
    )
    eff_max_boost = 0.0 if eff_cut_only else max_boost
    eff_rolloff_prot = (
        bool(payload.rolloff_protection)
        if payload.rolloff_protection is not None
        else bool(getattr(session, "rolloff_protection", True))
    )
    eff_prot_hpf_enabled = (
        bool(payload.protective_hpf_enabled)
        if payload.protective_hpf_enabled is not None
        else bool(getattr(session, "protective_hpf_enabled", True))
    )
    if "protective_hpf_hz" in payload.model_fields_set:
        eff_prot_hpf_hz = round(float(payload.protective_hpf_hz), 1) if payload.protective_hpf_hz is not None else None
    else:
        eff_prot_hpf_hz = getattr(session, "protective_hpf_hz", None)
    eff_prot_hpf_slope = (
        12
        if int(
            payload.protective_hpf_slope_db
            if payload.protective_hpf_slope_db is not None
            else getattr(session, "protective_hpf_slope_db", 12)
        )
        <= 12
        else 24
    )

    per_channel_data: dict[str, tuple[list[float], list[float], Optional[list[float]], int, list[TraceRecord]]] = {}
    skipped: list[str] = []
    specs: list[tuple[str, str, list[float], list[float], Optional[float], Optional[float]]] = []
    resolved_max_bands = _resolve_max_bands(payload.max_bands, session)

    if payload.power_averages is not None:
        avg_n = payload.power_averages
    elif payload.higher_accuracy is False:
        avg_n = 1
    else:
        avg_n = 12

    for ch in session.channels:
        ch_traces = [t for t in all_traces if t.channel_id == ch.id and t.has_fr]
        chosen_list: list[TraceRecord] = []
        for st in (TraceStage.MMM_EQ, TraceStage.LP_TA_PASS2, TraceStage.LP_TA_PASS1, TraceStage.RAW):
            matches = [t for t in ch_traces if t.stage == st]
            if matches:
                chosen_list = matches[-avg_n:]
                break
        if not chosen_list:
            skipped.append(ch.id)
            continue

        loaded_for_avg: list[tuple[list[float], list[float], Optional[list[float]]]] = []
        for tr in chosen_list:
            arrs = store.load_trace_arrays(tr.trace_id)
            f_tr = arrs["fr_freqs"].tolist()
            m_tr = arrs["fr_mag"].tolist()
            p_tr = (
                arrs["fr_phase"].tolist()
                if "fr_phase" in arrs and len(arrs["fr_phase"]) == len(f_tr)
                else None
            )
            loaded_for_avg.append((f_tr, m_tr, p_tr))

        if len(loaded_for_avg) >= 2:
            freqs, mags, avg_phase = average_fr_traces(loaded_for_avg)
            phase: Optional[list[float]] = avg_phase if avg_phase else None
        else:
            freqs, mags, phase = loaded_for_avg[0]

        per_channel_data[ch.id] = (freqs, mags, phase, len(chosen_list), chosen_list)
        specs.append((ch.id, ch.label, freqs, mags, ch.dsp_state.hpf_hz or ch.min_safe_hz, ch.dsp_state.lpf_hz))

    if not per_channel_data:
        raise HTTPException(
            status_code=400,
            detail="No channel frequency response traces found yet. Measure at least one channel first.",
        )

    limiting_id: Optional[str] = None
    limiting_label: Optional[str] = None
    target_shift_db = 0.0
    forced_offset: Optional[float] = None
    if payload.use_weakest_speaker_leveling and len(specs) >= 2:
        plan = compute_weakest_speaker_target_shift(
            specs,
            target_curve_id=curve_id,
            max_boost_db=eff_max_boost,
            custom_target_curve=session.custom_target_curve,
            center_anchor=(session.tuning_mode == TuningMode.EQ_ONLY),
        )
        if plan is not None:
            forced_offset = plan.system_offset_db
            limiting_id = plan.limiting_channel_id
            limiting_label = plan.limiting_channel_label
            target_shift_db = plan.downward_shift_db

    results: list[SolveEqResponse] = []
    eq_results_by_id: dict[str, EqEngineResult] = {}
    solved_ids: list[str] = []
    prior_bands_snapshot: dict[str, list[dict[str, Any]]] = {
        c.id: list(session.peq_bands_by_channel.get(c.id, [])) for c in session.channels
    }
    session.selected_target_curve_id = curve_id
    adapter = ManualDspAdapter()
    amb_freqs, amb_mags = _load_ambient_fr(store, session_id, traces=all_traces, session=session)

    for ch in session.channels:
        if ch.id not in per_channel_data:
            continue
        freqs, mags, phase, avg_cnt, chosen_list = per_channel_data[ch.id]
        existing_peq = (
            session.imported_peq_by_channel.get(ch.id)
            if session.tuning_mode == TuningMode.ITERATE and session.iterate_eq_strategy == "subtract_imported"
            else None
        )
        prior_bands = prior_bands_snapshot.get(ch.id, [])
        cur_sig = ",".join(t.trace_id for t in chosen_list)
        prev_sig = session.peq_solved_trace_sig_by_channel.get(ch.id)
        use_in_place = (
            _should_refine_in_place(
                refine_in_place=payload.refine_in_place,
                append_refinement=payload.append_refinement,
                prior_bands=prior_bands,
                prev_trace_sig=prev_sig,
                chosen_list=chosen_list,
            )
            if existing_peq is None
            else False
        )
        if use_in_place:
            applied_during_trace = [b for b in prior_bands if b.get("change_status") != "removed"]
            eff_existing_peq = existing_peq
            prior_prot = session.protective_hpf_by_channel.get(ch.id)
            applied_hpf_during_trace = (
                dict(prior_prot)
                if isinstance(prior_prot, dict) and prior_prot.get("enabled", True) and float(prior_prot.get("freq_hz") or 0.0) > 0.0
                else None
            )
            locked_lf = session.detected_lf_rolloff_by_channel.get(ch.id)
            locked_hf = session.detected_hf_rolloff_by_channel.get(ch.id)
        elif existing_peq is None and cur_sig == prev_sig:
            applied_during_trace = list(session.peq_applied_during_trace_by_channel.get(ch.id, []))
            eff_existing_peq = applied_during_trace or None
            applied_hpf_during_trace = session.protective_hpf_applied_during_trace_by_channel.get(ch.id)
            is_pass2_trace = bool(applied_during_trace) or bool(applied_hpf_during_trace)
            locked_lf = session.detected_lf_rolloff_by_channel.get(ch.id) if is_pass2_trace else None
            locked_hf = session.detected_hf_rolloff_by_channel.get(ch.id) if is_pass2_trace else None
        else:
            applied_during_trace = []
            eff_existing_peq = existing_peq
            applied_hpf_during_trace = None
            locked_lf = None
            locked_hf = None
        is_pass2_refinement = bool(use_in_place or applied_during_trace or applied_hpf_during_trace)

        eq_res = run_unsmoothed_eq_engine(
            frequencies_hz=freqs,
            magnitude_db=mags,
            target_curve_id=curve_id,
            phase_deg=phase,
            hpf_hz=ch.dsp_state.hpf_hz if (ch.dsp_state.hpf_hz and ch.dsp_state.hpf_hz > 0) else min(35.0, float(ch.min_safe_hz)),
            lpf_hz=ch.dsp_state.lpf_hz,
            max_boost_db=eff_max_boost,
            max_bands=resolved_max_bands,
            forced_target_offset_db=forced_offset,
            custom_target_curve=session.custom_target_curve,
            existing_peq_bands=eff_existing_peq,
            previous_peq_bands=prior_bands if use_in_place else None,
            refine_in_place=use_in_place,
            ambient_freqs_hz=amb_freqs,
            ambient_mag_db=amb_mags,
            target_level_offset_db=eff_target_offset_db,
            rolloff_protection=eff_rolloff_prot,
            protective_hpf_enabled=eff_prot_hpf_enabled,
            protective_hpf_hz=eff_prot_hpf_hz,
            protective_hpf_slope_db=eff_prot_hpf_slope,
            driver_type=ch.driver_type.value,
            locked_lf_rolloff_hz=locked_lf,
            locked_hf_rolloff_hz=locked_hf,
            existing_protective_hpf=applied_hpf_during_trace,
        )
        eq_results_by_id[ch.id] = eq_res
        if not eff_cut_only:
            session.max_boost_db = eq_res.max_boost_db
        session.target_level_offset_db = eff_target_offset_db
        session.cut_only = eff_cut_only
        session.rolloff_protection = eff_rolloff_prot
        session.protective_hpf_enabled = eff_prot_hpf_enabled
        session.protective_hpf_hz = eff_prot_hpf_hz
        session.protective_hpf_slope_db = eff_prot_hpf_slope
        if eq_res.detected_lf_rolloff_hz is not None:
            session.detected_lf_rolloff_by_channel[ch.id] = eq_res.detected_lf_rolloff_hz
        else:
            session.detected_lf_rolloff_by_channel.pop(ch.id, None)
        if eq_res.detected_hf_rolloff_hz is not None:
            session.detected_hf_rolloff_by_channel[ch.id] = eq_res.detected_hf_rolloff_hz
        else:
            session.detected_hf_rolloff_by_channel.pop(ch.id, None)
        ch_prot_hpf: Optional[dict[str, Any]] = None
        if eq_res.protective_hpf_active and eq_res.protective_hpf_hz is not None:
            ch_prot_hpf = {
                "enabled": True,
                "freq_hz": eq_res.protective_hpf_hz,
                "slope_db": eq_res.protective_hpf_slope_db,
            }
            session.protective_hpf_by_channel[ch.id] = ch_prot_hpf
        else:
            session.protective_hpf_by_channel.pop(ch.id, None)
        if applied_hpf_during_trace:
            session.protective_hpf_applied_during_trace_by_channel[ch.id] = dict(applied_hpf_during_trace)
        else:
            session.protective_hpf_applied_during_trace_by_channel.pop(ch.id, None)
        if payload.max_bands is not None:
            session.max_peq_bands_per_channel = resolved_max_bands
        raw_band_dicts = [_peq_band_to_dict(b) for b in eq_res.bands]
        removed_band_dicts = [_peq_band_to_dict(b) for b in eq_res.removed_bands]
        band_dicts = _merge_peq_pass_bands(
            prior_bands,
            raw_band_dicts,
            payload.append_refinement,
        )
        session.peq_bands_by_channel[ch.id] = band_dicts
        session.peq_solved_trace_sig_by_channel[ch.id] = cur_sig
        session.peq_applied_during_trace_by_channel[ch.id] = applied_during_trace
        solved_ids.append(ch.id)
        card = adapter.format_peq_bands(
            ch.label,
            ch.id,
            band_dicts,
            max_boost_db=eq_res.max_boost_db,
            removed_bands=removed_band_dicts,
            max_bands_budget=resolved_max_bands,
            protective_hpf=ch_prot_hpf,
        )
        g_arr_ch = np.asarray(eq_res.frequencies_hz, dtype=np.float64)
        r_arr_ch = np.asarray(eq_res.raw_db, dtype=np.float64)
        t_arr_ch = np.asarray(eq_res.target_db, dtype=np.float64)
        p_arr_ch = np.asarray(eq_res.predicted_db, dtype=np.float64)
        m_ch = (g_arr_ch >= float(ch.dsp_state.hpf_hz or ch.min_safe_hz)) & (
            g_arr_ch <= float(ch.dsp_state.lpf_hz or 16000.0)
        )
        if not np.any(m_ch):
            m_ch = np.ones_like(g_arr_ch, dtype=bool)
        ch_rms_before = round(float(np.sqrt(np.mean((r_arr_ch[m_ch] - t_arr_ch[m_ch]) ** 2))), 2)
        ch_rms_after = round(float(np.sqrt(np.mean((p_arr_ch[m_ch] - t_arr_ch[m_ch]) ** 2))), 2)
        rel_house = np.asarray(
            evaluate_target_curve(curve_id, eq_res.frequencies_hz, custom_curve=session.custom_target_curve),
            dtype=np.float64,
        )
        used_offset = float(np.median(np.asarray(eq_res.target_db, dtype=np.float64) - rel_house))
        rel_pair = np.asarray(
            compute_pair_target_curve(
                curve_id,
                eq_res.frequencies_hz,
                hpf_hz=ch.dsp_state.hpf_hz or (ch.min_safe_hz if ch.driver_type != DriverType.SUBWOOFER else None),
                lpf_hz=ch.dsp_state.lpf_hz,
                custom_curve=session.custom_target_curve,
            ),
            dtype=np.float64,
        )
        pair_tgt = np.round(rel_pair + used_offset, 2).tolist()
        unshifted_tgt = (
            np.round(rel_pair + used_offset + target_shift_db, 2).tolist()
            if target_shift_db > 0.1
            else []
        )
        results.append(
            SolveEqResponse(
                channel_id=ch.id,
                target_curve_id=eq_res.target_curve_id,
                max_boost_db=eq_res.max_boost_db,
                frequencies_hz=eq_res.frequencies_hz,
                raw_db=eq_res.raw_db,
                smoothed_db=eq_res.smoothed_db,
                target_db=eq_res.target_db,
                predicted_db=eq_res.predicted_db,
                null_masks=[
                    NullMaskDto(center_hz=n.center_hz, low_hz=n.low_hz, high_hz=n.high_hz, depth_db=n.depth_db, reason=n.reason)
                    for n in eq_res.null_masks
                ],
                reflection_spikes=[
                    ReflectionSpikeDto(freq_hz=s.freq_hz, prominence_db=s.prominence_db, q=s.q, cut_db=s.cut_db, reason=s.reason)
                    for s in eq_res.reflection_spikes
                ],
                bands=[PeqBandDto(**bd) for bd in band_dicts],
                removed_bands=[PeqBandDto(**rb) for rb in removed_band_dicts],
                dsp_card=card,
                session=session,
                max_bands_budget=resolved_max_bands,
                rms_before_db=ch_rms_before,
                rms_after_db=ch_rms_after,
                refined_in_place=eq_res.refined_in_place,
                is_pass2_refinement=is_pass2_refinement,
                traces_averaged=avg_cnt,
                limiting_channel_id=limiting_id,
                limiting_channel_label=limiting_label,
                target_shift_db=target_shift_db,
                low_end_capped=eq_res.low_end_capped,
                detected_lf_rolloff_hz=eq_res.detected_lf_rolloff_hz,
                detected_hf_rolloff_hz=eq_res.detected_hf_rolloff_hz,
                protective_hpf_hz=eq_res.protective_hpf_hz,
                protective_hpf_slope_db=eq_res.protective_hpf_slope_db,
                protective_hpf_active=eq_res.protective_hpf_active,
                used_imported_peq_subtraction=bool(existing_peq),
                pair_target_db=pair_tgt,
                unshifted_target_db=unshifted_tgt,
            )
        )

    # Apply L/R asymmetric EQ divergence guardrail per stereo pair before saving & headroom calculation
    lr_divergence_warnings: dict[str, str] = {}
    lr_dip_compensation_offers: dict[str, LrDipCompensationOfferDto] = {}
    pairs_map: dict[str, list[ChannelConfig]] = {}
    for ch in session.channels:
        if ch.id in eq_results_by_id:
            pairs_map.setdefault(ch.pair_key, []).append(ch)
    res_by_id = {r.channel_id: r for r in results}
    for pk, pchs in pairs_map.items():
        left_ch = next((c for c in pchs if c.side == SpeakerSide.LEFT), None)
        right_ch = next((c for c in pchs if c.side == SpeakerSide.RIGHT), None)
        if not left_ch or not right_ch:
            continue
        eq_l = eq_results_by_id[left_ch.id]
        eq_r = eq_results_by_id[right_ch.id]
        if (
            eff_prot_hpf_enabled
            and eff_prot_hpf_hz is None
            and eq_l.protective_hpf_active
            and eq_r.protective_hpf_active
            and eq_l.protective_hpf_hz is not None
            and eq_r.protective_hpf_hz is not None
        ):
            shared_fc = round(max(float(eq_l.protective_hpf_hz), float(eq_r.protective_hpf_hz)), 1)
            for ch_pair, eq_pair in ((left_ch, eq_l), (right_ch, eq_r)):
                eq_pair.protective_hpf_hz = shared_fc
                g_hz = np.asarray(eq_pair.frequencies_hz, dtype=np.float64)
                r_vals = np.asarray(eq_pair.raw_db, dtype=np.float64)
                eq_pair.predicted_db = np.round(
                    apply_peq_cascade(g_hz, r_vals, eq_pair.bands)
                    + rbj_hpf_mag_db(g_hz, shared_fc, slope_db=eq_pair.protective_hpf_slope_db),
                    2,
                ).tolist()
                session.protective_hpf_by_channel[ch_pair.id] = {
                    "enabled": True,
                    "freq_hz": shared_fc,
                    "slope_db": eq_pair.protective_hpf_slope_db,
                }
                r_dto_hpf = res_by_id[ch_pair.id]
                r_dto_hpf.protective_hpf_hz = shared_fc
                r_dto_hpf.predicted_db = eq_pair.predicted_db
                m_pair = (g_hz >= float(ch_pair.dsp_state.hpf_hz or ch_pair.min_safe_hz)) & (
                    g_hz <= float(ch_pair.dsp_state.lpf_hz or 16000.0)
                )
                if not np.any(m_pair):
                    m_pair = np.ones_like(g_hz, dtype=bool)
                t_vals = np.asarray(eq_pair.target_db, dtype=np.float64)
                p_vals = np.asarray(eq_pair.predicted_db, dtype=np.float64)
                r_dto_hpf.rms_after_db = round(float(np.sqrt(np.mean((p_vals[m_pair] - t_vals[m_pair]) ** 2))), 2)
        lo_shared = max(
            float(left_ch.dsp_state.hpf_hz or left_ch.min_safe_hz),
            float(right_ch.dsp_state.hpf_hz or right_ch.min_safe_hz),
        )
        hi_shared = min(
            float(left_ch.dsp_state.lpf_hz or 16000.0),
            float(right_ch.dsp_state.lpf_hz or 16000.0),
        )
        div_warn = enforce_lr_eq_divergence_guardrail(
            eq_l,
            eq_r,
            passband_lo_hz=lo_shared,
            passband_hi_hz=hi_shared,
            max_divergence_db=6.0,
        )
        for ch_pair, eq_pair in ((left_ch, eq_l), (right_ch, eq_r)):
            raw_pair_dicts = [_peq_band_to_dict(b) for b in eq_pair.bands]
            removed_pair_dicts = [_peq_band_to_dict(b) for b in eq_pair.removed_bands]
            new_dicts = _merge_peq_pass_bands(
                prior_bands_snapshot.get(ch_pair.id, []),
                raw_pair_dicts,
                payload.append_refinement,
            )
            session.peq_bands_by_channel[ch_pair.id] = new_dicts
            r_dto = res_by_id[ch_pair.id]
            r_dto.bands = [PeqBandDto(**bd) for bd in new_dicts]
            r_dto.removed_bands = [PeqBandDto(**rb) for rb in removed_pair_dicts]
            r_dto.predicted_db = eq_pair.predicted_db
            r_dto.dsp_card = adapter.format_peq_bands(
                ch_pair.label,
                ch_pair.id,
                new_dicts,
                max_boost_db=eq_pair.max_boost_db,
                removed_bands=removed_pair_dicts,
                max_bands_budget=resolved_max_bands,
                protective_hpf=session.protective_hpf_by_channel.get(ch_pair.id),
            )
            if div_warn:
                r_dto.lr_divergence_warning = div_warn
                r_dto.warnings.append(div_warn)
        if div_warn:
            lr_divergence_warnings[pk] = div_warn

        trace_sig = _pair_trace_sig(all_traces, left_ch.id, right_ch.id)
        existing_res = session.lr_dip_resolution_by_pair.get(pk)
        is_resolved = (
            isinstance(existing_res, dict)
            and existing_res.get("trace_sig") == trace_sig
            and existing_res.get("status") in ("applied", "dismissed")
        )
        if not is_resolved:
            offer = detect_lr_dip_compensation_offer(
                pair_key=pk,
                left_channel_id=left_ch.id,
                left_channel_label=left_ch.label,
                right_channel_id=right_ch.id,
                right_channel_label=right_ch.label,
                left_res=eq_l,
                right_res=eq_r,
                passband_lo_hz=lo_shared,
                passband_hi_hz=hi_shared,
            )
            if offer is not None:
                session.lr_dip_offers_by_pair[pk] = {**asdict(offer), "trace_sig": trace_sig}
                offer_dto = LrDipCompensationOfferDto(**asdict(offer))
                lr_dip_compensation_offers[pk] = offer_dto
                res_by_id[left_ch.id].lr_dip_compensation_offer = offer_dto
                res_by_id[right_ch.id].lr_dip_compensation_offer = offer_dto
            else:
                session.lr_dip_offers_by_pair.pop(pk, None)

    if 7 not in session.completed_steps:
        session.completed_steps.append(7)
    _reset_stale_headroom_trim(session, eff_cut_only)
    record_change_and_flag_downstream(session, "eq", detail=f"Batch solved {len(solved_ids)} channels")
    session.current_step = max(session.current_step, 7)
    store.save_session(session)

    hr_plan = compute_system_headroom_plan(
        session.channels,
        session.peq_bands_by_channel,
        isp_margin_db=recommended_isp_margin_db(
            session.peq_bands_by_channel,
            cut_only=bool(getattr(session, "cut_only", False)),
        ),
        protective_hpf_by_channel=session.protective_hpf_by_channel,
    )
    hr_dto = SystemHeadroomDto(
        safe=hr_plan.safe,
        max_net_peak_db=hr_plan.max_net_peak_db,
        limiting_channel_id=hr_plan.limiting_channel_id,
        limiting_channel_label=hr_plan.limiting_channel_label,
        limiting_freq_hz=hr_plan.limiting_freq_hz,
        recommended_uniform_trim_db=hr_plan.recommended_uniform_trim_db,
        channels=[ChannelHeadroomDto(**asdict(a)) for a in hr_plan.channels],
    )
    by_ch_hr = {a.channel_id: a for a in hr_plan.channels}
    for res in results:
        res.session = session
        res.headroom = hr_dto
        if res.channel_id in by_ch_hr:
            res.electrical_peak_db = by_ch_hr[res.channel_id].net_peak_db
            res.electrical_peak_freq_hz = by_ch_hr[res.channel_id].peak_freq_hz

    all_pos = [b.gain_db for res_item in results for b in res_item.bands if b.gain_db > 0]
    all_low_pos = [b.gain_db for res_item in results for b in res_item.bands if b.gain_db > 0 and b.freq_hz < 60.0]
    total_null_overlap = sum(
        1
        for res_item in results
        for b in res_item.bands
        if b.gain_db > 0 and any(n.low_hz <= b.freq_hz <= n.high_hz for n in res_item.null_masks)
    )
    rms_bef_list: list[float] = []
    rms_aft_list: list[float] = []
    for res_item in results:
        ch_cfg = next((c for c in session.channels if c.id == res_item.channel_id), None)
        g_arr = np.asarray(res_item.frequencies_hz, dtype=np.float64)
        r_arr = np.asarray(res_item.raw_db, dtype=np.float64)
        t_arr = np.asarray(res_item.target_db, dtype=np.float64)
        p_arr = np.asarray(res_item.predicted_db, dtype=np.float64)
        m = np.ones_like(g_arr, dtype=bool)
        if ch_cfg is not None:
            m = (g_arr >= float(ch_cfg.dsp_state.hpf_hz or ch_cfg.min_safe_hz)) & (
                g_arr <= float(ch_cfg.dsp_state.lpf_hz or 16000.0)
            )
            if not np.any(m):
                m = np.ones_like(g_arr, dtype=bool)
        rms_bef_list.append(float(np.sqrt(np.mean((r_arr[m] - t_arr[m]) ** 2))))
        rms_aft_list.append(float(np.sqrt(np.mean((p_arr[m] - t_arr[m]) ** 2))))

    record_event(
        "solver",
        "solve_all_eq",
        {
            "session_id": session_id,
            "solved_count": len(solved_ids),
            "skipped_count": len(skipped),
            "limiting_channel_id": limiting_id,
            "max_boost_db": round(max(all_pos, default=0.0), 2),
            "low_end_max_boost_db": round(max(all_low_pos, default=0.0), 2),
            "total_null_overlap_count": total_null_overlap,
            "mean_rms_before_db": round(float(np.mean(rms_bef_list)), 2) if rms_bef_list else None,
            "mean_rms_after_db": round(float(np.mean(rms_aft_list)), 2) if rms_aft_list else None,
            "peak_dbfs": hr_dto.max_net_peak_db,
            "headroom_safe": hr_dto.safe,
        },
    )
    batch_warnings: list[str] = list(lr_divergence_warnings.values())
    for res_item in results:
        ch_cfg = next((c for c in session.channels if c.id == res_item.channel_id), None)
        if ch_cfg is not None:
            xo_rep = detect_sweep_safety_issues(
                channel=ch_cfg,
                frequencies_hz=res_item.frequencies_hz,
                magnitude_db=res_item.raw_db,
                check_active_crossovers=True,
                ambient_noise_floor_db=session.ambient_noise_floor_db,
            )
            res_item.warnings.extend(xo_rep.warnings)
            batch_warnings.extend(xo_rep.warnings)

    return SolveAllEqResponse(
        results=results,
        solved_channel_ids=solved_ids,
        skipped_channel_ids=skipped,
        limiting_channel_id=limiting_id,
        limiting_channel_label=limiting_label,
        target_shift_db=target_shift_db,
        headroom=hr_dto,
        lr_divergence_warnings=lr_divergence_warnings,
        lr_dip_compensation_offers=lr_dip_compensation_offers,
        warnings=batch_warnings,
        session=session,
    )


@router.post("/sessions/{session_id}/eq/mirror-dip", response_model=MirrorDipResponse)
async def apply_or_dismiss_lr_dip_mirror(
    request: Request,
    session_id: str,
    payload: MirrorDipRequest,
) -> MirrorDipResponse:
    """Apply, dismiss, or undo a guided L/R dip-mirroring compensation cut for a stereo pair."""
    store = _get_store(request)
    session = _require_session(store, session_id)
    offer_dict = session.lr_dip_offers_by_pair.get(payload.pair_key)
    res_rec = session.lr_dip_resolution_by_pair.get(payload.pair_key)
    trace_sig = (
        str(offer_dict.get("trace_sig", ""))
        if isinstance(offer_dict, dict) and offer_dict.get("trace_sig")
        else (
            str(res_rec.get("trace_sig", ""))
            if isinstance(res_rec, dict) and res_rec.get("trace_sig")
            else _current_pair_trace_sig(store, session, payload.pair_key)
        )
    )
    adapter = ManualDspAdapter()

    if payload.undo:
        stronger_id = (
            str(res_rec.get("stronger_channel_id"))
            if isinstance(res_rec, dict) and res_rec.get("stronger_channel_id")
            else (str(offer_dict.get("stronger_channel_id")) if isinstance(offer_dict, dict) and offer_dict.get("stronger_channel_id") else "")
        )
        if not stronger_id:
            raise HTTPException(status_code=404, detail=f"No applied L/R mirror cut found for pair '{payload.pair_key}'.")
        stronger_ch = _require_channel(session, stronger_id)
        prior_bands = res_rec.get("prior_bands") if isinstance(res_rec, dict) else None
        if isinstance(prior_bands, list):
            restored_dicts = [dict(b) for b in prior_bands]
        else:
            restored_dicts = [
                dict(b)
                for b in session.peq_bands_by_channel.get(stronger_ch.id, [])
                if b.get("role") != "lr_mirror_cut"
            ]
        session.peq_bands_by_channel[stronger_ch.id] = restored_dicts
        session.lr_dip_resolution_by_pair[payload.pair_key] = {
            "status": "dismissed",
            "trace_sig": trace_sig,
            "stronger_channel_id": stronger_ch.id,
        }
        session.lr_dip_offers_by_pair.pop(payload.pair_key, None)
        record_change_and_flag_downstream(session, "eq", detail=f"Undid L/R mirror cut on {stronger_ch.id}")
        store.save_session(session)

        restored_peq = [
            PeqBand(
                freq_hz=float(b["freq_hz"]),
                gain_db=float(b["gain_db"]),
                q=float(b["q"]),
                role=str(b.get("role", "tonal_shape")),
                notes=str(b.get("notes", "")),
            )
            for b in restored_dicts
        ]
        freqs_list, pred_list = _recompute_channel_predicted(store, session, stronger_ch, restored_peq)
        card = adapter.format_peq_bands(stronger_ch.label, stronger_ch.id, restored_dicts, max_boost_db=session.max_boost_db)
        return MirrorDipResponse(
            pair_key=payload.pair_key,
            status="undone",
            stronger_channel_id=stronger_ch.id,
            bands=[PeqBandDto(**bd) for bd in restored_dicts],
            frequencies_hz=freqs_list,
            predicted_db=pred_list,
            dsp_card=card,
            headroom=_build_headroom_dto(session),
            session=session,
        )

    if not payload.apply:
        session.lr_dip_resolution_by_pair[payload.pair_key] = {
            "status": "dismissed",
            "trace_sig": trace_sig,
        }
        session.lr_dip_offers_by_pair.pop(payload.pair_key, None)
        store.save_session(session)
        return MirrorDipResponse(
            pair_key=payload.pair_key,
            status="dismissed",
            headroom=_build_headroom_dto(session),
            session=session,
        )

    if not isinstance(offer_dict, dict):
        raise HTTPException(status_code=404, detail=f"No pending L/R dip compensation offer for '{payload.pair_key}'.")

    offer = LrDipCompensationOffer(
        pair_key=str(offer_dict["pair_key"]),
        weaker_channel_id=str(offer_dict["weaker_channel_id"]),
        weaker_channel_label=str(offer_dict["weaker_channel_label"]),
        stronger_channel_id=str(offer_dict["stronger_channel_id"]),
        stronger_channel_label=str(offer_dict["stronger_channel_label"]),
        center_hz=float(offer_dict["center_hz"]),
        asymmetry_db=float(offer_dict["asymmetry_db"]),
        proposed_cut_db=float(offer_dict["proposed_cut_db"]),
        proposed_q=float(offer_dict["proposed_q"]),
        summary=str(offer_dict["summary"]),
    )
    stronger_ch = _require_channel(session, offer.stronger_channel_id)
    prior_bands = [dict(b) for b in session.peq_bands_by_channel.get(stronger_ch.id, [])]
    existing_peq = [
        PeqBand(
            freq_hz=float(b["freq_hz"]),
            gain_db=float(b["gain_db"]),
            q=float(b["q"]),
            role=str(b.get("role", "tonal_shape")),
            notes=str(b.get("notes", "")),
        )
        for b in prior_bands
    ]
    updated_peq = apply_lr_mirror_cut(existing_peq, offer, max_bands=payload.max_bands)
    new_band_dicts = [
        {"freq_hz": b.freq_hz, "gain_db": b.gain_db, "q": b.q, "role": b.role, "notes": b.notes}
        for b in updated_peq
    ]
    session.peq_bands_by_channel[stronger_ch.id] = new_band_dicts
    session.lr_dip_resolution_by_pair[payload.pair_key] = {
        "status": "applied",
        "trace_sig": trace_sig,
        "stronger_channel_id": stronger_ch.id,
        "prior_bands": prior_bands,
        "offer": asdict(offer),
    }
    session.lr_dip_offers_by_pair.pop(payload.pair_key, None)
    record_change_and_flag_downstream(session, "eq", detail=f"Applied L/R mirror cut on {stronger_ch.id}")
    store.save_session(session)

    freqs_list, pred_list = _recompute_channel_predicted(store, session, stronger_ch, updated_peq)
    card = adapter.format_peq_bands(stronger_ch.label, stronger_ch.id, new_band_dicts, max_boost_db=session.max_boost_db)
    return MirrorDipResponse(
        pair_key=payload.pair_key,
        status="applied",
        stronger_channel_id=stronger_ch.id,
        bands=[PeqBandDto(**bd) for bd in new_band_dicts],
        frequencies_hz=freqs_list,
        predicted_db=pred_list,
        dsp_card=card,
        headroom=_build_headroom_dto(session),
        session=session,
    )


_BAND_ORDER: dict[DriverType, int] = {
    DriverType.SUBWOOFER: 0,
    DriverType.MIDBASS: 1,
    DriverType.MIDRANGE: 2,
    DriverType.FULL_RANGE: 2,
    DriverType.TWEETER: 3,
}


@router.post("/sessions/{session_id}/solve/upper-crossovers", response_model=SolveUpperCrossoversResponse)
async def solve_upper_crossovers(request: Request, session_id: str) -> SolveUpperCrossoversResponse:
    store = _get_store(request)
    session = _require_session(store, session_id)
    traces = _filter_traces_for_mode(session, store.list_traces(session_id))
    amb_freqs, amb_mag = _load_ambient_arrays(store, session)

    present_ranks = sorted({_BAND_ORDER.get(ch.driver_type, 1) for ch in session.channels})
    analyses: list[UpperCrossoverDto] = []
    notes_by_id: dict[str, str] = {}
    warnings: list[str] = []
    missing_step3_hpf = False

    for ch in session.channels:
        rank = _BAND_ORDER.get(ch.driver_type, 1)
        higher_ranks = [r for r in present_ranks if r > rank]
        next_up: Optional[ChannelConfig] = None
        if higher_ranks:
            target_rank = higher_ranks[0]
            same_side = [
                c
                for c in session.channels
                if _BAND_ORDER.get(c.driver_type, 1) == target_rank and c.side == ch.side
            ]
            any_next = [c for c in session.channels if _BAND_ORDER.get(c.driver_type, 1) == target_rank]
            next_up = (same_side or any_next)[0]
            if next_up.dsp_state.hpf_hz is None:
                missing_step3_hpf = True

        raw_tr = next(
            (t for t in reversed(traces) if t.channel_id == ch.id and t.stage == TraceStage.RAW and t.has_fr),
            None,
        ) or next(
            (t for t in reversed(traces) if t.channel_id == ch.id and t.stage == TraceStage.MMM_EQ and t.has_fr),
            None,
        )
        freqs: list[float] = []
        mags: list[float] = []
        if raw_tr is not None:
            arrs = store.load_trace_arrays(raw_tr.trace_id)
            freqs = arrs.get("fr_freqs", np.array([])).tolist()
            mags = arrs.get("fr_mag", np.array([])).tolist()

        rec = solve_upper_crossover(
            ch,
            next_up,
            freqs,
            mags,
            ambient_freqs_hz=amb_freqs,
            ambient_mag_db=amb_mag,
        )
        slopes_ok = False
        status_msg: Optional[str] = None
        existing_lpf = ch.dsp_state.lpf_hz
        if (
            session.tuning_mode == TuningMode.ITERATE
            and next_up is not None
            and existing_lpf is not None
            and freqs
        ):
            fit_ok, meas_slope = assess_existing_slope_fit(freqs, mags, existing_lpf, kind="lpf")
            if fit_ok:
                slopes_ok = True
                status_msg = "Slopes look good — no change needed"
                rec.electrical_lpf_hz = float(existing_lpf)
                rec.electrical_slope_db = int(ch.dsp_state.lpf_slope_db or rec.electrical_slope_db or 24)
                rec.electrical_type = ch.dsp_state.lpf_type or rec.electrical_type
                rec.notes = (
                    f"{status_msg} (measured ~{meas_slope:.1f} dB/oct HF roll-off matches 24 dB/oct LR target at {existing_lpf:.0f} Hz)."
                )

        plot_data = None
        if rec.electrical_lpf_hz is not None and rec.electrical_slope_db is not None:
            plot_data = build_crossover_plot(
                raw_frequencies_hz=freqs,
                raw_magnitude_db=mags,
                corner_hz=rec.electrical_lpf_hz,
                electrical_slope_db=rec.electrical_slope_db,
                electrical_type=rec.electrical_type or "Linkwitz-Riley",
                kind="lpf",
                target_corner_hz=(next_up.dsp_state.hpf_hz or rec.electrical_lpf_hz) if next_up else rec.electrical_lpf_hz,
            )
        ch.dsp_state.lpf_hz = rec.electrical_lpf_hz
        ch.dsp_state.lpf_slope_db = rec.electrical_slope_db
        ch.dsp_state.lpf_type = rec.electrical_type
        notes_by_id[ch.id] = rec.notes
        analyses.append(
            UpperCrossoverDto(
                channel_id=rec.channel_id,
                next_up_channel_id=rec.next_up_channel_id,
                natural_hf_rolloff_db_per_oct=rec.natural_hf_rolloff_db_per_oct,
                electrical_lpf_hz=rec.electrical_lpf_hz,
                electrical_slope_db=rec.electrical_slope_db,
                electrical_type=rec.electrical_type,
                notes=rec.notes,
                slopes_look_good=slopes_ok,
                status_message=status_msg,
                plot=CrossoverPlotDto(**asdict(plot_data)) if plot_data is not None else None,
            )
        )

    if missing_step3_hpf:
        warnings.append(
            "Step 3 lower crossovers are not set yet — upper LPFs fell back to driver safety floors. Run Step 3 first for accurate crossover alignment."
        )

    if 6 not in session.completed_steps:
        session.completed_steps.append(6)
    record_change_and_flag_downstream(session, "upper_crossovers")
    session.current_step = max(session.current_step, 7)
    store.save_session(session)

    card = ManualDspAdapter().format_upper_crossovers(session.channels, notes_by_id)
    any_inverted_crossover = any(
        c.dsp_state.hpf_hz is not None
        and c.dsp_state.lpf_hz is not None
        and c.dsp_state.lpf_hz <= c.dsp_state.hpf_hz
        for c in session.channels
    )
    record_event(
        "solver",
        "upper_crossovers",
        {
            "session_id": session_id,
            "any_inverted_crossover": any_inverted_crossover,
            "warnings_count": len(warnings),
            "warnings": warnings,
        },
    )
    return SolveUpperCrossoversResponse(analyses=analyses, dsp_card=card, session=session, warnings=warnings)


@router.post("/sessions/{session_id}/measure/phase", response_model=MeasureResponse)
async def measure_phase(
    request: Request,
    session_id: str,
    payload: ChannelMeasureRequest,
) -> MeasureResponse:
    store = _get_store(request)
    session = _require_session(store, session_id)
    channel = _require_channel(session, payload.channel_id)
    try:
        validate_sweep_range(
            channel=channel,
            start_freq_hz=payload.start_freq_hz,
            end_freq_hz=payload.end_freq_hz,
            crossovers_active=True,
        )
    except SafetyViolationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    pass_num = payload.pass_number or store.next_pass_number(session_id, channel.id, TraceStage.PHASE)
    label = store.format_trace_label(channel.id, TraceStage.PHASE, pass_num)

    if payload.use_mock:
        mock_app = create_mock_rew_app(pro_licensed=False)
        transport = httpx.ASGITransport(app=mock_app)
        async with RewApiClient(base_url="http://rew.mock", transport=transport) as client:
            coord = SweepCoordinator(
                client=client,
                config=request.app.state.config,
                uia_trigger=_MockPhaseTrigger(mock_app, title=label),
                poll_interval_s=0.01,
            )
            result, _ = await coord.capture_sweep(
                SweepRequest(
                    label=label,
                    start_freq_hz=payload.start_freq_hz,
                    end_freq_hz=payload.end_freq_hz,
                    level_dbfs=payload.level_dbfs,
                    use_acoustic_timing_ref=True,
                )
            )
        bundle = _synthesize_driver_mock_bundle(channel, label, pass_number=pass_num)
        # Simulate realistic phase difference on right midbass / sub for Step 8 demo clarity
        if bundle.frequency_response and channel.side == SpeakerSide.RIGHT and channel.driver_type == DriverType.MIDBASS:
            shifted = (np.asarray(bundle.frequency_response.phase_deg) + 175.0 + 180.0) % 360.0 - 180.0
            bundle.frequency_response.phase_deg = shifted.tolist()
        trigger_method = result.trigger_method
    else:
        with _suspend_mic_meter(request):
            has_sim = _has_sim_rew(request)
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
                            label=label,
                            start_freq_hz=payload.start_freq_hz,
                            end_freq_hz=payload.end_freq_hz,
                            level_dbfs=payload.level_dbfs,
                            use_acoustic_timing_ref=True,
                        )
                    )
                trigger_method = result.trigger_method
            except Exception as exc:
                raise_rew_http_error(exc, "REW phase capture failed")

    _maybe_apply_software_cal(session, bundle)
    trace = store.save_trace(
        session_id=session_id,
        channel_id=channel.id,
        stage=TraceStage.PHASE,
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
    )
    if snr_check is not None or sweep_warn:
        trace = (
            store.update_trace_metadata(
                trace.trace_id,
                snr_passed=(
                    snr_check.passed if snr_check is not None else (False if sweep_warn else trace.snr_passed)
                ),
                snr_margin_db=snr_check.snr_margin_db if snr_check is not None else trace.snr_margin_db,
                snr_warning=sweep_warn or (snr_check.warning if snr_check is not None else trace.snr_warning),
            )
            or trace
        )
    return MeasureResponse(
        trace=trace,
        measurement_title=label,
        trigger_method=trigger_method,
        fr_points=len(bundle.frequency_response.frequencies_hz) if bundle.frequency_response else 0,
        peak_time_ms=trace.peak_time_ms,
        snr_check=snr_check,
        wrong_speaker_suspected=safety_rep.wrong_speaker_suspected if safety_rep else False,
        safety_warnings=merged_warnings,
        sweep_level_warning=sweep_warn,
        recommended_volume_action=vol_action,
    )


@router.post("/sessions/{session_id}/solve/phase", response_model=SolvePhaseResponse)
async def solve_phase_alignment(request: Request, session_id: str) -> SolvePhaseResponse:
    store = _get_store(request)
    session = _require_session(store, session_id)
    traces = _filter_traces_for_mode(session, store.list_traces(session_id))
    amb_freqs, amb_mag = _load_ambient_arrays(store, session)

    phase_traces: dict[str, TraceRecord] = {}
    for ch in session.channels:
        for st in (TraceStage.PHASE, TraceStage.LP_TA_PASS2, TraceStage.LP_TA_PASS1):
            found = [t for t in traces if t.channel_id == ch.id and t.stage == st and t.has_fr]
            if found:
                phase_traces[ch.id] = found[-1]
                break

    if len(phase_traces) < 2:
        raise HTTPException(
            status_code=400,
            detail="Capture stationary-mic phase sweeps for at least 2 channels before solving phase alignment.",
        )

    loaded: dict[str, tuple[list[float], list[float], list[float]]] = {}
    for cid, tr in phase_traces.items():
        arrs = store.load_trace_arrays(tr.trace_id)
        if "fr_freqs" in arrs and "fr_phase" in arrs and len(arrs["fr_phase"]) > 0:
            loaded[cid] = (
                arrs["fr_freqs"].tolist(),
                arrs["fr_phase"].tolist(),
                arrs["fr_mag"].tolist() if "fr_mag" in arrs else [],
            )

    intra_results: list[IntraPairPhaseResult] = []
    inter_results: list[InterPairPhaseResult] = []
    dsp_rows: list[DspInstructionRow] = []
    warnings: list[str] = []

    phase_sig = ",".join(f"{cid}:{tr.trace_id}" for cid, tr in sorted(phase_traces.items()))
    already_applied = session.last_phase_solve_sig == phase_sig
    if already_applied:
        warnings.append(
            "Phase alignment was already applied for these exact sweeps — update your DSP and re-measure Step 8 before solving again."
        )

    initial_delay = {ch.id: float(ch.dsp_state.delay_ms) for ch in session.channels}
    initial_inverted = {ch.id: bool(ch.dsp_state.inverted) for ch in session.channels}
    working_delay = {ch.id: float(ch.dsp_state.delay_ms) for ch in session.channels}
    working_inverted = {ch.id: bool(ch.dsp_state.inverted) for ch in session.channels}

    def _effective_phase_deg(
        freqs_hz: list[float],
        phase_deg: list[float],
        delta_ms: float,
        flipped: bool,
    ) -> list[float]:
        if not flipped and abs(delta_ms) < 1e-6:
            return phase_deg
        f_arr = np.asarray(freqs_hz, dtype=np.float64)
        p_arr = np.asarray(phase_deg, dtype=np.float64)
        if flipped:
            p_arr = p_arr + 180.0
        if abs(delta_ms) >= 1e-6:
            p_arr = p_arr - 360.0 * f_arr * (delta_ms / 1000.0)
        return ((p_arr + 180.0) % 360.0 - 180.0).tolist()

    # 1. Intra-Pair Phase (Left vs Right)
    pairs: dict[str, list[ChannelConfig]] = {}
    for ch in session.channels:
        pairs.setdefault(ch.pair_key, []).append(ch)

    pending_intra: list[tuple[str, ChannelConfig, ChannelConfig, IntraPairPhaseResult]] = []
    for pk, pchs in pairs.items():
        left = next((c for c in pchs if c.side == SpeakerSide.LEFT), None)
        right = next((c for c in pchs if c.side == SpeakerSide.RIGHT), None)
        if left and right and left.id in loaded and right.id in loaded:
            lf, lp, _lm = loaded[left.id]
            rf, rp, _rm = loaded[right.id]
            res = solve_intra_pair_phase(
                pair_key=pk,
                left_channel_id=left.id,
                right_channel_id=right.id,
                left_freqs_hz=lf,
                left_phase_deg=lp,
                right_freqs_hz=rf,
                right_phase_deg=rp,
                passband_lo_hz=left.dsp_state.hpf_hz or left.min_safe_hz,
                passband_hi_hz=left.dsp_state.lpf_hz or 16000.0,
            )
            if res is not None:
                intra_results.append(res)
                pending_intra.append((pk, left, right, res))
                if not already_applied:
                    if res.invert_right_polarity:
                        working_inverted[right.id] = not working_inverted[right.id]
                    tweak = float(res.recommended_delay_tweak_ms)
                    if abs(tweak) >= 0.02:
                        next_right = working_delay[right.id] + tweak
                        if next_right < 0.0:
                            working_delay[left.id] = working_delay[left.id] + abs(next_right)
                            working_delay[right.id] = 0.0
                        else:
                            working_delay[right.id] = next_right

    # 2. Inter-Pair Phase across crossover regions (Sub<->Midbass, Midbass<->Midrange, Midrange<->Tweeter)
    ordered_bands = sorted(
        pairs.items(),
        key=lambda kv: _BAND_ORDER.get(kv[1][0].driver_type, 1),
    )
    pending_inter: list[tuple[str, str, list[ChannelConfig], ChannelConfig, InterPairPhaseResult]] = []
    for idx in range(len(ordered_bands) - 1):
        low_pk, low_chs = ordered_bands[idx]
        high_pk, high_chs = ordered_bands[idx + 1]
        low_rep = next((c for c in low_chs if c.id in loaded), None)
        high_rep = next((c for c in high_chs if c.id in loaded), None)
        if not low_rep or not high_rep:
            continue
        xover_hz = high_rep.dsp_state.hpf_hz or low_rep.dsp_state.lpf_hz or high_rep.min_safe_hz
        lf, lp_raw, lm = loaded[low_rep.id]
        hf, hp_raw, hm = loaded[high_rep.id]
        lp = _effective_phase_deg(
            lf,
            lp_raw,
            working_delay[low_rep.id] - initial_delay[low_rep.id],
            working_inverted[low_rep.id] != initial_inverted[low_rep.id],
        )
        hp = _effective_phase_deg(
            hf,
            hp_raw,
            working_delay[high_rep.id] - initial_delay[high_rep.id],
            working_inverted[high_rep.id] != initial_inverted[high_rep.id],
        )
        inter = solve_inter_pair_phase(
            lower_label=low_pk,
            upper_label=high_pk,
            crossover_hz=xover_hz,
            lower_freqs_hz=lf,
            lower_phase_deg=lp,
            upper_freqs_hz=hf,
            upper_phase_deg=hp,
            lower_channel_ids=[c.id for c in low_chs],
            lower_mag_db=lm,
            upper_mag_db=hm,
        )
        if inter is not None:
            inter_results.append(inter)
            pending_inter.append((low_pk, high_pk, low_chs, low_rep, inter))
            if inter.geometric_null_warning:
                warnings.append(inter.geometric_null_warning)
            if not already_applied:
                for band_idx in range(idx + 1):
                    for lc in ordered_bands[band_idx][1]:
                        if inter.invert_lower_polarity:
                            working_inverted[lc.id] = not working_inverted[lc.id]
                        if abs(inter.recommended_delay_tweak_ms) >= 0.02:
                            working_delay[lc.id] = working_delay[lc.id] + float(inter.recommended_delay_tweak_ms)

    if not already_applied:
        min_delay = min((working_delay[ch.id] for ch in session.channels), default=0.0)
        if min_delay < 0.0:
            global_shift = abs(min_delay)
            for ch in session.channels:
                working_delay[ch.id] = working_delay[ch.id] + global_shift
        for ch in session.channels:
            ch.dsp_state.delay_ms = max(0.0, round(working_delay[ch.id], 2))
            ch.dsp_state.inverted = working_inverted[ch.id]

    reported_final_delay_ids: set[str] = set()
    for pk, _left, right, res in pending_intra:
        bef_delay = initial_delay[right.id]
        bef_inv = initial_inverted[right.id]
        aft_delay = float(right.dsp_state.delay_ms)
        net_delta = round(aft_delay - bef_delay, 2)
        pol_desc = (
            f"{'INV' if bef_inv else 'Norm'} → {'Flip' if res.invert_right_polarity else 'Keep'} → {'INV' if right.dsp_state.inverted else 'Norm'}"
            if session.tuning_mode == TuningMode.ITERATE
            else ("INVERT" if res.invert_right_polarity else "Normal")
        )
        delay_desc = (
            f"{bef_delay:.2f} → {net_delta:+.2f} → {aft_delay:.2f} ms"
            if session.tuning_mode == TuningMode.ITERATE or bef_delay > 0.0
            else f"Delay Δ: {net_delta:+.2f} ms (→ {aft_delay:.2f} ms)"
        )
        dsp_rows.append(
            DspInstructionRow(
                id=f"intra_{pk}",
                channel_id=right.id,
                channel_label=right.label,
                setting=f"Intra-Pair Phase ({pk})",
                value=f"Polarity: {pol_desc} | {delay_desc}",
                notes=res.guidance,
            )
        )
        reported_final_delay_ids.add(right.id)

    for low_pk, high_pk, low_chs, low_rep, inter in pending_inter:
        final_delays_str = ", ".join(f"{c.id}: {c.dsp_state.delay_ms:.2f} ms" for c in low_chs)
        net_deltas_str = ", ".join(
            f"{round(c.dsp_state.delay_ms - initial_delay[c.id], 2):+.2f} ms" for c in low_chs
        )
        dsp_rows.append(
            DspInstructionRow(
                id=f"inter_{low_pk}_{high_pk}",
                channel_id=low_rep.id,
                channel_label=f"{low_pk} (all ch)",
                setting=f"Inter-Pair Phase @ {inter.crossover_hz:.0f} Hz",
                value=(
                    f"Polarity: {'INVERT' if inter.invert_lower_polarity else 'Normal'} | "
                    f"Delay Δ: {inter.recommended_delay_tweak_ms:+.2f} ms | "
                    f"Final: {final_delays_str} (net {net_deltas_str})"
                ),
                notes=inter.guidance,
            )
        )
        for c in low_chs:
            reported_final_delay_ids.add(c.id)

    for ch in session.channels:
        net_ch_delta = round(float(ch.dsp_state.delay_ms) - initial_delay[ch.id], 2)
        if abs(net_ch_delta) >= 0.02 and ch.id not in reported_final_delay_ids:
            dsp_rows.append(
                DspInstructionRow(
                    id=f"norm_{ch.id}",
                    channel_id=ch.id,
                    channel_label=ch.label,
                    setting="Post-Normalization Delay",
                    value=(
                        f"{initial_delay[ch.id]:.2f} → {net_ch_delta:+.2f} → {ch.dsp_state.delay_ms:.2f} ms | "
                        f"Polarity: {'INVERTED' if ch.dsp_state.inverted else 'Normal'}"
                    ),
                    notes="Relative non-negative delay shift so all channels remain >= 0.00 ms.",
                )
            )

    if not already_applied:
        session.last_phase_solve_sig = phase_sig
        if 8 not in session.completed_steps:
            session.completed_steps.append(8)
        session.dirty_steps = [s for s in session.dirty_steps if s != 8]
        record_change_and_flag_downstream(session, "phase")
        store.save_session(session)

    card = ManualDspAdapter().format_phase_alignment(dsp_rows)
    any_phase_worsened = any(
        r.mean_phase_error_after_deg > r.mean_phase_error_before_deg + 1.0 for r in intra_results
    ) or any(r.phase_diff_after_deg > r.phase_diff_before_deg + 1.0 for r in inter_results)
    geo_null_count = sum(1 for r in inter_results if r.geometric_null_detected)
    record_event(
        "solver",
        "phase_alignment",
        {
            "session_id": session_id,
            "intra_count": len(intra_results),
            "inter_count": len(inter_results),
            "intra_phase_err_before_deg": {r.pair_key: r.mean_phase_error_before_deg for r in intra_results},
            "intra_phase_err_after_deg": {r.pair_key: r.mean_phase_error_after_deg for r in intra_results},
            "inter_phase_err_before_deg": {f"{r.lower_label}_{r.upper_label}": r.phase_diff_before_deg for r in inter_results},
            "inter_phase_err_after_deg": {f"{r.lower_label}_{r.upper_label}": r.phase_diff_after_deg for r in inter_results},
            "geometric_null_detected": geo_null_count > 0,
            "geometric_null_count": geo_null_count,
            "any_phase_worsened": any_phase_worsened,
            "already_applied": already_applied,
            "warnings": warnings,
        },
    )
    return SolvePhaseResponse(
        intra_pair=[
            IntraPairPhaseDto(
                pair_key=r.pair_key,
                left_channel_id=r.left_channel_id,
                right_channel_id=r.right_channel_id,
                mean_phase_error_before_deg=r.mean_phase_error_before_deg,
                mean_phase_error_after_deg=r.mean_phase_error_after_deg,
                invert_right_polarity=r.invert_right_polarity,
                recommended_delay_tweak_ms=r.recommended_delay_tweak_ms,
                target_channel_id=r.target_channel_id,
                guidance=r.guidance,
            )
            for r in intra_results
        ],
        inter_pair=[
            InterPairPhaseDto(
                lower_label=r.lower_label,
                upper_label=r.upper_label,
                crossover_hz=r.crossover_hz,
                phase_diff_before_deg=r.phase_diff_before_deg,
                phase_diff_after_deg=r.phase_diff_after_deg,
                invert_lower_polarity=r.invert_lower_polarity,
                recommended_delay_tweak_ms=r.recommended_delay_tweak_ms,
                target_channel_ids=r.target_channel_ids,
                guidance=r.guidance,
                sum_freqs_hz=r.sum_freqs_hz,
                sum_before_db=r.sum_before_db,
                sum_after_db=r.sum_after_db,
                driver_a_db=r.driver_a_db,
                driver_b_db=r.driver_b_db,
                sum_gain_at_xo_db=r.sum_gain_at_xo_db,
                geometric_null_detected=r.geometric_null_detected,
                geometric_null_freq_hz=r.geometric_null_freq_hz,
                geometric_null_warning=r.geometric_null_warning,
            )
            for r in inter_results
        ],
        dsp_card=card,
        session=session,
        warnings=warnings,
    )


class SubAlignTrialDto(BaseModel):
    step_index: int
    delay_ms: float
    inverted: bool
    crossover_band_spl_db: float


class SubAlignMeasureRequest(BaseModel):
    mode: str = "max_summation"
    trial_delay_ms: float
    trial_inverted: bool = False
    history: list[SubAlignTrialDto] = Field(default_factory=list)
    crossover_hz_override: Optional[float] = Field(default=None, ge=20.0, le=250.0)
    use_mock: bool = False


class SubAlignAdviceDto(BaseModel):
    mode: str
    crossover_hz: float
    baseline_delay_ms: float
    min_delay_ms: float
    max_delay_ms: float
    half_cycle_ms: float
    recommended_delay_ms: float
    recommended_inverted: bool
    next_step_delta_ms: float
    converged: bool
    must_flip_polarity_back: bool
    out_of_cycle_guard: bool
    best_delay_ms: float
    best_inverted: bool
    best_spl_db: float
    instruction: str
    warnings: list[str] = Field(default_factory=list)


class SubAlignMeasureResponse(BaseModel):
    trial: SubAlignTrialDto
    advice: SubAlignAdviceDto
    snr_check: Optional[SnrCheckResult] = None


class SubAlignApplyRequest(BaseModel):
    delay_ms: float
    inverted: bool


class SubAlignApplyResponse(BaseModel):
    dsp_card: DspInstructionCard
    session: TuningSession


def _resolve_sub_midbass_xo_hz(
    sub_ch: ChannelConfig,
    mb_chs: list[ChannelConfig],
    override_hz: Optional[float] = None,
) -> float:
    """Resolve the live sub-to-midbass crossover from DSP state (Lpf/Hpf midpoint), or 80 Hz if unset."""
    if override_hz is not None:
        return round(float(override_hz), 1)
    sub_lpf = sub_ch.dsp_state.lpf_hz
    mb_hpfs = [float(c.dsp_state.hpf_hz) for c in mb_chs if c.dsp_state.hpf_hz is not None]
    if sub_lpf is not None and mb_hpfs:
        return round((float(sub_lpf) + (sum(mb_hpfs) / len(mb_hpfs))) / 2.0, 1)
    if sub_lpf is not None:
        return round(float(sub_lpf), 1)
    if mb_hpfs:
        return round(sum(mb_hpfs) / len(mb_hpfs), 1)
    return 80.0


@router.post("/sessions/{session_id}/phase/sub-align/measure", response_model=SubAlignMeasureResponse)
async def measure_sub_midbass_align(
    request: Request,
    session_id: str,
    payload: SubAlignMeasureRequest,
) -> SubAlignMeasureResponse:
    store = _get_store(request)
    session = _require_session(store, session_id)
    sub_ch = next((c for c in session.channels if c.driver_type == DriverType.SUBWOOFER), None)
    if sub_ch is None:
        raise HTTPException(
            status_code=400,
            detail="No subwoofer channel configured in this session for Sub-to-Midbass alignment.",
        )
    mb_chs = [c for c in session.channels if c.driver_type == DriverType.MIDBASS]
    xo_hz = _resolve_sub_midbass_xo_hz(sub_ch, mb_chs, payload.crossover_hz_override)
    baseline_ms = float(sub_ch.dsp_state.delay_ms)
    snr_check: Optional[SnrCheckResult] = None

    if payload.use_mock:
        true_opt = baseline_ms + 1.75
        delta_phase = (
            2.0 * math.pi * xo_hz * (float(payload.trial_delay_ms) - true_opt) / 1000.0
            + (math.pi if payload.trial_inverted else 0.0)
        )
        amp = math.sqrt(max(1e-4, 1.0 + 1.0 + 2.0 * 0.96 * math.cos(delta_phase)))
        spl_db = round(74.0 + 20.0 * math.log10(amp), 2)
    else:
        with _suspend_mic_meter(request):
            has_sim = _has_sim_rew(request)
            try:
                async with _make_rew_client(request) as client:
                    coord = SweepCoordinator(
                        client=client,
                        config=request.app.state.config,
                        uia_trigger=_get_uia_trigger(request),
                        poll_interval_s=0.02 if has_sim else 0.25,
                    )
                    label = f"{sub_ch.id}_sub_align_{len(payload.history) + 1}"
                    _, bundle = await coord.capture_sweep(
                        SweepRequest(
                            label=label,
                            start_freq_hz=max(18.0, round(xo_hz * 0.4, 1)),
                            end_freq_hz=min(300.0, round(xo_hz * 2.2, 1)),
                            level_dbfs=-18.0,
                            use_acoustic_timing_ref=True,
                        )
                    )
            except Exception as exc:
                raise_rew_http_error(exc, "REW sub-align sweep failed")

        _maybe_apply_software_cal(session, bundle)
        snr_check = _check_trace_snr(store, session, bundle, sub_ch)
        if bundle.frequency_response is None or not bundle.frequency_response.frequencies_hz:
            raise HTTPException(status_code=502, detail="Sub-align sweep returned no frequency response data.")
        await _cleanup_rew_measurement(request, bundle.summary.id)
        freqs = np.asarray(bundle.frequency_response.frequencies_hz, dtype=np.float64)
        mags = np.asarray(bundle.frequency_response.magnitude_db, dtype=np.float64)
        band_lo = xo_hz * (2.0 ** (-1.0 / 3.0))
        band_hi = xo_hz * (2.0 ** (1.0 / 3.0))
        band = (freqs >= band_lo) & (freqs <= band_hi)
        if not np.any(band):
            band = np.ones_like(freqs, dtype=bool)
        spl_db = round(float(np.mean(mags[band])), 2)

    new_trial = SubAlignTrialDto(
        step_index=len(payload.history) + 1,
        delay_ms=round(float(payload.trial_delay_ms), 2),
        inverted=bool(payload.trial_inverted),
        crossover_band_spl_db=spl_db,
    )
    trials = [
        SubAlignTrial(
            step_index=t.step_index,
            delay_ms=t.delay_ms,
            inverted=t.inverted,
            crossover_band_spl_db=t.crossover_band_spl_db,
        )
        for t in (*payload.history, new_trial)
    ]
    adv = evaluate_sub_midbass_step(
        mode=payload.mode,
        crossover_hz=xo_hz,
        baseline_delay_ms=baseline_ms,
        history=trials,
    )
    return SubAlignMeasureResponse(
        trial=new_trial,
        advice=SubAlignAdviceDto(**asdict(adv)),
        snr_check=snr_check,
    )


@router.post("/sessions/{session_id}/phase/sub-align/apply", response_model=SubAlignApplyResponse)
async def apply_sub_midbass_align(
    request: Request,
    session_id: str,
    payload: SubAlignApplyRequest,
) -> SubAlignApplyResponse:
    store = _get_store(request)
    session = _require_session(store, session_id)
    sub_ch = next((c for c in session.channels if c.driver_type == DriverType.SUBWOOFER), None)
    if sub_ch is None:
        raise HTTPException(
            status_code=400,
            detail="No subwoofer channel configured in this session for Sub-to-Midbass alignment.",
        )

    raw_delay = float(payload.delay_ms)
    sub_ch.dsp_state.inverted = bool(payload.inverted)
    rows: list[DspInstructionRow] = []
    if raw_delay < 0.0:
        shift_ms = round(abs(raw_delay), 2)
        sub_ch.dsp_state.delay_ms = 0.0
        rows.append(
            DspInstructionRow(
                id="sub_midbass_align",
                channel_id=sub_ch.id,
                channel_label=sub_ch.label,
                setting="Sub ↔ Midbass Alignment",
                value=f"Delay: 0.00 ms | Polarity: {'INVERTED (180°)' if sub_ch.dsp_state.inverted else 'Normal (0°)'}",
                notes=(
                    f"Subwoofer kept at 0.00 ms while non-subwoofer channels shift +{shift_ms:.2f} ms "
                    "to apply negative relative sub offset."
                ),
            )
        )
        for ch in session.channels:
            if ch.driver_type != DriverType.SUBWOOFER:
                ch.dsp_state.delay_ms = round(float(ch.dsp_state.delay_ms) + shift_ms, 2)
                rows.append(
                    DspInstructionRow(
                        id=f"sub_midbass_align_{ch.id}",
                        channel_id=ch.id,
                        channel_label=ch.label,
                        setting="Sub ↔ Midbass Alignment",
                        value=f"Delay: {ch.dsp_state.delay_ms:.2f} ms (+{shift_ms:.2f} ms)",
                        notes=f"Added +{shift_ms:.2f} ms relative to Subwoofer.",
                    )
                )
        detail_str = f"sub_align:0.00ms:+{shift_ms:.2f}ms_mains:{'INV' if sub_ch.dsp_state.inverted else 'NORM'}"
    else:
        sub_ch.dsp_state.delay_ms = max(0.0, round(raw_delay, 2))
        rows.append(
            DspInstructionRow(
                id="sub_midbass_align",
                channel_id=sub_ch.id,
                channel_label=sub_ch.label,
                setting="Sub ↔ Midbass Alignment",
                value=f"Delay: {sub_ch.dsp_state.delay_ms:.2f} ms | Polarity: {'INVERTED (180°)' if sub_ch.dsp_state.inverted else 'Normal (0°)'}",
                notes="Enter final Subwoofer delay and polarity into your DSP before re-measuring or continuing to Step 9/10.",
            )
        )
        detail_str = f"sub_align:{sub_ch.dsp_state.delay_ms:.2f}ms:{'INV' if sub_ch.dsp_state.inverted else 'NORM'}"

    if 8 not in session.completed_steps:
        session.completed_steps.append(8)
    session.dirty_steps = [s for s in session.dirty_steps if s != 8]
    record_change_and_flag_downstream(
        session,
        "phase",
        detail=detail_str,
    )
    session.current_step = max(session.current_step, 8)
    store.save_session(session)

    card = ManualDspAdapter().format_phase_alignment(rows)
    return SubAlignApplyResponse(dsp_card=card, session=session)
