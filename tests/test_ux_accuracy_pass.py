"""Tests for comprehensive UX, workflow, and audio-engineering accuracy fixes."""

from __future__ import annotations

import asyncio
import gc
import os
import tempfile

import httpx
import numpy as np
import pytest

from backend.app import create_app
from backend.audio.generator import (
    SignalType,
    generate_signal_block,
    get_recommended_gain_tone_level_dbfs,
)
from backend.config import AppConfig
from backend.diagnostics import close_diagnostics_handlers


def test_gain_staging_tone_levels_reserve_minus_5_for_subwoofer() -> None:
    """Head unit / mids / highs default to 0 dBFS (zero overlap); -5 dBFS is strictly for subwoofers."""
    assert get_recommended_gain_tone_level_dbfs(SignalType.SINE_1KHZ) == 0.0
    assert get_recommended_gain_tone_level_dbfs(SignalType.SINE_40HZ) == -5.0
    assert get_recommended_gain_tone_level_dbfs(SignalType.SINE_50HZ) == -5.0
    assert get_recommended_gain_tone_level_dbfs(SignalType.PINK_MONO) == -6.0


def test_uncorrelated_stereo_pink_noise_channels_are_independent() -> None:
    """Step 4 stereo level-match pink noise must use independent L/R buffers (near-zero correlation)."""
    block = generate_signal_block(
        SignalType.UNCORRELATED_PINK,
        frames=48000,
        sample_rate=48000,
        level_dbfs=-20.0,
        highpass_hz=80.0,
    )
    assert block.shape == (48000, 2)
    corr = float(np.corrcoef(block[:, 0], block[:, 1])[0, 1])
    assert abs(corr) < 0.08


def test_mic_level_matching_timing_ref_restriction_and_multi_avg_reset() -> None:
    """Verify Step 4 mic leveling, timing-ref tweeter/mid restriction (422 sub/midbass), multi-avg & reset."""

    async def _run() -> None:
        old_data = os.environ.get("UTT_DATA_DIR")
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmpdir:
            close_diagnostics_handlers()
            os.environ["UTT_DATA_DIR"] = tmpdir
            app = None
            try:
                app = create_app(AppConfig(data_dir=tmpdir, db_path=os.path.join(tmpdir, "sessions.db")))
                transport = httpx.ASGITransport(app=app)
                async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                    sess_resp = await client.post(
                        "/api/sessions",
                        json={"name": "Accuracy Audit", "topology": "2_way_active_sub"},
                    )
                    assert sess_resp.status_code == 200
                    session = sess_resp.json()
                    sid = session["session_id"]

                    # 1) Timing reference restriction: subwoofer and midbass must be rejected (422)
                    bad_sub = await client.patch(
                        f"/api/sessions/{sid}",
                        json={"timing_ref_channel_id": "Subwoofer"},
                    )
                    assert bad_sub.status_code == 422

                    bad_mb = await client.patch(
                        f"/api/sessions/{sid}",
                        json={"timing_ref_channel_id": "FL_Midbass"},
                    )
                    assert bad_mb.status_code == 422

                    ok_tw = await client.patch(
                        f"/api/sessions/{sid}",
                        json={"timing_ref_channel_id": "FR_Tweeter"},
                    )
                    assert ok_tw.status_code == 200
                    assert ok_tw.json()["timing_ref_channel_id"] == "FR_Tweeter"

                    # 2) Automated mic level matching computes exact cut-only trim on louder side
                    for ch in session["channels"]:
                        m_lvl = await client.post(
                            f"/api/sessions/{sid}/measure/level",
                            json={"channel_id": ch["id"], "use_mock": True},
                        )
                        assert m_lvl.status_code == 200
                        assert m_lvl.json()["passband_spl_db"] > 0.0

                    solve_lvl = await client.post(f"/api/sessions/{sid}/solve/mic-levels")
                    assert solve_lvl.status_code == 200
                    lvl_body = solve_lvl.json()
                    stereo_trims = [p for p in lvl_body["pairs"] if p["right_channel_id"]]
                    assert len(stereo_trims) >= 2
                    for p in stereo_trims:
                        assert p["cut_channel_id"] == p["left_channel_id"]
                        assert p["cut_db"] == pytest.approx(1.6, abs=0.25)

                    updated_left = next(
                        c for c in lvl_body["session"]["channels"] if c["id"] == "FL_Tweeter"
                    )
                    assert updated_left["dsp_state"]["gain_db"] < 0.0

                    # 3) Step 7 multi-averaging (1/2 -> 1, 2/2 -> 2, 3/3 -> 3) & per-channel reset
                    r1 = await client.post(
                        f"/api/sessions/{sid}/measure/mmm",
                        json={"channel_id": "FL_Tweeter", "averages": 10, "use_mock": True},
                    )
                    assert r1.status_code == 200
                    eq1 = await client.post(
                        f"/api/sessions/{sid}/solve/eq",
                        json={"channel_id": "FL_Tweeter"},
                    )
                    assert eq1.status_code == 200
                    assert eq1.json()["traces_averaged"] == 1

                    for _ in range(2):
                        r_mmm = await client.post(
                            f"/api/sessions/{sid}/measure/mmm",
                            json={"channel_id": "FL_Tweeter", "averages": 10, "use_mock": True},
                        )
                        assert r_mmm.status_code == 200
                    # Add 1 trace on FR_Tweeter to ensure reset only affects target channel
                    r_fr = await client.post(
                        f"/api/sessions/{sid}/measure/mmm",
                        json={"channel_id": "FR_Tweeter", "averages": 10, "use_mock": True},
                    )
                    assert r_fr.status_code == 200

                    eq_all_3 = await client.post(
                        f"/api/sessions/{sid}/solve/eq",
                        json={"channel_id": "FL_Tweeter"},
                    )
                    assert eq_all_3.status_code == 200
                    assert eq_all_3.json()["traces_averaged"] == 3

                    eq_single = await client.post(
                        f"/api/sessions/{sid}/solve/eq",
                        json={"channel_id": "FL_Tweeter", "power_averages": 1},
                    )
                    assert eq_single.status_code == 200
                    assert eq_single.json()["traces_averaged"] == 1

                    # Reset FL_Tweeter MMM traces only; FR_Tweeter trace must remain intact
                    reset_resp = await client.delete(f"/api/sessions/{sid}/channels/FL_Tweeter/mmm-traces")
                    assert reset_resp.status_code == 200
                    assert reset_resp.json()["deleted_count"] == 3

                    traces_after = await client.get(f"/api/sessions/{sid}/traces")
                    assert traces_after.status_code == 200
                    mmm_left = [
                        t
                        for t in traces_after.json()
                        if t["stage"] == "mmm_eq" and t["channel_id"] == "FL_Tweeter"
                    ]
                    mmm_right = [
                        t
                        for t in traces_after.json()
                        if t["stage"] == "mmm_eq" and t["channel_id"] == "FR_Tweeter"
                    ]
                    assert len(mmm_left) == 0
                    assert len(mmm_right) == 1
            finally:
                close_diagnostics_handlers()
                del app
                gc.collect()
                if old_data is None:
                    os.environ.pop("UTT_DATA_DIR", None)
                else:
                    os.environ["UTT_DATA_DIR"] = old_data

    asyncio.run(_run())
