"""Phase 3 FastAPI routes for Steps 6-8 (Target Curves, MMM/RTA, Unsmoothed EQ, LPF, Phase)."""

from __future__ import annotations

from dataclasses import asdict
from typing import Any, Optional

from fastapi import APIRouter, HTTPException, Request
import httpx
import numpy as np
from pydantic import BaseModel, Field

from backend.acoustic.crossovers import build_crossover_plot, solve_upper_crossover
from backend.acoustic.eq_engine import (
    average_fr_traces,
    compute_system_headroom_plan,
    compute_weakest_speaker_target_shift,
    evaluate_channel_electrical_peak,
    run_unsmoothed_eq_engine,
)
from backend.acoustic.phase import (
    InterPairPhaseResult,
    IntraPairPhaseResult,
    solve_inter_pair_phase,
    solve_intra_pair_phase,
)
from backend.acoustic.safety import SafetyViolationError, validate_sweep_range
from backend.acoustic.targets import (
    evaluate_target_curve,
    get_target_curve,
    list_target_curves,
    parse_rew_house_curve_txt,
)
from backend.audio.generator import SignalType, get_driver_pink_noise_hpf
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
    _check_trace_snr,
    _get_player,
    _get_store,
    _maybe_apply_software_cal,
    _require_channel,
    _require_session,
    _synthesize_driver_mock_bundle,
)
from backend.session.dependencies import record_change_and_flag_downstream
from backend.session.models import (
    ChannelConfig,
    DriverType,
    SpeakerSide,
    TraceRecord,
    TraceStage,
    TuningSession,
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
    max_bands: int = 10
    higher_accuracy: bool = False
    use_weakest_speaker_leveling: bool = True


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
    dsp_card: DspInstructionCard
    session: TuningSession
    traces_averaged: int = 1
    limiting_channel_id: Optional[str] = None
    limiting_channel_label: Optional[str] = None
    target_shift_db: float = 0.0
    low_end_capped: bool = True
    electrical_peak_db: float = 0.0
    electrical_peak_freq_hz: float = 1000.0
    headroom: Optional[SystemHeadroomDto] = None


class UpperCrossoverDto(BaseModel):
    channel_id: str
    next_up_channel_id: Optional[str]
    natural_hf_rolloff_db_per_oct: float
    electrical_lpf_hz: Optional[float]
    electrical_slope_db: Optional[int]
    electrical_type: Optional[str]
    notes: str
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
    sum_gain_at_xo_db: float = 0.0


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
        safe_hpf = channel.dsp_state.hpf_hz or get_driver_pink_noise_hpf(channel.driver_type)
        sig_type = (
            SignalType.PINK_LEFT
            if channel.side == SpeakerSide.LEFT
            else (SignalType.PINK_RIGHT if channel.side == SpeakerSide.RIGHT else SignalType.PINK_MONO)
        )
        try:
            async with RewApiClient(base_url=request.app.state.config.rew_base_url) as client:
                coord = MmmCoordinator(
                    client=client,
                    config=request.app.state.config,
                    signal_player=player if payload.play_pink_noise else None,
                )
                result, bundle = await coord.capture_mmm(
                    label=label,
                    duration_s=payload.duration_s,
                    averages=payload.averages,
                    level_dbfs=payload.level_dbfs,
                    signal_type=sig_type,
                    output_device=session.output_device,
                    play_pink_noise=payload.play_pink_noise,
                    highpass_hz=safe_hpf,
                )
            trigger_method = result.trigger_method
        except Exception as exc:
            raise HTTPException(status_code=502, detail=f"REW MMM/RTA capture failed: {exc}") from exc

    _maybe_apply_software_cal(session, bundle)
    trace = store.save_trace(
        session_id=session_id,
        channel_id=channel.id,
        stage=TraceStage.MMM_EQ,
        bundle=bundle,
        trigger_method=trigger_method,
        pass_number=pass_num,
    )
    snr_check = _check_trace_snr(store, session, bundle, channel)
    return MeasureResponse(
        trace=trace,
        measurement_title=label,
        trigger_method=trigger_method,
        fr_points=len(bundle.frequency_response.frequencies_hz) if bundle.frequency_response else 0,
        peak_time_ms=None,
        snr_check=snr_check,
    )


@router.post("/sessions/{session_id}/solve/eq", response_model=SolveEqResponse)
async def solve_unsmoothed_eq(
    request: Request,
    session_id: str,
    payload: SolveEqRequest,
) -> SolveEqResponse:
    store = _get_store(request)
    session = _require_session(store, session_id)
    channel = _require_channel(session, payload.channel_id)

    traces = store.list_traces(session_id, channel_id=channel.id)
    chosen_list: list[TraceRecord] = []
    for st in (TraceStage.MMM_EQ, TraceStage.LP_TA_PASS2, TraceStage.LP_TA_PASS1, TraceStage.RAW):
        matches = [t for t in traces if t.stage == st and t.has_fr]
        if matches:
            chosen_list = matches[-2:] if payload.higher_accuracy else [matches[-1]]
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

    # System-wide weakest-speaker target curve leveling
    limiting_id: Optional[str] = None
    limiting_label: Optional[str] = None
    target_shift_db = 0.0
    forced_offset: Optional[float] = None
    if payload.use_weakest_speaker_leveling:
        all_traces = store.list_traces(session_id)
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
                max_boost_db=max_boost,
                custom_target_curve=session.custom_target_curve,
            )
            if plan is not None:
                forced_offset = plan.system_offset_db
                limiting_id = plan.limiting_channel_id
                limiting_label = plan.limiting_channel_label
                target_shift_db = plan.downward_shift_db

    eq_res = run_unsmoothed_eq_engine(
        frequencies_hz=freqs,
        magnitude_db=mags,
        target_curve_id=curve_id,
        phase_deg=phase,
        hpf_hz=channel.dsp_state.hpf_hz or channel.min_safe_hz,
        lpf_hz=channel.dsp_state.lpf_hz,
        max_boost_db=max_boost,
        max_bands=payload.max_bands,
        forced_target_offset_db=forced_offset,
        custom_target_curve=session.custom_target_curve,
    )

    band_dicts = [
        {
            "freq_hz": b.freq_hz,
            "gain_db": b.gain_db,
            "q": b.q,
            "role": b.role,
            "notes": b.notes,
        }
        for b in eq_res.bands
    ]
    session.selected_target_curve_id = curve_id
    session.max_boost_db = eq_res.max_boost_db
    session.peq_bands_by_channel[channel.id] = band_dicts
    if 7 not in session.completed_steps:
        session.completed_steps.append(7)
    record_change_and_flag_downstream(session, "eq", detail=channel.id)
    session.current_step = max(session.current_step, 7)
    store.save_session(session)

    _peq_pk, ch_net_pk, ch_pk_freq = evaluate_channel_electrical_peak(band_dicts, channel.dsp_state.gain_db)
    hr_plan = compute_system_headroom_plan(session.channels, session.peq_bands_by_channel)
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
        dsp_card=card,
        session=session,
        traces_averaged=len(chosen_list),
        limiting_channel_id=limiting_id,
        limiting_channel_label=limiting_label,
        target_shift_db=target_shift_db,
        low_end_capped=eq_res.low_end_capped,
        electrical_peak_db=ch_net_pk,
        electrical_peak_freq_hz=ch_pk_freq,
        headroom=hr_dto,
    )


class SolveAllEqRequest(BaseModel):
    target_curve_id: Optional[str] = None
    max_boost_db: Optional[float] = None
    max_bands: int = 10
    higher_accuracy: bool = False
    use_weakest_speaker_leveling: bool = True


class SolveAllEqResponse(BaseModel):
    results: list[SolveEqResponse]
    solved_channel_ids: list[str]
    skipped_channel_ids: list[str]
    limiting_channel_id: Optional[str] = None
    limiting_channel_label: Optional[str] = None
    target_shift_db: float = 0.0
    headroom: Optional[SystemHeadroomDto] = None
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
    all_traces = store.list_traces(session_id)

    curve_id = payload.target_curve_id or session.selected_target_curve_id
    max_boost = payload.max_boost_db if payload.max_boost_db is not None else session.max_boost_db

    per_channel_data: dict[str, tuple[list[float], list[float], Optional[list[float]], int]] = {}
    skipped: list[str] = []
    specs: list[tuple[str, str, list[float], list[float], Optional[float], Optional[float]]] = []

    for ch in session.channels:
        ch_traces = [t for t in all_traces if t.channel_id == ch.id and t.has_fr]
        chosen_list: list[TraceRecord] = []
        for st in (TraceStage.MMM_EQ, TraceStage.LP_TA_PASS2, TraceStage.LP_TA_PASS1, TraceStage.RAW):
            matches = [t for t in ch_traces if t.stage == st]
            if matches:
                chosen_list = matches[-2:] if payload.higher_accuracy else [matches[-1]]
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

        per_channel_data[ch.id] = (freqs, mags, phase, len(chosen_list))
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
            max_boost_db=max_boost,
            custom_target_curve=session.custom_target_curve,
        )
        if plan is not None:
            forced_offset = plan.system_offset_db
            limiting_id = plan.limiting_channel_id
            limiting_label = plan.limiting_channel_label
            target_shift_db = plan.downward_shift_db

    results: list[SolveEqResponse] = []
    solved_ids: list[str] = []
    session.selected_target_curve_id = curve_id
    adapter = ManualDspAdapter()

    for ch in session.channels:
        if ch.id not in per_channel_data:
            continue
        freqs, mags, phase, avg_cnt = per_channel_data[ch.id]
        eq_res = run_unsmoothed_eq_engine(
            frequencies_hz=freqs,
            magnitude_db=mags,
            target_curve_id=curve_id,
            phase_deg=phase,
            hpf_hz=ch.dsp_state.hpf_hz or ch.min_safe_hz,
            lpf_hz=ch.dsp_state.lpf_hz,
            max_boost_db=max_boost,
            max_bands=payload.max_bands,
            forced_target_offset_db=forced_offset,
            custom_target_curve=session.custom_target_curve,
        )
        session.max_boost_db = eq_res.max_boost_db
        band_dicts = [
            {"freq_hz": b.freq_hz, "gain_db": b.gain_db, "q": b.q, "role": b.role, "notes": b.notes}
            for b in eq_res.bands
        ]
        session.peq_bands_by_channel[ch.id] = band_dicts
        solved_ids.append(ch.id)
        card = adapter.format_peq_bands(ch.label, ch.id, band_dicts, max_boost_db=eq_res.max_boost_db)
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
                dsp_card=card,
                session=session,
                traces_averaged=avg_cnt,
                limiting_channel_id=limiting_id,
                limiting_channel_label=limiting_label,
                target_shift_db=target_shift_db,
                low_end_capped=eq_res.low_end_capped,
            )
        )

    if 7 not in session.completed_steps:
        session.completed_steps.append(7)
    record_change_and_flag_downstream(session, "eq", detail=f"Batch solved {len(solved_ids)} channels")
    session.current_step = max(session.current_step, 7)
    store.save_session(session)

    hr_plan = compute_system_headroom_plan(session.channels, session.peq_bands_by_channel)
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

    return SolveAllEqResponse(
        results=results,
        solved_channel_ids=solved_ids,
        skipped_channel_ids=skipped,
        limiting_channel_id=limiting_id,
        limiting_channel_label=limiting_label,
        target_shift_db=target_shift_db,
        headroom=hr_dto,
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
    traces = store.list_traces(session_id)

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
            (t for t in reversed(traces) if t.channel_id == ch.id and t.stage in (TraceStage.RAW, TraceStage.MMM_EQ) and t.has_fr),
            None,
        )
        freqs: list[float] = []
        mags: list[float] = []
        if raw_tr is not None:
            arrs = store.load_trace_arrays(raw_tr.trace_id)
            freqs = arrs.get("fr_freqs", np.array([])).tolist()
            mags = arrs.get("fr_mag", np.array([])).tolist()

        rec = solve_upper_crossover(ch, next_up, freqs, mags)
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
        try:
            async with RewApiClient(base_url=request.app.state.config.rew_base_url) as client:
                coord = SweepCoordinator(client=client, config=request.app.state.config)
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
            raise HTTPException(status_code=502, detail=f"REW phase capture failed: {exc}") from exc

    _maybe_apply_software_cal(session, bundle)
    trace = store.save_trace(
        session_id=session_id,
        channel_id=channel.id,
        stage=TraceStage.PHASE,
        bundle=bundle,
        trigger_method=trigger_method,
        pass_number=pass_num,
    )
    snr_check = _check_trace_snr(store, session, bundle, channel)
    return MeasureResponse(
        trace=trace,
        measurement_title=label,
        trigger_method=trigger_method,
        fr_points=len(bundle.frequency_response.frequencies_hz) if bundle.frequency_response else 0,
        peak_time_ms=trace.peak_time_ms,
        snr_check=snr_check,
    )


@router.post("/sessions/{session_id}/solve/phase", response_model=SolvePhaseResponse)
async def solve_phase_alignment(request: Request, session_id: str) -> SolvePhaseResponse:
    store = _get_store(request)
    session = _require_session(store, session_id)
    traces = store.list_traces(session_id)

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

    # 1. Intra-Pair Phase (Left vs Right)
    pairs: dict[str, list[ChannelConfig]] = {}
    for ch in session.channels:
        pairs.setdefault(ch.pair_key, []).append(ch)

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
                if not already_applied:
                    if res.invert_right_polarity:
                        right.dsp_state.inverted = not right.dsp_state.inverted
                    if abs(res.recommended_delay_tweak_ms) >= 0.02:
                        right.dsp_state.delay_ms = max(0.0, round(right.dsp_state.delay_ms + res.recommended_delay_tweak_ms, 2))
                dsp_rows.append(
                    DspInstructionRow(
                        id=f"intra_{pk}",
                        channel_id=right.id,
                        channel_label=right.label,
                        setting=f"Intra-Pair Phase ({pk})",
                        value=(
                            f"Polarity: {'INVERT' if res.invert_right_polarity else 'Normal'} | "
                            f"Delay Δ: {res.recommended_delay_tweak_ms:+.2f} ms (→ {right.dsp_state.delay_ms:.2f} ms)"
                        ),
                        notes=res.guidance,
                    )
                )

    # 2. Inter-Pair Phase across crossover regions (Sub<->Midbass, Midbass<->Midrange, Midrange<->Tweeter)
    ordered_bands = sorted(
        pairs.items(),
        key=lambda kv: _BAND_ORDER.get(kv[1][0].driver_type, 1),
    )
    for idx in range(len(ordered_bands) - 1):
        low_pk, low_chs = ordered_bands[idx]
        high_pk, high_chs = ordered_bands[idx + 1]
        low_rep = next((c for c in low_chs if c.id in loaded), None)
        high_rep = next((c for c in high_chs if c.id in loaded), None)
        if not low_rep or not high_rep:
            continue
        xover_hz = high_rep.dsp_state.hpf_hz or low_rep.dsp_state.lpf_hz or high_rep.min_safe_hz
        lf, lp, lm = loaded[low_rep.id]
        hf, hp, hm = loaded[high_rep.id]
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
            if not already_applied:
                for lc in low_chs:
                    if inter.invert_lower_polarity:
                        lc.dsp_state.inverted = not lc.dsp_state.inverted
                    if abs(inter.recommended_delay_tweak_ms) >= 0.02:
                        lc.dsp_state.delay_ms = max(0.0, round(lc.dsp_state.delay_ms + inter.recommended_delay_tweak_ms, 2))
            dsp_rows.append(
                DspInstructionRow(
                    id=f"inter_{low_pk}_{high_pk}",
                    channel_id=low_rep.id,
                    channel_label=f"{low_pk} (all ch)",
                    setting=f"Inter-Pair Phase @ {inter.crossover_hz:.0f} Hz",
                    value=(
                        f"Polarity: {'INVERT' if inter.invert_lower_polarity else 'Normal'} | "
                        f"Delay Δ: {inter.recommended_delay_tweak_ms:+.2f} ms"
                    ),
                    notes=inter.guidance,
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
                sum_gain_at_xo_db=r.sum_gain_at_xo_db,
            )
            for r in inter_results
        ],
        dsp_card=card,
        session=session,
        warnings=warnings,
    )
