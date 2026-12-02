"""Unit & API integration tests for Phase 4 (Iteration Hub, dirty flags, APF optimizer)."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient
import numpy as np

from backend.acoustic.phase import optimize_lr_apf, second_order_apf_phase_deg
from backend.app import create_app
from backend.config import AppConfig
from backend.session.dependencies import record_change_and_flag_downstream
from backend.session.models import TuningSession


def test_dependency_dirty_flag_propagation() -> None:
    session = TuningSession(
        name="Dirty Test",
        current_step=8,
        completed_steps=[0, 1, 2, 3, 4, 5, 6, 7, 8],
    )

    record_change_and_flag_downstream(session, "eq", detail="FL_Midbass")
    assert session.dirty_steps == [8]
    assert len(session.change_log) == 1

    session.dirty_steps = []
    record_change_and_flag_downstream(session, "levels", detail="tweeter: left")
    assert session.dirty_steps == [5]

    session.dirty_steps = []
    record_change_and_flag_downstream(session, "lower_crossovers")
    assert set(session.dirty_steps) == {5, 6, 7, 8}


def test_apf_optimizer_strips_linear_delay_and_recovers_localized_mismatch() -> None:
    freqs = np.geomspace(80.0, 4000.0, 180)
    # Base left phase + synthetic localized 2nd-order APF mismatch at 450 Hz (Q=1.0)
    # plus a linear 0.25 ms time delay mismatch on Right channel
    base_left = -60.0 * np.log2(freqs / 100.0)
    delay_phase = -360.0 * freqs * (0.25 / 1000.0)
    apf_shift = second_order_apf_phase_deg(freqs, fc_hz=450.0, q=1.0)
    # If Left already contains an extra APF lag, applying APF on Right matches it
    right_phase = base_left + delay_phase - apf_shift

    wrapped_left = ((base_left + 180.0) % 360.0) - 180.0
    wrapped_right = ((right_phase + 180.0) % 360.0) - 180.0

    rec = optimize_lr_apf(
        pair_key="midbass",
        left_channel_id="FL_Midbass",
        right_channel_id="FR_Midbass",
        left_freqs_hz=freqs.tolist(),
        left_phase_deg=wrapped_left.tolist(),
        right_freqs_hz=freqs.tolist(),
        right_phase_deg=wrapped_right.tolist(),
        passband_lo_hz=80.0,
        passband_hi_hz=3000.0,
    )
    assert rec is not None
    assert abs(rec.linear_delay_stripped_ms - 0.25) < 0.08
    assert rec.order == 2
    assert 350.0 <= rec.freq_hz <= 580.0
    assert rec.rms_phase_error_after_deg < rec.rms_phase_error_before_deg * 0.5


def test_phase4_iteration_summary_compare_and_apf_routes(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setenv("REW_CAR_TUNER_DATA_DIR", str(tmp_path / "RewCarTuner"))
    client = TestClient(create_app(AppConfig()))

    sess = client.post(
        "/api/sessions",
        json={"name": "Phase4 Car", "topology_preset": "2way_front_sub"},
    ).json()
    sid = sess["session_id"]

    # Capture Raw, MMM, and L/R Phase sweeps with use_mock=True
    raw_fl = client.post(
        f"/api/sessions/{sid}/measure/raw",
        json={"channel_id": "FL_Midbass", "start_freq_hz": 40.0, "end_freq_hz": 20000.0, "use_mock": True},
    ).json()
    mmm_fl = client.post(
        f"/api/sessions/{sid}/measure/mmm",
        json={"channel_id": "FL_Midbass", "use_mock": True},
    ).json()

    for cid in ("FL_Midbass", "FR_Midbass"):
        resp = client.post(
            f"/api/sessions/{sid}/measure/phase",
            json={"channel_id": cid, "start_freq_hz": 40.0, "end_freq_hz": 20000.0, "use_mock": True},
        )
        assert resp.status_code == 200

    # Solve Phase (Step 8) then re-solve EQ (Step 7) -> should flag Step 8 dirty
    assert client.post(f"/api/sessions/{sid}/solve/phase").status_code == 200
    assert client.post(f"/api/sessions/{sid}/solve/eq", json={"channel_id": "FL_Midbass"}).status_code == 200

    summary_resp = client.get(f"/api/sessions/{sid}/iteration-summary")
    assert summary_resp.status_code == 200
    summary = summary_resp.json()
    assert 8 in summary["dirty_steps"]
    assert len(summary["traces"]) >= 4

    # Before vs After trace comparison
    cmp_resp = client.post(
        f"/api/sessions/{sid}/compare-traces",
        json={
            "before_trace_id": raw_fl["trace"]["trace_id"],
            "after_trace_id": mmm_fl["trace"]["trace_id"],
        },
    )
    assert cmp_resp.status_code == 200
    cmp_data = cmp_resp.json()
    assert len(cmp_data["frequencies_hz"]) == 240
    assert cmp_data["before_target_rms_db"] is not None

    # Optional APF optimizer route
    apf_resp = client.post(
        f"/api/sessions/{sid}/solve/apf",
        json={"pair_key": "midbass"},
    )
    assert apf_resp.status_code == 200
    apf_data = apf_resp.json()
    assert len(apf_data["recommendations"]) == 1
    assert "All-Pass" in apf_data["dsp_card"]["title"]

    # Calibration REW-status toggle, timing ref persistence, & manual DSP override
    cal_up = client.post(
        f"/api/sessions/{sid}/calibration",
        json={"filename": "umik.cal", "content": "20 -1.5\n1000 0.0\n20000 2.0\n"},
    )
    assert cal_up.status_code == 200
    cal_confirm = client.patch(
        f"/api/sessions/{sid}/calibration/rew-status",
        json={"user_confirmed_loaded_in_rew": False},
    )
    assert cal_confirm.status_code == 200
    assert cal_confirm.json()["user_confirmed_loaded_in_rew"] is False

    upd_sess = client.patch(
        f"/api/sessions/{sid}",
        json={"timing_ref_channel_id": "FR_Tweeter"},
    )
    assert upd_sess.status_code == 200
    assert upd_sess.json()["timing_ref_channel_id"] == "FR_Tweeter"

    ovr = client.patch(
        f"/api/sessions/{sid}/channels/FL_Midbass/dsp",
        json={"hpf_hz": 80.0, "lpf_hz": 3150.0, "delay_ms": 1.15},
    )
    assert ovr.status_code == 200
    fl_mb = next(c for c in ovr.json()["channels"] if c["id"] == "FL_Midbass")
    assert fl_mb["dsp_state"]["hpf_hz"] == 80.0
    assert fl_mb["dsp_state"]["lpf_hz"] == 3150.0
    assert fl_mb["dsp_state"]["delay_ms"] == 1.15

    # Capture MMM for FR_Midbass too so batch EQ solves multiple channels cleanly
    mmm_fr = client.post(
        f"/api/sessions/{sid}/measure/mmm",
        json={"channel_id": "FR_Midbass", "use_mock": True},
    )
    assert mmm_fr.status_code == 200

    # Batch solve all measured channels + REW PEQ exports + tuning sheet
    batch_eq = client.post(
        f"/api/sessions/{sid}/solve/eq-all",
        json={"max_boost_db": 4.5},
    )
    assert batch_eq.status_code == 200
    assert "FL_Midbass" in batch_eq.json()["solved_channel_ids"]
    assert "FR_Midbass" in batch_eq.json()["solved_channel_ids"]

    peq_txt = client.get(f"/api/sessions/{sid}/export/peq/FL_Midbass")
    assert peq_txt.status_code == 200
    assert "Equaliser: Generic" in peq_txt.text

    peq_zip = client.get(f"/api/sessions/{sid}/export/peq-zip")
    assert peq_zip.status_code == 200
    assert peq_zip.headers["content-type"] == "application/zip"
    import io, zipfile
    with zipfile.ZipFile(io.BytesIO(peq_zip.content), "r") as zf:
        znames = zf.namelist()
        assert not any(n.endswith(".afpx") for n in znames)
        assert "helix_dsp_pc_tool/Helix_Manual_Entry_Sheet.txt" in znames
        assert "helix_dsp_pc_tool/FL_Midbass_REW_PEQ.txt" in znames
        assert "equalizer_apo/FL_Midbass_EQAPO.txt" in znames
        assert "minidsp_96k/FL_Midbass_peq.txt" in znames
        assert "minidsp_96k/FL_Midbass_xo_apf.txt" in znames
        mini_peq_txt = zf.read("minidsp_96k/FL_Midbass_peq.txt").decode("utf-8")
        mini_xo_txt = zf.read("minidsp_96k/FL_Midbass_xo_apf.txt").decode("utf-8")
        assert "#" not in mini_peq_txt and "a0=" not in mini_peq_txt
        assert "#" not in mini_xo_txt and "a0=" not in mini_xo_txt
        eqapo_txt = zf.read("equalizer_apo/FL_Midbass_EQAPO.txt").decode("utf-8")
        assert "Filter: ON PK Fc" in eqapo_txt
        helix_sheet_txt = zf.read("helix_dsp_pc_tool/Helix_Manual_Entry_Sheet.txt").decode("utf-8")
        assert "FL_Midbass_REW_PEQ.txt" in helix_sheet_txt

    sheet = client.get(f"/api/sessions/{sid}/export/tuning-sheet")
    assert sheet.status_code == 200
    assert "FR_Tweeter" in sheet.json()["content"]

    # Final Full-System Verification MMM
    verify = client.post(
        f"/api/sessions/{sid}/verify/full-system",
        json={"use_mock": True},
    )
    assert verify.status_code == 200
    v_data = verify.json()
    assert v_data["trace"]["stage"] == "full_system_verify"
    assert len(v_data["frequencies_hz"]) == 240
    assert v_data["target_rms_db"] >= 0.0
