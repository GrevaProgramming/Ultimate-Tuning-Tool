"""Deterministic unit tests for v1.4.1 Psychoacoustic Hardening Pass guardrails."""

from __future__ import annotations

import math
from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient
import httpx
import numpy as np
import pytest

from backend.acoustic.crossovers import _filter_response_db
from backend.acoustic.eq_engine import (
    apply_peq_cascade,
    enforce_lr_eq_divergence_guardrail,
    run_unsmoothed_eq_engine,
)
from backend.acoustic.phase import (
    AdjacentDriverMeasurement,
    first_order_apf_phase_deg,
    optimize_lr_apf,
    second_order_apf_phase_deg,
)
from backend.acoustic.timing import detect_first_arrival_ms
from backend.app import create_app
from backend.audio.devices import detect_cal_orientation, parse_calibration_file
from backend.config import AppConfig, TriggerMode
from backend.rew_bridge.client import RewApiClient
from backend.rew_bridge.codec import encode_base64_float32
from backend.rew_bridge.models import FrequencyResponseData, MeasurementBundle, MeasurementSummary
from backend.session.models import TraceStage


def _log_freqs(n: int = 360) -> np.ndarray:
    return np.geomspace(20.0, 20000.0, n)


# ---- 1. APF Crossover Collateral-Damage Guard ----


def test_apf_crossover_collateral_damage_rejected_direct_and_route(monkeypatch, tmp_path: Path) -> None:
    """APF that fixes L/R phase RMS but creates >2.5 dB dip at adjacent crossover must be rejected."""
    freqs = _log_freqs()
    f_list = freqs.tolist()
    xo_hz = 350.0

    # L and R midbass (50-350 Hz) have a clean 2nd-order APF difference near 260 Hz,
    # BUT both Left and Right midbass already sum smoothly with their respective midranges at 350 Hz.
    lp_l_deg = np.zeros_like(freqs)
    lp_r_deg = second_order_apf_phase_deg(freqs, 250.0, 2.5)

    mag_mb = (80.0 + _filter_response_db(freqs, xo_hz, 24, "Linkwitz-Riley", "lpf")).tolist()
    mag_mr = (80.0 + _filter_response_db(freqs, xo_hz, 24, "Linkwitz-Riley", "hpf")).tolist()

    adj = {
        "FL_Midbass": [
            AdjacentDriverMeasurement(
                channel_id="FL_Midrange",
                crossover_hz=xo_hz,
                frequencies_hz=f_list,
                magnitude_db=mag_mr,
                phase_deg=lp_l_deg.tolist(),
            )
        ],
        "FR_Midbass": [
            AdjacentDriverMeasurement(
                channel_id="FR_Midrange",
                crossover_hz=xo_hz,
                frequencies_hz=f_list,
                magnitude_db=mag_mr,
                phase_deg=lp_r_deg.tolist(),
            )
        ],
    }

    # Without collateral guard, APF looks beneficial; with collateral guard, it is rejected
    rec_unconstrained = optimize_lr_apf(
        pair_key="midbass",
        left_channel_id="FL_Midbass",
        right_channel_id="FR_Midbass",
        left_freqs_hz=f_list,
        left_phase_deg=lp_l_deg.tolist(),
        right_freqs_hz=f_list,
        right_phase_deg=lp_r_deg.tolist(),
        passband_lo_hz=50.0,
        passband_hi_hz=350.0,
    )
    assert rec_unconstrained is not None and rec_unconstrained.beneficial is True

    rec_guarded = optimize_lr_apf(
        pair_key="midbass",
        left_channel_id="FL_Midbass",
        right_channel_id="FR_Midbass",
        left_freqs_hz=f_list,
        left_phase_deg=lp_l_deg.tolist(),
        right_freqs_hz=f_list,
        right_phase_deg=lp_r_deg.tolist(),
        passband_lo_hz=50.0,
        passband_hi_hz=350.0,
        left_mag_db=mag_mb,
        right_mag_db=mag_mb,
        adjacent_by_channel=adj,
    )
    assert rec_guarded is not None
    assert rec_guarded.beneficial is False
    assert rec_guarded.rejected_crossover_collateral_damage is True
    assert rec_guarded.collateral_damage_detail is not None
    assert "rejected_crossover_collateral_damage" in rec_guarded.collateral_damage_detail

    # End-to-end Step 9 route check
    monkeypatch.setenv("UTT_DATA_DIR", str(tmp_path / "utt_apf_guard"))
    app = create_app(AppConfig())
    client = TestClient(app)
    sid = client.post("/api/sessions", json={"name": "APF Collateral", "topology_preset": "3way_front_sub"}).json()[
        "session_id"
    ]
    for cid, hpf, lpf in (
        ("FL_Midbass", 50.0, 350.0),
        ("FR_Midbass", 50.0, 350.0),
        ("FL_Midrange", 350.0, 3200.0),
        ("FR_Midrange", 350.0, 3200.0),
    ):
        client.patch(
            f"/api/sessions/{sid}/channels/{cid}/dsp",
            json={"hpf_hz": hpf, "hpf_slope_db": 24, "lpf_hz": lpf, "lpf_slope_db": 24},
        )

    store = app.state.store
    for cid, m_arr, p_arr in (
        ("FL_Midbass", mag_mb, lp_l_deg.tolist()),
        ("FR_Midbass", mag_mb, lp_r_deg.tolist()),
        ("FL_Midrange", mag_mr, lp_l_deg.tolist()),
        ("FR_Midrange", mag_mr, lp_r_deg.tolist()),
    ):
        store.save_trace(
            sid,
            cid,
            TraceStage.PHASE,
            MeasurementBundle(
                summary=MeasurementSummary(id=cid, title=f"{cid}_Phase"),
                frequency_response=FrequencyResponseData(
                    frequencies_hz=f_list,
                    magnitude_db=m_arr,
                    phase_deg=p_arr,
                    start_freq_hz=float(f_list[0]),
                ),
            ),
        )

    resp = client.post(f"/api/sessions/{sid}/solve/apf", json={"pair_key": "midbass"})
    assert resp.status_code == 200
    recs = resp.json()["recommendations"]
    assert len(recs) == 1
    assert recs[0]["beneficial"] is False
    assert recs[0]["rejected_crossover_collateral_damage"] is True


# ---- 2. High-Frequency (> 2 kHz) & Crossover-Skirt EQ Taper ----


def test_hf_restraint_and_crossover_skirt_protection() -> None:
    """HF reflections 3.5-8 kHz stay gentle/broad and active crossover skirts stay untouched."""
    freqs = _log_freqs()
    # Moderate HF bumps at 3.8 kHz (+5 dB) & 5.8 kHz (+4.5 dB), broad dip at 4.6 kHz (-5 dB),
    # and dips right on HPF/LPF skirts (128 Hz & 7400 Hz)
    bump_3800 = 5.0 * np.exp(-0.5 * ((freqs - 3800.0) / 220.0) ** 2)
    bump_5800 = 4.5 * np.exp(-0.5 * ((freqs - 5800.0) / 300.0) ** 2)
    dip_4600 = -5.0 * np.exp(-0.5 * (np.log2(freqs / 4600.0) / 0.45) ** 2)
    skirt_dip = -4.0 * np.exp(-0.5 * ((freqs - 128.0) / 14.0) ** 2)
    mags = (80.0 + bump_3800 + bump_5800 + dip_4600 + skirt_dip).tolist()

    res = run_unsmoothed_eq_engine(
        frequencies_hz=freqs.tolist(),
        magnitude_db=mags,
        target_curve_id="audiofrog_wehmeyer",
        hpf_hz=120.0,
        lpf_hz=8000.0,
        max_boost_db=4.5,
        max_bands=10,
    )

    for b in res.bands:
        # Crossover skirt protection (within 0.25 oct of 120 Hz or 8000 Hz)
        assert math.log2(b.freq_hz / 120.0) >= 0.24, f"PEQ placed on HPF skirt: {b}"
        assert math.log2(8000.0 / b.freq_hz) >= 0.24, f"PEQ placed on LPF skirt: {b}"
        # Above-Schroeder boost cap <= +2.0 dB above 4 kHz
        if b.freq_hz >= 4000.0 and b.gain_db > 0:
            assert b.gain_db <= 2.0 + 1e-6, f"HF boost > 2 dB above 4 kHz: {b}"
        # Above-Schroeder Q caps for tonal bands; no moderate (<8 dB) HF surgical cuts
        if b.freq_hz > 5000.0:
            assert b.q <= 2.0 + 1e-6, f"High-Q filter > 5 kHz: {b}"
        elif b.freq_hz > 2500.0:
            assert b.q <= 3.0 + 1e-6, f"High-Q filter > 2.5 kHz: {b}"
            assert b.role != "surgical_cut", f"Moderate HF bump triggered surgical cut: {b}"

    # Verify extreme metal-dome breakup (>= 8 dB prominence, e.g. +11.5 dB narrow Q=9 at 4200 Hz) DOES still get cut
    breakup = 11.5 * np.exp(-0.5 * ((freqs - 4200.0) / 110.0) ** 2)
    res_breakup = run_unsmoothed_eq_engine(
        frequencies_hz=freqs.tolist(),
        magnitude_db=(80.0 + breakup).tolist(),
        target_curve_id="audiofrog_wehmeyer",
        hpf_hz=2000.0,
        lpf_hz=16000.0,
        max_boost_db=4.5,
        max_bands=8,
    )
    breakup_cuts = [b for b in res_breakup.bands if b.gain_db <= -4.0 and 3800.0 <= b.freq_hz <= 4600.0]
    assert breakup_cuts, f"Expected surgical cut on +10.5 dB breakup spike: {res_breakup.bands}"


# ---- 3. L/R Asymmetric EQ Divergence Guardrail ----


def test_lr_asymmetric_eq_divergence_guardrail_and_null_warning(monkeypatch, tmp_path: Path) -> None:
    """Opposing L/R EQ curves are capped <= 6.0 dB in passband and single-side nulls emit advisory."""
    freqs = _log_freqs()
    f_list = freqs.tolist()

    # Left needs broad boost around 900 Hz; Right has broad +7 dB peak at 900 Hz
    mags_l = (80.0 - 5.5 * np.exp(-0.5 * (np.log2(freqs / 900.0) / 0.50) ** 2)).tolist()
    mags_r = (80.0 + 7.0 * np.exp(-0.5 * (np.log2(freqs / 900.0) / 0.50) ** 2)).tolist()

    res_l = run_unsmoothed_eq_engine(
        frequencies_hz=f_list,
        magnitude_db=mags_l,
        target_curve_id="audiofrog_wehmeyer",
        hpf_hz=100.0,
        lpf_hz=4000.0,
        max_boost_db=4.5,
    )
    res_r = run_unsmoothed_eq_engine(
        frequencies_hz=f_list,
        magnitude_db=mags_r,
        target_curve_id="audiofrog_wehmeyer",
        hpf_hz=100.0,
        lpf_hz=4000.0,
        max_boost_db=4.5,
    )

    eval_grid = np.geomspace(150.0, 4000.0, 128)
    raw_div = np.max(
        np.abs(
            apply_peq_cascade(eval_grid, np.zeros_like(eval_grid), res_l.bands)
            - apply_peq_cascade(eval_grid, np.zeros_like(eval_grid), res_r.bands)
        )
    )
    assert raw_div > 6.0, f"Test fixture should diverge > 6 dB before guardrail, got {raw_div:.2f}"

    enforce_lr_eq_divergence_guardrail(res_l, res_r, passband_lo_hz=100.0, passband_hi_hz=4000.0, max_divergence_db=6.0)
    guarded_div = np.max(
        np.abs(
            apply_peq_cascade(eval_grid, np.zeros_like(eval_grid), res_l.bands)
            - apply_peq_cascade(eval_grid, np.zeros_like(eval_grid), res_r.bands)
        )
    )
    assert guarded_div <= 6.1, f"Guarded L/R EQ divergence exceeded cap: {guarded_div:.2f} dB"

    # API route check for single-side null leaving > 5 dB asymmetry -> lr_divergence_warning
    monkeypatch.setenv("UTT_DATA_DIR", str(tmp_path / "utt_lr_div"))
    app = create_app(AppConfig())
    client = TestClient(app)
    sid = client.post("/api/sessions", json={"name": "LR Null Warn", "topology_preset": "2way_front_sub"}).json()[
        "session_id"
    ]
    client.patch(
        f"/api/sessions/{sid}/channels/FL_Midbass/dsp",
        json={"hpf_hz": 80.0, "hpf_slope_db": 24, "lpf_hz": 2500.0, "lpf_slope_db": 24},
    )
    client.patch(
        f"/api/sessions/{sid}/channels/FR_Midbass/dsp",
        json={"hpf_hz": 80.0, "hpf_slope_db": 24, "lpf_hz": 2500.0, "lpf_slope_db": 24},
    )
    null_bw = 260.0 / (2.355 * 7.5)
    asym_l = (80.0 - 17.5 * np.exp(-0.5 * ((freqs - 260.0) / null_bw) ** 2)).tolist()
    flat_r = np.full_like(freqs, 80.0).tolist()
    for cid, mm in (("FL_Midbass", asym_l), ("FR_Midbass", flat_r)):
        app.state.store.save_trace(
            sid,
            cid,
            TraceStage.MMM_EQ,
            MeasurementBundle(
                summary=MeasurementSummary(id=cid, title=f"{cid}_MMM"),
                frequency_response=FrequencyResponseData(
                    frequencies_hz=f_list,
                    magnitude_db=mm,
                    phase_deg=np.zeros_like(freqs).tolist(),
                    start_freq_hz=float(f_list[0]),
                ),
            ),
        )
    eq_all = client.post(f"/api/sessions/{sid}/solve/eq-all", json={"use_weakest_speaker_leveling": True})
    assert eq_all.status_code == 200
    body = eq_all.json()
    assert "midbass" in body["lr_divergence_warnings"]
    assert "mirroring" in body["lr_divergence_warnings"]["midbass"].lower()


# ---- 4. First-Arrival Impulse Onset Detection ----


@pytest.mark.asyncio
async def test_first_arrival_impulse_onset_beats_louder_reflection() -> None:
    """+3 dB louder reflection 1.2 ms after direct peak must not hijack first-arrival time."""
    sr = 48000.0
    dt = 1.0 / sr
    n = 2048
    direct_idx = int(round(0.0032 * sr))
    refl_idx = int(round((0.0032 + 0.0012) * sr))
    t = np.arange(n, dtype=np.float64)

    ir = np.zeros(n, dtype=np.float64)
    ir += np.where(t >= direct_idx, 95.0 * np.exp(-(t - direct_idx) / 8.0), 0.0)
    ir += np.where(t >= refl_idx, 134.2 * np.exp(-(t - refl_idx) / 8.0), 0.0)  # +3 dB louder reflection

    arrival_ms, method = detect_first_arrival_ms(ir, dt, start_time_s=0.0)
    assert method == "first_arrival"
    assert arrival_ms is not None
    assert abs(arrival_ms - 3.20) <= 0.05, f"Locked onto reflection instead of direct arrival: {arrival_ms:.3f} ms"

    # End-to-end RewApiClient.get_impulse_response check
    rew_mock = FastAPI()

    @rew_mock.get("/measurements/1/impulse-response")
    def _get_ir():
        return {
            "unit": "percent",
            "sampleInterval": dt,
            "sampleRate": int(sr),
            "startTime": 0.0,
            "data": encode_base64_float32(ir.tolist()),
        }

    async with RewApiClient(base_url="http://rew.test", transport=httpx.ASGITransport(app=rew_mock)) as client:
        parsed = await client.get_impulse_response("1")
    assert parsed.arrival_method == "first_arrival"
    assert parsed.peak_time_ms is not None
    assert abs(parsed.peak_time_ms - 3.20) <= 0.05


# ---- 5. 0 deg vs 90 deg .cal Orientation Detection ----


def test_cal_orientation_detection_90deg_0deg_and_unknown() -> None:
    sample_body = "20.0 -1.2\n1000.0 0.0\n20000.0 1.4\n"

    cal90 = parse_calibration_file("* UMIK-1 90 deg calibration\n" + sample_body, filename="UMIK1_7001234.txt")
    assert cal90.cal_orientation == "90deg"

    cal90_fn = parse_calibration_file(sample_body, filename="UMIK1_90deg.txt")
    assert cal90_fn.cal_orientation == "90deg"

    cal0 = parse_calibration_file(sample_body, filename="EMM6_0deg.cal")
    assert cal0.cal_orientation == "0deg"

    cal0_hdr = parse_calibration_file("* 0_deg Free-Field Calibration\n" + sample_body, filename="dayton.cal")
    assert cal0_hdr.cal_orientation == "0deg"

    cal_unk = parse_calibration_file(sample_body, filename="generic_mic.cal")
    assert cal_unk.cal_orientation == "unknown"
    assert detect_cal_orientation("mic_90deg.txt", "") == "90deg"


def test_solo_solve_eq_enforces_lr_divergence_and_sim_bridge_first_arrival(monkeypatch, tmp_path: Path) -> None:
    """Single-channel POST /solve/eq checks peer L/R divergence & sim_bridge/mock_rew expose arrivalMethod."""
    from backend.rew_bridge.mock_rew import create_mock_rew_app
    from dev_sim.faults import CabinAcousticsSpec, SimScenarioConfig
    from dev_sim.sim_bridge import SimRewState, create_sim_rew_app

    # 1) Single-channel POST /solve/eq L/R divergence guard
    monkeypatch.setenv("UTT_DATA_DIR", str(tmp_path / "utt_solo_lr"))
    app = create_app(AppConfig())
    client = TestClient(app)
    sid = client.post("/api/sessions", json={"name": "Solo LR", "topology_preset": "2way_front_sub"}).json()[
        "session_id"
    ]
    client.patch(
        f"/api/sessions/{sid}/channels/FL_Midbass/dsp",
        json={"hpf_hz": 100.0, "hpf_slope_db": 24, "lpf_hz": 4000.0, "lpf_slope_db": 24},
    )
    client.patch(
        f"/api/sessions/{sid}/channels/FR_Midbass/dsp",
        json={"hpf_hz": 100.0, "hpf_slope_db": 24, "lpf_hz": 4000.0, "lpf_slope_db": 24},
    )
    freqs = _log_freqs()
    f_list = freqs.tolist()
    null_bw = 260.0 / (2.355 * 7.5)
    mags_l = (
        80.0
        - 5.5 * np.exp(-0.5 * (np.log2(freqs / 900.0) / 0.50) ** 2)
        - 17.5 * np.exp(-0.5 * ((freqs - 260.0) / null_bw) ** 2)
    ).tolist()
    mags_r = (80.0 + 7.0 * np.exp(-0.5 * (np.log2(freqs / 900.0) / 0.50) ** 2)).tolist()

    for cid, mm in (("FR_Midbass", mags_r), ("FL_Midbass", mags_l)):
        app.state.store.save_trace(
            sid,
            cid,
            TraceStage.MMM_EQ,
            MeasurementBundle(
                summary=MeasurementSummary(id=cid, title=f"{cid}_MMM"),
                frequency_response=FrequencyResponseData(
                    frequencies_hz=f_list,
                    magnitude_db=mm,
                    phase_deg=np.zeros_like(freqs).tolist(),
                    start_freq_hz=float(f_list[0]),
                ),
            ),
        )

    solo_r = client.post(
        f"/api/sessions/{sid}/solve/eq",
        json={"channel_id": "FR_Midbass", "use_weakest_speaker_leveling": True},
    )
    assert solo_r.status_code == 200
    solo_l = client.post(
        f"/api/sessions/{sid}/solve/eq",
        json={"channel_id": "FL_Midbass", "use_weakest_speaker_leveling": True},
    )
    assert solo_l.status_code == 200
    body_l = solo_l.json()
    assert body_l["lr_divergence_warning"] is not None
    assert "mirroring" in body_l["lr_divergence_warning"].lower()

    updated_sess = body_l["session"]
    l_bands = updated_sess["peq_bands_by_channel"]["FL_Midbass"]
    r_bands = updated_sess["peq_bands_by_channel"]["FR_Midbass"]
    from backend.acoustic.eq_engine import PeqBand

    eval_grid = np.geomspace(150.0, 4000.0, 128)
    non_null = ~((eval_grid >= 220.0) & (eval_grid <= 310.0))
    eq_l = apply_peq_cascade(eval_grid, np.zeros_like(eval_grid), [PeqBand(**b) for b in l_bands])
    eq_r = apply_peq_cascade(eval_grid, np.zeros_like(eval_grid), [PeqBand(**b) for b in r_bands])
    assert float(np.max(np.abs((eq_l - eq_r)[non_null]))) <= 6.1

    # 2) dev_sim/sim_bridge.py & mock_rew.py expose arrivalMethod via detect_first_arrival_ms
    sim_state = SimRewState(
        SimScenarioConfig(
            name="louder_refl_ir_test",
            cabin=CabinAcousticsSpec(louder_early_reflection_channels=["FR_Tweeter"]),
        )
    )
    rec = sim_state.trigger_sweep_measurement()
    sim_payload = sim_state.car.measure_sweep("FR_Tweeter", stage="lp_ta_pass1", use_acoustic_timing_ref=True)
    rec.payload = sim_payload
    sim_client = TestClient(create_sim_rew_app(sim_state))
    sim_ir = sim_client.get(f"/measurements/{rec.index}/impulse-response").json()
    assert sim_ir["arrivalMethod"] == "first_arrival"
    assert abs(float(sim_ir["timingOffset"]) - float(sim_payload["peak_time_ms"])) <= 0.05

    mock_app = create_mock_rew_app(pro_licensed=True)
    mock_rec = mock_app.state.add_synthetic_measurement(title="Mock_Tw_IR")
    mock_client = TestClient(mock_app)
    mock_ir = mock_client.get(f"/measurements/{mock_rec.index}/impulse-response").json()
    assert mock_ir["arrivalMethod"] == "first_arrival"
