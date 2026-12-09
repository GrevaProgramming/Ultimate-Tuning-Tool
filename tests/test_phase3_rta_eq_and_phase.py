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
