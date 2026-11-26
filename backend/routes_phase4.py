"""Phase 4 FastAPI routes for Step 9 Iteration Hub, Before/After deltas, and Optional APF."""

from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, HTTPException, Request
import numpy as np
from pydantic import BaseModel, Field

from backend.acoustic.phase import ApfRecommendation, optimize_lr_apf
from backend.acoustic.targets import evaluate_target_curve
from backend.dsp_targets.base import DspInstructionCard, DspInstructionRow
from backend.dsp_targets.manual_dsp import ManualDspAdapter
from backend.routes_phase2 import _get_store, _require_session
from backend.session.models import ChannelConfig, SpeakerSide, TraceRecord, TraceStage, TuningSession

router = APIRouter(prefix="/api", tags=["phase4"])


class StepIterationStatus(BaseModel):
    step_id: int
    title: str
    completed: bool
    dirty: bool
    trace_count: int


class IterationSummaryResponse(BaseModel):
    session_id: str
    steps: list[StepIterationStatus]
    traces: list[TraceRecord]
    change_log: list[dict[str, str]]
    dirty_steps: list[int]


class CompareTracesRequest(BaseModel):
    before_trace_id: str
    after_trace_id: str
    target_curve_id: Optional[str] = None


class CompareTracesResponse(BaseModel):
    before_label: str
    after_label: str
    frequencies_hz: list[float]
    before_fr_db: list[float]
    after_fr_db: list[float]
    target_db: list[float]
    before_phase_deg: list[float] = Field(default_factory=list)
    after_phase_deg: list[float] = Field(default_factory=list)
    before_target_rms_db: Optional[float] = None
    after_target_rms_db: Optional[float] = None
    target_rms_improvement_db: Optional[float] = None
    before_mean_phase_abs_deg: Optional[float] = None
    after_mean_phase_abs_deg: Optional[float] = None
    before_peak_ms: Optional[float] = None
    after_peak_ms: Optional[float] = None
    peak_shift_ms: Optional[float] = None


class SolveApfRequest(BaseModel):
    pair_key: Optional[str] = None


class ApfRecommendationDto(BaseModel):
    pair_key: str
    target_channel_id: str
    order: int
    freq_hz: float
    q: Optional[float] = None
    rms_phase_error_before_deg: float
    rms_phase_error_after_deg: float
    linear_delay_stripped_ms: float
    frequencies_hz: list[float]
    phase_diff_before_deg: list[float]
    phase_diff_after_deg: list[float]
    guidance: str


class SolveApfResponse(BaseModel):
    recommendations: list[ApfRecommendationDto]
    dsp_card: DspInstructionCard
    session: TuningSession


_STEP_TITLES: list[tuple[int, str]] = [
    (0, "Gain Staging"),
    (1, "Hardware & Topology"),
    (2, "Raw Driver Sweeps"),
    (3, "Near-Field & Lower Crossovers"),
    (4, "Ruler TA & Level Matching"),
    (5, "2-Pass Impulse TA"),
    (6, "Target Curve & Upper Crossovers"),
    (7, "Unsmoothed-Aware EQ"),
    (8, "Phase Alignment"),
]

_STEP_STAGES: dict[int, tuple[TraceStage, ...]] = {
    2: (TraceStage.RAW,),
    3: (TraceStage.NEARFIELD_DISTORTION,),
    5: (TraceStage.LP_TA_PASS1, TraceStage.LP_TA_PASS2),
    6: (TraceStage.MMM_EQ,),
    7: (TraceStage.MMM_EQ,),
    8: (TraceStage.PHASE,),
}


@router.get("/sessions/{session_id}/iteration-summary", response_model=IterationSummaryResponse)
async def get_iteration_summary(request: Request, session_id: str) -> IterationSummaryResponse:
    store = _get_store(request)
    session = _require_session(store, session_id)
    traces = store.list_traces(session_id)

    steps: list[StepIterationStatus] = []
    for step_id, title in _STEP_TITLES:
        stages = _STEP_STAGES.get(step_id, ())
        count = sum(1 for t in traces if t.stage in stages)
        steps.append(
            StepIterationStatus(
                step_id=step_id,
                title=title,
                completed=step_id in session.completed_steps,
                dirty=step_id in session.dirty_steps,
                trace_count=count,
            )
        )

    return IterationSummaryResponse(
        session_id=session_id,
        steps=steps,
        traces=traces,
        change_log=list(reversed(session.change_log)),
        dirty_steps=session.dirty_steps,
    )


@router.post("/sessions/{session_id}/compare-traces", response_model=CompareTracesResponse)
async def compare_traces(
    request: Request,
    session_id: str,
    payload: CompareTracesRequest,
) -> CompareTracesResponse:
    store = _get_store(request)
    session = _require_session(store, session_id)
    traces = {t.trace_id: t for t in store.list_traces(session_id)}
    before_tr = traces.get(payload.before_trace_id)
    after_tr = traces.get(payload.after_trace_id)
    if before_tr is None or after_tr is None:
        raise HTTPException(status_code=404, detail="One or both selected traces were not found.")

    arr_b = store.load_trace_arrays(before_tr.trace_id)
    arr_a = store.load_trace_arrays(after_tr.trace_id)
    if "fr_freqs" not in arr_b or "fr_freqs" not in arr_a:
        raise HTTPException(status_code=400, detail="Both traces must include frequency response data.")

    fb, mb = arr_b["fr_freqs"], arr_b["fr_mag"]
    fa, ma = arr_a["fr_freqs"], arr_a["fr_mag"]
    lo = max(20.0, float(fb[0]), float(fa[0]))
    hi = min(20000.0, float(fb[-1]), float(fa[-1]))
    grid = np.geomspace(lo, max(lo * 1.1, hi), 240)

    before_fr = np.interp(grid, fb, mb)
    after_fr = np.interp(grid, fa, ma)

    curve_id = payload.target_curve_id or session.selected_target_curve_id
    rel_target = np.asarray(evaluate_target_curve(curve_id, grid.tolist()), dtype=np.float64)
    # Level-align target to after trace median across 80 Hz - 10 kHz
    mid_mask = (grid >= max(lo, 80.0)) & (grid <= min(hi, 10000.0))
    if not np.any(mid_mask):
        mid_mask = np.ones_like(grid, dtype=bool)
    target_b = rel_target + float(np.median(before_fr[mid_mask] - rel_target[mid_mask]))
    target_a = rel_target + float(np.median(after_fr[mid_mask] - rel_target[mid_mask]))

    rms_before = float(np.sqrt(np.mean((before_fr[mid_mask] - target_b[mid_mask]) ** 2)))
    rms_after = float(np.sqrt(np.mean((after_fr[mid_mask] - target_a[mid_mask]) ** 2)))

    before_phase_list: list[float] = []
    after_phase_list: list[float] = []
    mean_ph_b: Optional[float] = None
    mean_ph_a: Optional[float] = None
    if "fr_phase" in arr_b and len(arr_b["fr_phase"]) == len(fb) and "fr_phase" in arr_a and len(arr_a["fr_phase"]) == len(fa):
        pb = (np.rad2deg(np.interp(grid, fb, np.unwrap(np.deg2rad(arr_b["fr_phase"])))) + 180.0) % 360.0 - 180.0
        pa = (np.rad2deg(np.interp(grid, fa, np.unwrap(np.deg2rad(arr_a["fr_phase"])))) + 180.0) % 360.0 - 180.0
        before_phase_list = np.round(pb, 1).tolist()
        after_phase_list = np.round(pa, 1).tolist()
        mean_ph_b = round(float(np.mean(np.abs(pb[mid_mask]))), 1)
        mean_ph_a = round(float(np.mean(np.abs(pa[mid_mask]))), 1)

    peak_shift: Optional[float] = None
    if before_tr.peak_time_ms is not None and after_tr.peak_time_ms is not None:
        peak_shift = round(after_tr.peak_time_ms - before_tr.peak_time_ms, 3)

    return CompareTracesResponse(
        before_label=before_tr.label,
        after_label=after_tr.label,
        frequencies_hz=np.round(grid, 2).tolist(),
        before_fr_db=np.round(before_fr, 2).tolist(),
        after_fr_db=np.round(after_fr, 2).tolist(),
        target_db=np.round(target_a, 2).tolist(),
        before_phase_deg=before_phase_list,
        after_phase_deg=after_phase_list,
        before_target_rms_db=round(rms_before, 2),
        after_target_rms_db=round(rms_after, 2),
        target_rms_improvement_db=round(rms_before - rms_after, 2),
        before_mean_phase_abs_deg=mean_ph_b,
        after_mean_phase_abs_deg=mean_ph_a,
        before_peak_ms=round(before_tr.peak_time_ms, 3) if before_tr.peak_time_ms is not None else None,
        after_peak_ms=round(after_tr.peak_time_ms, 3) if after_tr.peak_time_ms is not None else None,
        peak_shift_ms=peak_shift,
    )


@router.post("/sessions/{session_id}/solve/apf", response_model=SolveApfResponse)
async def solve_optional_apf(
    request: Request,
    session_id: str,
    payload: SolveApfRequest,
) -> SolveApfResponse:
    store = _get_store(request)
    session = _require_session(store, session_id)
    traces = store.list_traces(session_id)

    latest_by_ch: dict[str, TraceRecord] = {}
    for ch in session.channels:
        for st in (TraceStage.PHASE, TraceStage.LP_TA_PASS2, TraceStage.LP_TA_PASS1):
            found = [t for t in traces if t.channel_id == ch.id and t.stage == st and t.has_fr]
            if found:
                latest_by_ch[ch.id] = found[-1]
                break

    pairs: dict[str, list[ChannelConfig]] = {}
    for ch in session.channels:
        if payload.pair_key and ch.pair_key != payload.pair_key:
            continue
        pairs.setdefault(ch.pair_key, []).append(ch)

    recs: list[ApfRecommendation] = []
    dsp_rows: list[DspInstructionRow] = []

    for pk, pchs in pairs.items():
        left = next((c for c in pchs if c.side == SpeakerSide.LEFT), None)
        right = next((c for c in pchs if c.side == SpeakerSide.RIGHT), None)
        if not left or not right:
            continue
        tr_l = latest_by_ch.get(left.id)
        tr_r = latest_by_ch.get(right.id)
        if not tr_l or not tr_r:
            continue
        arr_l = store.load_trace_arrays(tr_l.trace_id)
        arr_r = store.load_trace_arrays(tr_r.trace_id)
        if "fr_phase" not in arr_l or "fr_phase" not in arr_r or len(arr_l["fr_phase"]) == 0 or len(arr_r["fr_phase"]) == 0:
            continue

        rec = optimize_lr_apf(
            pair_key=pk,
            left_channel_id=left.id,
            right_channel_id=right.id,
            left_freqs_hz=arr_l["fr_freqs"].tolist(),
            left_phase_deg=arr_l["fr_phase"].tolist(),
            right_freqs_hz=arr_r["fr_freqs"].tolist(),
            right_phase_deg=arr_r["fr_phase"].tolist(),
            passband_lo_hz=left.dsp_state.hpf_hz or left.min_safe_hz,
            passband_hi_hz=left.dsp_state.lpf_hz or 16000.0,
        )
        if rec is None:
            continue
        recs.append(rec)
        q_txt = f" | Q={rec.q:.2f}" if rec.q is not None else ""
        dsp_rows.append(
            DspInstructionRow(
                id=f"apf_{pk}",
                channel_id=rec.target_channel_id,
                channel_label=rec.target_channel_id,
                setting=f"All-Pass Filter ({pk})",
                value=f"{'1st' if rec.order == 1 else '2nd'}-Order APF @ {rec.freq_hz:.1f} Hz{q_txt}",
                notes=rec.guidance,
            )
        )

    if not recs:
        raise HTTPException(
            status_code=400,
            detail="Capture post-EQ L & R phase sweeps (Step 8) for at least one stereo pair before running APF optimization.",
        )

    session.apf_recommendations = [
        {
            "pair_key": r.pair_key,
            "target_channel_id": r.target_channel_id,
            "order": r.order,
            "freq_hz": r.freq_hz,
            "q": r.q,
            "rms_phase_error_before_deg": r.rms_phase_error_before_deg,
            "rms_phase_error_after_deg": r.rms_phase_error_after_deg,
        }
        for r in recs
    ]
    if 9 not in session.completed_steps:
        session.completed_steps.append(9)
    store.save_session(session)

    card = ManualDspAdapter().format_apf_recommendations(dsp_rows)
    return SolveApfResponse(
        recommendations=[
            ApfRecommendationDto(
                pair_key=r.pair_key,
                target_channel_id=r.target_channel_id,
                order=r.order,
                freq_hz=r.freq_hz,
                q=r.q,
                rms_phase_error_before_deg=r.rms_phase_error_before_deg,
                rms_phase_error_after_deg=r.rms_phase_error_after_deg,
                linear_delay_stripped_ms=r.linear_delay_stripped_ms,
                frequencies_hz=r.frequencies_hz,
                phase_diff_before_deg=r.phase_diff_before_deg,
                phase_diff_after_deg=r.phase_diff_after_deg,
                guidance=r.guidance,
            )
            for r in recs
        ],
        dsp_card=card,
        session=session,
    )
