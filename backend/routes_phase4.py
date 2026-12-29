"""Phase 4 FastAPI routes for Step 9 Iteration Hub, Before/After deltas, and Optional APF."""

from __future__ import annotations

import base64
from dataclasses import asdict
from datetime import datetime, timezone
import os
from pathlib import Path
from typing import Any, Optional
import uuid

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import PlainTextResponse, Response
import httpx
import numpy as np
from pydantic import BaseModel, Field

from backend.acoustic.eq_engine import compute_system_headroom_plan, fractional_octave_smooth, recommended_isp_margin_db
from backend.acoustic.phase import AdjacentDriverMeasurement, ApfRecommendation, optimize_lr_apf
from backend.acoustic.snr import SnrCheckResult
from backend.acoustic.targets import evaluate_target_curve
from backend.audio.generator import SignalType
from backend.diagnostics import record_event
from backend.paths import get_user_data_dir
from backend.dsp_targets.base import DspInstructionCard, DspInstructionRow
from backend.dsp_targets.exporter import (
    build_peq_export_zip,
    format_equalizer_apo_session_txt,
    format_equalizer_apo_txt,
    format_fletcher_eq_txt,
    format_full_car_tuning_sheet,
    format_generic_peq_csv,
    format_goldhorn_manual_sheet,
    format_helix_manual_sheet,
    format_minidsp_biquads_txt,
    format_minidsp_xo_apf_biquads_txt,
    format_peace_equalizer_ini,
    format_rew_generic_peq_txt,
    format_rew_generic_session_txt,
)
from backend.dsp_targets.manual_dsp import ManualDspAdapter
from backend.rew_bridge.automation import MmmCoordinator, SweepTriggerBackend
from backend.rew_bridge.client import RewApiClient
from backend.rew_bridge.mock_rew import create_mock_rew_app
from backend.rew_bridge.models import FrequencyResponseData, MeasurementBundle, MeasurementSummary
from backend.routes_phase2 import (
    _check_trace_snr,
    _cleanup_rew_measurement,
    _filter_traces_for_mode,
    _finalize_sweep_snr_and_warnings,
    _get_player,
    _get_store,
    _get_uia_trigger,
    _has_sim_rew,
    _make_rew_client,
    _maybe_apply_software_cal,
    _require_channel,
    _require_session,
    _suspend_mic_meter,
    raise_rew_http_error,
)
from backend.routes_phase3 import ChannelHeadroomDto, SystemHeadroomDto
from backend.session.models import (
    ChannelConfig,
    DriverType,
    PresetSnapshotRecord,
    SpeakerSide,
    TraceRecord,
    TraceStage,
    TuningSession,
)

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
    warnings: list[str] = Field(default_factory=list)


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
    beneficial: bool = True
    peak_group_delay_ms: float = 0.0
    rejected_crossover_collateral_damage: bool = False
    collateral_damage_detail: Optional[str] = None
    frequencies_hz: list[float]
    phase_diff_before_deg: list[float]
    phase_diff_after_deg: list[float]
    apf_group_delay_ms: list[float] = Field(default_factory=list)
    blauert_ceiling_ms: list[float] = Field(default_factory=list)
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
    traces = _filter_traces_for_mode(session, store.list_traces(session_id))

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
    rel_target = np.asarray(
        evaluate_target_curve(curve_id, grid.tolist(), custom_curve=session.custom_target_curve),
        dtype=np.float64,
    )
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

    warnings: list[str] = []
    if before_tr.trace_id == after_tr.trace_id:
        warnings.append("Before and After are the same trace — select two different passes to inspect a real delta.")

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
        warnings=warnings,
    )


@router.post("/sessions/{session_id}/solve/apf", response_model=SolveApfResponse)
async def solve_optional_apf(
    request: Request,
    session_id: str,
    payload: SolveApfRequest,
) -> SolveApfResponse:
    store = _get_store(request)
    session = _require_session(store, session_id)
    traces = _filter_traces_for_mode(session, store.list_traces(session_id))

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

    band_order = {
        DriverType.SUBWOOFER: 0,
        DriverType.MIDBASS: 1,
        DriverType.MIDRANGE: 2,
        DriverType.FULL_RANGE: 2,
        DriverType.TWEETER: 3,
    }
    arrays_by_ch: dict[str, dict[str, np.ndarray]] = {}
    for ch in session.channels:
        tr = latest_by_ch.get(ch.id)
        if tr is not None:
            arrays_by_ch[ch.id] = store.load_trace_arrays(tr.trace_id)

    for pk, pchs in pairs.items():
        left = next((c for c in pchs if c.side == SpeakerSide.LEFT), None)
        right = next((c for c in pchs if c.side == SpeakerSide.RIGHT), None)
        if not left or not right:
            continue
        arr_l = arrays_by_ch.get(left.id)
        arr_r = arrays_by_ch.get(right.id)
        if not arr_l or not arr_r:
            continue
        if "fr_phase" not in arr_l or "fr_phase" not in arr_r or len(arr_l["fr_phase"]) == 0 or len(arr_r["fr_phase"]) == 0:
            continue

        adjacent_by_channel: dict[str, list[AdjacentDriverMeasurement]] = {}
        for side_ch in (left, right):
            adj_list: list[AdjacentDriverMeasurement] = []
            ord_cur = band_order.get(side_ch.driver_type, 1)
            for other in session.channels:
                if other.id == side_ch.id:
                    continue
                if other.side not in (side_ch.side, SpeakerSide.MONO):
                    continue
                ord_other = band_order.get(other.driver_type, 1)
                if abs(ord_cur - ord_other) != 1:
                    continue
                other_arr = arrays_by_ch.get(other.id)
                if not other_arr or "fr_phase" not in other_arr or len(other_arr["fr_phase"]) == 0:
                    continue
                lower_c, upper_c = (side_ch, other) if ord_cur < ord_other else (other, side_ch)
                xo_hz = upper_c.dsp_state.hpf_hz or lower_c.dsp_state.lpf_hz
                if not xo_hz or xo_hz <= 20.0:
                    continue
                adj_list.append(
                    AdjacentDriverMeasurement(
                        channel_id=other.id,
                        crossover_hz=float(xo_hz),
                        frequencies_hz=other_arr["fr_freqs"].tolist(),
                        magnitude_db=other_arr["fr_mag"].tolist(),
                        phase_deg=other_arr["fr_phase"].tolist(),
                    )
                )
            if adj_list:
                adjacent_by_channel[side_ch.id] = adj_list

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
            left_mag_db=arr_l["fr_mag"].tolist(),
            right_mag_db=arr_r["fr_mag"].tolist(),
            adjacent_by_channel=adjacent_by_channel,
        )
        if rec is None:
            continue
        recs.append(rec)
        if rec.beneficial:
            q_txt = f" | Q={rec.q:.2f}" if rec.q is not None else ""
            dsp_val = f"{'1st' if rec.order == 1 else '2nd'}-Order APF @ {rec.freq_hz:.1f} Hz{q_txt}"
        else:
            dsp_val = "Bypass (no APF needed)"
        dsp_rows.append(
            DspInstructionRow(
                id=f"apf_{pk}",
                channel_id=rec.target_channel_id,
                channel_label=rec.target_channel_id,
                setting=f"All-Pass Filter ({pk})",
                value=dsp_val,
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
            "beneficial": r.beneficial,
            "peak_group_delay_ms": r.peak_group_delay_ms,
        }
        for r in recs
        if r.beneficial
    ]
    if 9 not in session.completed_steps:
        session.completed_steps.append(9)
    store.save_session(session)

    card = ManualDspAdapter().format_apf_recommendations(dsp_rows)
    any_apf_worsened = any(r.rms_phase_error_after_deg > r.rms_phase_error_before_deg + 0.5 for r in recs)
    max_gd_ms = round(max((r.peak_group_delay_ms for r in recs if r.beneficial), default=0.0), 2)
    beneficial_count = sum(1 for r in recs if r.beneficial)
    record_event(
        "solver",
        "solve_apf",
        {
            "session_id": session_id,
            "rec_count": len(recs),
            "beneficial_count": beneficial_count,
            "max_apf_group_delay_ms": max_gd_ms,
            "rms_phase_err_before_deg": {r.pair_key: r.rms_phase_error_before_deg for r in recs},
            "rms_phase_err_after_deg": {r.pair_key: r.rms_phase_error_after_deg for r in recs},
            "any_apf_worsened": any_apf_worsened,
        },
    )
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
                beneficial=r.beneficial,
                peak_group_delay_ms=r.peak_group_delay_ms,
                rejected_crossover_collateral_damage=r.rejected_crossover_collateral_damage,
                collateral_damage_detail=r.collateral_damage_detail,
                frequencies_hz=r.frequencies_hz,
                phase_diff_before_deg=r.phase_diff_before_deg,
                phase_diff_after_deg=r.phase_diff_after_deg,
                apf_group_delay_ms=r.apf_group_delay_ms,
                blauert_ceiling_ms=r.blauert_ceiling_ms,
                guidance=r.guidance,
            )
            for r in recs
        ],
        dsp_card=card,
        session=session,
    )


# ---- PEQ Export (.txt / .zip), Tuning Sheet, and Full-System Verification MMM ----

@router.get("/sessions/{session_id}/export/peq/{channel_id}")
async def export_channel_peq_txt(request: Request, session_id: str, channel_id: str) -> PlainTextResponse:
    store = _get_store(request)
    session = _require_session(store, session_id)
    ch = _require_channel(session, channel_id)
    bands = session.peq_bands_by_channel.get(ch.id, [])
    content = format_rew_generic_peq_txt(
        ch,
        bands,
        session_name=session.name,
        protective_hpf=session.protective_hpf_by_channel.get(ch.id),
    )
    return PlainTextResponse(
        content=content,
        headers={"Content-Disposition": f'attachment; filename="{ch.id}_PEQ.txt"'},
    )


@router.get("/sessions/{session_id}/export/peq-zip")
async def export_all_peq_zip(request: Request, session_id: str) -> Response:
    store = _get_store(request)
    session = _require_session(store, session_id)
    zip_bytes = build_peq_export_zip(session)
    safe_sess = "".join(c if c.isalnum() or c in "-_" else "_" for c in session.name).strip("_") or "car_tune"
    return Response(
        content=zip_bytes,
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{safe_sess}_PEQ_Export.zip"'},
    )


@router.get("/sessions/{session_id}/export/tuning-sheet")
async def export_full_car_tuning_sheet(request: Request, session_id: str) -> dict[str, str]:
    store = _get_store(request)
    session = _require_session(store, session_id)
    safe_sess = "".join(c if c.isalnum() or c in "-_" else "_" for c in session.name).strip("_") or "car_tune"
    return {
        "filename": f"{safe_sess}_Tuning_Sheet.txt",
        "content": format_full_car_tuning_sheet(session),
    }


@router.get("/sessions/{session_id}/export/minidsp/{channel_id}")
async def export_minidsp_biquads(
    request: Request,
    session_id: str,
    channel_id: str,
    sample_rate: int = 96000,
    bank: str = "peq",
) -> PlainTextResponse:
    store = _get_store(request)
    session = _require_session(store, session_id)
    ch = _require_channel(session, channel_id)
    sr_tag = "48k" if sample_rate <= 48000 else "96k"
    prot = session.protective_hpf_by_channel.get(ch.id)
    if bank.strip().lower() in ("xo_apf", "crossover", "xo"):
        content = format_minidsp_xo_apf_biquads_txt(
            ch,
            apf_recommendations=session.apf_recommendations,
            sample_rate=sample_rate,
            protective_hpf=prot,
        )
        filename = f"{ch.id}_minidsp_{sr_tag}_xo_apf.txt"
    else:
        bands = session.peq_bands_by_channel.get(ch.id, [])
        content = format_minidsp_biquads_txt(ch, bands, sample_rate=sample_rate, protective_hpf=prot)
        filename = f"{ch.id}_minidsp_{sr_tag}_peq.txt"
    return PlainTextResponse(
        content=content,
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get("/sessions/{session_id}/export/helix/{channel_id}")
async def export_helix_rew_peq(request: Request, session_id: str, channel_id: str) -> PlainTextResponse:
    store = _get_store(request)
    session = _require_session(store, session_id)
    ch = _require_channel(session, channel_id)
    bands = session.peq_bands_by_channel.get(ch.id, [])
    content = format_rew_generic_peq_txt(
        ch,
        bands,
        session_name=session.name,
        protective_hpf=session.protective_hpf_by_channel.get(ch.id),
    )
    return PlainTextResponse(
        content=content,
        headers={"Content-Disposition": f'attachment; filename="{ch.id}_Helix_REW_PEQ.txt"'},
    )


@router.get("/sessions/{session_id}/export/helix-sheet")
async def export_helix_manual_sheet(request: Request, session_id: str) -> PlainTextResponse:
    store = _get_store(request)
    session = _require_session(store, session_id)
    safe_sess = "".join(c if c.isalnum() or c in "-_" else "_" for c in session.name).strip("_") or "car_tune"
    content = format_helix_manual_sheet(session)
    return PlainTextResponse(
        content=content,
        headers={"Content-Disposition": f'attachment; filename="{safe_sess}_Helix_Manual_Entry_Sheet.txt"'},
    )


@router.get("/sessions/{session_id}/export/equalizer-apo")
async def export_equalizer_apo_session(request: Request, session_id: str) -> PlainTextResponse:
    store = _get_store(request)
    session = _require_session(store, session_id)
    safe_sess = "".join(c if c.isalnum() or c in "-_" else "_" for c in session.name).strip("_") or "utt_tune"
    content = format_equalizer_apo_session_txt(session)
    return PlainTextResponse(
        content=content,
        headers={"Content-Disposition": f'attachment; filename="{safe_sess}_EqualizerAPO.txt"'},
    )


@router.get("/sessions/{session_id}/export/equalizer-apo/{channel_id}")
async def export_equalizer_apo(request: Request, session_id: str, channel_id: str) -> PlainTextResponse:
    store = _get_store(request)
    session = _require_session(store, session_id)
    ch = _require_channel(session, channel_id)
    bands = session.peq_bands_by_channel.get(ch.id, [])
    content = format_equalizer_apo_txt(
        ch,
        bands,
        apf_recommendations=session.apf_recommendations,
        session_name=session.name,
        protective_hpf=session.protective_hpf_by_channel.get(ch.id),
    )
    return PlainTextResponse(
        content=content,
        headers={"Content-Disposition": f'attachment; filename="{ch.id}_EQAPO.txt"'},
    )


class SaveEqualizerApoRequest(BaseModel):
    channel_id: Optional[str] = None
    target_path: Optional[str] = None
    filename: Optional[str] = None


@router.post("/sessions/{session_id}/export/equalizer-apo/save")
async def save_equalizer_apo_to_disk(
    request: Request,
    session_id: str,
    payload: SaveEqualizerApoRequest,
) -> dict[str, Any]:
    """Write Equalizer APO config to disk (defaulting to EqualizerAPO/config if writable, Downloads, or app exports)."""
    store = _get_store(request)
    session = _require_session(store, session_id)
    if payload.channel_id:
        ch = _require_channel(session, payload.channel_id)
        content = format_equalizer_apo_txt(
            ch,
            session.peq_bands_by_channel.get(ch.id, []),
            apf_recommendations=session.apf_recommendations,
            session_name=session.name,
            protective_hpf=session.protective_hpf_by_channel.get(ch.id),
        )
        default_name = payload.filename or f"{ch.id}_EQAPO.txt"
    else:
        content = format_equalizer_apo_session_txt(session)
        default_name = payload.filename or "EqualizerAPO_UTT.txt"

    eqapo_dir = Path("C:/Program Files/EqualizerAPO/config").resolve()
    downloads_dir = (Path.home() / "Downloads").resolve()
    exports_dir = (get_user_data_dir() / "exports").resolve()
    appdata = os.environ.get("APPDATA", "")
    fletcher_dir = (Path(appdata) / "Fletcher" / "presets").resolve() if appdata else None
    allowed_dirs = [d for d in (eqapo_dir, downloads_dir, exports_dir, fletcher_dir) if d is not None]

    if payload.target_path:
        raw_tp = payload.target_path
        if "\x00" in raw_tp or any(part == ".." for part in Path(raw_tp).parts):
            raise HTTPException(status_code=400, detail="Invalid target path.")
        dest = Path(raw_tp).expanduser().resolve()
        if not any(dest != allowed and dest.is_relative_to(allowed) for allowed in allowed_dirs):
            raise HTTPException(
                status_code=403,
                detail="Target path must be inside EqualizerAPO/config, Downloads, app exports, or Fletcher presets.",
            )
        safe_leaf = _sanitize_export_filename(dest.name)
        dest = dest.parent / safe_leaf
    else:
        safe_name = _sanitize_export_filename(default_name)
        if eqapo_dir.is_dir():
            base_dir = eqapo_dir
        elif downloads_dir.is_dir():
            base_dir = downloads_dir
        else:
            base_dir = exports_dir
        dest = (base_dir / safe_name).resolve()
        if dest.parent != base_dir:
            raise HTTPException(status_code=400, detail="Invalid export path.")

    raw_bytes = content.encode("utf-8")
    try:
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(raw_bytes)
    except PermissionError as exc:
        if payload.target_path:
            raise HTTPException(
                status_code=403,
                detail=f"Permission denied writing to '{dest}'. Run as Administrator or choose a user-writable folder.",
            ) from exc
        fallback_dir = downloads_dir if downloads_dir.is_dir() else exports_dir
        dest = (fallback_dir / _sanitize_export_filename(default_name)).resolve()
        if dest.parent != fallback_dir:
            raise HTTPException(status_code=400, detail="Invalid export path.") from exc
        try:
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(raw_bytes)
        except PermissionError as exc2:
            raise HTTPException(
                status_code=403,
                detail=f"Permission denied writing to '{dest}'.",
            ) from exc2

    return {
        "saved_path": str(dest),
        "bytes_written": len(raw_bytes),
        "content": content,
    }


@router.get("/sessions/{session_id}/export/peace")
async def export_peace_ini(request: Request, session_id: str) -> PlainTextResponse:
    store = _get_store(request)
    session = _require_session(store, session_id)
    safe_sess = "".join(c if c.isalnum() or c in "-_" else "_" for c in session.name).strip("_") or "utt_tune"
    content = format_peace_equalizer_ini(session)
    return PlainTextResponse(
        content=content,
        headers={"Content-Disposition": f'attachment; filename="{safe_sess}_Peace.peace"'},
    )


@router.get("/sessions/{session_id}/export/fletcher")
async def export_fletcher_eq(
    request: Request,
    session_id: str,
) -> PlainTextResponse:
    store = _get_store(request)
    session = _require_session(store, session_id)
    safe_sess = "".join(c if c.isalnum() or c in "-_" else "_" for c in session.name).strip("_") or "utt_tune"
    content = format_fletcher_eq_txt(session)
    return PlainTextResponse(
        content=content,
        headers={"Content-Disposition": f'attachment; filename="{safe_sess}_Fletcher.txt"'},
    )


@router.get("/sessions/{session_id}/export/goldhorn")
async def export_goldhorn_sheet(request: Request, session_id: str) -> PlainTextResponse:
    store = _get_store(request)
    session = _require_session(store, session_id)
    safe_sess = "".join(c if c.isalnum() or c in "-_" else "_" for c in session.name).strip("_") or "utt_tune"
    content = format_goldhorn_manual_sheet(session)
    return PlainTextResponse(
        content=content,
        headers={"Content-Disposition": f'attachment; filename="{safe_sess}_Goldhorn_Sheet.txt"'},
    )


@router.get("/sessions/{session_id}/export/rew-session")
async def export_rew_session_txt(request: Request, session_id: str) -> PlainTextResponse:
    store = _get_store(request)
    session = _require_session(store, session_id)
    safe_sess = "".join(c if c.isalnum() or c in "-_" else "_" for c in session.name).strip("_") or "utt_tune"
    content = format_rew_generic_session_txt(session)
    return PlainTextResponse(
        content=content,
        headers={"Content-Disposition": f'attachment; filename="{safe_sess}_REW_PEQ_All.txt"'},
    )


@router.get("/sessions/{session_id}/export/csv")
async def export_generic_peq_csv(request: Request, session_id: str) -> PlainTextResponse:
    store = _get_store(request)
    session = _require_session(store, session_id)
    safe_sess = "".join(c if c.isalnum() or c in "-_" else "_" for c in session.name).strip("_") or "utt_tune"
    content = format_generic_peq_csv(session)
    return PlainTextResponse(
        content=content,
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{safe_sess}_PEQ.csv"'},
    )


_WINDOWS_RESERVED_NAMES = {
    "CON",
    "PRN",
    "AUX",
    "NUL",
    *{f"COM{i}" for i in range(1, 10)},
    *{f"LPT{i}" for i in range(1, 10)},
}


def _sanitize_export_filename(raw_name: str) -> str:
    """Validate and sanitize an export filename cleanly for Windows filesystems without path traversal."""
    if not raw_name or "\x00" in raw_name or ".." in raw_name or "/" in raw_name or "\\" in raw_name:
        raise HTTPException(status_code=400, detail="Invalid export filename")
    if any(ord(c) < 32 or c in '<>:"|?*' for c in raw_name):
        raise HTTPException(status_code=400, detail="Invalid export filename")
    clean = raw_name.strip().rstrip(". ")
    if not clean or Path(clean).stem.upper() in _WINDOWS_RESERVED_NAMES:
        raise HTTPException(status_code=400, detail="Invalid export filename")
    return clean


class SaveExportTextRequest(BaseModel):
    filename: str
    content: str
    prefer_eqapo_dir: bool = False
    prefer_fletcher_dir: bool = False


@router.post("/sessions/{session_id}/export/save-text")
async def save_generic_export_text(
    request: Request,
    session_id: str,
    payload: SaveExportTextRequest,
) -> dict[str, Any]:
    """Write exported filter text/preset safely to EqualizerAPO/config, Fletcher presets, or Downloads/exports."""
    store = _get_store(request)
    _require_session(store, session_id)
    safe_name = _sanitize_export_filename(payload.filename)
    eqapo_dir = Path("C:/Program Files/EqualizerAPO/config")
    appdata = os.environ.get("APPDATA", "")
    fletcher_dir = (Path(appdata) / "Fletcher" / "presets") if appdata else None
    downloads_dir = Path.home() / "Downloads"
    if payload.prefer_fletcher_dir and fletcher_dir is not None and fletcher_dir.is_dir():
        base_dir = fletcher_dir.resolve()
    elif payload.prefer_eqapo_dir and eqapo_dir.is_dir():
        base_dir = eqapo_dir.resolve()
    elif downloads_dir.is_dir():
        base_dir = downloads_dir.resolve()
    else:
        base_dir = (get_user_data_dir() / "exports").resolve()
    dest = (base_dir / safe_name).resolve()
    if dest.parent != base_dir:
        raise HTTPException(status_code=400, detail="Invalid export path")
    raw_bytes = payload.content.encode("utf-8")
    try:
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(raw_bytes)
    except PermissionError:
        fallback_base = (
            downloads_dir.resolve()
            if downloads_dir.is_dir()
            else (get_user_data_dir() / "exports").resolve()
        )
        dest = (fallback_base / safe_name).resolve()
        if dest.parent != fallback_base:
            raise HTTPException(status_code=400, detail="Invalid export path")
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(raw_bytes)
    return {
        "saved_path": str(dest),
        "bytes_written": len(raw_bytes),
    }


@router.get("/sessions/{session_id}/backup")
async def backup_session_archive(request: Request, session_id: str) -> Response:
    store = _get_store(request)
    session = _require_session(store, session_id)
    archive_bytes = store.export_session_archive(session_id)
    safe_sess = "".join(c if c.isalnum() or c in "-_" else "_" for c in session.name).strip("_") or "utt_tune"
    return Response(
        content=archive_bytes,
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{safe_sess}.utt.zip"'},
    )


class SessionImportRequest(BaseModel):
    filename: str = "session.utt.zip"
    content_base64: str


@router.post("/sessions/import", response_model=TuningSession)
async def import_session_archive(request: Request, payload: SessionImportRequest) -> TuningSession:
    store = _get_store(request)
    try:
        raw_bytes = base64.b64decode(payload.content_base64)
        return store.import_session_archive(raw_bytes)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Failed to import session archive: {exc}") from exc


class FullSystemVerifyRequest(BaseModel):
    duration_s: float = 8.0
    averages: int = 30
    level_dbfs: float = -20.0
    play_pink_noise: bool = True
    use_mock: bool = False


class FullSystemVerifyResponse(BaseModel):
    trace: TraceRecord
    frequencies_hz: list[float]
    measured_db: list[float]
    target_db: list[float]
    target_rms_db: float
    passed: bool
    crossover_warnings: list[str] = Field(default_factory=list)
    lr_balance_warnings: list[str] = Field(default_factory=list)
    snr_check: Optional[SnrCheckResult] = None
    sweep_level_warning: Optional[str] = None
    recommended_volume_action: Optional[str] = None
    rew_free_manual_rta_required: bool = False
    rew_free_rta_checklist: Optional[str] = None
    session: TuningSession


class _MockVerifyTrigger(SweepTriggerBackend):
    def __init__(self, mock_app: object) -> None:
        self.mock_app = mock_app

    def dismiss_blocking_dialogs(self) -> int:
        return 0

    def trigger_rew_measure(self) -> None:
        pass

    def trigger_rew_rta(self, action: str = "toggle") -> None:
        rta = getattr(self.mock_app, "state").rta_state
        if action == "start":
            rta["running"] = True
            rta["has_data"] = True
        elif action == "stop":
            rta["running"] = False


def _synthesize_full_system_bundle(session: TuningSession, label: str) -> MeasurementBundle:
    """Create realistic combined all-speakers-unmuted MMM trace following selected target curve."""
    freqs = (20.0 * np.power(2.0, np.arange(480, dtype=np.float64) / 48.0)).tolist()
    rel = np.asarray(
        evaluate_target_curve(
            session.selected_target_curve_id,
            freqs,
            custom_curve=session.custom_target_curve,
        ),
        dtype=np.float64,
    )
    rng = np.random.default_rng(77)
    mags = 78.0 + rel + rng.normal(0.0, 0.7, size=len(freqs))
    return MeasurementBundle(
        summary=MeasurementSummary(id=str(uuid.uuid4()), title=label),
        frequency_response=FrequencyResponseData(
            frequencies_hz=[round(f, 2) for f in freqs],
            magnitude_db=np.round(mags, 2).tolist(),
            phase_deg=[0.0] * len(freqs),
            start_freq_hz=20.0,
            ppo=48,
            smoothing="None",
            unit="SPL",
        ),
    )


@router.post("/sessions/{session_id}/verify/full-system", response_model=FullSystemVerifyResponse)
async def verify_full_system_mmm(
    request: Request,
    session_id: str,
    payload: FullSystemVerifyRequest,
) -> FullSystemVerifyResponse:
    """Capture an all-speakers-unmuted MMM sweep and evaluate combined car fit vs target curve."""
    store = _get_store(request)
    session = _require_session(store, session_id)
    pass_num = store.next_pass_number(session_id, "full_system", TraceStage.FULL_SYSTEM_VERIFY)
    label = f"Full_System_Verify_Pass{pass_num}"
    player = _get_player(request)

    if payload.use_mock:
        mock_app = create_mock_rew_app(pro_licensed=False)
        transport = httpx.ASGITransport(app=mock_app)
        async with RewApiClient(base_url="http://rew.mock", transport=transport) as client:
            coord = MmmCoordinator(
                client=client,
                config=request.app.state.config,
                signal_player=None,
                uia_trigger=_MockVerifyTrigger(mock_app),
            )
            result, _ = await coord.capture_mmm(
                label=label,
                duration_s=0.05,
                averages=payload.averages,
                play_pink_noise=False,
            )
        bundle = _synthesize_full_system_bundle(session, label)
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
                        signal_type=SignalType.UNCORRELATED_PINK,
                        output_device=session.output_device,
                        play_pink_noise=payload.play_pink_noise and not has_sim,
                        highpass_hz=20.0,
                    )
                trigger_method = result.trigger_method
            except Exception as exc:
                raise_rew_http_error(exc, "REW Full-System Verification failed")

    _maybe_apply_software_cal(session, bundle)
    trace = store.save_trace(
        session_id=session_id,
        channel_id="full_system",
        stage=TraceStage.FULL_SYSTEM_VERIFY,
        bundle=bundle,
        trigger_method=trigger_method,
        pass_number=pass_num,
    )
    if not payload.use_mock:
        await _cleanup_rew_measurement(request, trace.rew_measurement_id)
    snr_check, _merged_warns, sweep_warn, vol_action = _finalize_sweep_snr_and_warnings(
        store,
        session,
        bundle,
        None,
        [],
        sweep_result=None if payload.use_mock else result,
    )

    fr = bundle.frequency_response
    assert fr is not None
    raw_f = np.asarray(fr.frequencies_hz, dtype=np.float64)
    raw_m = np.asarray(fr.magnitude_db, dtype=np.float64)
    grid = np.geomspace(max(20.0, float(raw_f[0])), min(20000.0, float(raw_f[-1])), 240)
    meas_smooth = fractional_octave_smooth(grid, np.interp(grid, raw_f, raw_m), 1.0 / 6.0)
    rel_target = np.asarray(
        evaluate_target_curve(
            session.selected_target_curve_id,
            grid.tolist(),
            custom_curve=session.custom_target_curve,
        ),
        dtype=np.float64,
    )
    mid_mask = (grid >= 60.0) & (grid <= 12000.0)
    if not np.any(mid_mask):
        mid_mask = np.ones_like(grid, dtype=bool)
    offset = float(np.median(meas_smooth[mid_mask] - rel_target[mid_mask]))
    target_aligned = rel_target + offset
    rms_err = float(np.sqrt(np.mean((meas_smooth[mid_mask] - target_aligned[mid_mask]) ** 2)))

    # Flag crossover-region dips > 3.5 dB below target across adjacent active crossovers
    xover_warnings: list[str] = []
    seen_xos: list[float] = []
    for ch in session.channels:
        for xo in (ch.dsp_state.hpf_hz, ch.dsp_state.lpf_hz):
            if xo and 40.0 <= xo <= 10000.0 and not any(abs(xo - s) < 10.0 for s in seen_xos):
                seen_xos.append(xo)
                mask = (grid >= xo * 0.78) & (grid <= xo * 1.28)
                if np.any(mask):
                    min_err = float(np.min(meas_smooth[mask] - target_aligned[mask]))
                    if min_err <= -3.5:
                        xover_warnings.append(
                            f"Crossover dip near {xo:.0f} Hz ({min_err:.1f} dB below target) — re-check Step 8 Inter-Pair Phase/Delay."
                        )

    # Check L vs R tonal balance from latest MMM traces if both sides were captured
    lr_warnings: list[str] = []
    all_traces = _filter_traces_for_mode(session, store.list_traces(session_id))
    pairs: dict[str, list[ChannelConfig]] = {}
    for ch in session.channels:
        pairs.setdefault(ch.pair_key, []).append(ch)
    for pk, pchs in pairs.items():
        left = next((c for c in pchs if c.side == SpeakerSide.LEFT), None)
        right = next((c for c in pchs if c.side == SpeakerSide.RIGHT), None)
        if not left or not right:
            continue
        tr_l = next((t for t in reversed(all_traces) if t.channel_id == left.id and t.stage == TraceStage.MMM_EQ and t.has_fr), None)
        tr_r = next((t for t in reversed(all_traces) if t.channel_id == right.id and t.stage == TraceStage.MMM_EQ and t.has_fr), None)
        if tr_l and tr_r:
            al = store.load_trace_arrays(tr_l.trace_id)
            ar = store.load_trace_arrays(tr_r.trace_id)
            lo_b = left.dsp_state.hpf_hz or left.min_safe_hz
            hi_b = left.dsp_state.lpf_hz or 16000.0
            pm = (grid >= lo_b) & (grid <= hi_b)
            if np.any(pm):
                ml = np.interp(grid[pm], al["fr_freqs"], al["fr_mag"])
                mr = np.interp(grid[pm], ar["fr_freqs"], ar["fr_mag"])
                lr_delta = float(np.median(ml - mr))
                if abs(lr_delta) >= 2.0:
                    louder = "Left" if lr_delta > 0 else "Right"
                    lr_warnings.append(
                        f"Pair '{pk}' L/R median level differs by {abs(lr_delta):.1f} dB ({louder} louder) — verify gain balance."
                    )

    passed = rms_err <= 3.0 and len(xover_warnings) == 0
    record_event(
        "solver",
        "verify_full_system",
        {
            "session_id": session_id,
            "passed": passed,
            "target_rms_db": round(rms_err, 2),
            "xover_warnings": len(xover_warnings),
            "lr_warnings": len(lr_warnings),
        },
    )
    return FullSystemVerifyResponse(
        trace=trace,
        frequencies_hz=np.round(grid, 2).tolist(),
        measured_db=np.round(meas_smooth, 2).tolist(),
        target_db=np.round(target_aligned, 2).tolist(),
        target_rms_db=round(rms_err, 2),
        passed=passed,
        crossover_warnings=xover_warnings,
        lr_balance_warnings=lr_warnings,
        snr_check=snr_check,
        sweep_level_warning=sweep_warn,
        recommended_volume_action=vol_action,
        rew_free_manual_rta_required=False if payload.use_mock else result.rew_free_manual_rta_required,
        rew_free_rta_checklist=None if payload.use_mock else result.rew_free_rta_checklist,
        session=session,
    )


class ApplyHeadroomTrimResponse(BaseModel):
    applied_trim_db: float
    headroom: SystemHeadroomDto
    dsp_card: DspInstructionCard
    session: TuningSession


def _to_headroom_dto(session: TuningSession) -> SystemHeadroomDto:
    plan = compute_system_headroom_plan(
        session.channels,
        session.peq_bands_by_channel,
        isp_margin_db=recommended_isp_margin_db(
            session.peq_bands_by_channel,
            cut_only=bool(getattr(session, "cut_only", False)),
        ),
        protective_hpf_by_channel=getattr(session, "protective_hpf_by_channel", None),
    )
    return SystemHeadroomDto(
        safe=plan.safe,
        max_net_peak_db=plan.max_net_peak_db,
        limiting_channel_id=plan.limiting_channel_id,
        limiting_channel_label=plan.limiting_channel_label,
        limiting_freq_hz=plan.limiting_freq_hz,
        recommended_uniform_trim_db=plan.recommended_uniform_trim_db,
        channels=[ChannelHeadroomDto(**asdict(a)) for a in plan.channels],
    )


@router.get("/sessions/{session_id}/headroom", response_model=SystemHeadroomDto)
async def get_system_headroom(request: Request, session_id: str) -> SystemHeadroomDto:
    store = _get_store(request)
    session = _require_session(store, session_id)
    return _to_headroom_dto(session)


@router.post("/sessions/{session_id}/headroom/apply-trim", response_model=ApplyHeadroomTrimResponse)
async def apply_system_headroom_trim(request: Request, session_id: str) -> ApplyHeadroomTrimResponse:
    """Uniformly reduce all channel gains so max PEQ+gain digital peak stays <= 0.0 dBFS."""
    store = _get_store(request)
    session = _require_session(store, session_id)
    plan = compute_system_headroom_plan(
        session.channels,
        session.peq_bands_by_channel,
        isp_margin_db=recommended_isp_margin_db(
            session.peq_bands_by_channel,
            cut_only=bool(getattr(session, "cut_only", False)),
        ),
        protective_hpf_by_channel=getattr(session, "protective_hpf_by_channel", None),
    )
    trim = plan.recommended_uniform_trim_db

    if trim < 0.0:
        for ch in session.channels:
            ch.dsp_state.gain_db = max(-24.0, round(ch.dsp_state.gain_db + trim, 2))
        session.applied_headroom_trim_db = round(
            float(getattr(session, "applied_headroom_trim_db", 0.0)) + trim, 2
        )
        session.change_log.append(
            {
                "timestamp": datetime.now(timezone.utc).isoformat(),
                "change_key": "headroom_trim",
                "summary": f"Applied {trim:+.1f} dB uniform gain trim across all channels for 0 dBFS safety.",
            }
        )
        store.save_session(session)

    post_dto = _to_headroom_dto(session)
    rows = [
        DspInstructionRow(
            id=f"trim_{ch.id}",
            channel_id=ch.id,
            channel_label=ch.label,
            setting="Total Channel Gain",
            value=f"{ch.dsp_state.gain_db:+.1f} dB",
            notes="Total DSP gain (includes level-matching & uniform trim)" if trim < 0.0 else "Already <= 0.0 dBFS",
        )
        for ch in session.channels
    ]
    copy_lines = ["Channel\tSetting\tValue\tNotes"] + [
        f"{r.channel_label}\t{r.setting}\t{r.value}\t{r.notes}" for r in rows
    ]
    card = DspInstructionCard(
        title="Manual DSP: Total Channel Output Gains (0 dBFS Safe)",
        subtitle="Set each channel's total output gain in your DSP to these exact values (includes level-matching & any uniform headroom trim — do not subtract again).",
        mode=session.dsp_mode.value,
        warning_banner=(
            f"Applied {trim:+.1f} dB uniformly to all {len(session.channels)} channels (L/R balance preserved)."
            if trim < 0.0
            else None
        ),
        rows=rows,
        copy_text="\n".join(copy_lines),
    )
    record_event(
        "solver",
        "headroom_trim",
        {
            "session_id": session_id,
            "applied_trim_db": trim if trim < 0.0 else 0.0,
            "peak_dbfs_before": plan.max_net_peak_db,
            "peak_dbfs_after": post_dto.max_net_peak_db,
            "headroom_safe": post_dto.safe,
        },
    )
    return ApplyHeadroomTrimResponse(
        applied_trim_db=trim if trim < 0.0 else 0.0,
        headroom=post_dto,
        dsp_card=card,
        session=session,
    )


# ---- Built-In DSP Preset Snapshot Vault (Rolling 20 + Star Protection) ----

_STEP_TAG_TITLES: dict[str, str] = {
    "before_xover": "DSP Preset — Before Crossovers",
    "after_xover": "DSP Preset — After Crossovers",
    "before_levels": "DSP Preset — Before Level Match",
    "after_levels": "DSP Preset — After Level Match",
    "before_ta": "DSP Preset — Before TA Adjustment",
    "after_ta": "DSP Preset — After TA Adjustment",
    "before_eq": "DSP Preset — Before EQ",
    "after_eq": "DSP Preset — After EQ",
    "before_phase": "DSP Preset — Before Phase Alignment",
    "after_phase": "DSP Preset — After Phase Alignment",
}


class PresetUploadRequest(BaseModel):
    title: Optional[str] = None
    step_tag: str = "manual"
    filename: str
    content_base64: str
    starred: bool = False
    notes: str = ""


class PresetUpdateRequest(BaseModel):
    starred: Optional[bool] = None
    title: Optional[str] = None
    notes: Optional[str] = None


@router.get("/sessions/{session_id}/presets", response_model=list[PresetSnapshotRecord])
async def list_preset_snapshots(
    request: Request,
    session_id: str,
    starred_only: bool = False,
) -> list[PresetSnapshotRecord]:
    store = _get_store(request)
    _require_session(store, session_id)
    return store.list_preset_snapshots(session_id, starred_only=starred_only)


@router.post("/sessions/{session_id}/presets", response_model=PresetSnapshotRecord)
async def upload_preset_snapshot(
    request: Request,
    session_id: str,
    payload: PresetUploadRequest,
) -> PresetSnapshotRecord:
    store = _get_store(request)
    _require_session(store, session_id)
    try:
        raw_bytes = base64.b64decode(payload.content_base64)
    except Exception as exc:
        raise HTTPException(status_code=422, detail=f"Invalid base64 preset payload: {exc}") from exc
    if not raw_bytes:
        raise HTTPException(status_code=422, detail="Preset file cannot be empty.")

    auto_title = _STEP_TAG_TITLES.get(payload.step_tag, f"DSP Preset — {payload.filename}")
    title = payload.title.strip() if payload.title and payload.title.strip() else auto_title
    return store.save_preset_snapshot(
        session_id=session_id,
        title=title,
        step_tag=payload.step_tag,
        original_filename=payload.filename,
        raw_bytes=raw_bytes,
        starred=payload.starred,
        notes=payload.notes,
        max_unstarred=20,
    )


@router.get("/sessions/{session_id}/presets/{snapshot_id}/download")
async def download_preset_snapshot(
    request: Request,
    session_id: str,
    snapshot_id: str,
) -> Response:
    store = _get_store(request)
    _require_session(store, session_id)
    found = store.get_preset_snapshot_file(session_id, snapshot_id)
    if not found:
        raise HTTPException(status_code=404, detail="Preset snapshot not found.")
    rec, path = found
    if not path.is_file():
        raise HTTPException(status_code=404, detail="Preset snapshot file missing from disk.")
    safe_fname = (
        "".join(
            c if c.isalnum() or c in "._- ()" else "_"
            for c in Path(rec.original_filename.replace("\\", "/")).name
        ).strip(" .")
        or "preset.bin"
    )
    return Response(
        content=path.read_bytes(),
        media_type="application/octet-stream",
        headers={"Content-Disposition": f'attachment; filename="{safe_fname}"'},
    )


@router.patch("/sessions/{session_id}/presets/{snapshot_id}", response_model=PresetSnapshotRecord)
async def update_preset_snapshot(
    request: Request,
    session_id: str,
    snapshot_id: str,
    payload: PresetUpdateRequest,
) -> PresetSnapshotRecord:
    store = _get_store(request)
    _require_session(store, session_id)
    updated = store.update_preset_snapshot(
        session_id=session_id,
        snapshot_id=snapshot_id,
        starred=payload.starred,
        title=payload.title,
        notes=payload.notes,
    )
    if updated is None:
        raise HTTPException(status_code=404, detail="Preset snapshot not found.")
    return updated


@router.delete("/sessions/{session_id}/presets/{snapshot_id}")
async def delete_preset_snapshot(
    request: Request,
    session_id: str,
    snapshot_id: str,
) -> dict[str, bool]:
    store = _get_store(request)
    _require_session(store, session_id)
    deleted = store.delete_preset_snapshot(session_id, snapshot_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="Preset snapshot not found.")
    return {"deleted": True}
