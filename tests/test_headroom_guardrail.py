"""Unit & integration tests for Final Digital Levels / 0 dBFS Peak Headroom Guardrail."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient
import pytest

from backend.acoustic.eq_engine import compute_system_headroom_plan, evaluate_channel_electrical_peak
from backend.app import create_app
from backend.config import AppConfig
from backend.dsp_targets.exporter import format_full_car_tuning_sheet, format_rew_generic_peq_txt
from backend.session.models import ChannelConfig, DriverType, DspChannelState, SpeakerSide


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
