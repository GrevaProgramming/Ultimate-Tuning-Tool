"""Unit & integration tests for REW protocol chaos, .cal fuzzing, geometric XO nulls, and APF no-harm."""

from __future__ import annotations

from pathlib import Path

import httpx
import numpy as np
import pytest

from backend.acoustic.crossovers import _filter_response_db
from backend.acoustic.phase import (
    detect_geometric_crossover_null,
    optimize_lr_apf,
    solve_inter_pair_phase,
)
from backend.app import create_app
from backend.audio.devices import parse_calibration_file, should_apply_software_cal
from backend.config import AppConfig, TriggerMode
from backend.rew_bridge.client import RewApiClient, RewApiError, sanitize_frequency_response
from backend.rew_bridge.launcher import wait_for_rew_api
from dev_sim.faults import ProtocolFaultSpec, SimScenarioConfig
from dev_sim.sim_bridge import SimRewState, create_sim_rew_app


def test_cal_parsing_variants_and_rejections() -> None:
    # 1. Valid 90 deg file
    cal_90 = parse_calibration_file(
        'Sens Factor = -0.75 dB\n* UMIK-1 90 deg\n10.0 -1.2 0.0\n100.0 0.0 0.0\n1000.0 0.1 0.0\n20000.0 -3.4 0.0\n',
        filename="umik90.cal",
    )
    assert cal_90.point_count == 4
    assert cal_90.sensitivity_offset_db == -0.75

    # 2. Comma-delimited table
    cal_csv = parse_calibration_file(
        "20.0,-1.0\n200.0,0.2\n2000.0,0.4\n16000.0,-2.1\n",
        filename="umik_csv.cal",
    )
    assert cal_csv.point_count == 4
    assert cal_csv.min_freq_hz == 20.0
    assert cal_csv.max_freq_hz == 16000.0

    # 3. Corrupt Sens Factor line still parses valid table cleanly with None sens offset
    cal_bad_sens = parse_calibration_file(
        "Sens Factor = BAD_VALUE dB\n20.0 -0.5\n1000.0 0.0\n12000.0 -1.2\n",
        filename="bad_sens.cal",
    )
    assert cal_bad_sens.sensitivity_offset_db is None
    assert cal_bad_sens.point_count == 3

    # 4. Out-of-range frequency table rejected
    with pytest.raises(ValueError, match="out of range"):
        parse_calibration_file("20.0 0.0\n500.0 0.1\n1500.0 -0.2\n", filename="narrow.cal")

    # 5. Malformed text / NaN / absurd dB rows rejected
    with pytest.raises(ValueError):
        parse_calibration_file(
            "* corrupt file\nhello world\n100.0 NaN\n1000.0 99.5\n",
            filename="garbage.cal",
        )


@pytest.mark.asyncio
async def test_rew_handshake_retries_timeouts_and_max_limit(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("UTT_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("UTT_DEV_SIM", "1")
    monkeypatch.delenv("REW_CAR_TUNER_DATA_DIR", raising=False)

    sim_state = SimRewState(
        SimScenarioConfig(
            name="handshake_chaos",
            protocol_faults=ProtocolFaultSpec(
                pro_licensed=True,
                startup_connect_refused_count=2,
                startup_503_count=2,
                timeout_endpoints={"/measurements": 1},
                disconnect_endpoints={"/measurements": 1},
                max_measurements_limit=1,
                rew_already_has_cal=True,
            ),
        )
    )
    rew_app = create_sim_rew_app(sim_state)
    transport = httpx.ASGITransport(app=rew_app)

    # Staged ConnectError + 503 startup recovery
    reachable, version = await wait_for_rew_api(
        "http://rew.sim", timeout_s=3.0, poll_interval_s=0.01, transport=transport
    )
    assert reachable is True
    assert version is not None

    async with RewApiClient(base_url="http://rew.sim", transport=transport) as client:
        # GET /measurements recovers automatically from 1 timeout + 1 disconnect
        ms = await client.list_measurements()
        assert ms == []

        # Double-cal guard: REW already reports calibration loaded
        cal_status = await client.get_input_calibration_status()
        assert cal_status == "loaded_in_rew"
        cal_info = parse_calibration_file(
            "20.0 -0.5\n500.0 0.0\n10000.0 -1.0\n",
            filename="umik.cal",
        )
        cal_info.rew_cal_status = cal_status
        assert should_apply_software_cal(cal_info) is False

        # First measurement succeeds
        from backend.rew_bridge.models import SweepRequest

        res1 = await client.trigger_pro_sweep(SweepRequest(label="M1"))
        assert "uuid" in res1

        # Second hits max_measurements_limit=1 -> 409 RewApiError with actionable message
        with pytest.raises(RewApiError) as exc_info:
            await client.trigger_pro_sweep(SweepRequest(label="M2"))
        assert exc_info.value.status_code == 409
        assert "maximum measurement limit" in str(exc_info.value).lower()


def test_payload_sanitization_nan_inf_truncated_and_bumped_mic() -> None:
    freqs = (20.0 * (2.0 ** (np.arange(480) / 48.0))).tolist()
    mags = [80.0] * 480
    phases = [0.0] * 480

    # Isolated NaN, Inf, and 2-bin +30 dB bumped-mic transient spike
    mags_dirty = list(mags)
    mags_dirty[10] = float("nan")
    mags_dirty[25] = float("inf")
    mags_dirty[240] = 112.0
    mags_dirty[241] = 111.5
    f_out, m_out, _p_out, warns = sanitize_frequency_response(freqs, mags_dirty, phases)
    assert len(f_out) == 480
    assert np.all(np.isfinite(m_out))
    assert m_out[240] < 85.0
    assert len(warns) >= 2

    # Truncated axis rejected
    with pytest.raises(RewApiError, match="Truncated"):
        sanitize_frequency_response(freqs[:8], mags[:8], phases[:8])

    # Majority NaN payload rejected
    mostly_nan = [float("nan")] * 300 + [80.0] * 180
    with pytest.raises(RewApiError, match="corrupted"):
        sanitize_frequency_response(freqs, mostly_nan, phases)


def test_geometric_crossover_null_detection_and_phase_guard() -> None:
    freqs = (20.0 * (2.0 ** (np.arange(960) / 96.0))).tolist()
    f_arr = np.asarray(freqs, dtype=np.float64)

    # Smooth LR24 HPF at 85 Hz must NOT false-trigger
    lr24_mb = (82.0 + _filter_response_db(f_arr, 85.0, 24, "Linkwitz-Riley", "hpf")).tolist()
    hit_clean, _, _ = detect_geometric_crossover_null(freqs, lr24_mb, crossover_hz=85.0)
    assert hit_clean is False

    # Deep midbass door bounce SBIR null at 95 Hz inside 85 Hz crossover band MUST trigger
    mb_sbir = np.asarray(lr24_mb) - 18.0 * np.exp(-0.5 * ((f_arr - 92.0) / 5.5) ** 2)
    hit_mb, null_f, dip_db = detect_geometric_crossover_null(freqs, mb_sbir.tolist(), crossover_hz=85.0)
    assert hit_mb is True
    assert null_f is not None and 82.0 <= null_f <= 102.0
    assert dip_db >= 12.0

    # Deep tweeter windshield bounce null at 3000 Hz
    lr24_tw = (82.0 + _filter_response_db(f_arr, 3000.0, 24, "Linkwitz-Riley", "hpf")).tolist()
    tw_bounce = np.asarray(lr24_tw) - 17.5 * np.exp(-0.5 * ((f_arr - 3050.0) / 160.0) ** 2)
    hit_tw, tw_f, _ = detect_geometric_crossover_null(freqs, tw_bounce.tolist(), crossover_hz=3000.0)
    assert hit_tw is True
    assert tw_f is not None and 2800.0 <= tw_f <= 3300.0

    # Inter-pair phase solver surfaces exact advisory warning and avoids bogus polarity flip when gain < 1.5 dB
    sub_lpf = (82.0 + _filter_response_db(f_arr, 85.0, 24, "Linkwitz-Riley", "lpf")).tolist()
    zero_phase = [0.0] * len(freqs)
    inter = solve_inter_pair_phase(
        lower_label="subwoofer",
        upper_label="front_midbass",
        crossover_hz=85.0,
        lower_freqs_hz=freqs,
        lower_phase_deg=zero_phase,
        upper_freqs_hz=freqs,
        upper_phase_deg=zero_phase,
        lower_channel_ids=["Subwoofer"],
        lower_mag_db=sub_lpf,
        upper_mag_db=mb_sbir.tolist(),
    )
    assert inter is not None
    assert inter.geometric_null_detected is True
    assert inter.geometric_null_warning is not None
    assert "Geometric null detected in crossover range" in inter.geometric_null_warning
    assert inter.invert_lower_polarity is False
    assert abs(inter.recommended_delay_tweak_ms) < 0.02


def test_apf_rejects_unfixable_multiwrap_chaos() -> None:
    freqs = (20.0 * (2.0 ** (np.arange(960) / 96.0))).tolist()
    f_arr = np.asarray(freqs, dtype=np.float64)
    logf = np.log2(f_arr / 100.0)

    p_right = np.zeros_like(f_arr)
    # Multi-wrap oscillatory non-minimum-phase response on left that 1st/2nd APF cannot solve cleanly
    p_left = ((155.0 * np.sin(3.4 * logf) + 115.0 * np.cos(8.7 * logf) + 180.0) % 360.0) - 180.0

    rec = optimize_lr_apf(
        pair_key="front_midbass",
        left_channel_id="FL_Midbass",
        right_channel_id="FR_Midbass",
        left_freqs_hz=freqs,
        left_phase_deg=p_left.tolist(),
        right_freqs_hz=freqs,
        right_phase_deg=p_right.tolist(),
        passband_lo_hz=80.0,
        passband_hi_hz=1200.0,
    )
    assert rec is not None
    assert rec.beneficial is False
    assert rec.peak_group_delay_ms == 0.0
    assert rec.rms_phase_error_after_deg == rec.rms_phase_error_before_deg
    assert "No beneficial APF found" in rec.guidance


@pytest.mark.asyncio
async def test_session_cal_upload_and_rew_double_cal_flag(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("UTT_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("UTT_DEV_SIM", "1")
    monkeypatch.delenv("REW_CAR_TUNER_DATA_DIR", raising=False)

    app = create_app(AppConfig(trigger_mode=TriggerMode.AUTO, sweep_timeout_seconds=5.0))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://utt.sim") as client:
        await client.post(
            "/api/dev/sim/reset",
            json=SimScenarioConfig(
                name="double_cal_check",
                protocol_faults=ProtocolFaultSpec(rew_already_has_cal=True),
            ).model_dump(),
        )
        sess = (await client.post("/api/sessions", json={"name": "Cal Guard Test"})).json()
        sid = sess["session_id"]

        bad = await client.post(
            f"/api/sessions/{sid}/calibration",
            json={"filename": "bad.cal", "content": "20.0 0.0\n400.0 0.5\n"},
        )
        assert bad.status_code == 400

        ok = await client.post(
            f"/api/sessions/{sid}/calibration",
            json={
                "filename": "umik1_90deg.cal",
                "content": "Sens Factor = -0.45 dB\n20.0 -0.5\n100.0 0.0\n1000.0 0.0\n15000.0 -1.5\n",
            },
        )
        assert ok.status_code == 200
        assert ok.json()["rew_cal_status"] == "loaded_in_rew"
