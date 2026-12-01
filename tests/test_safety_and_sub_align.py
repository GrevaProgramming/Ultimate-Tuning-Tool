"""Tests for sweep safety detectors and Step 8 Sub-to-Midbass guided alignment wizard."""

from __future__ import annotations

import math

from fastapi.testclient import TestClient
import numpy as np
import pytest

from backend.acoustic.phase import SubAlignTrial, evaluate_sub_midbass_step
from backend.acoustic.safety import STARTER_HPF_HZ, detect_sweep_safety_issues
from backend.app import create_app
from backend.config import AppConfig
from backend.session.models import ChannelConfig, DriverType, DspChannelState, SpeakerSide


@pytest.fixture(autouse=True)
def _isolated_data_dir(tmp_path, monkeypatch) -> None:
    """Keep test sessions, traces, and presets out of the user's %LOCALAPPDATA% directory."""
    monkeypatch.setenv("REW_CAR_TUNER_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("UTT_DATA_DIR", str(tmp_path))


@pytest.fixture
def isolated_app():
    return create_app(AppConfig())


def _make_channel(
    cid: str,
    driver_type: DriverType,
    hpf_hz: float | None = None,
    lpf_hz: float | None = None,
) -> ChannelConfig:
    return ChannelConfig(
        id=cid,
        label=cid.upper(),
        driver_type=driver_type,
        side=SpeakerSide.LEFT if driver_type != DriverType.SUBWOOFER else SpeakerSide.MONO,
        pair_key="sub" if driver_type == DriverType.SUBWOOFER else driver_type.value,
        min_safe_hz=2000.0 if driver_type == DriverType.TWEETER else (20.0 if driver_type == DriverType.SUBWOOFER else 60.0),
        dsp_state=DspChannelState(hpf_hz=hpf_hz, lpf_hz=lpf_hz),
    )


def test_detect_missing_starter_hpf_and_clean_starter_hpf() -> None:
    freqs = np.geomspace(200.0, 20000.0, 96)
    ch = _make_channel("tw_l", DriverType.TWEETER)
    starter = STARTER_HPF_HZ[DriverType.TWEETER]

    # Flat unprotected response well below 3500 Hz should trigger STOP
    unprotected_mag = np.full_like(freqs, 82.0)
    rep_bad = detect_sweep_safety_issues(
        channel=ch,
        frequencies_hz=freqs.tolist(),
        magnitude_db=unprotected_mag.tolist(),
        check_starter_hpf=True,
    )
    assert rep_bad.missing_starter_hpf is True
    assert any("STOP" in w and "Starter HPF" in w for w in rep_bad.warnings)

    # LR24 roll-off below starter HPF should pass cleanly
    lr24_db = -10.0 * np.log10(1.0 + (starter / freqs) ** 4)
    protected_mag = 82.0 + lr24_db
    rep_ok = detect_sweep_safety_issues(
        channel=ch,
        frequencies_hz=freqs.tolist(),
        magnitude_db=protected_mag.tolist(),
        check_starter_hpf=True,
    )
    assert rep_ok.missing_starter_hpf is False
    assert rep_ok.wrong_speaker_suspected is False


def test_detect_wrong_speaker_unmuted() -> None:
    freqs = np.geomspace(30.0, 18000.0, 96)
    tw = _make_channel("tw_l", DriverType.TWEETER)
    # Full energy down at 80–400 Hz on a tweeter trace -> wrong speaker suspected
    rep_tw = detect_sweep_safety_issues(
        channel=tw,
        frequencies_hz=freqs.tolist(),
        magnitude_db=np.full_like(freqs, 80.0).tolist(),
        check_starter_hpf=False,
    )
    assert rep_tw.wrong_speaker_suspected is True
    assert any("selected speaker" in w for w in rep_tw.warnings)

    sub = _make_channel("sub", DriverType.SUBWOOFER)
    # Full energy at 600–4000 Hz on a subwoofer trace -> wrong speaker suspected
    rep_sub = detect_sweep_safety_issues(
        channel=sub,
        frequencies_hz=freqs.tolist(),
        magnitude_db=np.full_like(freqs, 85.0).tolist(),
        check_starter_hpf=False,
    )
    assert rep_sub.wrong_speaker_suspected is True


def test_detect_bypassed_active_crossovers() -> None:
    freqs = np.geomspace(25.0, 18000.0, 96)
    mb = _make_channel("mb_l", DriverType.MIDBASS, hpf_hz=80.0, lpf_hz=250.0)
    flat_mag = np.full_like(freqs, 80.0)
    rep = detect_sweep_safety_issues(
        channel=mb,
        frequencies_hz=freqs.tolist(),
        magnitude_db=flat_mag.tolist(),
        check_active_crossovers=True,
    )
    assert rep.bypassed_crossover_suspected is True
    assert any("Bypassed HPF" in w for w in rep.warnings)
    assert any("Bypassed LPF" in w for w in rep.warnings)


def test_step3_api_missing_hpf_blocks_and_overrides(isolated_app) -> None:
    with TestClient(isolated_app) as client:
        sess = client.post(
            "/api/sessions",
            json={"topology_preset": "2way_front_sub", "name": "SafetyTest"},
        ).json()
        sid = sess["session_id"]
        tw_id = next(c["id"] for c in sess["channels"] if c["driver_type"] == "tweeter")

        nf_bad = client.post(
            f"/api/sessions/{sid}/measure/nearfield",
            json={
                "channel_id": tw_id,
                "start_freq_hz": 2000,
                "end_freq_hz": 20000,
                "level_dbfs": -12,
                "crossovers_active": False,
                "use_mock": True,
                "simulate_missing_hpf": True,
            },
        )
        assert nf_bad.status_code == 200
        body = nf_bad.json()
        assert body["missing_starter_hpf"] is True
        assert any("STOP" in w for w in body["safety_warnings"])

        # Solve lower crossovers should be blocked (422) without override
        blocked = client.post(
            f"/api/sessions/{sid}/solve/lower-crossovers",
            json={"override_safety_warnings": False},
        )
        assert blocked.status_code == 422

        # With explicit override it succeeds
        allowed = client.post(
            f"/api/sessions/{sid}/solve/lower-crossovers",
            json={"override_safety_warnings": True},
        )
        assert allowed.status_code == 200
        assert "analyses" in allowed.json()


def test_evaluate_sub_midbass_step_modes_and_cycle_guard() -> None:
    xo_hz = 80.0
    baseline = 1.0
    true_opt = 2.75

    def _sim_spl(delay_ms: float, inv: bool) -> float:
        dphi = 2.0 * math.pi * xo_hz * (delay_ms - true_opt) / 1000.0 + (math.pi if inv else 0.0)
        amp = math.sqrt(max(1e-4, 2.0 + 2.0 * 0.96 * math.cos(dphi)))
        return round(74.0 + 20.0 * math.log10(amp), 2)

    # 1. Max Summation: Polarity flip check + adaptive narrowing to convergence
    history: list[SubAlignTrial] = [SubAlignTrial(1, baseline, False, _sim_spl(baseline, False))]
    adv = evaluate_sub_midbass_step("max_summation", xo_hz, baseline, history)
    assert adv.recommended_inverted is True

    for step in range(2, 12):
        nxt_d, nxt_i = adv.recommended_delay_ms, adv.recommended_inverted
        history.append(SubAlignTrial(step, nxt_d, nxt_i, _sim_spl(nxt_d, nxt_i)))
        adv = evaluate_sub_midbass_step("max_summation", xo_hz, baseline, history)
        if adv.converged:
            break
    assert adv.converged is True
    assert adv.must_flip_polarity_back is False
    assert abs(adv.best_delay_ms - true_opt) <= 0.6

    # 2. Inverted Null: converges on deep notch with mandatory polarity-flip-back flag
    inv_hist: list[SubAlignTrial] = [SubAlignTrial(1, baseline, True, _sim_spl(baseline, True))]
    adv_inv = evaluate_sub_midbass_step("inverted_null", xo_hz, baseline, inv_hist)
    for step in range(2, 12):
        nxt_d, nxt_i = adv_inv.recommended_delay_ms, adv_inv.recommended_inverted
        inv_hist.append(SubAlignTrial(step, nxt_d, nxt_i, _sim_spl(nxt_d, nxt_i)))
        adv_inv = evaluate_sub_midbass_step("inverted_null", xo_hz, baseline, inv_hist)
        if adv_inv.converged:
            break
    assert adv_inv.converged is True
    assert adv_inv.must_flip_polarity_back is True
    assert adv_inv.recommended_inverted is False
    assert abs(adv_inv.best_delay_ms - true_opt) <= 0.6

    # 3. Cycle Guard warns when jumping > half cycle away
    far_adv = evaluate_sub_midbass_step(
        "max_summation",
        xo_hz,
        baseline,
        [SubAlignTrial(1, baseline + 12.0, False, 70.0)],
    )
    assert far_adv.out_of_cycle_guard is True
    assert any("Cycle Guard" in w for w in far_adv.warnings)


def test_sub_align_api_roundtrip(isolated_app) -> None:
    with TestClient(isolated_app) as client:
        sess = client.post(
            "/api/sessions",
            json={"topology_preset": "2way_front_sub", "name": "SubAlignApi"},
        ).json()
        sid = sess["session_id"]
        sub_id = next(c["id"] for c in sess["channels"] if c["driver_type"] == "subwoofer")

        history: list[dict] = []
        delay = 0.0
        inverted = False
        advice = None
        for _ in range(8):
            r = client.post(
                f"/api/sessions/{sid}/phase/sub-align/measure",
                json={
                    "mode": "max_summation",
                    "trial_delay_ms": delay,
                    "trial_inverted": inverted,
                    "history": history,
                    "use_mock": True,
                },
            )
            assert r.status_code == 200
            data = r.json()
            history.append(data["trial"])
            advice = data["advice"]
            if advice["converged"]:
                break
            delay = advice["recommended_delay_ms"]
            inverted = advice["recommended_inverted"]

        assert advice is not None
        applied = client.post(
            f"/api/sessions/{sid}/phase/sub-align/apply",
            json={
                "delay_ms": advice["best_delay_ms"],
                "inverted": advice["best_inverted"],
            },
        )
        assert applied.status_code == 200
        app_body = applied.json()
        assert app_body["dsp_card"]["rows"][0]["channel_id"] == sub_id
        sub_out = next(c for c in app_body["session"]["channels"] if c["id"] == sub_id)
        assert abs(sub_out["dsp_state"]["delay_ms"] - advice["best_delay_ms"]) < 0.02


def test_sub_align_dynamic_xo_and_override(isolated_app) -> None:
    with TestClient(isolated_app) as client:
        sess = client.post(
            "/api/sessions",
            json={"topology_preset": "2way_front_sub", "name": "DynamicXoTest"},
        ).json()
        sid = sess["session_id"]
        sub_id = next(c["id"] for c in sess["channels"] if c["driver_type"] == "subwoofer")
        mb_ids = [c["id"] for c in sess["channels"] if c["driver_type"] == "midbass"]

        # 1. Set Sub LPF = 50 Hz -> Cycle Guard should scale to +/- 10.0 ms
        assert client.patch(f"/api/sessions/{sid}/channels/{sub_id}/dsp", json={"lpf_hz": 50.0}).status_code == 200
        r50 = client.post(
            f"/api/sessions/{sid}/phase/sub-align/measure",
            json={"mode": "max_summation", "trial_delay_ms": 0.0, "trial_inverted": False, "use_mock": True},
        )
        assert r50.status_code == 200
        adv50 = r50.json()["advice"]
        assert adv50["crossover_hz"] == 50.0
        assert adv50["half_cycle_ms"] == 10.0

        # 2. Midpoint resolution: Sub LPF = 60 Hz & Midbass HPF = 80 Hz -> 70 Hz midpoint
        assert client.patch(f"/api/sessions/{sid}/channels/{sub_id}/dsp", json={"lpf_hz": 60.0}).status_code == 200
        for mid in mb_ids:
            assert client.patch(f"/api/sessions/{sid}/channels/{mid}/dsp", json={"hpf_hz": 80.0}).status_code == 200
        r70 = client.post(
            f"/api/sessions/{sid}/phase/sub-align/measure",
            json={"mode": "max_summation", "trial_delay_ms": 0.0, "trial_inverted": False, "use_mock": True},
        )
        assert r70.status_code == 200
        assert r70.json()["advice"]["crossover_hz"] == 70.0

        # 3. Override to 120 Hz -> half_cycle_ms = round(500 / 120, 2) = 4.17 ms
        r120 = client.post(
            f"/api/sessions/{sid}/phase/sub-align/measure",
            json={
                "mode": "max_summation",
                "trial_delay_ms": 0.0,
                "trial_inverted": False,
                "crossover_hz_override": 120.0,
                "use_mock": True,
            },
        )
        assert r120.status_code == 200
        adv120 = r120.json()["advice"]
        assert adv120["crossover_hz"] == 120.0
        assert adv120["half_cycle_ms"] == 4.17


def test_delete_session_cleans_up_db_traces_presets_and_cal(isolated_app) -> None:
    import base64
    from backend.paths import get_projects_dir, get_user_data_dir

    with TestClient(isolated_app) as client:
        sess = client.post(
            "/api/sessions",
            json={"topology_preset": "2way_front_sub", "name": "DeleteMeTune"},
        ).json()
        sid = sess["session_id"]
        sub_id = next(c["id"] for c in sess["channels"] if c["driver_type"] == "subwoofer")

        # Create a trace, calibration file, and preset vault snapshot under this session
        assert (
            client.post(
                f"/api/sessions/{sid}/measure/raw",
                json={"channel_id": sub_id, "level_dbfs": -20.0, "crossovers_active": False, "use_mock": True},
            ).status_code
            == 200
        )
        assert (
            client.post(
                f"/api/sessions/{sid}/calibration",
                json={"filename": "mic_test.cal", "content": "20.0 0.0\n1000.0 0.0\n20000.0 0.0\n"},
            ).status_code
            == 200
        )
        assert (
            client.post(
                f"/api/sessions/{sid}/presets",
                json={
                    "title": "Starter",
                    "step_tag": "step_3",
                    "filename": "starter.dsp",
                    "content_base64": base64.b64encode(b"preset-bytes").decode("ascii"),
                },
            ).status_code
            == 200
        )

        sess_dir = get_projects_dir() / sid
        cal_matches = list((get_user_data_dir() / "calibrations").glob(f"{sid}_*"))
        assert sess_dir.exists()
        assert len(cal_matches) == 1

        del_res = client.delete(f"/api/sessions/{sid}")
        assert del_res.status_code == 200
        assert del_res.json()["deleted"] is True

        assert not sess_dir.exists()
        assert list((get_user_data_dir() / "calibrations").glob(f"{sid}_*")) == []
        assert client.get(f"/api/sessions/{sid}").status_code == 404
        assert client.delete(f"/api/sessions/{sid}").status_code == 404
