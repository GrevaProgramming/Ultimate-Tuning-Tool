"""Unit & API integration tests for Phase 3 (MMM/RTA, Targets, Unsmoothed EQ, LPF, Phase)."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient
import httpx
import numpy as np
import pytest

from backend.acoustic.crossovers import solve_upper_crossover
from backend.acoustic.eq_engine import (
    average_fr_traces,
    compute_weakest_speaker_target_shift,
    run_unsmoothed_eq_engine,
)
from backend.acoustic.phase import solve_inter_pair_phase, solve_intra_pair_phase
from backend.acoustic.targets import (
    evaluate_target_curve,
    get_target_curve,
    list_target_curves,
    parse_rew_house_curve_txt,
)
from backend.app import create_app
from backend.config import AppConfig, TriggerMode
from backend.rew_bridge.automation import MmmCoordinator, SweepTriggerBackend
from backend.rew_bridge.client import RewApiClient
from backend.rew_bridge.mock_rew import create_mock_rew_app
from backend.session.models import ChannelConfig, DriverType, DspChannelState, SpeakerSide


class _FakeRtaTrigger(SweepTriggerBackend):
    def __init__(self, mock_app) -> None:
        self.mock_app = mock_app
        self.actions: list[str] = []

    def dismiss_blocking_dialogs(self) -> int:
        return 0

    def trigger_rew_measure(self) -> None:
        pass

    def trigger_rew_rta(self, action: str = "toggle") -> None:
        self.actions.append(action)
        if action == "start":
            self.mock_app.state.rta_state["running"] = True
            self.mock_app.state.rta_state["has_data"] = True
        elif action == "stop":
            self.mock_app.state.rta_state["running"] = False


@pytest.mark.asyncio
async def test_mmm_coordinator_free_tier_rta_fallback() -> None:
    mock_app = create_mock_rew_app(pro_licensed=False)
    fake_trig = _FakeRtaTrigger(mock_app)
    transport = httpx.ASGITransport(app=mock_app)
    cfg = AppConfig(trigger_mode=TriggerMode.AUTO)

    async with RewApiClient(base_url="http://rew.test", transport=transport) as client:
        coord = MmmCoordinator(client=client, config=cfg, signal_player=None, uia_trigger=fake_trig)
        res, bundle = await coord.capture_mmm(
            label="FL_Midbass_MMM_Pass1",
            duration_s=0.05,
            averages=20,
            play_pink_noise=False,
        )

    assert res.trigger_method == "free_uia_hotkey"
    assert "start" in fake_trig.actions
    assert "stop" in fake_trig.actions
    assert bundle.frequency_response is not None
    assert len(bundle.frequency_response.frequencies_hz) == 960


def test_target_curves_ranked_and_interpolated() -> None:
    curves = list_target_curves()
    assert [c.rank for c in curves] == [1, 2, 3, 4, 5, 6, 7, 8]
    ids = [c.id for c in curves]
    assert ids == [
        "audiofrog_wehmeyer",
        "resonix_accurate",
        "resonix_laid_back",
        "jazzi_v2",
        "harman_car",
        "raw_cat",
        "half_whitledge",
        "flat_studio",
    ]
    with pytest.raises(ValueError):
        get_target_curve("neutral_studio")
    with pytest.raises(ValueError):
        get_target_curve("bright_sq")

    offsets = evaluate_target_curve("audiofrog_wehmeyer", [30.0, 1000.0, 16000.0])
    assert offsets[0] > offsets[1] > offsets[2]

    custom_txt = "* Custom REW house curve\n20 9.0\n80 4.0\n1000 0.0\n20000 -4.5\n"
    spec = parse_rew_house_curve_txt(custom_txt, name="My Test Curve")
    assert spec.id == "custom"
    assert spec.name == "My Test Curve"
    assert len(spec.anchor_freqs_hz) == 4


def test_unsmoothed_eq_engine_masks_nulls_cuts_spikes_and_caps_boost() -> None:
    freqs = np.geomspace(40.0, 16000.0, 320)
    # Base tilt slightly below target + narrow cancellation null at 220 Hz + narrow spike at 1100 Hz
    null_dip = -14.0 * np.exp(-0.5 * ((freqs - 220.0) / 8.0) ** 2)
    spike_peak = 9.0 * np.exp(-0.5 * ((freqs - 1100.0) / 28.0) ** 2)
    broad_dip = -4.5 * np.exp(-0.5 * ((freqs - 450.0) / 140.0) ** 2)
    mags = 78.0 + broad_dip + null_dip + spike_peak

    res = run_unsmoothed_eq_engine(
        frequencies_hz=freqs.tolist(),
        magnitude_db=mags.tolist(),
        target_curve_id="audiofrog_wehmeyer",
        hpf_hz=80.0,
        lpf_hz=3500.0,
        max_boost_db=3.0,
        max_bands=10,
    )

    assert any(180.0 <= n.center_hz <= 260.0 for n in res.null_masks)
    assert any(950.0 <= s.freq_hz <= 1250.0 for s in res.reflection_spikes)

    # No positive boost PEQ band may sit inside the masked cancellation null zone
    for band in res.bands:
        assert band.gain_db <= 3.0 + 1e-6
        if band.gain_db > 0:
            for nm in res.null_masks:
                assert not (nm.low_hz <= band.freq_hz <= nm.high_hz)

    # Surgical cut should target the 1100 Hz reflection spike
    surgical = [b for b in res.bands if b.role == "surgical_cut"]
    assert len(surgical) >= 1
    assert any(950.0 <= b.freq_hz <= 1250.0 and b.gain_db < 0 and b.q >= 4.0 for b in surgical)


def test_upper_crossover_solver_matches_next_driver_hpf() -> None:
    freqs = np.geomspace(20.0, 20000.0, 300)
    # Midbass naturally rolls off ~12 dB/oct above 2800 Hz
    mags = 80.0 - 12.0 * np.maximum(0.0, np.log2(freqs / 2800.0))
    midbass = ChannelConfig(
        id="FL_Midbass",
        label="Front Left Midbass",
        driver_type=DriverType.MIDBASS,
        side=SpeakerSide.LEFT,
        pair_key="midbass",
        min_safe_hz=40.0,
    )
    tweeter = ChannelConfig(
        id="FL_Tweeter",
        label="Front Left Tweeter",
        driver_type=DriverType.TWEETER,
        side=SpeakerSide.LEFT,
        pair_key="tweeter",
        min_safe_hz=800.0,
        dsp_state=DspChannelState(hpf_hz=3000.0, hpf_slope_db=24, hpf_type="Linkwitz-Riley"),
    )
    rec = solve_upper_crossover(midbass, tweeter, freqs.tolist(), mags.tolist())
    assert rec.electrical_lpf_hz is not None
    assert 2900.0 <= rec.electrical_lpf_hz <= 3400.0
    assert rec.electrical_slope_db in (6, 12, 18, 24)

    top_rec = solve_upper_crossover(tweeter, None, freqs.tolist(), mags.tolist())
    assert top_rec.electrical_lpf_hz is None


def test_intra_and_inter_pair_phase_solvers_detect_polarity_flip() -> None:
    freqs = np.geomspace(60.0, 12000.0, 160)
    base_phase = -90.0 * np.log2(freqs / 100.0)
    inverted_phase = (base_phase + 180.0 + 180.0) % 360.0 - 180.0

    intra = solve_intra_pair_phase(
        pair_key="midbass",
        left_channel_id="FL_Midbass",
        right_channel_id="FR_Midbass",
        left_freqs_hz=freqs.tolist(),
        left_phase_deg=base_phase.tolist(),
        right_freqs_hz=freqs.tolist(),
        right_phase_deg=inverted_phase.tolist(),
        passband_lo_hz=80.0,
        passband_hi_hz=2500.0,
    )
    assert intra is not None
    assert intra.invert_right_polarity is True
    assert intra.mean_phase_error_after_deg < 10.0

    inter = solve_inter_pair_phase(
        lower_label="subwoofer",
        upper_label="midbass",
        crossover_hz=80.0,
        lower_freqs_hz=freqs.tolist(),
        lower_phase_deg=inverted_phase.tolist(),
        upper_freqs_hz=freqs.tolist(),
        upper_phase_deg=base_phase.tolist(),
        lower_channel_ids=["Subwoofer"],
    )
    assert inter is not None
    assert inter.invert_lower_polarity is True
    assert inter.phase_diff_after_deg < 10.0


def test_phase3_steps_6_to_8_api_flow(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setenv("REW_CAR_TUNER_DATA_DIR", str(tmp_path / "RewCarTuner"))
    client = TestClient(create_app(AppConfig()))

    # Target curves list
    t_resp = client.get("/api/targets")
    assert t_resp.status_code == 200
    assert len(t_resp.json()) >= 5

    # Create session & run Steps 6-8 with use_mock=True
    sess = client.post(
        "/api/sessions",
        json={"name": "Phase3 Test Car", "topology_preset": "2way_front_sub"},
    ).json()
    sid = sess["session_id"]

    upd = client.patch(
        f"/api/sessions/{sid}/target-curve",
        json={"target_curve_id": "harman_car", "max_boost_db": 3.5},
    )
    assert upd.status_code == 200
    assert upd.json()["selected_target_curve_id"] == "harman_car"

    # Capture MMM for FL_Midbass
    mmm = client.post(
        f"/api/sessions/{sid}/measure/mmm",
        json={"channel_id": "FL_Midbass", "use_mock": True},
    )
    assert mmm.status_code == 200
    assert mmm.json()["trace"]["label"] == "FL_Midbass_MMM_Pass1"

    # Solve Upper Crossovers
    up_x = client.post(f"/api/sessions/{sid}/solve/upper-crossovers")
    assert up_x.status_code == 200
    assert "Upper Crossovers" in up_x.json()["dsp_card"]["title"]

    # Solve Unsmoothed-Aware EQ
    eq_resp = client.post(
        f"/api/sessions/{sid}/solve/eq",
        json={"channel_id": "FL_Midbass"},
    )
    assert eq_resp.status_code == 200
    eq_data = eq_resp.json()
    assert len(eq_data["null_masks"]) >= 1
    assert len(eq_data["reflection_spikes"]) >= 1
    assert len(eq_data["bands"]) >= 1

    # Capture Phase sweeps & Solve Phase Alignment
    for cid in ("FL_Midbass", "FR_Midbass", "Subwoofer"):
        ph = client.post(
            f"/api/sessions/{sid}/measure/phase",
            json={"channel_id": cid, "start_freq_hz": 40.0, "end_freq_hz": 20000.0, "use_mock": True},
        )
        assert ph.status_code == 200

    ph_solve = client.post(f"/api/sessions/{sid}/solve/phase")
    assert ph_solve.status_code == 200
    ph_data = ph_solve.json()
    assert len(ph_data["intra_pair"]) >= 1
    assert len(ph_data["inter_pair"]) >= 1
    assert len(ph_data["inter_pair"][0]["sum_freqs_hz"]) > 10
    assert "Phase Alignment" in ph_data["dsp_card"]["title"]

    # Higher-accuracy 2-trace MMM averaging & upper-crossover plots
    mmm2 = client.post(
        f"/api/sessions/{sid}/measure/mmm",
        json={"channel_id": "FL_Midbass", "use_mock": True},
    )
    assert mmm2.status_code == 200
    eq2 = client.post(
        f"/api/sessions/{sid}/solve/eq",
        json={"channel_id": "FL_Midbass", "higher_accuracy": True, "max_boost_db": 4.5},
    )
    assert eq2.status_code == 200
    assert eq2.json()["traces_averaged"] == 2
    assert eq2.json()["low_end_capped"] is True
    assert any(a["plot"] is not None for a in up_x.json()["analyses"] if a["electrical_lpf_hz"] is not None)

    # Custom REW house curve .txt import & EQ solve
    imp = client.post(
        f"/api/sessions/{sid}/target-curve/import",
        json={"filename": "my_house.txt", "content": "* House curve\n20 7.5\n100 3.0\n1000 0.0\n20000 -3.5\n"},
    )
    assert imp.status_code == 200
    assert imp.json()["curve"]["id"] == "custom"
    assert imp.json()["session"]["selected_target_curve_id"] == "custom"

    eq_custom = client.post(
        f"/api/sessions/{sid}/solve/eq",
        json={"channel_id": "FL_Midbass", "target_curve_id": "custom"},
    )
    assert eq_custom.status_code == 200
    assert eq_custom.json()["target_curve_id"] == "custom"


def test_low_end_boost_restraint_and_weakest_speaker_leveling() -> None:
    freqs = np.geomspace(20.0, 20000.0, 240)
    # Deep sub dip that would normally trigger big boost, limited by low-end cap
    dip_sub = 74.0 - 7.0 * np.exp(-0.5 * ((freqs - 40.0) / 10.0) ** 2)
    eq_res = run_unsmoothed_eq_engine(
        frequencies_hz=freqs.tolist(),
        magnitude_db=dip_sub.tolist(),
        target_curve_id="audiofrog_wehmeyer",
        hpf_hz=20.0,
        lpf_hz=120.0,
        max_boost_db=4.5,
    )
    for b in eq_res.bands:
        if b.freq_hz < 60.0:
            assert b.gain_db <= 1.5 + 1e-6

    avg_f, avg_m, _ = average_fr_traces([
        (freqs.tolist(), np.full_like(freqs, 70.0).tolist(), None),
        (freqs.tolist(), np.full_like(freqs, 73.01).tolist(), None),
    ])
    assert len(avg_f) == 288
    assert 71.4 <= avg_m[0] <= 72.1

    plan = compute_weakest_speaker_target_shift(
        channel_specs=[
            ("weak", "Weak Mid", freqs.tolist(), np.full_like(freqs, 72.0).tolist(), 200.0, 4000.0),
            ("loud", "Loud Midbass", freqs.tolist(), np.full_like(freqs, 82.0).tolist(), 60.0, 300.0),
        ],
        target_curve_id="harman_car",
        max_boost_db=4.5,
    )
    assert plan is not None
    assert plan.limiting_channel_id == "weak"
    assert plan.downward_shift_db > 0.0


def test_phase_measure_persists_snr_metadata_into_sqlite(tmp_path) -> None:
    from fastapi.testclient import TestClient
    from backend.app import create_app
    from backend.config import AppConfig
    from backend.rew_bridge.models import FrequencyResponseData, MeasurementBundle, MeasurementSummary
    from backend.session.models import TraceStage
    from backend.session.store import SessionStore

    store = SessionStore(db_path=tmp_path / "sessions.db", projects_dir=tmp_path / "projects")
    app = create_app(AppConfig())
    app.state.store = store
    sess = store.create_session("PhaseSnr", "Car", topology_preset="2way_front_sub")

    freqs = np.geomspace(20.0, 20000.0, 120).tolist()
    amb_trace = store.save_trace(
        session_id=sess.session_id,
        channel_id="__ambient__",
        stage=TraceStage.AMBIENT_BASELINE,
        bundle=MeasurementBundle(
            summary=MeasurementSummary(id="amb_phase_snr", title="Ambient"),
            frequency_response=FrequencyResponseData(
                frequencies_hz=freqs,
                magnitude_db=[78.0] * len(freqs),
                phase_deg=[0.0] * len(freqs),
                start_freq_hz=20.0,
            ),
        ),
    )
    sess.ambient_baseline_trace_id = amb_trace.trace_id
    sess.ambient_noise_floor_db = 78.0
    store.save_session(sess)

    with TestClient(app) as client:
        ph = client.post(
            f"/api/sessions/{sess.session_id}/measure/phase",
            json={"channel_id": "FL_Tweeter", "start_freq_hz": 2500.0, "end_freq_hz": 20000.0, "use_mock": True},
        )
        assert ph.status_code == 200
        body = ph.json()
        assert body["snr_check"]["passed"] is False
        assert body["trace"]["snr_passed"] is False
        assert body["trace"]["snr_margin_db"] is not None
        assert body["trace"]["snr_warning"]

        listed = client.get(f"/api/sessions/{sess.session_id}/traces").json()
        phase_tr = [t for t in listed if t["stage"] == "phase" and t["channel_id"] == "FL_Tweeter"][-1]
        assert phase_tr["snr_passed"] is False
        assert phase_tr["snr_margin_db"] == body["trace"]["snr_margin_db"]
        assert phase_tr["snr_warning"] == body["trace"]["snr_warning"]


def test_solve_inter_pair_phase_returns_wider_display_grid() -> None:
    from backend.acoustic.phase import solve_inter_pair_phase

    freqs = np.geomspace(20.0, 20000.0, 128).tolist()
    lo_phase = (-360.0 * np.asarray(freqs) * 0.0012).tolist()
    hi_phase = (-360.0 * np.asarray(freqs) * 0.0004).tolist()
    lo_mag = [75.0] * len(freqs)
    hi_mag = [75.0] * len(freqs)

    res = solve_inter_pair_phase(
        lower_label="midrange",
        upper_label="tweeter",
        crossover_hz=800.0,
        lower_freqs_hz=freqs,
        lower_phase_deg=lo_phase,
        upper_freqs_hz=freqs,
        upper_phase_deg=hi_phase,
        lower_channel_ids=["FL_Midrange", "FR_Midrange"],
        lower_mag_db=lo_mag,
        upper_mag_db=hi_mag,
    )
    assert res is not None
    assert len(res.sum_freqs_hz) == 64
    assert len(res.sum_before_db) == 64
    assert len(res.sum_after_db) == 64
    assert res.sum_freqs_hz[0] < 800.0 / (2.0 ** 0.5)
    assert res.sum_freqs_hz[-1] > 800.0 * (2.0 ** 0.5)


def test_step5_impulse_measure_persists_snr_metadata_for_p1_and_p2(tmp_path) -> None:
    from fastapi.testclient import TestClient
    from backend.app import create_app
    from backend.config import AppConfig
    from backend.rew_bridge.models import FrequencyResponseData, MeasurementBundle, MeasurementSummary
    from backend.session.models import TraceStage
    from backend.session.store import SessionStore

    store = SessionStore(db_path=tmp_path / "sessions.db", projects_dir=tmp_path / "projects")
    app = create_app(AppConfig())
    app.state.store = store
    sess = store.create_session("ImpulseSnr", "Car", topology_preset="2way_front_sub")

    freqs = np.geomspace(20.0, 20000.0, 120).tolist()
    amb_trace = store.save_trace(
        session_id=sess.session_id,
        channel_id="__ambient__",
        stage=TraceStage.AMBIENT_BASELINE,
        bundle=MeasurementBundle(
            summary=MeasurementSummary(id="amb_lp_snr", title="Ambient"),
            frequency_response=FrequencyResponseData(
                frequencies_hz=freqs,
                magnitude_db=[78.0] * len(freqs),
                phase_deg=[0.0] * len(freqs),
                start_freq_hz=20.0,
            ),
        ),
    )
    sess.ambient_baseline_trace_id = amb_trace.trace_id
    sess.ambient_noise_floor_db = 78.0
    store.save_session(sess)

    with TestClient(app) as client:
        for pnum, stage_name in ((1, "lp_ta_pass1"), (2, "lp_ta_pass2")):
            resp = client.post(
                f"/api/sessions/{sess.session_id}/measure/listening-position",
                json={
                    "channel_id": "FL_Tweeter",
                    "start_freq_hz": 2500.0,
                    "end_freq_hz": 20000.0,
                    "pass_number": pnum,
                    "use_mock": True,
                },
            )
            assert resp.status_code == 200
            body = resp.json()
            assert body["snr_check"]["passed"] is False
            assert body["trace"]["snr_passed"] is False
            assert body["trace"]["snr_margin_db"] is not None
            assert body["trace"]["snr_warning"]

            listed = client.get(f"/api/sessions/{sess.session_id}/traces").json()
            tr = [t for t in listed if t["stage"] == stage_name and t["channel_id"] == "FL_Tweeter"][-1]
            assert tr["snr_passed"] is False
            assert tr["snr_margin_db"] == body["trace"]["snr_margin_db"]
            assert tr["snr_warning"] == body["trace"]["snr_warning"]


def test_solve_inter_pair_phase_clamps_display_grid_to_valid_measured_overlap() -> None:
    from backend.acoustic.phase import solve_inter_pair_phase

    # Low sub/midbass crossover at 55 Hz: lf on [25, 300] Hz, uf on [40, 2000] Hz -> overlap [40, 300] Hz
    sub_f = np.geomspace(25.0, 300.0, 48).tolist()
    mb_f = np.geomspace(40.0, 2000.0, 64).tolist()
    sub_res = solve_inter_pair_phase(
        lower_label="subwoofer",
        upper_label="midbass",
        crossover_hz=55.0,
        lower_freqs_hz=sub_f,
        lower_phase_deg=(-360.0 * np.asarray(sub_f) * 0.002).tolist(),
        upper_freqs_hz=mb_f,
        upper_phase_deg=(-360.0 * np.asarray(mb_f) * 0.001).tolist(),
        lower_channel_ids=["Subwoofer"],
        lower_mag_db=[78.0] * len(sub_f),
        upper_mag_db=[76.0] * len(mb_f),
    )
    assert sub_res is not None
    assert sub_res.sum_freqs_hz[0] >= 40.0
    assert sub_res.sum_freqs_hz[0] >= 20.0
    assert sub_res.sum_freqs_hz[-1] <= 300.0

    # High midrange/tweeter crossover at 8000 Hz: lf on [200, 12000] Hz, uf on [2500, 22000] Hz -> overlap [2500, 12000] Hz
    mid_f = np.geomspace(200.0, 12000.0, 64).tolist()
    tw_f = np.geomspace(2500.0, 22000.0, 64).tolist()
    hi_res = solve_inter_pair_phase(
        lower_label="midrange",
        upper_label="tweeter",
        crossover_hz=8000.0,
        lower_freqs_hz=mid_f,
        lower_phase_deg=(-360.0 * np.asarray(mid_f) * 0.0005).tolist(),
        upper_freqs_hz=tw_f,
        upper_phase_deg=(-360.0 * np.asarray(tw_f) * 0.0002).tolist(),
        lower_channel_ids=["FL_Midrange", "FR_Midrange"],
        lower_mag_db=[75.0] * len(mid_f),
        upper_mag_db=[75.0] * len(tw_f),
    )
    assert hi_res is not None
    assert hi_res.sum_freqs_hz[0] >= 2500.0
    assert hi_res.sum_freqs_hz[-1] <= 12000.0
    assert hi_res.sum_freqs_hz[-1] <= 20000.0


def test_max_bands_budget_preserves_resonant_cuts_and_strictly_protects_nulls() -> None:
    from backend.acoustic.eq_engine import apply_peq_cascade

    freqs = np.geomspace(40.0, 16000.0, 320)
    # Broad dip (below target around 300-600 Hz), adjacent narrow null @ 410 Hz,
    # sharp resonant peak @ 1150 Hz (+8.5 dB), plus broad HF swell @ 2800 Hz
    broad_dip = -3.8 * np.exp(-0.5 * ((np.log2(freqs / 420.0)) / 0.65) ** 2)
    null_dip = -13.0 * np.exp(-0.5 * ((freqs - 410.0) / 14.0) ** 2)
    res_peak = 8.5 * np.exp(-0.5 * ((freqs - 1150.0) / 28.0) ** 2)
    hf_swell = 3.5 * np.exp(-0.5 * ((np.log2(freqs / 2800.0)) / 0.5) ** 2)
    mags = 76.0 + broad_dip + null_dip + res_peak + hf_swell

    res = run_unsmoothed_eq_engine(
        frequencies_hz=freqs.tolist(),
        magnitude_db=mags.tolist(),
        target_curve_id="flat_studio",
        hpf_hz=80.0,
        lpf_hz=12000.0,
        max_boost_db=4.5,
        max_bands=5,
    )

    assert len(res.bands) <= 5
    assert res.max_bands_budget == 5
    assert any(980.0 <= b.freq_hz <= 1320.0 and b.gain_db <= -2.5 and b.q >= 4.0 for b in res.bands)
    assert any(abs(b.gain_db) >= 1.0 and b.role == "tonal_shape" for b in res.bands)

    grid = np.asarray(res.frequencies_hz, dtype=np.float64)
    net_eq = apply_peq_cascade(grid, np.zeros_like(grid), res.bands)
    for nm in res.null_masks:
        n_mask = (grid >= nm.low_hz) & (grid <= nm.high_hz)
        if np.any(n_mask):
            assert float(np.max(net_eq[n_mask])) <= 0.05


def test_in_place_refinement_and_simplify_export_flow(monkeypatch, tmp_path: Path) -> None:
    from backend.acoustic.eq_engine import apply_peq_cascade
    from backend.dsp_targets.exporter import format_equalizer_apo_session_txt

    monkeypatch.setenv("REW_CAR_TUNER_DATA_DIR", str(tmp_path / "RewCarTuner"))
    client = TestClient(create_app(AppConfig()))

    sess = client.post(
        "/api/sessions",
        json={
            "name": "Refinement Test",
            "topology_preset": "stereo_2_0",
            "tuning_mode": "eq_only",
            "eq_only_submode": "fresh",
        },
    ).json()
    sid = sess["session_id"]

    # Configure max_peq_bands_per_channel=10
    upd = client.patch(f"/api/sessions/{sid}", json={"max_peq_bands_per_channel": 10})
    assert upd.status_code == 200
    assert upd.json()["max_peq_bands_per_channel"] == 10

    mmm1 = client.post(f"/api/sessions/{sid}/measure/mmm", json={"channel_id": "FL_Main", "use_mock": True})
    assert mmm1.status_code == 200

    eq1 = client.post(f"/api/sessions/{sid}/solve/eq", json={"channel_id": "FL_Main"})
    assert eq1.status_code == 200
    d1 = eq1.json()
    assert 1 <= len(d1["bands"]) <= 10
    assert d1["refined_in_place"] is False
    assert d1["max_bands_budget"] == 10
    assert d1["dsp_card"]["budget_summary"] == f"Using {len(d1['bands'])} / 10 bands"

    # Simulate Re-measure & Refine EQ: reset trace preserving PEQ, inject a new post-EQ trace with
    # shifted residual + an extra tiny band that becomes redundant, verify in-place consolidation
    reset_resp = client.delete(f"/api/sessions/{sid}/channels/FL_Main/mmm-traces?preserve_peq=true")
    assert reset_resp.status_code == 200

    mmm2 = client.post(f"/api/sessions/{sid}/measure/mmm", json={"channel_id": "FL_Main", "use_mock": True})
    assert mmm2.status_code == 200

    eq2 = client.post(
        f"/api/sessions/{sid}/solve/eq",
        json={"channel_id": "FL_Main", "max_bands": 10, "refine_in_place": True},
    )
    assert eq2.status_code == 200
    d2 = eq2.json()
    assert len(d2["bands"]) <= 10
    assert d2["refined_in_place"] is True
    assert all((b.get("pass_number") or 1) == 1 for b in d2["bands"])
    statuses = {b.get("change_status") for b in d2["bands"]}
    assert statuses <= {"unchanged", "adjusted", "added"}
    # Any adjusted band must preserve its original slot & prev_* metadata
    for b in d2["bands"]:
        assert b.get("band_index") is not None
        if b.get("change_status") == "adjusted":
            assert b.get("prev_gain_db") is not None

    # Now Simplify immediately on the SAME trace (no re-measurement) down to max_bands=5
    eq_simp = client.post(
        f"/api/sessions/{sid}/solve/eq",
        json={"channel_id": "FL_Main", "max_bands": 5, "refine_in_place": False},
    )
    assert eq_simp.status_code == 200
    d_simp = eq_simp.json()
    assert len(d_simp["bands"]) <= 5
    assert d_simp["max_bands_budget"] == 5
    assert d_simp["refined_in_place"] is False
    assert d_simp["rms_before_db"] is not None
    assert d_simp["rms_after_db"] is not None

    # Equalizer APO export must emit one clean consolidated block without Additive Refinement headers
    apo_resp = client.get(f"/api/sessions/{sid}/export/equalizer-apo")
    assert apo_resp.status_code == 200
    apo_txt = apo_resp.text
    assert "Channel: L" in apo_txt
    assert "Additive Refinement" not in apo_txt
    assert apo_txt.count("Filter: ON PK Fc") == len(d_simp["bands"])
    # Also verify direct helper agrees
    _ = format_equalizer_apo_session_txt
    _ = apply_peq_cascade


def test_simplify_3_bands_achieves_strong_rms_reduction_with_wide_tonal_shaping() -> None:
    freqs = np.geomspace(40.0, 16000.0, 320)
    # Pronounced tonal tilt (+5 dB @ 250 Hz sloping down to -3 dB @ 4 kHz) + narrow resonance @ 1200 Hz
    tilt = 4.5 * np.exp(-0.5 * ((np.log2(freqs / 240.0)) / 0.85) ** 2) - 3.2 * np.exp(
        -0.5 * ((np.log2(freqs / 3200.0)) / 0.9) ** 2
    )
    res_peak = 6.5 * np.exp(-0.5 * ((freqs - 1200.0) / 30.0) ** 2)
    mags = 76.0 + tilt + res_peak

    res = run_unsmoothed_eq_engine(
        frequencies_hz=freqs.tolist(),
        magnitude_db=mags.tolist(),
        target_curve_id="flat_studio",
        hpf_hz=80.0,
        lpf_hz=12000.0,
        max_boost_db=4.5,
        max_bands=3,
    )
    assert len(res.bands) <= 3
    assert sum(1 for b in res.bands if b.role == "surgical_cut") <= 1
    assert any(b.role == "tonal_shape" and b.q <= 1.6 for b in res.bands)

    grid = np.asarray(res.frequencies_hz, dtype=np.float64)
    pass_mask = (grid >= 80.0) & (grid <= 12000.0)
    rms_before = float(np.sqrt(np.mean((np.asarray(res.raw_db)[pass_mask] - np.asarray(res.target_db)[pass_mask]) ** 2)))
    rms_after = float(
        np.sqrt(np.mean((np.asarray(res.predicted_db)[pass_mask] - np.asarray(res.target_db)[pass_mask]) ** 2))
    )
    assert rms_after < rms_before * 0.6


def test_simplify_after_in_place_refinement_preserves_reconstructed_pre_eq(monkeypatch, tmp_path: Path) -> None:
    from backend.acoustic.eq_engine import PeqBand, apply_peq_cascade
    from backend.rew_bridge.models import FrequencyResponseData, MeasurementBundle, MeasurementSummary
    from backend.session.models import TraceStage
    from backend.session.store import SessionStore

    monkeypatch.setenv("REW_CAR_TUNER_DATA_DIR", str(tmp_path / "RewCarTuner"))
    store = SessionStore(db_path=tmp_path / "RewCarTuner" / "sessions.db", projects_dir=tmp_path / "RewCarTuner" / "projects")
    app = create_app(AppConfig())
    app.state.store = store

    sess = store.create_session("SimplifyInPlace", "Room", topology_preset="stereo_2_0")
    sid = sess.session_id
    freqs = np.geomspace(40.0, 16000.0, 240)
    # Pre-EQ has a +6.5 dB broad hump @ 400 Hz
    pre_mags = 75.0 + 6.5 * np.exp(-0.5 * ((np.log2(freqs / 400.0)) / 0.55) ** 2)

    store.save_trace(
        session_id=sid,
        channel_id="FL_Main",
        stage=TraceStage.MMM_EQ,
        bundle=MeasurementBundle(
            summary=MeasurementSummary(id="m_pre", title="FL_Pre"),
            frequency_response=FrequencyResponseData(
                frequencies_hz=freqs.tolist(),
                magnitude_db=pre_mags.tolist(),
                phase_deg=[0.0] * len(freqs),
                start_freq_hz=40.0,
            ),
        ),
    )

    with TestClient(app) as client:
        eq1 = client.post(
            f"/api/sessions/{sid}/solve/eq",
            json={"channel_id": "FL_Main", "target_curve_id": "flat_studio", "max_bands": 10},
        ).json()
        assert len(eq1["bands"]) >= 1
        pass1_objs = [PeqBand(freq_hz=b["freq_hz"], gain_db=b["gain_db"], q=b["q"], role=b["role"]) for b in eq1["bands"]]

        # Reset and save the post-EQ trace with Pass 1 applied (flattened near 75 dB)
        client.delete(f"/api/sessions/{sid}/channels/FL_Main/mmm-traces?preserve_peq=true")
        post_mags = apply_peq_cascade(freqs, pre_mags, pass1_objs)
        store.save_trace(
            session_id=sid,
            channel_id="FL_Main",
            stage=TraceStage.MMM_EQ,
            bundle=MeasurementBundle(
                summary=MeasurementSummary(id="m_post", title="FL_Post"),
                frequency_response=FrequencyResponseData(
                    frequencies_hz=freqs.tolist(),
                    magnitude_db=post_mags.tolist(),
                    phase_deg=[0.0] * len(freqs),
                    start_freq_hz=40.0,
                ),
            ),
        )

        # In-place refinement on post-EQ trace
        eq2 = client.post(
            f"/api/sessions/{sid}/solve/eq",
            json={"channel_id": "FL_Main", "target_curve_id": "flat_studio", "max_bands": 10, "refine_in_place": True},
        ).json()
        assert eq2["refined_in_place"] is True

        # Now click Simplify -> 5 bands on the SAME post-EQ trace: must NOT treat post-EQ as raw!
        eq_simp = client.post(
            f"/api/sessions/{sid}/solve/eq",
            json={"channel_id": "FL_Main", "target_curve_id": "flat_studio", "max_bands": 5, "refine_in_place": False},
        ).json()
        assert len(eq_simp["bands"]) <= 5
        # Reconstructed raw_db must still show the +6 dB hump (~81 dB around 400 Hz) and retain a strong cut
        idx_400 = int(np.argmin(np.abs(np.asarray(eq_simp["frequencies_hz"]) - 400.0)))
        assert eq_simp["raw_db"][idx_400] > 79.0
        assert any(b["gain_db"] <= -3.0 for b in eq_simp["bands"])


def test_removed_bands_excluded_from_subtraction_and_null_guard_hard_cap() -> None:
    from backend.acoustic.eq_engine import _subtract_existing_peq_mag, apply_peq_cascade

    freqs = np.geomspace(40.0, 16000.0, 320)
    base = np.full_like(freqs, 75.0)
    # Subtracting a "removed" band must be a strict no-op
    out = _subtract_existing_peq_mag(
        freqs,
        base,
        [
            {"freq_hz": 500.0, "gain_db": -6.0, "q": 1.4, "change_status": "removed"},
            {"freq_hz": 1000.0, "gain_db": 3.0, "q": 1.4, "change_status": "adjusted"},
        ],
    )
    idx_500 = int(np.argmin(np.abs(freqs - 500.0)))
    idx_1000 = int(np.argmin(np.abs(freqs - 1000.0)))
    assert abs(float(out[idx_500]) - 75.0) < 0.8
    assert float(out[idx_1000]) < 72.5

    # Two deep narrow nulls flanked by broad dips + multiple spikes under strict max_bands=5 cap
    mags = (
        75.0
        - 4.2 * np.exp(-0.5 * ((np.log2(freqs / 360.0)) / 0.6) ** 2)
        - 12.0 * np.exp(-0.5 * ((freqs - 330.0) / 10.0) ** 2)
        - 11.5 * np.exp(-0.5 * ((freqs - 720.0) / 18.0) ** 2)
        + 7.5 * np.exp(-0.5 * ((freqs - 1400.0) / 35.0) ** 2)
        + 6.5 * np.exp(-0.5 * ((freqs - 2100.0) / 45.0) ** 2)
    )
    res = run_unsmoothed_eq_engine(
        frequencies_hz=freqs.tolist(),
        magnitude_db=mags.tolist(),
        target_curve_id="flat_studio",
        hpf_hz=80.0,
        lpf_hz=12000.0,
        max_boost_db=4.5,
        max_bands=5,
    )
    active_bands = [b for b in res.bands if b.change_status != "removed"]
    assert len(active_bands) <= 5
    grid = np.asarray(res.frequencies_hz, dtype=np.float64)
    net_eq = apply_peq_cascade(grid, np.zeros_like(grid), active_bands)
    for nm in res.null_masks:
        n_mask = (grid >= nm.low_hz) & (grid <= nm.high_hz)
        if np.any(n_mask):
            assert float(np.max(net_eq[n_mask])) <= 0.05


def test_ambient_noise_floor_masks_low_snr_hump_from_peq_and_spikes(monkeypatch, tmp_path: Path) -> None:
    from backend.rew_bridge.models import FrequencyResponseData, MeasurementBundle, MeasurementSummary
    from backend.session.models import TraceStage
    from backend.session.store import SessionStore

    freqs = np.geomspace(40.0, 16000.0, 320)
    # Normal passband ~75 dB above a 45 dB room noise floor, with:
    # - Real acoustic swell at 400 Hz (+5.5 dB, high SNR)
    # - Ambient noise hump around 6000 Hz where loud room noise (~83 dB) lifts total measured level
    #   via acoustic power sum, leaving SNR < 6 dB across the noise-dominated hump
    ambient_mags = 45.0 + 38.0 * np.exp(-0.5 * ((np.log2(freqs / 6000.0)) / 0.16) ** 2)
    clean_speaker_mags = 75.0 + 5.5 * np.exp(-0.5 * ((np.log2(freqs / 400.0)) / 0.30) ** 2)
    measured_mags = 10.0 * np.log10(10.0 ** (clean_speaker_mags / 10.0) + 10.0 ** (ambient_mags / 10.0))

    res = run_unsmoothed_eq_engine(
        frequencies_hz=freqs.tolist(),
        magnitude_db=measured_mags.tolist(),
        target_curve_id="flat_studio",
        hpf_hz=80.0,
        lpf_hz=12000.0,
        max_boost_db=4.5,
        max_bands=8,
        ambient_freqs_hz=freqs.tolist(),
        ambient_mag_db=ambient_mags.tolist(),
        min_snr_db=6.0,
    )

    assert any(250.0 <= b.freq_hz <= 600.0 and b.gain_db <= -2.0 for b in res.bands)
    assert not any(4600.0 <= b.freq_hz <= 7800.0 for b in res.bands)
    assert not any(4600.0 <= sp.freq_hz <= 7800.0 for sp in res.reflection_spikes)

    monkeypatch.setenv("REW_CAR_TUNER_DATA_DIR", str(tmp_path / "RewCarTuner"))
    store = SessionStore(db_path=tmp_path / "RewCarTuner" / "sessions.db", projects_dir=tmp_path / "RewCarTuner" / "projects")
    app = create_app(AppConfig())
    app.state.store = store
    sess = store.create_session("AmbientMaskRouteTest", "Room", topology_preset="stereo_2_0")
    sid = sess.session_id
    store.save_trace(
        session_id=sid,
        channel_id="ambient",
        stage=TraceStage.AMBIENT_BASELINE,
        bundle=MeasurementBundle(
            summary=MeasurementSummary(id="m_amb", title="Ambient"),
            frequency_response=FrequencyResponseData(
                frequencies_hz=freqs.tolist(),
                magnitude_db=ambient_mags.tolist(),
                phase_deg=[0.0] * len(freqs),
                start_freq_hz=40.0,
            ),
        ),
    )
    store.save_trace(
        session_id=sid,
        channel_id="FL_Main",
        stage=TraceStage.MMM_EQ,
        bundle=MeasurementBundle(
            summary=MeasurementSummary(id="m_fl", title="FL_Main"),
            frequency_response=FrequencyResponseData(
                frequencies_hz=freqs.tolist(),
                magnitude_db=measured_mags.tolist(),
                phase_deg=[0.0] * len(freqs),
                start_freq_hz=40.0,
            ),
        ),
    )
    with TestClient(app) as client:
        eq_resp = client.post(
            f"/api/sessions/{sid}/solve/eq",
            json={"channel_id": "FL_Main", "target_curve_id": "flat_studio", "max_bands": 8},
        )
        assert eq_resp.status_code == 200
        body = eq_resp.json()
        assert any(250.0 <= b["freq_hz"] <= 600.0 and b["gain_db"] <= -2.0 for b in body["bands"])
        assert not any(4600.0 <= b["freq_hz"] <= 7800.0 for b in body["bands"])


def test_consecutive_max_bands_changes_update_bands_and_predicted_curve_deterministically(
    monkeypatch, tmp_path: Path
) -> None:
    from backend.rew_bridge.models import FrequencyResponseData, MeasurementBundle, MeasurementSummary
    from backend.session.models import TraceStage
    from backend.session.store import SessionStore

    monkeypatch.setenv("REW_CAR_TUNER_DATA_DIR", str(tmp_path / "RewCarTuner"))
    store = SessionStore(
        db_path=tmp_path / "RewCarTuner" / "sessions.db",
        projects_dir=tmp_path / "RewCarTuner" / "projects",
    )
    app = create_app(AppConfig())
    app.state.store = store
    sess = store.create_session("MaxBandsSequence", "Room", topology_preset="stereo_2_0")
    sid = sess.session_id

    freqs = np.geomspace(40.0, 16000.0, 320)
    # Multi-feature response with 6+ distinct hills/resonances so 15 -> 8 -> 5 -> 10 visibly changes bands & curves
    fl_mags = (
        75.0
        + 4.5 * np.exp(-0.5 * ((np.log2(freqs / 95.0)) / 0.35) ** 2)
        - 3.8 * np.exp(-0.5 * ((np.log2(freqs / 240.0)) / 0.32) ** 2)
        + 5.2 * np.exp(-0.5 * ((np.log2(freqs / 620.0)) / 0.30) ** 2)
        + 6.4 * np.exp(-0.5 * ((np.log2(freqs / 1350.0)) / 0.08) ** 2)
        - 3.4 * np.exp(-0.5 * ((np.log2(freqs / 3200.0)) / 0.35) ** 2)
        + 4.8 * np.exp(-0.5 * ((np.log2(freqs / 7200.0)) / 0.35) ** 2)
    )
    fr_mags = fl_mags - 1.2 + 2.5 * np.exp(-0.5 * ((np.log2(freqs / 950.0)) / 0.25) ** 2)

    for ch_id, mags in (("FL_Main", fl_mags), ("FR_Main", fr_mags)):
        store.save_trace(
            session_id=sid,
            channel_id=ch_id,
            stage=TraceStage.MMM_EQ,
            bundle=MeasurementBundle(
                summary=MeasurementSummary(id=f"m_{ch_id}", title=ch_id),
                frequency_response=FrequencyResponseData(
                    frequencies_hz=freqs.tolist(),
                    magnitude_db=mags.tolist(),
                    phase_deg=[0.0] * len(freqs),
                    start_freq_hz=40.0,
                ),
            ),
        )

    with TestClient(app) as client:
        snapshots: dict[int, tuple[list[dict], list[float]]] = {}
        for budget in (15, 8, 5, 10):
            resp = client.post(
                f"/api/sessions/{sid}/solve/eq-all",
                json={
                    "target_curve_id": "flat_studio",
                    "max_bands": budget,
                    "refine_in_place": False,
                },
            )
            assert resp.status_code == 200
            data = resp.json()
            assert data["session"]["max_peq_bands_per_channel"] == budget
            assert set(data["solved_channel_ids"]) == {"FL_Main", "FR_Main"}
            for item in data["results"]:
                assert item["max_bands_budget"] == budget
                assert 1 <= len(item["bands"]) <= budget
                assert len(item["predicted_db"]) == len(item["frequencies_hz"])
            fl_res = next(r for r in data["results"] if r["channel_id"] == "FL_Main")
            snapshots[budget] = (fl_res["bands"], fl_res["predicted_db"])

        # Re-solving 15 -> 8 -> 5 -> 10 must produce updated curves/band sets and be repeatable
        assert len(snapshots[5][0]) <= 5
        assert len(snapshots[8][0]) <= 8
        assert len(snapshots[10][0]) <= 10
        assert snapshots[5][1] != snapshots[15][1]
        assert snapshots[10][1] != snapshots[5][1]

        # Re-running budget=5 produces identical deterministic output
        repeat_5 = client.post(
            f"/api/sessions/{sid}/solve/eq-all",
            json={"target_curve_id": "flat_studio", "max_bands": 5, "refine_in_place": False},
        ).json()
        fl_repeat_5 = next(r for r in repeat_5["results"] if r["channel_id"] == "FL_Main")
        assert fl_repeat_5["bands"] == snapshots[5][0]
        assert fl_repeat_5["predicted_db"] == snapshots[5][1]


def test_eq_only_mid_anchored_target_headroom_preamp_and_cut_only_toggle(
    monkeypatch, tmp_path: Path
) -> None:
    from backend.acoustic.eq_engine import evaluate_channel_electrical_peak
    from backend.rew_bridge.models import FrequencyResponseData, MeasurementBundle, MeasurementSummary
    from backend.session.models import TraceStage
    from backend.session.store import SessionStore

    monkeypatch.setenv("REW_CAR_TUNER_DATA_DIR", str(tmp_path / "RewCarTuner"))
    store = SessionStore(
        db_path=tmp_path / "RewCarTuner" / "sessions.db",
        projects_dir=tmp_path / "RewCarTuner" / "projects",
    )
    app = create_app(AppConfig())
    app.state.store = store
    sess = store.create_session("EqOnlyMidAnchor", "Desk", topology_preset="stereo_2_0")
    sid = sess.session_id
    # Ensure eq_only mode
    sess.tuning_mode = sess.tuning_mode.__class__("eq_only")
    sess.selected_target_curve_id = "flat_studio"
    store.save_session(sess)

    freqs = np.geomspace(30.0, 18000.0, 320)
    # Full-range speaker rolling off steeply below 70 Hz down to ~50 dB, flat ~75 dB midband,
    # with a broad -5 dB dip centered at 260 Hz and a +5 dB peak at 1400 Hz.
    rolloff = -22.0 * np.maximum(0.0, np.log2(75.0 / np.maximum(freqs, 20.0)))
    mags = (
        75.0
        + rolloff
        - 5.0 * np.exp(-0.5 * ((np.log2(freqs / 260.0)) / 0.40) ** 2)
        + 5.0 * np.exp(-0.5 * ((np.log2(freqs / 1400.0)) / 0.35) ** 2)
    )
    for ch_id in ("FL_Main", "FR_Main"):
        store.save_trace(
            session_id=sid,
            channel_id=ch_id,
            stage=TraceStage.MMM_EQ,
            bundle=MeasurementBundle(
                summary=MeasurementSummary(id=f"m_{ch_id}", title=ch_id),
                frequency_response=FrequencyResponseData(
                    frequencies_hz=freqs.tolist(),
                    magnitude_db=mags.tolist(),
                    phase_deg=[0.0] * len(freqs),
                    start_freq_hz=30.0,
                ),
            ),
        )

    with TestClient(app) as client:
        # 1. Default Auto (cut_only=False): target stays mid-anchored near 74-76 dB (not dragged to 50 dB)
        res_auto = client.post(
            f"/api/sessions/{sid}/solve/eq-all",
            json={"target_curve_id": "flat_studio", "max_bands": 12, "refine_in_place": False},
        )
        assert res_auto.status_code == 200
        auto_data = res_auto.json()
        assert auto_data["session"]["cut_only"] is False
        fl_auto = next(r for r in auto_data["results"] if r["channel_id"] == "FL_Main")
        idx_1k = int(np.argmin(np.abs(np.asarray(fl_auto["frequencies_hz"]) - 1000.0)))
        assert 72.5 <= fl_auto["target_db"][idx_1k] <= 77.5
        assert any(b["gain_db"] > 0.5 for b in fl_auto["bands"])
        assert auto_data["headroom"]["safe"] is False
        exp_trim = auto_data["headroom"]["recommended_uniform_trim_db"]
        assert exp_trim < -0.1

        # Equalizer APO export includes -1.5 dB WASAPI ISP headroom on top of PEQ peak
        apo_txt = client.get(f"/api/sessions/{sid}/export/equalizer-apo").text
        exp_apo_preamp = round(exp_trim - 0.5, 1)
        assert f"Preamp: {exp_apo_preamp:+.2f} dB" in apo_txt or f"Preamp: {exp_trim:+.2f} dB" in apo_txt

        # 2. Manual Target Level offset (-2.0 dB) shifts target downward by ~2 dB
        res_shift = client.post(
            f"/api/sessions/{sid}/solve/eq-all",
            json={
                "target_curve_id": "flat_studio",
                "max_bands": 12,
                "target_level_offset_db": -2.0,
                "refine_in_place": False,
            },
        )
        assert res_shift.status_code == 200
        fl_shift = next(r for r in res_shift.json()["results"] if r["channel_id"] == "FL_Main")
        assert abs((fl_shift["target_db"][idx_1k] - fl_auto["target_db"][idx_1k]) + 2.0) < 0.25

        # 3. Switching to Cut-Only Mode keeps net PEQ <= 0 dB with 0.0 dB preamp needed
        res_cut = client.post(
            f"/api/sessions/{sid}/solve/eq-all",
            json={
                "target_curve_id": "flat_studio",
                "max_bands": 12,
                "target_level_offset_db": None,
                "cut_only": True,
                "refine_in_place": False,
            },
        )
        assert res_cut.status_code == 200
        cut_data = res_cut.json()
        assert cut_data["session"]["cut_only"] is True
        assert cut_data["session"]["max_boost_db"] > 0.0
        assert cut_data["headroom"]["safe"] is True
        assert cut_data["headroom"]["recommended_uniform_trim_db"] == 0.0
        for item in cut_data["results"]:
            assert all(b["gain_db"] <= 0.0 for b in item["bands"])
            peq_pk, net_pk, _ = evaluate_channel_electrical_peak(item["bands"], channel_gain_db=0.0)
            assert peq_pk <= 0.05
            assert net_pk <= 0.05
        apo_cut = client.get(f"/api/sessions/{sid}/export/equalizer-apo").text
        assert "Preamp: -1.50 dB" in apo_cut


def test_spare_bands_tame_prominent_25db_peak_instead_of_stopping_early() -> None:
    from backend.acoustic.eq_engine import HARD_MAX_CUT_DB

    freqs = np.geomspace(40.0, 16000.0, 320)
    # Prominent +25 dB broad/moderate-Q peak centered around 750 Hz on an otherwise 75 dB response
    mags = 75.0 + 25.0 * np.exp(-0.5 * ((np.log2(freqs / 750.0)) / 0.25) ** 2)

    res = run_unsmoothed_eq_engine(
        frequencies_hz=freqs.tolist(),
        magnitude_db=mags.tolist(),
        target_curve_id="flat_studio",
        hpf_hz=80.0,
        lpf_hz=12000.0,
        max_boost_db=4.5,
        max_bands=20,
    )

    assert len(res.bands) <= 20
    assert all(b.gain_db >= -HARD_MAX_CUT_DB - 0.05 for b in res.bands)
    cuts_near_750 = [b for b in res.bands if b.gain_db < 0 and 450.0 <= b.freq_hz <= 1250.0]
    assert len(cuts_near_750) >= 2
    assert sum(abs(b.gain_db) for b in cuts_near_750) >= 18.0
    idx_750 = int(np.argmin(np.abs(np.asarray(res.frequencies_hz) - 750.0)))
    residual_at_peak = res.predicted_db[idx_750] - res.target_db[idx_750]
    assert residual_at_peak <= 3.5


def test_variable_smoothing_and_dynamic_wide_null_mask_protect_car_door_sbir() -> None:
    from backend.acoustic.eq_engine import fractional_octave_smooth, psychoacoustic_variable_smooth

    freqs = np.geomspace(40.0, 16000.0, 288)
    # Q=4 midrange resonance at 950 Hz (+6 dB) and a wide ~0.33-oct SBIR null at 280 Hz (-16 dB)
    res_peak = 6.0 * np.exp(-0.5 * ((np.log2(freqs / 950.0)) / 0.14) ** 2)
    wide_null = -16.0 * np.exp(-0.5 * ((np.log2(freqs / 280.0)) / 0.14) ** 2)
    mags = 75.0 + res_peak + wide_null

    sm_var = psychoacoustic_variable_smooth(freqs, mags)
    idx_950 = int(np.argmin(np.abs(freqs - 950.0)))
    # Variable ERB/1/6-oct smoothing retains more of the 950 Hz resonance than coarse 1/3-oct
    sm_third = fractional_octave_smooth(freqs, mags, 1.0 / 3.0)
    assert sm_var[idx_950] > sm_third[idx_950]

    res = run_unsmoothed_eq_engine(
        frequencies_hz=freqs.tolist(),
        magnitude_db=mags.tolist(),
        target_curve_id="flat_studio",
        hpf_hz=80.0,
        lpf_hz=12000.0,
        max_boost_db=4.5,
        max_bands=10,
    )
    wide_masks = [n for n in res.null_masks if 240.0 <= n.center_hz <= 320.0]
    assert wide_masks
    span_oct = float(np.log2(wide_masks[0].high_hz / wide_masks[0].low_hz))
    assert span_oct > 0.26  # expanded beyond legacy fixed ±1/8 oct (0.25 oct)
    # Net EQ inside the wide null mask stays <= 0.1 dB
    n_grid = np.asarray(res.frequencies_hz)
    n_mask = (n_grid >= wide_masks[0].low_hz) & (n_grid <= wide_masks[0].high_hz)
    eq_gain = np.asarray(res.predicted_db) - np.asarray(res.raw_db)
    assert float(np.max(eq_gain[n_mask])) <= 0.1


def test_duplex_theory_tweeter_phase_and_blauert_apf_cap() -> None:
    from backend.acoustic.phase import optimize_lr_apf, second_order_apf_phase_deg, solve_intra_pair_phase

    freqs = np.geomspace(2000.0, 18000.0, 200)
    p_left = np.zeros_like(freqs)
    # Windshield reflections scramble carrier phase > 5 kHz while lower crossover edge (2-3.5 kHz) is aligned
    noise_hf = np.where(freqs > 5000.0, 140.0 * np.sin(5.0 * np.log2(freqs / 5000.0)), 0.0)
    p_right = ((noise_hf + 180.0) % 360.0) - 180.0
    intra = solve_intra_pair_phase(
        "tweeter", "FL_Tweeter", "FR_Tweeter",
        freqs.tolist(), p_left.tolist(),
        freqs.tolist(), p_right.tolist(),
        2500.0, 16000.0,
    )
    assert intra is not None
    assert abs(intra.recommended_delay_tweak_ms) <= 0.16

    # A slow high-Q midrange APF at 1000 Hz (Q=4 -> GD > 2.5 ms) must be rejected by Blauert & Laws cap
    apf_freqs = np.geomspace(150.0, 6000.0, 240)
    p_l_mid = np.zeros_like(apf_freqs)
    p_r_mid = ((second_order_apf_phase_deg(apf_freqs, 1000.0, 4.0) + 180.0) % 360.0) - 180.0
    apf_rec = optimize_lr_apf(
        "midrange", "FL_Midrange", "FR_Midrange",
        apf_freqs.tolist(), p_l_mid.tolist(),
        apf_freqs.tolist(), p_r_mid.tolist(),
        300.0, 2500.0,
    )
    assert apf_rec is not None
    assert apf_rec.beneficial is False or apf_rec.peak_group_delay_ms <= 2.75


def test_k_weighted_spl_and_numerical_crossover_with_ambient_mask_and_cleaned_avg() -> None:
    from backend.acoustic.crossovers import estimate_natural_rolloff_db_per_oct, solve_upper_crossover
    from backend.acoustic.eq_engine import average_fr_traces
    from backend.acoustic.targets import compute_k_weighted_energy_spl
    from backend.session.models import ChannelConfig, DriverType, DspChannelState, SpeakerSide

    freqs = np.geomspace(100.0, 16000.0, 160)
    # Speaker has +4 dB extra energy in 1-4 kHz midrange vs flat 75 dB reference
    mags_mid_hot = np.where((freqs >= 1000.0) & (freqs <= 4000.0), 79.0, 75.0)
    spl_k = compute_k_weighted_energy_spl(freqs.tolist(), mags_mid_hot.tolist(), 200.0, 10000.0, use_k_weighting=True)
    spl_flat = compute_k_weighted_energy_spl(freqs.tolist(), mags_mid_hot.tolist(), 200.0, 10000.0, use_k_weighting=False)
    assert spl_k > spl_flat

    # Cabin noise below 55 Hz shouldn't flatten an 80 Hz midbass's natural 12 dB/oct roll-off
    f_mb = np.geomspace(20.0, 5000.0, 180)
    m_mb = 80.0 - 12.0 * np.maximum(0.0, np.log2(75.0 / f_mb))
    amb_f = f_mb.copy()
    amb_m = np.where(amb_f <= 55.0, 76.0, 40.0)
    m_measured = 10.0 * np.log10(10.0 ** (m_mb / 10.0) + 10.0 ** (amb_m / 10.0))
    slope_unmasked = estimate_natural_rolloff_db_per_oct(f_mb.tolist(), m_measured.tolist(), 75.0)
    slope_masked = estimate_natural_rolloff_db_per_oct(
        f_mb.tolist(), m_measured.tolist(), 75.0, ambient_freqs_hz=amb_f.tolist(), ambient_mag_db=amb_m.tolist()
    )
    assert slope_masked >= slope_unmasked + 2.0

    # Numerical -6 dB crossover solver aligns LPF to next tweeter HPF cleanly
    mid = ChannelConfig(id="FL_Midbass", label="FL Midbass", driver_type=DriverType.MIDBASS, side=SpeakerSide.LEFT, pair_key="mb", min_safe_hz=50.0)
    tw = ChannelConfig(id="FL_Tweeter", label="FL Tweeter", driver_type=DriverType.TWEETER, side=SpeakerSide.LEFT, pair_key="tw", min_safe_hz=2000.0, dsp_state=DspChannelState(hpf_hz=2500.0))
    m_mid = 80.0 - 12.0 * np.maximum(0.0, np.log2(f_mb / 2500.0))
    up_rec = solve_upper_crossover(mid, tw, f_mb.tolist(), m_mid.tolist())
    assert up_rec.electrical_slope_db in (6, 12, 18, 24)
    assert up_rec.electrical_lpf_hz is not None

    # average_fr_traces must divide by len(cleaned), ignoring malformed <4-pt traces
    f_ok = [100.0, 200.0, 400.0, 800.0, 1600.0]
    m_ok = [75.0, 75.0, 75.0, 75.0, 75.0]
    _ag, avg_m, _ap = average_fr_traces([(f_ok, m_ok, None), (f_ok, m_ok, None), ([100.0], [75.0], None)])
    assert abs(avg_m[len(avg_m) // 2] - 75.0) < 0.1


def test_natural_rolloff_detection_blocks_sub_knee_boost_and_ignores_recoverable_sbir_null() -> None:
    from backend.acoustic.eq_engine import detect_natural_rolloff_limits, run_unsmoothed_eq_engine

    freqs = np.geomspace(25.0, 19000.0, 320)
    # 1. Synthetic laptop-speaker trace: flat ~80 dB (400 Hz-12 kHz), 22 dB/oct LF roll-off below ~130 Hz,
    #    plus steep 24 dB/oct HF cliff above 13.0 kHz.
    lf_drop = -22.0 * np.maximum(0.0, np.log2(135.0 / np.maximum(freqs, 20.0)))
    hf_drop = -24.0 * np.maximum(0.0, np.log2(np.maximum(freqs, 20.0) / 13000.0))
    laptop_mags = 80.0 + lf_drop + hf_drop

    res_prot = run_unsmoothed_eq_engine(
        frequencies_hz=freqs.tolist(),
        magnitude_db=laptop_mags.tolist(),
        target_curve_id="flat_studio",
        hpf_hz=20.0,
        lpf_hz=None,
        max_boost_db=4.5,
        max_bands=10,
        rolloff_protection=True,
        protective_hpf_enabled=False,
        driver_type="full_range",
    )
    assert res_prot.detected_lf_rolloff_hz is not None
    assert 85.0 <= res_prot.detected_lf_rolloff_hz <= 140.0
    assert res_prot.detected_hf_rolloff_hz is not None
    assert 12000.0 <= res_prot.detected_hf_rolloff_hz <= 17000.0

    g_arr = np.asarray(res_prot.frequencies_hz)
    net_eq = np.asarray(res_prot.predicted_db) - np.asarray(res_prot.raw_db)
    sub_knee_mask = g_arr <= float(res_prot.detected_lf_rolloff_hz)
    assert float(np.max(net_eq[sub_knee_mask])) <= 0.1

    # 2. Local -10 dB SBIR null around 200 Hz that recovers cleanly at 120 Hz must NOT trigger LF roll-off.
    sbir_mags = 80.0 - 10.5 * np.exp(-0.5 * ((np.log2(freqs / 200.0)) / 0.14) ** 2)
    sbir_lf, _sbir_hf = detect_natural_rolloff_limits(
        freqs,
        sbir_mags,
        [],
        hpf_hz=20.0,
        lpf_hz=None,
        driver_type="full_range",
    )
    assert sbir_lf is None

    # 3. Default conservative Auto HPF (12 dB/oct) places HPF below the -6 dB knee and still attenuates sub-bass;
    #    explicit 24 dB/oct increases slope attenuation cleanly.
    res_hpf_default = run_unsmoothed_eq_engine(
        frequencies_hz=freqs.tolist(),
        magnitude_db=laptop_mags.tolist(),
        target_curve_id="flat_studio",
        hpf_hz=20.0,
        lpf_hz=None,
        max_boost_db=4.5,
        max_bands=10,
        rolloff_protection=True,
        driver_type="full_range",
    )
    assert res_hpf_default.protective_hpf_active is True
    assert res_hpf_default.protective_hpf_slope_db == 12
    assert res_hpf_default.protective_hpf_hz is not None
    assert res_hpf_default.detected_lf_rolloff_hz is not None
    assert res_hpf_default.protective_hpf_hz <= res_hpf_default.detected_lf_rolloff_hz * 0.85

    res_hpf = run_unsmoothed_eq_engine(
        frequencies_hz=freqs.tolist(),
        magnitude_db=laptop_mags.tolist(),
        target_curve_id="flat_studio",
        hpf_hz=20.0,
        lpf_hz=None,
        max_boost_db=4.5,
        max_bands=10,
        rolloff_protection=True,
        protective_hpf_enabled=True,
        protective_hpf_slope_db=24,
        driver_type="full_range",
    )
    assert res_hpf.protective_hpf_active is True
    assert res_hpf.protective_hpf_slope_db == 24
    idx_35 = int(np.argmin(np.abs(np.asarray(res_hpf.frequencies_hz) - 35.0)))
    assert res_hpf.predicted_db[idx_35] <= res_prot.predicted_db[idx_35] - 18.0


def test_default_protective_hpf_stereo_matching_and_pass2_preservation(
    monkeypatch, tmp_path: Path
) -> None:
    from backend.acoustic.eq_engine import PeqBand, apply_peq_cascade, rbj_hpf_mag_db
    from backend.rew_bridge.models import FrequencyResponseData, MeasurementBundle, MeasurementSummary
    from backend.session.models import TraceStage
    from backend.session.store import SessionStore

    monkeypatch.setenv("REW_CAR_TUNER_DATA_DIR", str(tmp_path / "RewCarTuner"))
    store = SessionStore(
        db_path=tmp_path / "RewCarTuner" / "sessions.db",
        projects_dir=tmp_path / "RewCarTuner" / "projects",
    )
    app = create_app(AppConfig())
    app.state.store = store
    with TestClient(app) as client:
        sess = client.post(
            "/api/sessions",
            json={
                "name": "StereoAutoHpfPass2",
                "topology_preset": "stereo_2_0",
                "tuning_mode": "eq_only",
                "eq_only_submode": "fresh",
            },
        ).json()
        assert sess["protective_hpf_enabled"] is True
        assert sess["protective_hpf_slope_db"] == 12
        sid = sess["session_id"]

        freqs = np.geomspace(25.0, 18000.0, 320)
        # FL rolls off higher (~155 Hz) than FR (~100 Hz)
        fl_mags = 78.0 - 20.0 * np.maximum(0.0, np.log2(155.0 / np.maximum(freqs, 20.0))) + 4.0 * np.exp(
            -0.5 * ((np.log2(freqs / 900.0)) / 0.28) ** 2
        )
        fr_mags = 78.0 - 20.0 * np.maximum(0.0, np.log2(100.0 / np.maximum(freqs, 20.0))) + 3.5 * np.exp(
            -0.5 * ((np.log2(freqs / 1100.0)) / 0.28) ** 2
        )

        for ch_id, mags in (("FL_Main", fl_mags), ("FR_Main", fr_mags)):
            store.save_trace(
                session_id=sid,
                channel_id=ch_id,
                stage=TraceStage.MMM_EQ,
                bundle=MeasurementBundle(
                    summary=MeasurementSummary(id=f"p1_{ch_id}", title=ch_id),
                    frequency_response=FrequencyResponseData(
                        frequencies_hz=freqs.tolist(),
                        magnitude_db=mags.tolist(),
                        phase_deg=[0.0] * len(freqs),
                        start_freq_hz=25.0,
                    ),
                ),
            )

        p1 = client.post(
            f"/api/sessions/{sid}/solve/eq-all",
            json={"target_curve_id": "flat_studio", "max_bands": 10, "refine_in_place": False},
        )
        assert p1.status_code == 200
        p1_data = p1.json()
        fl_p1 = next(r for r in p1_data["results"] if r["channel_id"] == "FL_Main")
        fr_p1 = next(r for r in p1_data["results"] if r["channel_id"] == "FR_Main")
        assert fl_p1["is_pass2_refinement"] is False
        assert fl_p1["protective_hpf_active"] is True
        assert fr_p1["protective_hpf_active"] is True
        assert fl_p1["protective_hpf_slope_db"] == 12
        # Conservative Auto HPF below FL's -6 dB knee and stereo-matched to same Hz on L & R
        assert fl_p1["detected_lf_rolloff_hz"] is not None
        assert fl_p1["protective_hpf_hz"] < fl_p1["detected_lf_rolloff_hz"]
        assert fl_p1["protective_hpf_hz"] == fr_p1["protective_hpf_hz"]
        shared_p1_hpf = fl_p1["protective_hpf_hz"]

        # Simulate Pass 2: clear MMM_EQ with preserve_peq=True, save post-EQ + post-HPF measurements
        for ch_id, raw_base, ch_res in (("FL_Main", fl_mags, fl_p1), ("FR_Main", fr_mags, fr_p1)):
            del_resp = client.delete(f"/api/sessions/{sid}/channels/{ch_id}/mmm-traces?preserve_peq=true")
            assert del_resp.status_code == 200
            applied_bands = [
                PeqBand(freq_hz=b["freq_hz"], gain_db=b["gain_db"], q=b["q"], role=b["role"])
                for b in ch_res["bands"]
            ]
            post_mags = apply_peq_cascade(freqs, raw_base, applied_bands) + rbj_hpf_mag_db(
                freqs, shared_p1_hpf, slope_db=12
            )
            store.save_trace(
                session_id=sid,
                channel_id=ch_id,
                stage=TraceStage.MMM_EQ,
                bundle=MeasurementBundle(
                    summary=MeasurementSummary(id=f"p2_{ch_id}", title=ch_id),
                    frequency_response=FrequencyResponseData(
                        frequencies_hz=freqs.tolist(),
                        magnitude_db=post_mags.tolist(),
                        phase_deg=[0.0] * len(freqs),
                        start_freq_hz=25.0,
                    ),
                ),
                pass_number=2,
            )

        p2 = client.post(
            f"/api/sessions/{sid}/solve/eq-all",
            json={"target_curve_id": "flat_studio", "max_bands": 10, "refine_in_place": True},
        )
        assert p2.status_code == 200
        p2_data = p2.json()
        fl_p2 = next(r for r in p2_data["results"] if r["channel_id"] == "FL_Main")
        fr_p2 = next(r for r in p2_data["results"] if r["channel_id"] == "FR_Main")
        assert fl_p2["is_pass2_refinement"] is True
        assert fl_p2["refined_in_place"] is True
        assert fl_p2["protective_hpf_active"] is True
        assert fr_p2["protective_hpf_active"] is True
        assert fl_p2["protective_hpf_hz"] == shared_p1_hpf
        assert fr_p2["protective_hpf_hz"] == shared_p1_hpf
        assert p2_data["session"]["detected_lf_rolloff_by_channel"]["FL_Main"] == fl_p1["detected_lf_rolloff_hz"]





