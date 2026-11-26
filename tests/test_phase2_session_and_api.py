"""Integration tests for Phase 2 session store, REST routes (Steps 0-5), and built SPA serving."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient
import pytest

from backend.app import create_app
from backend.config import AppConfig
from backend.paths import get_frontend_dist_dir


def test_phase2_end_to_end_steps_0_to_5_and_persistence(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setenv("REW_CAR_TUNER_DATA_DIR", str(tmp_path / "RewCarTuner"))
    app = create_app(AppConfig())
    client = TestClient(app)

    # Create session
    sess_resp = client.post(
        "/api/sessions",
        json={"name": "2024 Civic Si", "vehicle": "Honda Civic", "topology_preset": "2way_front_sub"},
    )
    assert sess_resp.status_code == 200
    session_id = sess_resp.json()["session_id"]
    assert (tmp_path / "RewCarTuner" / "sessions.db").is_file()

    # Step 0: Gain staging
    gs_resp = client.patch(
        f"/api/sessions/{session_id}/gain-staging",
        json={
            "head_unit_method": "three_quarter_rule",
            "head_unit_max_clean_volume": "28/40",
            "head_unit_verified": True,
            "dsp_verified": True,
            "amp_method": "clip_light",
            "amps_verified": True,
            "notes": "Clean headroom verified",
        },
    )
    assert gs_resp.status_code == 200
    assert 0 in gs_resp.json()["completed_steps"]

    # Step 1: Calibration & Topology
    cal_resp = client.post(
        f"/api/sessions/{session_id}/calibration",
        json={"filename": "umik.cal", "content": "20 0.0\n1000 0.2\n20000 -0.5\n"},
    )
    assert cal_resp.status_code == 200
    assert cal_resp.json()["point_count"] == 3

    topo_resp = client.patch(
        f"/api/sessions/{session_id}/topology",
        json={"topology_preset": "2way_front_sub", "dsp_mode": "manual"},
    )
    assert topo_resp.status_code == 200
    assert len(topo_resp.json()["channels"]) == 5

    # Step 2A: Ambient noise floor baseline + Band-limited Raw MMM with SNR check
    amb_resp = client.post(
        f"/api/sessions/{session_id}/measure/ambient",
        json={"duration_s": 1.0, "averages": 16, "use_mock": True},
    )
    assert amb_resp.status_code == 200
    assert amb_resp.json()["trace"]["stage"] == "ambient_baseline"

    # Step 2B: Safety violation blocks tweeter pink noise < 600 Hz
    bad_sweep = client.post(
        f"/api/sessions/{session_id}/measure/raw",
        json={
            "channel_id": "FL_Tweeter",
            "start_freq_hz": 300.0,
            "end_freq_hz": 20000.0,
            "use_mock": True,
        },
    )
    assert bad_sweep.status_code == 422

    # Valid raw MMM capture with SNR comparison
    raw_mb = client.post(
        f"/api/sessions/{session_id}/measure/raw",
        json={
            "channel_id": "FL_Midbass",
            "highpass_hz": 40.0,
            "averages": 30,
            "use_mock": True,
        },
    )
    assert raw_mb.status_code == 200
    assert raw_mb.json()["trace"]["label"] == "FL_Midbass_Raw_Pass1"
    assert raw_mb.json()["snr_check"]["baseline_available"] is True
    assert raw_mb.json()["snr_check"]["passed"] is True

    # Step 3: Automatic mic-clip rejection + persistent conservative backoff, then clean recapture
    clipped_nf = client.post(
        f"/api/sessions/{session_id}/measure/nearfield",
        json={
            "channel_id": "FL_Midbass",
            "start_freq_hz": 40.0,
            "end_freq_hz": 20000.0,
            "level_dbfs": -10.0,
            "use_mock": True,
            "simulate_clip": True,
        },
    )
    assert clipped_nf.status_code == 200
    assert clipped_nf.json()["saved"] is False
    assert clipped_nf.json()["trace"] is None
    assert clipped_nf.json()["clip_check"]["clipped"] is True

    nf_mb = client.post(
        f"/api/sessions/{session_id}/measure/nearfield",
        json={
            "channel_id": "FL_Midbass",
            "start_freq_hz": 40.0,
            "end_freq_hz": 20000.0,
            "level_dbfs": -15.0,
            "use_mock": True,
        },
    )
    assert nf_mb.status_code == 200
    assert nf_mb.json()["saved"] is True
    assert nf_mb.json()["trace"]["label"] == "FL_Midbass_NF_Distortion_Pass1"
    assert nf_mb.json()["clip_check"]["clipped"] is False

    # Solve automatically remembers midbass clipping backoff from session without manual flag
    xover_resp = client.post(
        f"/api/sessions/{session_id}/solve/lower-crossovers",
        json={},
    )
    assert xover_resp.status_code == 200
    xover_data = xover_resp.json()
    assert "Manual DSP" in xover_data["dsp_card"]["title"]
    assert any(r["value"] == "OFF / Bypass" for r in xover_data["dsp_card"]["rows"])
    mb_analysis = next(a for a in xover_data["analyses"] if a["pair_key"] == "midbass")
    assert mb_analysis["mic_clipped_backoff"] is True
    assert mb_analysis["plot"] is not None

    # Step 4: Ruler TA & Level Check
    ruler_resp = client.post(
        f"/api/sessions/{session_id}/ruler-ta",
        json={
            "distances_cm": {
                "FL_Tweeter": 90.0,
                "FR_Tweeter": 130.0,
                "FL_Midbass": 100.0,
                "FR_Midbass": 138.0,
                "Subwoofer": 170.0,
            }
        },
    )
    assert ruler_resp.status_code == 200
    assert ruler_resp.json()["delays_ms"]["Subwoofer"] == 0.0

    lvl_resp = client.post(
        f"/api/sessions/{session_id}/level-check",
        json={"target_key": "tweeter", "signal_type": "uncorrelated_pink", "perception": "centered"},
    )
    assert lvl_resp.status_code == 200
    assert 4 in lvl_resp.json()["completed_steps"]

    # Step 5: Pass 1 & Pass 2 LP sweeps + Impulse TA + Ear Check loop-back
    for cid in ("FL_Tweeter", "FR_Tweeter"):
        lp1 = client.post(
            f"/api/sessions/{session_id}/measure/listening-position",
            json={
                "channel_id": cid,
                "start_freq_hz": 1200.0,
                "end_freq_hz": 20000.0,
                "pass_number": 1,
                "crossovers_active": True,
                "use_mock": True,
            },
        )
        assert lp1.status_code == 200

    ta1 = client.post(
        f"/api/sessions/{session_id}/solve/impulse-ta",
        json={"pass_number": 1, "include_midbass": False},
    )
    assert ta1.status_code == 200
    assert "Pass 1" in ta1.json()["dsp_card"]["title"]
    assert "Subwoofer" not in ta1.json()["delays_ms"]
    assert "FL_Midbass" not in ta1.json()["delays_ms"]

    ear_resp = client.post(
        f"/api/sessions/{session_id}/ear-check",
        json={"pair_key": "tweeter", "perception": "left"},
    )
    assert ear_resp.status_code == 200
    assert ear_resp.json()["recommend_level_recheck"] is True

    # Trace plot endpoint returns resampled FR/distortion data
    plot_resp = client.get(f"/api/sessions/{session_id}/traces/{nf_mb.json()['trace']['trace_id']}/plot")
    assert plot_resp.status_code == 200
    assert len(plot_resp.json()["fr"]["frequencies_hz"]) == 240
    assert len(plot_resp.json()["distortion"]["thd_percent"]) > 50


def test_built_frontend_dist_is_served_by_fastapi(monkeypatch, tmp_path: Path) -> None:
    dist = get_frontend_dist_dir()
    if not dist.is_dir():
        pytest.skip("frontend/dist not built yet")
    monkeypatch.setenv("REW_CAR_TUNER_DATA_DIR", str(tmp_path / "RewCarTuner"))
    client = TestClient(create_app(AppConfig()))
    resp = client.get("/")
    assert resp.status_code == 200
    assert "Ultimate Tuning Tool" in resp.text
