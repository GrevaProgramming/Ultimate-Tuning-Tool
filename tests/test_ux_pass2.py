"""Tests for Pass 2 UX & Workflow features: Step 0 Test Tones, Quiet Channel-ID Pink Noise & Pass 2 Lock."""

from __future__ import annotations

import asyncio
import gc
import os
import tempfile

import httpx
import numpy as np
import pytest

from backend.app import create_app
from backend.audio.generator import SignalType, generate_signal_block
from backend.config import AppConfig
from backend.diagnostics import close_diagnostics_handlers


def test_sine_test_tone_generator_frequencies_and_levels() -> None:
    """1 kHz, 40 Hz, and 50 Hz sine tones must hit target frequency and exact dBFS scaling."""
    sr = 48000
    for sig, expected_hz in (
        (SignalType.SINE_1KHZ, 1000.0),
        (SignalType.SINE_40HZ, 40.0),
        (SignalType.SINE_50HZ, 50.0),
    ):
        blk_0 = generate_signal_block(sig, frames=sr, sample_rate=sr, level_dbfs=0.0, allow_full_scale=True)
        blk_m5 = generate_signal_block(sig, frames=sr, sample_rate=sr, level_dbfs=-5.0, allow_full_scale=True)
        blk_m10 = generate_signal_block(sig, frames=sr, sample_rate=sr, level_dbfs=-10.0, allow_full_scale=True)

        assert blk_0.shape == (sr, 2)
        spec = np.abs(np.fft.rfft(blk_0[:, 0]))
        freqs = np.fft.rfftfreq(sr, d=1.0 / sr)
        peak_hz = float(freqs[int(np.argmax(spec))])
        assert peak_hz == pytest.approx(expected_hz, abs=1.0)

        assert float(np.max(np.abs(blk_0))) == pytest.approx(0.999, abs=0.01)
        assert float(np.max(np.abs(blk_m5))) == pytest.approx(10.0 ** (-5.0 / 20.0), abs=0.01)
        assert float(np.max(np.abs(blk_m10))) == pytest.approx(10.0 ** (-10.0 / 20.0), abs=0.01)

    # Pink noise remains hard-capped at -6.0 dBFS even if 0 dBFS is requested
    pink = generate_signal_block(SignalType.PINK_MONO, frames=sr, sample_rate=sr, level_dbfs=0.0, allow_full_scale=True)
    rms_db = 20.0 * np.log10(float(np.sqrt(np.mean(pink[:, 0] ** 2))) + 1e-12)
    assert rms_db <= -5.5


def test_channel_id_pink_noise_and_pass2_ta_lock() -> None:
    """Verify quiet band-limited channel-ID params, signal status route, and Pass 2 TA lock before Pass 1."""
    async def _run() -> None:
        old_data = os.environ.get("UTT_DATA_DIR")
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmpdir:
            close_diagnostics_handlers()
            os.environ["UTT_DATA_DIR"] = tmpdir
            app = None
            try:
                app = create_app(config=AppConfig())
                async with httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app),
                    base_url="http://utt.test",
                ) as client:
                    st = await client.get("/api/audio/signal/status")
                    st.raise_for_status()
                    assert st.json()["playing"] is False

                    sess = (
                        await client.post(
                            "/api/sessions",
                            json={"name": "Pass2 Test", "topology_preset": "2way_front_sub"},
                        )
                    ).json()
                    sid = sess["session_id"]

                    # Verify band-limited safe HPF + quiet level enforcement for tweeter, midbass, subwoofer, & stereo pair
                    r_tw = await client.post(
                        f"/api/sessions/{sid}/audio/channel-id",
                        json={"channel_id": "FL_Tweeter", "level_dbfs": -5.0, "dry_run": True},
                    )
                    r_tw.raise_for_status()
                    d_tw = r_tw.json()
                    assert d_tw["highpass_hz"] >= 600.0
                    assert d_tw["signal_type"] == "pink_left"
                    assert d_tw["level_dbfs"] <= -18.0

                    r_mb = await client.post(
                        f"/api/sessions/{sid}/audio/channel-id",
                        json={"channel_id": "FR_Midbass", "dry_run": True},
                    )
                    r_mb.raise_for_status()
                    assert r_mb.json()["highpass_hz"] >= 40.0
                    assert r_mb.json()["signal_type"] == "pink_right"

                    r_pair = await client.post(
                        f"/api/sessions/{sid}/audio/channel-id",
                        json={"pair_key": "tweeter", "dry_run": True},
                    )
                    r_pair.raise_for_status()
                    assert r_pair.json()["signal_type"] == "uncorrelated_pink"
                    assert r_pair.json()["highpass_hz"] >= 600.0

                    # Pass 2 trace-based TA must be rejected (422) before Pass 1 TA has completed
                    r_p2_locked = await client.post(
                        f"/api/sessions/{sid}/solve/impulse-ta",
                        json={"pass_number": 2, "include_midbass": True},
                    )
                    assert r_p2_locked.status_code == 422

                    # Capture Pass 1 mock sweeps -> Solve Pass 1 -> Now Pass 2 unlocks
                    for ch_id in ("FL_Tweeter", "FR_Tweeter", "FL_Midbass", "FR_Midbass"):
                        m1 = await client.post(
                            f"/api/sessions/{sid}/measure/listening-position",
                            json={
                                "channel_id": ch_id,
                                "start_freq_hz": 2500 if "Tweeter" in ch_id else 80,
                                "end_freq_hz": 20000,
                                "level_dbfs": -20,
                                "pass_number": 1,
                                "crossovers_active": True,
                                "use_mock": True,
                            },
                        )
                        m1.raise_for_status()

                    r_p1 = await client.post(
                        f"/api/sessions/{sid}/solve/impulse-ta",
                        json={"pass_number": 1, "include_midbass": True},
                    )
                    r_p1.raise_for_status()
                    assert "1" in r_p1.json()["session"]["last_ta_solve_sig"]

                    # Capture Pass 2 sweep and confirm Pass 2 now succeeds cleanly
                    for ch_id in ("FL_Tweeter", "FR_Tweeter", "FL_Midbass", "FR_Midbass"):
                        m2 = await client.post(
                            f"/api/sessions/{sid}/measure/listening-position",
                            json={
                                "channel_id": ch_id,
                                "start_freq_hz": 2500 if "Tweeter" in ch_id else 80,
                                "end_freq_hz": 20000,
                                "level_dbfs": -20,
                                "pass_number": 2,
                                "crossovers_active": True,
                                "use_mock": True,
                            },
                        )
                        m2.raise_for_status()

                    r_p2 = await client.post(
                        f"/api/sessions/{sid}/solve/impulse-ta",
                        json={"pass_number": 2, "include_midbass": True},
                    )
                    r_p2.raise_for_status()
            finally:
                app = None
                gc.collect()
                close_diagnostics_handlers()
                if old_data is None:
                    os.environ.pop("UTT_DATA_DIR", None)
                else:
                    os.environ["UTT_DATA_DIR"] = old_data

    asyncio.run(_run())
