"""Deterministic unit tests for v1.9.0 Pass 2 visual diagnostics & psychoacoustic overlays."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient
import numpy as np

from backend.acoustic.crossovers import _filter_response_db
from backend.acoustic.phase import (
    _max_audible_group_delay_ms,
    optimize_lr_apf,
    second_order_apf_phase_deg,
    solve_inter_pair_phase,
)
from backend.app import create_app
from backend.config import AppConfig, TriggerMode
from backend.rew_bridge.models import DistortionData, MeasurementBundle, MeasurementSummary
from backend.session.models import TraceStage
from backend.session.store import SessionStore


def test_store_harmonic_npz_round_trip_and_legacy_fallback(tmp_path: Path) -> None:
    store = SessionStore(db_path=tmp_path / "sessions.db", projects_dir=tmp_path / "projects")
    session = store.create_session("Harmonic Roundtrip")

    freqs = [50.0, 100.0, 200.0, 500.0, 1000.0]

    # 1. Explicit percentage harmonic columns
    pct_bundle = MeasurementBundle(
        summary=MeasurementSummary(id="1", title="NF_Pct"),
        distortion=DistortionData(
            frequencies_hz=freqs,
            fundamental_db=[85.0, 86.0, 87.0, 87.0, 86.0],
            thd_percent=[2.5, 1.4, 0.8, 0.4, 0.3],
            harmonics_db={
                "H2 (%)": [1.8, 1.0, 0.6, 0.3, 0.2],
                "H3 (%)": [1.5, 0.8, 0.4, 0.15, 0.1],
                "H5 (%)": [0.4, 0.2, 0.1, 0.05, 0.04],
            },
            headers=["Freq", "Fund", "THD (%)", "H2 (%)", "H3 (%)", "H5 (%)"],
        ),
    )
    tr_pct = store.save_trace(
        session.session_id,
        session.channels[0].id,
        TraceStage.NEARFIELD_DISTORTION,
        pct_bundle,
    )
    arr_pct = store.load_trace_arrays(tr_pct.trace_id)
    assert "dist_h2_pct" in arr_pct and "dist_h3_pct" in arr_pct and "dist_h5_pct" in arr_pct
    assert np.allclose(arr_pct["dist_h2_pct"], [1.8, 1.0, 0.6, 0.3, 0.2], atol=1e-4)
    assert np.allclose(arr_pct["dist_h3_pct"], [1.5, 0.8, 0.4, 0.15, 0.1], atol=1e-4)
    assert np.allclose(arr_pct["dist_h5_pct"], [0.4, 0.2, 0.1, 0.05, 0.04], atol=1e-4)

    # 2. Relative/absolute dB harmonic columns (e.g. -40 dB = 1.0% relative to fundamental)
    db_bundle = MeasurementBundle(
        summary=MeasurementSummary(id="2", title="NF_Db"),
        distortion=DistortionData(
            frequencies_hz=freqs,
            fundamental_db=[80.0, 80.0, 80.0, 80.0, 80.0],
            thd_percent=[1.5, 1.2, 0.9, 0.5, 0.4],
            harmonics_db={
                "H2 (dB)": [40.0, 40.0, 40.0, 34.0, 34.0],  # -40 dB -> 1.0%, -46 dB -> 0.501%
                "H3 (dB)": [46.0206, 40.0, 34.0, 28.0, 20.0],  # -33.98 dB -> ~2.0%
                "H5 (dB)": [20.0, 20.0, 20.0, 20.0, 20.0],  # -60 dB -> 0.1%
            },
            headers=["Freq", "Fund", "THD (%)", "H2 (dB)", "H3 (dB)", "H5 (dB)"],
        ),
    )
    tr_db = store.save_trace(
        session.session_id,
        session.channels[0].id,
        TraceStage.NEARFIELD_DISTORTION,
        db_bundle,
    )
    arr_db = store.load_trace_arrays(tr_db.trace_id)
    assert np.isclose(float(arr_db["dist_h2_pct"][0]), 1.0, atol=1e-3)
    assert np.isclose(float(arr_db["dist_h3_pct"][0]), 2.0, atol=1e-2)
    assert np.isclose(float(arr_db["dist_h5_pct"][0]), 0.1, atol=1e-3)

    # 2b. Explicit relative dBr columns & negative dB harmonics alongside positive SPL fundamental
    dbr_bundle = MeasurementBundle(
        summary=MeasurementSummary(id="2b", title="NF_Dbr"),
        distortion=DistortionData(
            frequencies_hz=freqs,
            fundamental_db=[85.0] * 5,
            thd_percent=[2.2, 1.5, 1.0, 0.5, 0.3],
            harmonics_db={
                "H2 (dBr)": [-40.0, -40.0, -46.0206, -50.0, -60.0],
                "H3 (dB rel)": [-33.9794, -40.0, -46.0206, -52.0, -60.0],
                "H5": [0.4, 0.2, 0.1, 0.05, 0.04],  # Unitless header with % THD headers -> % directly
            },
            headers=["Freq", "Fund (dB)", "THD (%)", "H2 (dBr)", "H3 (dB rel)", "H5"],
        ),
    )
    tr_dbr = store.save_trace(
        session.session_id,
        session.channels[0].id,
        TraceStage.NEARFIELD_DISTORTION,
        dbr_bundle,
    )
    arr_dbr = store.load_trace_arrays(tr_dbr.trace_id)
    assert np.isclose(float(arr_dbr["dist_h2_pct"][0]), 1.0, atol=1e-3)
    assert np.isclose(float(arr_dbr["dist_h3_pct"][0]), 2.0, atol=1e-2)
    assert np.isclose(float(arr_dbr["dist_h5_pct"][0]), 0.4, atol=1e-4)

    # 3. Legacy bundle without harmonics_db still persists and serves /plot cleanly
    legacy_bundle = MeasurementBundle(
        summary=MeasurementSummary(id="3", title="NF_Legacy"),
        distortion=DistortionData(
            frequencies_hz=freqs,
            fundamental_db=[80.0] * 5,
            thd_percent=[1.2, 0.9, 0.5, 0.3, 0.2],
        ),
    )
    tr_leg = store.save_trace(
        session.session_id,
        session.channels[0].id,
        TraceStage.NEARFIELD_DISTORTION,
        legacy_bundle,
    )
    arr_leg = store.load_trace_arrays(tr_leg.trace_id)
    assert "dist_h2_pct" not in arr_leg

    app = create_app(config=AppConfig(trigger_mode=TriggerMode.AUTO))
    app.state.store = store
    with TestClient(app) as client:
        r_pct = client.get(f"/api/sessions/{session.session_id}/traces/{tr_pct.trace_id}/plot")
        assert r_pct.status_code == 200
        d_pct = r_pct.json()["distortion"]
        assert len(d_pct["h2_pct"]) == 5 and len(d_pct["h3_pct"]) == 5 and len(d_pct["h5_pct"]) == 5

        r_leg = client.get(f"/api/sessions/{session.session_id}/traces/{tr_leg.trace_id}/plot")
        assert r_leg.status_code == 200
        d_leg = r_leg.json()["distortion"]
        assert "h2_pct" not in d_leg and len(d_leg["thd_percent"]) == 5


def test_solve_inter_pair_phase_returns_driver_a_and_driver_b_curves() -> None:
    freqs = np.geomspace(20.0, 20000.0, 240)
    xo = 250.0
    lo_mag = 75.0 + _filter_response_db(freqs, xo, 24, "Linkwitz-Riley", "lpf")
    hi_mag = 75.0 + _filter_response_db(freqs, xo, 24, "Linkwitz-Riley", "hpf")
    lo_phase = np.full_like(freqs, -180.0)  # Inverted relative to upper driver
    hi_phase = np.zeros_like(freqs)

    res = solve_inter_pair_phase(
        lower_label="front_midbass",
        upper_label="front_midrange",
        crossover_hz=xo,
        lower_freqs_hz=freqs.tolist(),
        lower_phase_deg=lo_phase.tolist(),
        upper_freqs_hz=freqs.tolist(),
        upper_phase_deg=hi_phase.tolist(),
        lower_channel_ids=["FL_Midbass", "FR_Midbass"],
        lower_mag_db=lo_mag.tolist(),
        upper_mag_db=hi_mag.tolist(),
    )
    assert res is not None
    assert len(res.sum_freqs_hz) > 10
    assert len(res.driver_a_db) == len(res.sum_freqs_hz)
    assert len(res.driver_b_db) == len(res.sum_freqs_hz)
    mid_idx = len(res.sum_freqs_hz) // 2
    assert res.sum_after_db[mid_idx] > res.driver_a_db[mid_idx]
    assert res.sum_after_db[mid_idx] > res.driver_b_db[mid_idx]


def test_optimize_lr_apf_returns_blauert_ceiling_and_group_delay_curves() -> None:
    freqs = np.geomspace(20.0, 20000.0, 240)
    left_phase = np.zeros_like(freqs)
    # Plant a localized 2nd-order APF mismatch at 450 Hz Q=1.0 on the Right channel
    right_phase = second_order_apf_phase_deg(freqs, 450.0, 1.0)
    flat_mag = np.full_like(freqs, 75.0)

    rec = optimize_lr_apf(
        pair_key="front_midrange",
        left_channel_id="FL_Midrange",
        right_channel_id="FR_Midrange",
        left_freqs_hz=freqs.tolist(),
        left_phase_deg=left_phase.tolist(),
        right_freqs_hz=freqs.tolist(),
        right_phase_deg=right_phase.tolist(),
        passband_lo_hz=200.0,
        passband_hi_hz=4000.0,
        left_mag_db=flat_mag.tolist(),
        right_mag_db=flat_mag.tolist(),
    )
    assert rec is not None
    assert rec.beneficial is True
    assert len(rec.frequencies_hz) > 10
    assert len(rec.apf_group_delay_ms) == len(rec.frequencies_hz)
    assert len(rec.blauert_ceiling_ms) == len(rec.frequencies_hz)
    assert all(np.isfinite(v) and v >= 0.0 for v in rec.apf_group_delay_ms)
    for f, ceil_val in zip(rec.frequencies_hz, rec.blauert_ceiling_ms):
        assert abs(ceil_val - _max_audible_group_delay_ms(f)) < 1e-2

    # Bypass branch also emits zero group-delay curve + Blauert ceiling curve
    bypassed = optimize_lr_apf(
        pair_key="front_midrange",
        left_channel_id="FL_Midrange",
        right_channel_id="FR_Midrange",
        left_freqs_hz=freqs.tolist(),
        left_phase_deg=left_phase.tolist(),
        right_freqs_hz=freqs.tolist(),
        right_phase_deg=left_phase.tolist(),
        passband_lo_hz=200.0,
        passband_hi_hz=4000.0,
    )
    assert bypassed is not None
    assert bypassed.beneficial is False
    assert len(bypassed.apf_group_delay_ms) == len(bypassed.frequencies_hz)
    assert all(v == 0.0 for v in bypassed.apf_group_delay_ms)
    assert len(bypassed.blauert_ceiling_ms) == len(bypassed.frequencies_hz)
