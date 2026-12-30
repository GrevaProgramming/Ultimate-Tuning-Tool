"""Comprehensive regression suite covering Workstreams A, B, and C audit fixes."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import io
import json
import math
from pathlib import Path
import threading
import zipfile

from fastapi import FastAPI
from fastapi.testclient import TestClient
import httpx
import numpy as np
import pytest

from backend.acoustic.crossovers import _filter_response_db
from backend.acoustic.distortion import DEFAULT_STARTING_HPF_HZ, analyze_nearfield_distortion
from backend.acoustic.eq_engine import (
    EqEngineResult,
    PeqBand,
    average_fr_traces,
    compute_system_headroom_plan,
    enforce_lr_eq_divergence_guardrail,
    recompute_predicted_eq_curve,
)
from backend.acoustic.phase import (
    _duplex_itd_weights,
    evaluate_sub_midbass_step,
    optimize_lr_apf,
    solve_inter_pair_phase,
    solve_intra_pair_phase,
    SubAlignTrial,
)
from backend.acoustic.safety import STARTER_HPF_HZ
from backend.app import create_app
from backend.audio.generator import SignalType, generate_signal_block
from backend.config import AppConfig
from backend.dsp_targets.exporter import (
    _crossover_section_qs,
    compute_rbj_apf_biquad,
    compute_rbj_crossover_biquads,
    format_equalizer_apo_txt,
    format_fletcher_eq_txt,
    format_full_car_tuning_sheet,
    format_peace_equalizer_ini,
    format_rew_generic_peq_txt,
)
from backend.rew_bridge.automation import MmmCoordinator, SweepTriggerBackend
from backend.rew_bridge.client import RewApiClient
from backend.rew_bridge.codec import parse_distortion_payload
from backend.rew_bridge.launcher import ensure_rew_running
from backend.rew_bridge.models import FrequencyResponseData, MeasurementBundle, MeasurementSummary
from backend.rew_bridge.version_guard import evaluate_rew_version
from backend.routes_phase3 import _build_headroom_dto, _recompute_channel_predicted
from backend.session.models import (
    CalibrationFileInfo,
    ChannelConfig,
    DriverType,
    DspChannelState,
    SpeakerSide,
    TraceStage,
    TuningMode,
)
from backend.session.store import SessionStore


@pytest.fixture(autouse=True)
def _isolate_data_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("UTT_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("REW_CAR_TUNER_DATA_DIR", str(tmp_path))


def _eval_biquads(biquads: list[tuple[float, float, float, float, float]], freqs_hz: np.ndarray, sr: float = 48000.0) -> np.ndarray:
    w = 2.0 * np.pi * np.asarray(freqs_hz, dtype=np.float64) / sr
    z1 = np.exp(-1j * w)
    z2 = z1 * z1
    h = np.ones_like(z1, dtype=np.complex128)
    for b0, b1, b2, neg_a1, neg_a2 in biquads:
        h *= (b0 + b1 * z1 + b2 * z2) / (1.0 - neg_a1 * z1 - neg_a2 * z2)
    return h


def _make_store_and_client(tmp_path: Path) -> tuple[SessionStore, TestClient]:
    store = SessionStore(db_path=tmp_path / "sessions.db", projects_dir=tmp_path / "projects")
    app = create_app(AppConfig())
    app.state.store = store
    return store, TestClient(app)


def _save_fr_trace(
    store: SessionStore,
    session_id: str,
    channel_id: str,
    stage: TraceStage,
    freqs: np.ndarray,
    mags: np.ndarray,
    phase: np.ndarray | None = None,
    *,
    tuning_mode: str | None = None,
    **meta: object,
):
    ph = np.zeros_like(freqs) if phase is None else phase
    bundle = MeasurementBundle(
        summary=MeasurementSummary(id=f"m_{channel_id}_{stage.value}", title=f"{channel_id}_{stage.value}"),
        frequency_response=FrequencyResponseData(
            frequencies_hz=freqs.tolist(),
            magnitude_db=mags.tolist(),
            phase_deg=ph.tolist(),
            start_freq_hz=float(freqs[0]),
        ),
    )
    return store.save_trace(session_id, channel_id, stage, bundle, tuning_mode=tuning_mode, **meta)


# =============================================================================
# WORKSTREAM A — DSP, Phase, Headroom & Exporter Math
# =============================================================================


def test_update_session_persists_and_resets_protective_hpf_fields(tmp_path: Path) -> None:
    _store, client = _make_store_and_client(tmp_path)
    with client:
        sess = client.post("/api/sessions", json={"name": "ProtHPF", "tuning_mode": "eq_only"}).json()
        sid = sess["session_id"]

        patched = client.patch(
            f"/api/sessions/{sid}",
            json={
                "rolloff_protection": False,
                "protective_hpf_enabled": True,
                "protective_hpf_hz": 68.44,
                "protective_hpf_slope_db": 12,
            },
        )
        assert patched.status_code == 200
        body = patched.json()
        assert body["rolloff_protection"] is False
        assert body["protective_hpf_enabled"] is True
        assert body["protective_hpf_hz"] == 68.4
        assert body["protective_hpf_slope_db"] == 12

        # Explicit null resets protective_hpf_hz back to Auto (None)
        reset = client.patch(f"/api/sessions/{sid}", json={"protective_hpf_hz": None})
        assert reset.status_code == 200
        assert reset.json()["protective_hpf_hz"] is None

        fetched = client.get(f"/api/sessions/{sid}").json()
        assert fetched["rolloff_protection"] is False
        assert fetched["protective_hpf_hz"] is None
        assert fetched["protective_hpf_slope_db"] == 12


def test_guardrail_and_recompute_preserve_active_protective_hpf(tmp_path: Path) -> None:
    freqs = np.geomspace(20.0, 20000.0, 120)
    raw = np.full_like(freqs, 75.0)
    tgt = np.full_like(freqs, 75.0)
    # Force large L/R EQ divergence at 500 Hz so guardrail dampens and recomputes predicted_db
    l_bands = [PeqBand(freq_hz=500.0, gain_db=4.5, q=2.0, role="broad_envelope")]
    r_bands = [PeqBand(freq_hz=500.0, gain_db=-4.5, q=2.0, role="broad_envelope")]

    left_res = EqEngineResult(
        target_curve_id="flat_studio",
        max_boost_db=4.5,
        frequencies_hz=freqs.tolist(),
        raw_db=raw.tolist(),
        smoothed_db=raw.tolist(),
        target_db=tgt.tolist(),
        predicted_db=raw.tolist(),
        bands=l_bands,
        protective_hpf_active=True,
        protective_hpf_hz=80.0,
        protective_hpf_slope_db=24,
    )
    right_res = EqEngineResult(
        target_curve_id="flat_studio",
        max_boost_db=4.5,
        frequencies_hz=freqs.tolist(),
        raw_db=raw.tolist(),
        smoothed_db=raw.tolist(),
        target_db=tgt.tolist(),
        predicted_db=raw.tolist(),
        bands=r_bands,
        protective_hpf_active=True,
        protective_hpf_hz=80.0,
        protective_hpf_slope_db=24,
    )
    enforce_lr_eq_divergence_guardrail(left_res, right_res, passband_lo_hz=150.0, passband_hi_hz=6000.0, max_divergence_db=2.0)
    # At 25 Hz (well below 80 Hz 24 dB/oct protective HPF), predicted_db must reflect ~-40 dB rolloff
    idx_25 = int(np.argmin(np.abs(freqs - 25.0)))
    assert left_res.predicted_db[idx_25] < 45.0
    assert right_res.predicted_db[idx_25] < 45.0

    g, pred = recompute_predicted_eq_curve(
        freqs.tolist(),
        raw.tolist(),
        [],
        protective_hpf={"enabled": True, "freq_hz": 80.0, "slope_db": 24},
    )
    idx_g25 = int(np.argmin(np.abs(np.asarray(g) - 25.0)))
    assert pred[idx_g25] < 45.0

    # Also verify routes_phase3._recompute_channel_predicted passes session.protective_hpf_by_channel
    store, _client = _make_store_and_client(tmp_path)
    sess = store.create_session("Recomp", topology_preset="stereo_2_0", tuning_mode=TuningMode.EQ_ONLY)
    _save_fr_trace(store, sess.session_id, "FL_Main", TraceStage.MMM_EQ, freqs, raw, tuning_mode="eq_only")
    sess.protective_hpf_by_channel["FL_Main"] = {"enabled": True, "freq_hz": 80.0, "slope_db": 24}
    g_ch, p_ch = _recompute_channel_predicted(store, sess, sess.channels[0], [])
    assert len(g_ch) > 0
    assert p_ch[int(np.argmin(np.abs(np.asarray(g_ch) - 25.0)))] < 45.0


def test_headroom_routes_and_tuning_sheet_sync_protective_hpf(tmp_path: Path) -> None:
    store, client = _make_store_and_client(tmp_path)
    with client:
        sess_data = client.post("/api/sessions", json={"name": "HeadroomSync", "tuning_mode": "eq_only"}).json()
        sid = sess_data["session_id"]
        sess = store.get_session(sid)
        assert sess is not None
        # +4.5 dB PEQ boost at 35 Hz would exceed 0 dBFS without protective HPF at 100 Hz (24 dB/oct),
        # while with protective HPF active at 100 Hz the 35 Hz peak is heavily attenuated.
        sess.peq_bands_by_channel["FL_Main"] = [
            {"freq_hz": 35.0, "gain_db": 4.5, "q": 1.2, "role": "broad_envelope"}
        ]
        sess.protective_hpf_by_channel["FL_Main"] = {"enabled": True, "freq_hz": 100.0, "slope_db": 24}
        store.save_session(sess)

        step7_hr = _build_headroom_dto(sess)
        get_hr = client.get(f"/api/sessions/{sid}/headroom").json()
        assert get_hr["safe"] == step7_hr.safe is True
        assert math.isclose(get_hr["max_net_peak_db"], step7_hr.max_net_peak_db, abs_tol=0.01)

        trim_resp = client.post(f"/api/sessions/{sid}/headroom/apply-trim").json()
        assert trim_resp["applied_trim_db"] == step7_hr.recommended_uniform_trim_db == 0.0

        sheet = format_full_car_tuning_sheet(sess)
        assert "ZERO-CLIP SAFE" in sheet


def test_crossover_biquads_bw36_bw48_and_lr12_response() -> None:
    assert len(_crossover_section_qs(36, "Butterworth")) == 3
    assert len(_crossover_section_qs(48, "Butterworth")) == 4

    fc = 500.0
    bw36 = compute_rbj_crossover_biquads("lpf", fc, slope_db=36, topology="Butterworth", sample_rate=96000.0)
    bw48 = compute_rbj_crossover_biquads("hpf", fc, slope_db=48, topology="Butterworth", sample_rate=96000.0)
    assert len(bw36) == 3
    assert len(bw48) == 4

    h_bw36 = _eval_biquads(bw36, np.array([fc, fc * 2.0]), sr=96000.0)
    assert math.isclose(20.0 * math.log10(abs(h_bw36[0])), -3.0103, abs_tol=0.05)
    assert math.isclose(20.0 * math.log10(abs(h_bw36[1])), -36.12, abs_tol=0.2)

    h_bw48 = _eval_biquads(bw48, np.array([fc, fc * 0.5]), sr=96000.0)
    assert math.isclose(20.0 * math.log10(abs(h_bw48[0])), -3.0103, abs_tol=0.05)
    assert math.isclose(20.0 * math.log10(abs(h_bw48[1])), -48.16, abs_tol=0.2)

    # crossovers._filter_response_db: LR12=-6.02 dB, BW12=-3.01 dB, LR36=-6.02 dB, BW36=-3.01 dB
    fc_arr = np.array([1000.0])
    assert math.isclose(float(_filter_response_db(fc_arr, 1000.0, 12, "Linkwitz-Riley", "hpf")[0]), -6.0206, abs_tol=0.02)
    assert math.isclose(float(_filter_response_db(fc_arr, 1000.0, 12, "Butterworth", "hpf")[0]), -3.0103, abs_tol=0.02)
    assert math.isclose(float(_filter_response_db(fc_arr, 1000.0, 36, "Linkwitz-Riley", "hpf")[0]), -6.0206, abs_tol=0.02)
    assert math.isclose(float(_filter_response_db(fc_arr, 1000.0, 36, "Butterworth", "hpf")[0]), -3.0103, abs_tol=0.02)


def test_exporters_apf_iir_6_18db_protective_hpf_and_preamp_trims(tmp_path: Path) -> None:
    store, _client = _make_store_and_client(tmp_path)
    sess = store.create_session("ExporterCheck", topology_preset="stereo_2_1", tuning_mode=TuningMode.EQ_ONLY)
    fl, fr, sub = sess.channels[0], sess.channels[1], sess.channels[2]
    fl.dsp_state.gain_db = -2.0
    fr.dsp_state.gain_db = 0.0
    sub.dsp_state.gain_db = -10.0  # Omitted by Fletcher; must NOT pull down L/R preamp!

    # 1st-order & 2nd-order APFs -> valid Equalizer APO IIR syntax, never Filter: ON AP
    apfs = [
        {"target_channel_id": "FL_Main", "order": 1, "freq_hz": 320.0, "q": None, "beneficial": True},
        {"target_channel_id": "FL_Main", "order": 2, "freq_hz": 640.0, "q": 1.2, "beneficial": True},
    ]
    eqapo = format_equalizer_apo_txt(fl, [], apf_recommendations=apfs)
    assert "Filter: ON AP " not in eqapo
    assert "48 kHz" in eqapo
    assert "Filter: ON IIR Order 1 Coefficients " in eqapo
    assert "Filter: ON IIR Order 2 Coefficients " in eqapo
    eqapo_no_apf = format_equalizer_apo_txt(fl, [], apf_recommendations=[])
    assert "48 kHz" not in eqapo_no_apf
    b0, b1, _b2, neg_a1, _neg_a2 = compute_rbj_apf_biquad(1, 320.0, sample_rate=48000.0)
    assert f"Filter: ON IIR Order 1 Coefficients {b0:.10f} {b1:.10f} 1.0000000000 {-neg_a1:.10f}" in eqapo

    # REW generic PEQ protective HPF 6 dB/oct and 18 dB/oct emit HP (not HPQ ... Q 0.71)
    rew_6 = format_rew_generic_peq_txt(fl, [], protective_hpf={"enabled": True, "freq_hz": 70.0, "slope_db": 6})
    assert "ON  HP       Fc     70.0 Hz" in rew_6
    assert "Q  0.71" not in rew_6

    rew_18 = format_rew_generic_peq_txt(fl, [], protective_hpf={"enabled": True, "freq_hz": 70.0, "slope_db": 18})
    assert "ON  HP       Fc     70.0 Hz" in rew_18
    assert "ON  HPQ      Fc     70.0 Hz  Q  1.00" in rew_18

    # Fletcher 2.1 with unequal L/R gains and -10 dB Subwoofer gain
    fletcher = format_fletcher_eq_txt(sess, isp_headroom_db=1.5)
    assert "Subwoofer channel omitted" in fletcher
    assert "Preamp: -11.50 dB" not in fletcher
    assert "Channel: L\nPreamp: -3.50 dB" in fletcher
    assert "Channel: R\nPreamp: -1.50 dB" in fletcher

    # Peace documents per-channel gain trims clearly in comments
    peace = format_peace_equalizer_ini(sess, isp_headroom_db=1.5)
    assert "Per-channel trims" in peace
    assert "FL_Main=-2.00 dB" in peace


def test_solve_phase_alignment_negative_tweaks_and_3way_cumulative_propagation(tmp_path: Path) -> None:
    store, client = _make_store_and_client(tmp_path)
    with client:
        sess_json = client.post(
            "/api/sessions",
            json={"name": "3WayPhase", "topology_preset": "3way_front_sub", "tuning_mode": "fresh"},
        ).json()
        sid = sess_json["session_id"]
        sess = store.get_session(sid)
        assert sess is not None

        # Configure clean crossovers and zero initial delays so negative tweaks would underflow without normalization
        for ch in sess.channels:
            ch.dsp_state.delay_ms = 0.0
            ch.dsp_state.inverted = False
            if ch.driver_type == DriverType.SUBWOOFER:
                ch.dsp_state.lpf_hz = 80.0
            elif ch.driver_type == DriverType.MIDBASS:
                ch.dsp_state.hpf_hz = 80.0
                ch.dsp_state.lpf_hz = 350.0
            elif ch.driver_type == DriverType.MIDRANGE:
                ch.dsp_state.hpf_hz = 350.0
                ch.dsp_state.lpf_hz = 3000.0
            elif ch.driver_type == DriverType.TWEETER:
                ch.dsp_state.hpf_hz = 3000.0
        store.save_session(sess)

        freqs = np.geomspace(20.0, 20000.0, 240)
        # Sub leads Midbass by +0.5 ms -> inter-pair Sub<->Midbass needs +0.5 ms on Sub (relative)
        # Midbass lags Midrange by -0.8 ms -> inter-pair Midbass<->Midrange needs -0.8 ms on Midbass (and Sub cumulatively!)
        # Tweeter Right leads Tweeter Left by 0.25 ms -> intra-pair needs -0.25 ms on Right (shifts Left +0.25 ms)
        def _phase_for_delay(delay_ms: float) -> np.ndarray:
            return ((0.0 - 360.0 * freqs * (delay_ms / 1000.0) + 180.0) % 360.0) - 180.0

        mags = np.full_like(freqs, 80.0)
        # FL_Tweeter @ 0.0 ms, FR_Tweeter delayed +0.10 ms -> intra-pair recommends -0.10 ms tweak on Right
        # (triggers negative-tweak branch: shifts FL_Tweeter +0.10 ms relative to FR_Tweeter)
        _save_fr_trace(store, sid, "Subwoofer", TraceStage.PHASE, freqs, mags, _phase_for_delay(-0.5))
        _save_fr_trace(store, sid, "FL_Midbass", TraceStage.PHASE, freqs, mags, _phase_for_delay(0.0))
        _save_fr_trace(store, sid, "FR_Midbass", TraceStage.PHASE, freqs, mags, _phase_for_delay(0.0))
        _save_fr_trace(store, sid, "FL_Midrange", TraceStage.PHASE, freqs, mags, _phase_for_delay(-0.8))
        _save_fr_trace(store, sid, "FR_Midrange", TraceStage.PHASE, freqs, mags, _phase_for_delay(-0.8))
        _save_fr_trace(store, sid, "FL_Tweeter", TraceStage.PHASE, freqs, mags, _phase_for_delay(0.0))
        _save_fr_trace(store, sid, "FR_Tweeter", TraceStage.PHASE, freqs, mags, _phase_for_delay(0.10))

        resp = client.post(f"/api/sessions/{sid}/solve/phase")
        assert resp.status_code == 200
        data = resp.json()
        chs = {c["id"]: c["dsp_state"] for c in data["session"]["channels"]}
        # All delays must remain >= 0.0
        assert all(st["delay_ms"] >= 0.0 for st in chs.values())
        # Tweeter intra-pair relative delay: FL_Tweeter must be ~+0.10 ms relative to FR_Tweeter
        assert math.isclose(chs["FL_Tweeter"]["delay_ms"] - chs["FR_Tweeter"]["delay_ms"], 0.10, abs_tol=0.03)
        # Sub <-> Midbass relative alignment must be preserved even after Midbass <-> Midrange shifts Midbass!
        assert math.isclose(chs["Subwoofer"]["delay_ms"] - chs["FL_Midbass"]["delay_ms"], 0.5, abs_tol=0.1)


def test_sub_midbass_negative_offset_wizard_and_apply_route(tmp_path: Path) -> None:
    advice = evaluate_sub_midbass_step(
        mode="max_summation",
        crossover_hz=80.0,
        baseline_delay_ms=0.0,
        history=[
            SubAlignTrial(step_index=1, delay_ms=0.0, inverted=False, crossover_band_spl_db=78.0),
            SubAlignTrial(step_index=2, delay_ms=0.0, inverted=True, crossover_band_spl_db=74.0),
            SubAlignTrial(step_index=3, delay_ms=2.0, inverted=False, crossover_band_spl_db=73.0),
            SubAlignTrial(step_index=4, delay_ms=-2.5, inverted=False, crossover_band_spl_db=84.5),
            SubAlignTrial(step_index=5, delay_ms=-2.55, inverted=False, crossover_band_spl_db=84.5),
        ],
    )
    assert advice.min_delay_ms < 0.0
    assert advice.best_delay_ms < 0.0
    assert "Keep Sub at 0.00 ms" in advice.instruction
    assert "non-Subwoofer" in advice.instruction

    _store, client = _make_store_and_client(tmp_path)
    with client:
        sess = client.post("/api/sessions", json={"name": "SubNeg", "topology_preset": "2way_front_sub"}).json()
        sid = sess["session_id"]
        apply_resp = client.post(
            f"/api/sessions/{sid}/phase/sub-align/apply",
            json={"delay_ms": -2.5, "inverted": False, "crossover_hz": 80.0},
        )
        assert apply_resp.status_code == 200
        updated_chs = {c["id"]: c["dsp_state"] for c in apply_resp.json()["session"]["channels"]}
        assert updated_chs["Subwoofer"]["delay_ms"] == 0.0
        for cid, st in updated_chs.items():
            if cid != "Subwoofer":
                assert math.isclose(st["delay_ms"], 2.5, abs_tol=0.01)


def test_optimize_lr_apf_dc_peak_gd_q05_and_duplex_itd_weights() -> None:
    freqs = np.geomspace(40.0, 12000.0, 240)
    # _duplex_itd_weights must prioritize 200-1200 Hz over >= 2 kHz
    w = _duplex_itd_weights(np.array([500.0, 4000.0]))
    assert w[0] > w[1] * 2.0

    # Low-frequency APF at fc=120 Hz, Q=0.5 has analytical DC peak GD = 1000 / (pi * 120 * 0.5) ~= 5.305 ms
    # (which exceeds the Blauert ceiling at 120 Hz; old 2x underreporting would compute ~1.326 ms).
    from backend.acoustic.phase import second_order_apf_phase_deg

    apf_target_phase = -second_order_apf_phase_deg(freqs, fc_hz=500.0, q=0.5)
    res = optimize_lr_apf(
        pair_key="midbass",
        left_channel_id="FL_Midbass",
        right_channel_id="FR_Midbass",
        left_freqs_hz=freqs.tolist(),
        left_phase_deg=apf_target_phase.tolist(),
        right_freqs_hz=freqs.tolist(),
        right_phase_deg=np.zeros_like(freqs).tolist(),
        passband_lo_hz=80.0,
        passband_hi_hz=4000.0,
    )
    assert res is not None
    if res.q is not None and res.q <= 0.71:
        expected_dc_gd = 1000.0 / (math.pi * res.freq_hz * res.q)
        assert res.peak_group_delay_ms >= expected_dc_gd * 0.98


def test_solve_upper_crossovers_prefers_raw_over_mmm_eq(tmp_path: Path) -> None:
    store, client = _make_store_and_client(tmp_path)
    with client:
        sess = client.post("/api/sessions", json={"name": "PreferRaw", "topology_preset": "2way_front"}).json()
        sid = sess["session_id"]
        freqs = np.geomspace(20.0, 20000.0, 160)
        # RAW Midbass rolls off steeply above 1.2 kHz; MMM_EQ was saved AFTER RAW and stays flat to 5 kHz.
        # If solve_upper_crossovers wrongly picks MMM_EQ via reversed(traces), it will solve a much higher LPF!
        raw_mb = 80.0 - np.where(freqs > 1200.0, 24.0 * np.log2(freqs / 1200.0), 0.0)
        mmm_mb = np.full_like(freqs, 80.0)
        tw_fr = np.where(freqs < 2500.0, 60.0, 80.0)

        for cid in ("FL_Midbass", "FR_Midbass"):
            _save_fr_trace(store, sid, cid, TraceStage.RAW, freqs, raw_mb)
            _save_fr_trace(store, sid, cid, TraceStage.MMM_EQ, freqs, mmm_mb)
        for cid in ("FL_Tweeter", "FR_Tweeter"):
            _save_fr_trace(store, sid, cid, TraceStage.RAW, freqs, tw_fr)
            client.patch(f"/api/sessions/{sid}/channels/{cid}/dsp", json={"hpf_hz": 2500.0})

        resp = client.post(f"/api/sessions/{sid}/solve/upper-crossovers")
        assert resp.status_code == 200
        mb_rec = next(a for a in resp.json()["analyses"] if a["channel_id"] == "FL_Midbass")
        assert mb_rec["natural_hf_rolloff_db_per_oct"] > 12.0
        assert mb_rec["electrical_slope_db"] is not None and mb_rec["electrical_slope_db"] < 24


def test_pink_noise_minus_6_dbfs_zero_clipped_samples() -> None:
    rng = np.random.default_rng(42)
    for sig in (SignalType.PINK_MONO, SignalType.UNCORRELATED_PINK, SignalType.PINK_LEFT, SignalType.PINK_RIGHT):
        buf = generate_signal_block(sig, frames=48000 * 4, sample_rate=48000, level_dbfs=-6.0, rng=rng)
        assert int(np.sum(np.abs(buf) >= 0.99)) == 0
        assert float(np.max(np.abs(buf))) < 0.99


def test_nan_guards_circular_phase_average_and_unified_starter_hpf() -> None:
    # 1) Distortion NaN guard
    res_all_nan = analyze_nearfield_distortion(
        frequencies_hz=[math.nan, 100.0, 200.0],
        thd_percent=[math.nan, math.nan, math.inf],
        driver_type=DriverType.MIDBASS,
        min_safe_hz=60.0,
    )
    assert math.isfinite(res_all_nan.recommended_hpf_hz)
    assert math.isfinite(res_all_nan.passband_thd_pct)

    # 2) Phase NaN/unsorted guards
    assert solve_intra_pair_phase("midbass", "L", "R", [100.0, math.nan], [0.0, 10.0], [100.0, 200.0], [0.0, 10.0], 80.0, 1000.0) is None
    assert solve_inter_pair_phase("sub", "midbass", 80.0, [40.0, math.nan], [0.0, 10.0], [80.0, 100.0], [0.0, 10.0], ["Subwoofer"]) is None
    assert optimize_lr_apf("midbass", "L", "R", [100.0, math.nan], [0.0, 10.0], [100.0, 200.0], [0.0, 10.0], 80.0, 1000.0) is None

    # 3) Circular phasor averaging: +179 and -179 average to +-180 deg (NOT 0 deg)
    freqs = np.geomspace(100.0, 10000.0, 24).tolist()
    _g, _m, avg_p = average_fr_traces([
        (freqs, [80.0] * len(freqs), [179.0] * len(freqs)),
        (freqs, [80.0] * len(freqs), [-179.0] * len(freqs)),
    ])
    assert all(abs(p) >= 178.0 for p in avg_p)

    # 4) Unified tweeter starter HPF
    assert STARTER_HPF_HZ[DriverType.TWEETER] == DEFAULT_STARTING_HPF_HZ[DriverType.TWEETER] == 2500.0


# =============================================================================
# WORKSTREAM B — Security, Archive, REW Bridge, SQLite WAL & Lifecycle
# =============================================================================


def test_equalizer_apo_save_security_and_preset_download_sanitization(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _store, client = _make_store_and_client(tmp_path)
    with client:
        sid = client.post("/api/sessions", json={"name": "SecCheck", "tuning_mode": "eq_only"}).json()["session_id"]

        # Filename sanitization rejects reserved Windows names and traversal
        bad_name = client.post(
            f"/api/sessions/{sid}/export/equalizer-apo/save",
            json={"filename": "CON.txt"},
        )
        assert bad_name.status_code == 400

        # PermissionError when target_path is inside allowed dir -> 403 (never 500)
        orig_write_bytes = Path.write_bytes

        def _deny_write(self: Path, data: bytes) -> int:
            if self.name == "perm_test.txt":
                raise PermissionError("uac blocked")
            return orig_write_bytes(self, data)

        monkeypatch.setattr(Path, "write_bytes", _deny_write)
        perm_resp = client.post(
            f"/api/sessions/{sid}/export/equalizer-apo/save",
            json={"target_path": str(tmp_path / "exports" / "perm_test.txt")},
        )
        assert perm_resp.status_code == 403

        # Preset snapshot download sanitizes Content-Disposition filename
        up = client.post(
            f"/api/sessions/{sid}/presets",
            json={
                "filename": '../../evil"preset\r\n.afp',
                "content_base64": base64.b64encode(b"PRESET_DATA").decode("ascii"),
            },
        )
        assert up.status_code == 200
        snap_id = up.json()["snapshot_id"]
        dl = client.get(f"/api/sessions/{sid}/presets/{snap_id}/download")
        assert dl.status_code == 200
        cd = dl.headers["content-disposition"]
        assert ".." not in cd and "/" not in cd and "\\" not in cd and "\n" not in cd


def test_import_session_archive_zipslip_trace_columns_and_presets_cal_roundtrip(tmp_path: Path) -> None:
    store, _client = _make_store_and_client(tmp_path)

    # 1) ZipSlip member path rejected
    bad_zip_buf = io.BytesIO()
    with zipfile.ZipFile(bad_zip_buf, "w") as zf:
        zf.writestr("../escape.txt", "pwn")
        zf.writestr("session.json", "{}")
    with pytest.raises(ValueError, match="Unsafe zip"):
        store.import_session_archive(bad_zip_buf.getvalue())

    # 2) Unsafe trace_id rejected
    sess = store.create_session("ArchiveTest", tuning_mode=TuningMode.EQ_ONLY)
    freqs = np.geomspace(20.0, 20000.0, 40)
    mags = np.full_like(freqs, 78.0)
    tr = _save_fr_trace(
        store,
        sess.session_id,
        "FL_Main",
        TraceStage.MMM_EQ,
        freqs,
        mags,
        tuning_mode="eq_only",
        current_hpf_hz=75.0,
        crossover_thd_pct=0.42,
        snr_passed=True,
        snr_margin_db=18.5,
        snr_warning="ok_warn",
    )
    cal_file = tmp_path / "calibrations" / f"{sess.session_id}_umik.txt"
    cal_file.parent.mkdir(parents=True, exist_ok=True)
    cal_file.write_text("100.0 0.5\n1000.0 0.0\n", encoding="utf-8")
    sess.calibration_file = CalibrationFileInfo(
        filename="umik.txt",
        point_count=2,
        min_freq_hz=100.0,
        max_freq_hz=1000.0,
        saved_path=str(cal_file),
        raw_content="100.0 0.5\n1000.0 0.0\n",
    )
    store.save_session(sess)
    store.save_preset_snapshot(
        sess.session_id,
        title="Snap 1",
        step_tag="after_eq",
        original_filename="my_dsp.afp",
        raw_bytes=b"DSP_BINARY_V1",
        starred=True,
    )

    arc_bytes = store.export_session_archive(sess.session_id)
    # Tamper copy to test unsafe trace_id rejection
    tampered_buf = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(arc_bytes), "r") as zin, zipfile.ZipFile(tampered_buf, "w") as zout:
        for item in zin.infolist():
            data = zin.read(item.filename)
            if item.filename == "traces.json":
                arr = json.loads(data.decode("utf-8"))
                arr[0]["trace_id"] = "../bad_id"
                data = json.dumps(arr).encode("utf-8")
            zout.writestr(item.filename, data)
    # Unsafe trace_id triggers fresh UUID regeneration (or safe handling) without writing outside traces_dir
    imported_safe = store.import_session_archive(tampered_buf.getvalue())
    assert all(".." not in t.trace_id for t in store.list_traces(imported_safe.session_id))
    store.delete_session(imported_safe.session_id)

    # Full roundtrip preserves all 5 trace columns + tuning_mode + preset_snapshots + calibrations
    imported = store.import_session_archive(arc_bytes)
    imp_traces = store.list_traces(imported.session_id)
    assert len(imp_traces) == 1
    it = imp_traces[0]
    assert it.current_hpf_hz == 75.0
    assert math.isclose(it.crossover_thd_pct or 0.0, 0.42, abs_tol=1e-4)
    assert it.snr_passed is True
    assert math.isclose(it.snr_margin_db or 0.0, 18.5, abs_tol=1e-4)
    assert it.snr_warning == "ok_warn"
    assert it.tuning_mode == "eq_only"

    imp_snaps = store.list_preset_snapshots(imported.session_id)
    assert len(imp_snaps) == 1
    assert imp_snaps[0].starred is True
    snap_rec, snap_path = store.get_preset_snapshot_file(imported.session_id, imp_snaps[0].snapshot_id)  # type: ignore[misc]
    assert snap_path.read_bytes() == b"DSP_BINARY_V1"

    assert imported.calibration_file is not None and imported.calibration_file.saved_path is not None
    restored_cal = Path(imported.calibration_file.saved_path)
    assert restored_cal.is_file()
    assert imported.session_id in restored_cal.name
    assert store.delete_session(imported.session_id) is True
    assert not restored_cal.exists()


def test_update_install_allowlist_sha256_and_loopback_headers(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    store = SessionStore(db_path=tmp_path / "sessions.db", projects_dir=tmp_path / "projects")
    app = create_app(AppConfig())
    app.state.store = store

    # 1) Non-GitHub URL rejected (400) and non-loopback Host/Origin rejected (403)
    with TestClient(app, base_url="http://127.0.0.1") as client:
        bad_host = client.post(
            "/api/app/update-install",
            headers={"Host": "evil.example.com"},
            json={"installer_url": "https://github.com/GrevaProgramming/Ultimate-Tuning-Tool/releases/download/v2.0.0/UTT-Setup-2.0.0.exe"},
        )
        assert bad_host.status_code == 403

        bad_origin = client.post(
            "/api/app/update-install",
            headers={"Origin": "https://evil.example.com"},
            json={"installer_url": "https://github.com/GrevaProgramming/Ultimate-Tuning-Tool/releases/download/v2.0.0/UTT-Setup-2.0.0.exe"},
        )
        assert bad_origin.status_code == 403

        bad_url = client.post(
            "/api/app/update-install",
            json={"installer_url": "https://attacker.invalid/UTT-Setup-2.0.0.exe"},
        )
        assert bad_url.status_code == 400

        # 2) SHA-256 verification via update_transport
        payload_bytes = b"MZ" + b"\x00" * 64
        good_sha = hashlib.sha256(payload_bytes).hexdigest()
        bad_sha = "0" * 64

        mock_gh = FastAPI()

        @mock_gh.get("/UTT-Setup.exe")
        def _dl():
            from fastapi.responses import Response
            return Response(content=payload_bytes, media_type="application/octet-stream")

        app.state.update_transport = httpx.ASGITransport(app=mock_gh)
        launched_cmds: list[object] = []
        import backend.updater as upd_mod
        monkeypatch.setattr(upd_mod.subprocess, "Popen", lambda cmd, **_kw: launched_cmds.append(cmd))

        mismatch = client.post(
            "/api/app/update-install",
            json={
                "installer_url": "https://gh.mock/UTT-Setup.exe",
                "asset_name": "UTT-Setup.exe",
                "expected_sha256": bad_sha,
            },
        )
        assert mismatch.status_code == 400
        assert "SHA-256 mismatch" in mismatch.json()["detail"]
        assert launched_cmds == []

        ok = client.post(
            "/api/app/update-install",
            json={
                "installer_url": "https://gh.mock/UTT-Setup.exe",
                "asset_name": "UTT-Setup.exe",
                "expected_sha256": good_sha,
            },
        )
        assert ok.status_code == 200
        assert ok.json()["launched"] is True
        assert len(launched_cmds) == 1


def test_rew_bridge_delete_version_codec_launcher_and_mmm_audio_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # 1) Single delete_measurement works on REW Free (401/403 -> False, 200 -> True)
    def _rew_handler(req: httpx.Request) -> httpx.Response:
        if req.method == "DELETE" and req.url.path == "/measurements/1":
            return httpx.Response(401, json={"error": "Pro required"})
        if req.method == "DELETE" and req.url.path == "/measurements/2":
            return httpx.Response(200, json={"deleted": "2"})
        return httpx.Response(404)

    async def _run_del() -> tuple[bool, bool]:
        async with RewApiClient("http://rew.mock", transport=httpx.MockTransport(_rew_handler)) as c:
            return await c.delete_measurement("1"), await c.delete_measurement("2")

    assert asyncio.run(_run_del()) == (False, True)

    # 2) evaluate_rew_version accepts 5.40.1+ while flagging beta 140 / 5.31.3 / 5.41.0
    assert evaluate_rew_version("5.40.1").mismatch is False
    assert evaluate_rew_version("5.40.2").mismatch is False
    assert evaluate_rew_version("5.40 beta 140").mismatch is True
    assert evaluate_rew_version("5.31.3").mismatch is True
    assert evaluate_rew_version("5.41.0").mismatch is True

    # 3) parse_distortion_payload handles None / empty / non-numeric cells
    dist = parse_distortion_payload({
        "columnHeaders": ["Freq", "Fundamental", "THD (%)", "H2 (%)", "H3 (%)"],
        "data": [
            [100.0, None, "", "0.5", None],
            [None, 80.0, 1.0, 0.2, 0.1],
            [200.0, 82.0, 0.4, "N/A", 0.2],
        ],
    })
    assert dist.frequencies_hz == [100.0, 200.0]
    assert math.isnan(dist.fundamental_db[0])
    assert math.isnan(dist.thd_percent[0])

    # 4) ensure_rew_running serializes concurrent calls via _launch_lock
    import backend.rew_bridge.launcher as launcher_mod
    launch_count = 0
    reachable = {"ok": False}
    fake_exe = tmp_path / "roomeqwizard.exe"
    fake_exe.write_bytes(b"MZ")

    async def _fake_check(_cfg, persist_if_discovered: bool = False, transport=None):
        from backend.rew_bridge.models import RewDetectionStatus
        return RewDetectionStatus(
            found=True,
            api_reachable=reachable["ok"],
            api_supported=True,
            executable_path=str(fake_exe),
        )

    async def _fake_wait(*_a, **_kw):
        return reachable["ok"], "5.40 beta 155"

    monkeypatch.setattr(launcher_mod, "check_rew_status", _fake_check)
    monkeypatch.setattr(launcher_mod, "wait_for_rew_api", _fake_wait)
    monkeypatch.setattr(launcher_mod, "prepare_rew_registry_before_launch", lambda: {})
    monkeypatch.setattr(launcher_mod, "schedule_rew_startup_watcher", lambda *_a, **_kw: None)
    monkeypatch.setattr(launcher_mod, "finalize_rew_startup_window", lambda *_a, **_kw: None, raising=False)

    class _DummyProc:
        pid = 9999
        def poll(self):
            return None

    def _fake_popen(*_a, **_kw):
        nonlocal launch_count
        launch_count += 1
        reachable["ok"] = True
        return _DummyProc()

    monkeypatch.setattr(launcher_mod.subprocess, "Popen", _fake_popen)
    monkeypatch.setattr(launcher_mod, "_owned_rew_process", None)
    monkeypatch.setattr(launcher_mod, "_owned_rew_pid", None)

    async def _run_concurrent_launch():
        cfg = AppConfig()
        return await asyncio.gather(
            ensure_rew_running(cfg, launch_if_needed=True, startup_timeout_seconds=1.0, poll_interval_s=0.01),
            ensure_rew_running(cfg, launch_if_needed=True, startup_timeout_seconds=1.0, poll_interval_s=0.01),
        )

    res_l = asyncio.run(_run_concurrent_launch())
    assert launch_count == 1
    assert all(r.api_reachable for r in res_l)

    # 5) MmmCoordinator surfaces signal_player.start RuntimeError cleanly
    class _FailingPlayer:
        def start(self, **_kw):
            raise RuntimeError("No audio output device")
        def stop(self):
            pass

    class _DummyTrigger(SweepTriggerBackend):
        def dismiss_blocking_dialogs(self) -> int:
            return 0
        def trigger_rew_measure(self) -> None:
            pass
        def trigger_rew_rta(self, action: str = "toggle") -> None:
            pass

    async def _run_mmm_fail():
        def _h(req: httpx.Request) -> httpx.Response:
            if req.url.path == "/measurements":
                return httpx.Response(200, json=[])
            if req.url.path == "/rta/configuration":
                return httpx.Response(401)
            return httpx.Response(404)

        async with RewApiClient("http://rew.mock", transport=httpx.MockTransport(_h)) as c:
            coord = MmmCoordinator(c, AppConfig(), signal_player=_FailingPlayer(), uia_trigger=_DummyTrigger())
            await coord.capture_mmm(label="Test", duration_s=0.05, averages=5, play_pink_noise=True, highpass_hz=80.0)

    with pytest.raises(RuntimeError, match="No audio output device"):
        asyncio.run(_run_mmm_fail())


def test_session_store_wal_and_concurrent_writes(tmp_path: Path) -> None:
    store = SessionStore(db_path=tmp_path / "sessions.db", projects_dir=tmp_path / "projects")
    with store._connect() as conn:
        mode = conn.execute("PRAGMA journal_mode;").fetchone()[0]
        assert str(mode).lower() == "wal"

    sess = store.create_session("Concurrent")
    errors: list[BaseException] = []

    def _worker(idx: int) -> None:
        try:
            for j in range(10):
                s = store.get_session(sess.session_id)
                assert s is not None
                s.notes = f"worker-{idx}-{j}"
                store.save_session(s)
        except BaseException as exc:
            errors.append(exc)

    threads = [threading.Thread(target=_worker, args=(i,)) for i in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=10.0)
    assert errors == []
    assert store.get_session(sess.session_id) is not None


def test_mode_switch_snapshot_isolation_and_subwoofer_trace_isolation(tmp_path: Path) -> None:
    store, client = _make_store_and_client(tmp_path)
    with client:
        sess = client.post(
            "/api/sessions",
            json={"name": "ModeIso", "topology_preset": "2way_front_sub", "tuning_mode": "fresh"},
        ).json()
        sid = sess["session_id"]

        # Populate Normal-only state + Subwoofer trace
        s_obj = store.get_session(sid)
        assert s_obj is not None
        s_obj.apf_recommendations = [{"pair_key": "midbass", "order": 2, "freq_hz": 300.0, "beneficial": True}]
        s_obj.lr_dip_offers_by_pair = {"midbass": {"freq_hz": 200.0}}
        s_obj.peq_solved_trace_sig_by_channel = {"FL_Midbass": "sig_norm"}
        s_obj.peq_applied_during_trace_by_channel = {"FL_Midbass": [{"freq_hz": 200.0, "gain_db": -2.0, "q": 2.0}]}
        s_obj.imported_peq_by_channel = {"FL_Midbass": [{"freq_hz": 120.0, "gain_db": -1.5, "q": 1.5}]}
        s_obj.max_boost_db = 2.5
        s_obj.ambient_baseline_trace_id = "amb_norm"
        store.save_session(s_obj)

        freqs = np.geomspace(20.0, 20000.0, 40)
        mags = np.full_like(freqs, 80.0)
        _save_fr_trace(store, sid, "Subwoofer", TraceStage.RAW, freqs, mags, tuning_mode="fresh")

        # Switch to EQ Only (stereo_2_1 also has Subwoofer!): Normal state & Normal Subwoofer trace must NOT leak
        eq_sess = client.patch(
            f"/api/sessions/{sid}",
            json={"tuning_mode": "eq_only", "eq_only_submode": "iterate"},
        ).json()
        assert eq_sess["eq_only_submode"] == "iterate"
        assert eq_sess["apf_recommendations"] == []
        assert eq_sess["lr_dip_offers_by_pair"] == {}
        assert eq_sess["peq_solved_trace_sig_by_channel"] == {}
        assert eq_sess["peq_applied_during_trace_by_channel"] == {}
        assert eq_sess["imported_peq_by_channel"] == {}
        assert eq_sess["max_boost_db"] == 4.5
        assert eq_sess["ambient_baseline_trace_id"] is None

        client.patch(f"/api/sessions/{sid}/topology", json={"topology_preset": "stereo_2_1", "dsp_mode": "manual"})
        eq_traces = client.get(f"/api/sessions/{sid}/traces").json()
        assert eq_traces == []

        # Save an eq_only Subwoofer trace, switch back to Normal -> Normal state restores & eq_only Subwoofer trace is hidden
        _save_fr_trace(store, sid, "Subwoofer", TraceStage.MMM_EQ, freqs, mags, tuning_mode="eq_only")
        norm_back = client.patch(f"/api/sessions/{sid}", json={"tuning_mode": "fresh"}).json()
        assert norm_back["apf_recommendations"][0]["freq_hz"] == 300.0
        assert norm_back["lr_dip_offers_by_pair"] == {"midbass": {"freq_hz": 200.0}}
        assert norm_back["peq_solved_trace_sig_by_channel"] == {"FL_Midbass": "sig_norm"}
        assert norm_back["max_boost_db"] == 2.5
        assert norm_back["ambient_baseline_trace_id"] == "amb_norm"

        norm_traces = client.get(f"/api/sessions/{sid}/traces").json()
        assert len(norm_traces) == 1
        assert norm_traces[0]["tuning_mode"] == "fresh"


def test_legacy_null_tuning_mode_traces_isolated_on_switch_to_eq_only(tmp_path: Path) -> None:
    store, client = _make_store_and_client(tmp_path)
    with client:
        sess = client.post(
            "/api/sessions",
            json={"name": "LegacyNullTraces", "topology_preset": "2way_front_sub", "tuning_mode": "fresh"},
        ).json()
        sid = sess["session_id"]

        freqs = np.geomspace(20.0, 20000.0, 40)
        mags = np.full_like(freqs, 80.0)
        _save_fr_trace(store, sid, "Subwoofer", TraceStage.RAW, freqs, mags)
        _save_fr_trace(store, sid, "Subwoofer", TraceStage.PHASE, freqs, mags)
        _save_fr_trace(store, sid, "FL_Tweeter", TraceStage.RAW, freqs, mags)
        _save_fr_trace(store, sid, "FL_Tweeter", TraceStage.MMM_EQ, freqs, mags)
        _save_fr_trace(store, sid, "FL_Main", TraceStage.MMM_EQ, freqs, mags)
        _save_fr_trace(store, sid, "cabin_ambient", TraceStage.AMBIENT_BASELINE, freqs, mags)

        # Simulate pre-migration legacy DB rows where traces.tuning_mode is NULL
        with store._connect() as conn:
            conn.execute("UPDATE traces SET tuning_mode = NULL WHERE session_id = ?", (sid,))

        client.patch(f"/api/sessions/{sid}", json={"tuning_mode": "eq_only"})
        client.patch(f"/api/sessions/{sid}/topology", json={"topology_preset": "stereo_2_1", "dsp_mode": "manual"})

        eq_traces = client.get(f"/api/sessions/{sid}/traces").json()
        kept = {(t["channel_id"], t["stage"]) for t in eq_traces}
        assert ("Subwoofer", "raw") not in kept
        assert ("Subwoofer", "phase") not in kept
        assert ("FL_Tweeter", "raw") not in kept
        assert ("FL_Tweeter", "mmm_eq") not in kept
        assert ("FL_Main", "mmm_eq") in kept
        assert ("cabin_ambient", "ambient_baseline") in kept


def test_single_delete_route_and_topology_baseline_validation(tmp_path: Path) -> None:
    _store, client = _make_store_and_client(tmp_path)
    with client:
        sess = client.post("/api/sessions", json={"name": "RoutesVal", "topology_preset": "2way_front_sub"}).json()
        sid = sess["session_id"]

        # Reject min_safe_hz below driver safety floor (tweeter floor = 1200 Hz)
        bad_chs = [dict(c) for c in sess["channels"]]
        for c in bad_chs:
            if c["driver_type"] == "tweeter":
                c["min_safe_hz"] = 100.0
        bad_topo = client.patch(
            f"/api/sessions/{sid}/topology",
            json={"topology_preset": "2way_front_sub", "dsp_mode": "manual", "channels": bad_chs},
        )
        assert bad_topo.status_code == 422

        # Reject hpf_hz >= lpf_hz in baseline-dsp
        bad_base = client.post(
            f"/api/sessions/{sid}/baseline-dsp",
            json={"channels": [{"channel_id": "FL_Midbass", "hpf_hz": 500.0, "lpf_hz": 400.0}]},
        )
        assert bad_base.status_code == 422

        # Single canonical DELETE /api/sessions/{sid} returns {"deleted": True, "session_id": sid}
        del_resp = client.delete(f"/api/sessions/{sid}")
        assert del_resp.status_code == 200
        assert del_resp.json() == {"deleted": True, "session_id": sid}
        assert client.delete(f"/api/sessions/{sid}").status_code == 404


def test_installer_restart_flag_and_desktop_startup_checks(monkeypatch: pytest.MonkeyPatch) -> None:
    iss_text = Path("installer/rew-car-tuner.iss").read_text(encoding="utf-8")
    assert "RestartApplications=yes" in iss_text
    assert "ShouldRelaunchAfterSilentUpdate" in iss_text
    assert "runasoriginaluser" in iss_text
    updater_text = Path("backend/updater.py").read_text(encoding="utf-8")
    assert '"/relaunch=1"' in updater_text

    import desktop.main as desk_main
    shown_dialogs: list[tuple[str, str]] = []
    monkeypatch.setattr(desk_main, "_acquire_single_instance_mutex", lambda: (None, False))
    monkeypatch.setattr(desk_main, "_show_error_dialog", lambda t, m, icon=0x10: shown_dialogs.append((t, m)))

    class _DeadServer:
        def __init__(self, _cfg):
            self.should_exit = False
        def run(self):
            raise RuntimeError("port bind failed")

    monkeypatch.setattr(desk_main.uvicorn, "Server", _DeadServer)
    rc = desk_main.main([])
    assert rc == 1
    assert len(shown_dialogs) == 1
    assert "port bind failed" in shown_dialogs[0][1]


# =============================================================================
# WORKSTREAM C — Clear HPF, EQ-Only End-to-End Exports & Frontend Smoke
# =============================================================================


def test_clear_hpf_endpoint_removes_hpf_state(tmp_path: Path) -> None:
    _store, client = _make_store_and_client(tmp_path)
    with client:
        sess = client.post("/api/sessions", json={"name": "ClearHpf", "topology_preset": "stereo_2_0", "tuning_mode": "eq_only"}).json()
        sid = sess["session_id"]
        set_r = client.patch(
            f"/api/sessions/{sid}/channels/FL_Main/dsp",
            json={"hpf_hz": 80.0, "hpf_slope_db": 24, "hpf_type": "Linkwitz-Riley"},
        )
        assert set_r.status_code == 200
        assert set_r.json()["channels"][0]["dsp_state"]["hpf_hz"] == 80.0

        clr_r = client.patch(
            f"/api/sessions/{sid}/channels/FL_Main/dsp",
            json={"hpf_hz": None, "clear_hpf": True},
        )
        assert clr_r.status_code == 200
        st = clr_r.json()["channels"][0]["dsp_state"]
        assert st["hpf_hz"] is None
        assert st["hpf_slope_db"] is None
        assert st["hpf_type"] is None


def test_eq_only_end_to_end_export_workflow(tmp_path: Path) -> None:
    store, client = _make_store_and_client(tmp_path)
    with client:
        sess = client.post(
            "/api/sessions",
            json={"name": "EqOnlyE2E", "topology_preset": "stereo_2_1", "tuning_mode": "eq_only", "eq_only_submode": "fresh"},
        ).json()
        sid = sess["session_id"]

        # Upload calibration & save ambient baseline + MMM traces for all 3 channels
        cal = client.post(
            f"/api/sessions/{sid}/calibration",
            json={"filename": "umik.cal", "content": "20.0 -1.0\n1000.0 0.0\n20000.0 0.5\n"},
        )
        assert cal.status_code == 200

        freqs = np.geomspace(20.0, 20000.0, 180)
        _save_fr_trace(store, sid, "ambient", TraceStage.AMBIENT_BASELINE, freqs, np.full_like(freqs, 42.0), tuning_mode="eq_only")
        for cid, peak_hz in (("FL_Main", 240.0), ("FR_Main", 310.0), ("Subwoofer", 55.0)):
            mags = 78.0 + 6.0 * np.exp(-0.5 * ((freqs - peak_hz) / (peak_hz * 0.12)) ** 2)
            _save_fr_trace(store, sid, cid, TraceStage.MMM_EQ, freqs, mags, tuning_mode="eq_only")

        solve_all = client.post(f"/api/sessions/{sid}/solve/eq-all", json={"target_curve_id": "flat_studio"})
        assert solve_all.status_code == 200
        assert "FL_Main" in solve_all.json()["session"]["peq_bands_by_channel"]

        hr = client.get(f"/api/sessions/{sid}/headroom")
        assert hr.status_code == 200
        trim = client.post(f"/api/sessions/{sid}/headroom/apply-trim")
        assert trim.status_code == 200

        apo = client.get(f"/api/sessions/{sid}/export/equalizer-apo")
        assert apo.status_code == 200 and "Filter: ON PK" in apo.text
        assert "Channel: LFE" in apo.text

        peace = client.get(f"/api/sessions/{sid}/export/peace")
        assert peace.status_code == 200 and "[General]" in peace.text

        fletcher = client.get(f"/api/sessions/{sid}/export/fletcher")
        assert fletcher.status_code == 200 and "Channel: L" in fletcher.text

        rew_peq = client.get(f"/api/sessions/{sid}/export/peq/FL_Main")
        assert rew_peq.status_code == 200 and "Equaliser: Generic" in rew_peq.text

        saved = client.post(
            f"/api/sessions/{sid}/export/equalizer-apo/save",
            json={"target_path": str(tmp_path / "exports" / "EqOnlyE2E_APO.txt")},
        )
        assert saved.status_code == 200
        assert Path(saved.json()["saved_path"]).is_file()


def test_frontend_audit_fixes_smoke() -> None:
    app_tsx = Path("frontend/src/App.tsx").read_text(encoding="utf-8")
    assert "key={activeSession.session_id}" in app_tsx
    assert 'activeSession?.tuning_mode === "eq_only"' in app_tsx
    assert 'nextTab === "vault"' in app_tsx

    client_ts = Path("frontend/src/api/client.ts").read_text(encoding="utf-8")
    assert "await resp.text()" in client_ts
    assert "clear_hpf?: boolean" in client_ts
    assert "protective_hpf_hz?: number | null" in client_ts

    step2 = Path("frontend/src/steps/Step2RawSweeps.tsx").read_text(encoding="utf-8")
    assert "prevSessionIdRef" in step2

    step6 = Path("frontend/src/steps/Step6TargetAndMmm.tsx").read_text(encoding="utf-8")
    assert "passbandHz={" in step6

    step10 = Path("frontend/src/steps/Step10VerificationHub.tsx").read_text(encoding="utf-8")
    assert "clear_hpf: !ed.hpf.trim()" in step10

    eq_wf = Path("frontend/src/steps/EqOnlyWorkflow.tsx").read_text(encoding="utf-8")
    assert "await api.getRewStatus()" in eq_wf
    assert '<AcousticChart plot={null} ambientPlot={ambientPlot} mode="snr"' in eq_wf

    chart_tsx = Path("frontend/src/components/AcousticChart.tsx").read_text(encoding="utf-8")
    assert "buildWrappedPhaseSegments(frequencies_hz, phaseDeltaBefore" in chart_tsx
    assert "buildWrappedPhaseSegments(frequencies_hz, phaseDeltaAfter" in chart_tsx
