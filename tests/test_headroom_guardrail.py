"""Unit & integration tests for Final Digital Levels / 0 dBFS Peak Headroom Guardrail."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient
import pytest

from backend.acoustic.eq_engine import compute_system_headroom_plan, evaluate_channel_electrical_peak
from backend.app import create_app
from backend.config import AppConfig
from backend.dsp_targets.exporter import (
    format_equalizer_apo_session_txt,
    format_equalizer_apo_txt,
    format_full_car_tuning_sheet,
    format_rew_generic_peq_txt,
)
from backend.session.models import ChannelConfig, DriverType, DspChannelState, SpeakerSide, TraceStage, TuningMode


def test_overlapping_peq_boosts_detected_and_system_plan_computes_trim() -> None:
    # Two adjacent +3.0 dB Q=1.0 filters at 80 Hz and 110 Hz sum well above +3.0 dB
    bands = [
        {"freq_hz": 80.0, "gain_db": 3.0, "q": 1.0, "role": "tonal_shape"},
        {"freq_hz": 110.0, "gain_db": 3.0, "q": 1.0, "role": "tonal_shape"},
    ]
    peq_peak, net_peak, peak_freq = evaluate_channel_electrical_peak(bands, channel_gain_db=0.0)
    assert peq_peak > 4.2
    assert net_peak == pytest.approx(peq_peak, abs=0.01)
    assert 75.0 <= peak_freq <= 120.0

    channels = [
        ChannelConfig(
            id="FL_Midbass",
            label="Front Left Midbass",
            driver_type=DriverType.MIDBASS,
            side=SpeakerSide.LEFT,
            pair_key="midbass",
            min_safe_hz=40.0,
            dsp_state=DspChannelState(gain_db=0.0),
        ),
        ChannelConfig(
            id="FR_Midbass",
            label="Front Right Midbass",
            driver_type=DriverType.MIDBASS,
            side=SpeakerSide.RIGHT,
            pair_key="midbass",
            min_safe_hz=40.0,
            dsp_state=DspChannelState(gain_db=-1.5),
        ),
    ]
    plan = compute_system_headroom_plan(channels, {"FL_Midbass": bands, "FR_Midbass": []})
    assert plan.safe is False
    assert plan.limiting_channel_id == "FL_Midbass"
    assert plan.max_net_peak_db > 4.2
    assert plan.recommended_uniform_trim_db <= -4.3


def test_headroom_api_uniform_trim_preserves_balance_and_updates_tuning_sheet(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setenv("REW_CAR_TUNER_DATA_DIR", str(tmp_path / "RewCarTuner"))
    client = TestClient(create_app(AppConfig()))
    sess = client.post("/api/sessions", json={"name": "Headroom Car", "topology_preset": "2way_front_sub"}).json()
    sid = sess["session_id"]

    # Give FL_Midbass a +1.0 dB gain trim and FR_Midbass -0.5 dB (1.5 dB L/R balance delta)
    # plus Subwoofer -2.0 dB; with zero PEQ boosts, FL_Midbass exceeds 0.0 dBFS by +1.0 dB!
    client.patch(f"/api/sessions/{sid}/channels/FL_Midbass/dsp", json={"gain_db": 1.0})
    client.patch(f"/api/sessions/{sid}/channels/FR_Midbass/dsp", json={"gain_db": -0.5})
    client.patch(f"/api/sessions/{sid}/channels/Subwoofer/dsp", json={"gain_db": -2.0})

    audit = client.get(f"/api/sessions/{sid}/headroom")
    assert audit.status_code == 200
    assert audit.json()["safe"] is False
    assert audit.json()["limiting_channel_id"] == "FL_Midbass"
    assert audit.json()["max_net_peak_db"] == pytest.approx(1.0, abs=0.05)
    assert audit.json()["recommended_uniform_trim_db"] == pytest.approx(-1.0, abs=0.05)

    # Apply uniform trim across ALL channels
    applied = client.post(f"/api/sessions/{sid}/headroom/apply-trim")
    assert applied.status_code == 200
    body = applied.json()
    assert body["applied_trim_db"] == pytest.approx(-1.0, abs=0.05)
    assert body["headroom"]["safe"] is True
    assert body["headroom"]["max_net_peak_db"] <= 0.05

    chs = {c["id"]: c["dsp_state"]["gain_db"] for c in body["session"]["channels"]}
    assert chs["FL_Midbass"] == pytest.approx(0.0, abs=0.01)
    assert chs["FR_Midbass"] == pytest.approx(-1.5, abs=0.01)
    assert chs["Subwoofer"] == pytest.approx(-3.0, abs=0.01)
    assert (chs["FL_Midbass"] - chs["FR_Midbass"]) == pytest.approx(1.5, abs=0.01)

    # Applying again is idempotent (0.0 dB change)
    again = client.post(f"/api/sessions/{sid}/headroom/apply-trim")
    assert again.status_code == 200
    assert again.json()["applied_trim_db"] == 0.0

    # Full-Car Tuning Sheet includes DIGITAL HEADROOM status
    sheet_resp = client.get(f"/api/sessions/{sid}/export/tuning-sheet")
    assert sheet_resp.status_code == 200
    assert "DIGITAL HEADROOM (0 dBFS CHECK): ZERO-CLIP SAFE" in sheet_resp.json()["content"]


def test_exporter_includes_channel_gain_and_headroom_risk_in_sheet() -> None:
    ch = ChannelConfig(
        id="Subwoofer",
        label="Subwoofer",
        driver_type=DriverType.SUBWOOFER,
        side=SpeakerSide.MONO,
        pair_key="subwoofer",
        min_safe_hz=15.0,
        dsp_state=DspChannelState(gain_db=-2.5),
    )
    txt = format_rew_generic_peq_txt(ch, [{"freq_hz": 45.0, "gain_db": -3.0, "q": 2.0}], session_name="Sub Test")
    assert "Channel Gain: -2.5 dB" in txt


def test_equalizer_apo_no_double_trim_and_eq_only_resets_stale_trim(monkeypatch, tmp_path: Path) -> None:
    import numpy as np

    from backend.rew_bridge.models import FrequencyResponseData, MeasurementBundle, MeasurementSummary
    from backend.session.store import SessionStore

    monkeypatch.setenv("REW_CAR_TUNER_DATA_DIR", str(tmp_path / "RewCarTuner"))
    store = SessionStore(
        db_path=tmp_path / "RewCarTuner" / "sessions.db",
        projects_dir=tmp_path / "RewCarTuner" / "projects",
    )
    app = create_app(AppConfig())
    app.state.store = store
    sess = store.create_session("EqOnlyTrimReset", "Desk", topology_preset="stereo_2_0")
    sid = sess.session_id
    sess.tuning_mode = TuningMode.EQ_ONLY
    sess.selected_target_curve_id = "flat_studio"
    store.save_session(sess)

    freqs = np.geomspace(30.0, 18000.0, 320)
    mags = (
        75.0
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
        # 1. Solve boost + cut EQ and apply uniform trim -> persisted channel gain_db offsets peak
        res_solve = client.post(
            f"/api/sessions/{sid}/solve/eq-all",
            json={"target_curve_id": "flat_studio", "max_bands": 12, "refine_in_place": False},
        )
        assert res_solve.status_code == 200
        pre_hr = res_solve.json()["headroom"]
        assert pre_hr["safe"] is False

        applied = client.post(f"/api/sessions/{sid}/headroom/apply-trim").json()
        expected_trim = applied["applied_trim_db"]
        assert expected_trim < -0.5
        assert applied["headroom"]["safe"] is True
        assert applied["dsp_card"]["title"] == "Manual DSP: Total Channel Output Gains (0 dBFS Safe)"
        assert all(r["setting"] == "Total Channel Gain" for r in applied["dsp_card"]["rows"])

        # Simulate persisted uniform trim check + Equalizer APO -1.5 dB ISP margin (never double-applies trim)
        reloaded = store.get_session(sid)
        assert reloaded is not None
        single_apo = format_equalizer_apo_txt(
            reloaded.channels[0],
            reloaded.peq_bands_by_channel["FL_Main"],
            session_name=reloaded.name,
        )
        combined_apo = format_equalizer_apo_session_txt(reloaded)
        # Since apply-trim included 1.0 dB car-DSP ISP margin (net_peak ~= -1.0 dB), EqAPO adds only ~-0.50 dB for -1.5 dB ISP
        expected_apo_preamp = round(expected_trim - 0.5, 1)
        assert f"Preamp: {expected_apo_preamp:+.2f} dB" in single_apo or f"Preamp: {expected_trim:+.2f} dB" in single_apo
        assert f"Preamp: {(expected_trim * 2):+.2f} dB" not in combined_apo
        assert "Preamp: -1.50 dB" in format_equalizer_apo_session_txt(
            store.create_session("CutOnlyCheck", "Desk", topology_preset="stereo_2_0")
        )

        # 2. Switching to cut_only=True in EQ Only Mode resets stale gain_db back to 0.0 dB
        # Hardware car DSP sees 0.0 dB trim required (safe=True); Equalizer APO keeps -1.50 dB ISP margin
        res_cut = client.post(
            f"/api/sessions/{sid}/solve/eq-all",
            json={
                "target_curve_id": "flat_studio",
                "max_bands": 12,
                "cut_only": True,
                "refine_in_place": False,
            },
        )
        assert res_cut.status_code == 200
        cut_body = res_cut.json()
        assert cut_body["headroom"]["safe"] is True
        assert cut_body["headroom"]["recommended_uniform_trim_db"] == 0.0
        for ch_dto in cut_body["session"]["channels"]:
            assert ch_dto["dsp_state"]["gain_db"] == pytest.approx(0.0, abs=0.01)
        assert cut_body["session"]["applied_headroom_trim_db"] == pytest.approx(0.0, abs=0.01)

        cut_apo = client.get(f"/api/sessions/{sid}/export/equalizer-apo").text
        assert "Preamp: -1.50 dB" in cut_apo


def test_normal_mode_cut_only_unwinds_uniform_trim_preserving_level_match(
    monkeypatch, tmp_path: Path
) -> None:
    import numpy as np

    from backend.rew_bridge.models import FrequencyResponseData, MeasurementBundle, MeasurementSummary
    from backend.session.store import SessionStore

    monkeypatch.setenv("REW_CAR_TUNER_DATA_DIR", str(tmp_path / "RewCarTuner"))
    store = SessionStore(
        db_path=tmp_path / "RewCarTuner" / "sessions.db",
        projects_dir=tmp_path / "RewCarTuner" / "projects",
    )
    app = create_app(AppConfig())
    app.state.store = store
    sess = store.create_session("NormalTrimUnwind", "Car", topology_preset="2way_front")
    sid = sess.session_id

    freqs = np.geomspace(40.0, 18000.0, 320)
    mags = (
        75.0
        - 5.0 * np.exp(-0.5 * ((np.log2(freqs / 400.0)) / 0.40) ** 2)
        + 4.0 * np.exp(-0.5 * ((np.log2(freqs / 2500.0)) / 0.35) ** 2)
    )
    for ch in sess.channels:
        store.save_trace(
            session_id=sid,
            channel_id=ch.id,
            stage=TraceStage.MMM_EQ,
            bundle=MeasurementBundle(
                summary=MeasurementSummary(id=f"m_{ch.id}", title=ch.id),
                frequency_response=FrequencyResponseData(
                    frequencies_hz=freqs.tolist(),
                    magnitude_db=mags.tolist(),
                    phase_deg=[0.0] * len(freqs),
                    start_freq_hz=40.0,
                ),
            ),
        )

    with TestClient(app) as client:
        # Simulate Step 4 relative level matching (FL=0.0 dB, FR=-1.5 dB)
        client.patch(f"/api/sessions/{sid}/channels/FL_Midbass/dsp", json={"gain_db": 0.0})
        client.patch(f"/api/sessions/{sid}/channels/FR_Midbass/dsp", json={"gain_db": -1.5})

        res_eq = client.post(
            f"/api/sessions/{sid}/solve/eq-all",
            json={"target_curve_id": "flat_studio", "max_bands": 10, "refine_in_place": False},
        )
        assert res_eq.status_code == 200
        applied = client.post(f"/api/sessions/{sid}/headroom/apply-trim").json()
        uniform_trim = applied["applied_trim_db"]
        assert uniform_trim < -0.5

        # Enabling cut_only=True unwinds ONLY the uniform trim, keeping FL=0.0 and FR=-1.5 dB
        res_cut = client.post(
            f"/api/sessions/{sid}/solve/eq-all",
            json={
                "target_curve_id": "flat_studio",
                "max_bands": 10,
                "cut_only": True,
                "refine_in_place": False,
            },
        )
        assert res_cut.status_code == 200
        chs = {c["id"]: c["dsp_state"]["gain_db"] for c in res_cut.json()["session"]["channels"]}
        assert chs["FL_Midbass"] == pytest.approx(0.0, abs=0.05)
        assert chs["FR_Midbass"] == pytest.approx(-1.5, abs=0.05)
        assert res_cut.json()["session"]["applied_headroom_trim_db"] == pytest.approx(0.0, abs=0.01)


def test_mode_snapshots_isolate_applied_headroom_trim_across_modes(
    monkeypatch, tmp_path: Path
) -> None:
    import numpy as np

    from backend.rew_bridge.models import FrequencyResponseData, MeasurementBundle, MeasurementSummary
    from backend.session.store import SessionStore

    monkeypatch.setenv("REW_CAR_TUNER_DATA_DIR", str(tmp_path / "RewCarTuner"))
    store = SessionStore(
        db_path=tmp_path / "RewCarTuner" / "sessions.db",
        projects_dir=tmp_path / "RewCarTuner" / "projects",
    )
    app = create_app(AppConfig())
    app.state.store = store
    sess = store.create_session("SnapshotTrimTest", "Car", topology_preset="2way_front")
    sid = sess.session_id

    freqs = np.geomspace(40.0, 18000.0, 200)
    mags = 75.0 - 4.0 * np.exp(-0.5 * ((np.log2(freqs / 400.0)) / 0.40) ** 2)
    for ch in sess.channels:
        store.save_trace(
            session_id=sid,
            channel_id=ch.id,
            stage=TraceStage.MMM_EQ,
            bundle=MeasurementBundle(
                summary=MeasurementSummary(id=f"m_{ch.id}", title=ch.id),
                frequency_response=FrequencyResponseData(
                    frequencies_hz=freqs.tolist(),
                    magnitude_db=mags.tolist(),
                    phase_deg=[0.0] * len(freqs),
                    start_freq_hz=40.0,
                ),
            ),
        )

    with TestClient(app) as client:
        client.patch(f"/api/sessions/{sid}/channels/FL_Midbass/dsp", json={"gain_db": 0.0})
        client.patch(f"/api/sessions/{sid}/channels/FR_Midbass/dsp", json={"gain_db": -1.0})
        res_eq = client.post(
            f"/api/sessions/{sid}/solve/eq-all",
            json={"target_curve_id": "flat_studio", "max_bands": 10, "refine_in_place": False},
        )
        assert res_eq.status_code == 200
        applied = client.post(f"/api/sessions/{sid}/headroom/apply-trim").json()
        trim_val = applied["applied_trim_db"]
        assert trim_val < -0.5

        # Switch Normal -> EQ Only: resets applied_headroom_trim_db cleanly without leaking Normal's trim
        to_eq = client.patch(f"/api/sessions/{sid}", json={"tuning_mode": "eq_only"}).json()
        assert to_eq["applied_headroom_trim_db"] == pytest.approx(0.0, abs=0.01)
        assert all(c["dsp_state"]["gain_db"] == pytest.approx(0.0, abs=0.01) for c in to_eq["channels"])

        # Switch EQ Only -> Normal (fresh): restores Normal's applied_headroom_trim_db and channel gains
        back_normal = client.patch(f"/api/sessions/{sid}", json={"tuning_mode": "fresh"}).json()
        assert back_normal["applied_headroom_trim_db"] == pytest.approx(trim_val, abs=0.01)
        chs = {c["id"]: c["dsp_state"]["gain_db"] for c in back_normal["channels"]}
        assert chs["FL_Midbass"] == pytest.approx(trim_val, abs=0.05)
        assert chs["FR_Midbass"] == pytest.approx(-1.0 + trim_val, abs=0.05)


def test_subwoofer_unweighted_vs_k_weighted_and_isp_uniform_trim_no_loop(
    monkeypatch, tmp_path: Path
) -> None:
    import numpy as np

    from backend.acoustic.targets import compute_k_weighted_energy_spl
    from backend.rew_bridge.models import FrequencyResponseData, MeasurementBundle, MeasurementSummary
    from backend.routes_phase2 import _compute_passband_spl
    from backend.session.store import SessionStore

    # 1. Subwoofers (30-75 Hz) must not suffer 38 Hz K-weighting HPF attenuation in Step 4 level match
    f_sub = np.geomspace(20.0, 200.0, 80).tolist()
    m_sub = [80.0] * len(f_sub)
    sub_ch = ChannelConfig(
        id="Subwoofer",
        label="Subwoofer",
        driver_type=DriverType.SUBWOOFER,
        side=SpeakerSide.MONO,
        pair_key="subwoofer",
        min_safe_hz=15.0,
    )
    assert compute_k_weighted_energy_spl(f_sub, m_sub, 30.0, 75.0, use_k_weighting=False) == pytest.approx(80.0, abs=0.05)
    assert compute_k_weighted_energy_spl(f_sub, m_sub, 30.0, 75.0, use_k_weighting=True) == pytest.approx(80.0, abs=0.05)
    assert _compute_passband_spl(f_sub, m_sub, sub_ch) == pytest.approx(80.0, abs=0.05)

    # Non-flat 30-75 Hz sub slope (dropping above 50 Hz) should stay unbiased vs K-weight tilt
    m_tilted = [82.0 if f <= 45.0 else 76.0 for f in f_sub]
    assert compute_k_weighted_energy_spl(f_sub, m_tilted, 30.0, 75.0, use_k_weighting=False) > compute_k_weighted_energy_spl(
        f_sub, m_tilted, 30.0, 75.0, use_k_weighting=True
    )

    # 2. One-click Apply Uniform Trim includes 1.0 dB ISP margin on boost+cut and lands cleanly at safe=True (no loop)
    monkeypatch.setenv("REW_CAR_TUNER_DATA_DIR", str(tmp_path / "RewCarTuner"))
    store = SessionStore(
        db_path=tmp_path / "RewCarTuner" / "sessions.db",
        projects_dir=tmp_path / "RewCarTuner" / "projects",
    )
    app = create_app(AppConfig())
    app.state.store = store
    sess = store.create_session("IspTrimNoLoop", "Car", topology_preset="stereo_2_0")
    sid = sess.session_id

    freqs = np.geomspace(30.0, 18000.0, 240)
    mags = 75.0 - 5.0 * np.exp(-0.5 * ((np.log2(freqs / 280.0)) / 0.40) ** 2)
    for ch in sess.channels:
        store.save_trace(
            session_id=sid,
            channel_id=ch.id,
            stage=TraceStage.MMM_EQ,
            bundle=MeasurementBundle(
                summary=MeasurementSummary(id=f"m_{ch.id}", title=ch.id),
                frequency_response=FrequencyResponseData(
                    frequencies_hz=freqs.tolist(),
                    magnitude_db=mags.tolist(),
                    phase_deg=[0.0] * len(freqs),
                    start_freq_hz=30.0,
                ),
            ),
        )

    with TestClient(app) as client:
        res_eq = client.post(
            f"/api/sessions/{sid}/solve/eq-all",
            json={"target_curve_id": "flat_studio", "max_bands": 10, "refine_in_place": False},
        )
        assert res_eq.status_code == 200
        hr_before = res_eq.json()["headroom"]
        assert hr_before["safe"] is False
        assert hr_before["recommended_uniform_trim_db"] <= -(hr_before["max_net_peak_db"] + 0.9)

        applied = client.post(f"/api/sessions/{sid}/headroom/apply-trim").json()
        assert applied["headroom"]["safe"] is True
        assert applied["headroom"]["max_net_peak_db"] <= -0.9
        assert applied["headroom"]["recommended_uniform_trim_db"] == 0.0

        # Re-audit and repeat apply-trim: remains safe=True with 0.0 dB incremental trim (no trim loop)
        reaudit = client.get(f"/api/sessions/{sid}/headroom").json()
        assert reaudit["safe"] is True
        assert reaudit["recommended_uniform_trim_db"] == 0.0
        second_apply = client.post(f"/api/sessions/{sid}/headroom/apply-trim").json()
        assert second_apply["applied_trim_db"] == 0.0
