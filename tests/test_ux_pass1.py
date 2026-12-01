"""Tests for Pass 1 UX & Workflow features: Mic Ranking, Iterate Mode Math, and Preset Vault."""

from __future__ import annotations

import asyncio
import base64
import gc
import os
import tempfile

import httpx
import numpy as np
import pytest

from backend.acoustic.eq_engine import parse_rew_peq_txt, rbj_peaking_eq_mag_db, run_unsmoothed_eq_engine
from backend.app import create_app
from backend.audio.devices import AudioDeviceInfo, classify_driver_tier, rank_audio_inputs
from backend.config import AppConfig
from backend.diagnostics import close_diagnostics_handlers
from backend.session.models import DriverType, TuningMode


def test_mic_auto_recommender_and_wasapi_ranking() -> None:
    """Windows duplicates of USB mics & XLR interfaces must rank WASAPI Exclusive #1 with explanation."""
    devices = [
        AudioDeviceInfo(
            index=0,
            name="Microphone Array (Realtek High Definition Audio)",
            hostapi="MME",
            max_input_channels=2,
            max_output_channels=0,
            default_samplerate=48000,
            is_default_input=True,
        ),
        AudioDeviceInfo(
            index=1,
            name="Microphone (UMIK-1 Gain: 18dB)",
            hostapi="MME",
            max_input_channels=2,
            max_output_channels=0,
            default_samplerate=48000,
        ),
        AudioDeviceInfo(
            index=2,
            name="Microphone (UMIK-1 Gain: 18dB)",
            hostapi="Windows DirectSound",
            max_input_channels=2,
            max_output_channels=0,
            default_samplerate=48000,
        ),
        AudioDeviceInfo(
            index=3,
            name="Focusrite Scarlett 2i2 USB",
            hostapi="Windows WASAPI",
            max_input_channels=2,
            max_output_channels=0,
            default_samplerate=48000,
        ),
        AudioDeviceInfo(
            index=4,
            name="Microphone (UMIK-1 Gain: 18dB)",
            hostapi="Windows WASAPI",
            max_input_channels=2,
            max_output_channels=0,
            default_samplerate=48000,
        ),
        AudioDeviceInfo(
            index=5,
            name="Audient iD14",
            hostapi="Windows WDM-KS",
            max_input_channels=2,
            max_output_channels=0,
            default_samplerate=48000,
        ),
    ]
    ranked = rank_audio_inputs(devices)
    assert ranked[0].index == 4
    assert ranked[0].is_top_recommendation is True
    assert ranked[0].is_recommended_mic is True
    assert ranked[0].driver_tier == 0
    assert "WASAPI" in (ranked[0].recommendation_reason or "")
    assert "bypasses Windows mixer" in (ranked[0].recommendation_reason or "")

    # XLR interface tier follows calibrated USB mics when both on WASAPI
    idx_scarlett = next(i for i, d in enumerate(ranked) if d.index == 3)
    idx_realtek = next(i for i, d in enumerate(ranked) if d.index == 0)
    assert idx_scarlett < idx_realtek
    assert classify_driver_tier("EXCL: Dayton UMM-6", "") == 0


def test_iterate_mode_peq_parsing_and_subtraction_unification() -> None:
    """Subtracting an active REW PEQ .txt curve must recover the raw underlying response for unified EQ."""
    peq_txt = (
        "Filter Settings file\n"
        "Equaliser: Generic\n"
        "Filter  1: ON  PK       Fc    620.0 Hz  Gain  -6.50 dB  Q  5.00\n"
        "Filter  2: ON  PK       Fc   1800.0 Hz  Gain  +3.00 dB  Q  2.50\n"
    )
    bands = parse_rew_peq_txt(peq_txt)
    assert len(bands) == 2
    assert bands[0]["freq_hz"] == 620.0
    assert bands[0]["gain_db"] == -6.5

    freqs = (20.0 * np.power(2.0, np.arange(384) / 48.0)).astype(float)
    # Physical raw car response has a +7 dB spike at 620 Hz
    raw_physical = 80.0 + 7.0 * np.exp(-0.5 * ((freqs - 620.0) / 35.0) ** 2)
    # Measured trace with Filter 1 (-6.5 dB @ 620 Hz) already active in DSP looks nearly flat at 620 Hz
    active_mag = rbj_peaking_eq_mag_db(freqs, 620.0, -6.5, 5.0)
    measured_with_active_eq = raw_physical + active_mag

    res = run_unsmoothed_eq_engine(
        frequencies_hz=freqs.tolist(),
        magnitude_db=measured_with_active_eq.tolist(),
        target_curve_id="resonix_accurate",
        hpf_hz=80.0,
        lpf_hz=3000.0,
        existing_peq_bands=[bands[0]],
    )
    # Unsmoothed raw curve inside UTT result should have the raw +7 dB spike recovered after subtracting -6.5 dB!
    idx_620 = int(np.argmin(np.abs(np.asarray(res.frequencies_hz) - 620.0)))
    assert res.raw_db[idx_620] > 85.0
    # And the unified filter set should place a cut near 620 Hz instead of wasting bands stacked
    assert any(abs(b.freq_hz - 620.0) < 90.0 and b.gain_db < -2.0 for b in res.bands)


def test_iterate_mode_endpoints_and_preset_vault_rolling_20_with_stars() -> None:
    """Verify Iterate Mode slope check / TA delta / PEQ import routes and Vault rolling-20 + star keep."""
    async def _run() -> None:
        old_data = os.environ.get("UTT_DATA_DIR")
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmpdir:
            close_diagnostics_handlers()
            os.environ["UTT_DATA_DIR"] = tmpdir
            app = None
            try:
                app = create_app(config=AppConfig())
                store = app.state.store
                async with httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app),
                    base_url="http://utt.test",
                ) as client:
                    # 1. Create Iterate Mode session and import existing baseline DSP
                    r_sess = await client.post(
                        "/api/sessions",
                        json={"name": "Iterate Car", "topology_preset": "2way_front_sub", "tuning_mode": "iterate"},
                    )
                    r_sess.raise_for_status()
                    sid = r_sess.json()["session_id"]

                    r_base = await client.post(
                        f"/api/sessions/{sid}/baseline-dsp",
                        json={
                            "channels": [
                                {"channel_id": "FL_Midbass", "hpf_hz": 80, "lpf_hz": 2500, "delay_ms": 1.40, "gain_db": -1.5, "inverted": False},
                                {"channel_id": "FR_Midbass", "hpf_hz": 80, "lpf_hz": 2500, "delay_ms": 0.60, "gain_db": 0.0, "inverted": False},
                                {"channel_id": "FL_Tweeter", "hpf_hz": 2500, "delay_ms": 1.80, "gain_db": -3.0, "inverted": False},
                                {"channel_id": "FR_Tweeter", "hpf_hz": 2500, "delay_ms": 1.10, "gain_db": -3.0, "inverted": False},
                                {"channel_id": "Subwoofer", "hpf_hz": 25, "lpf_hz": 80, "delay_ms": 0.0, "gain_db": 0.0, "inverted": False},
                            ]
                        },
                    )
                    r_base.raise_for_status()
                    assert r_base.json()["tuning_mode"] == "iterate"

                    # Save synthetic traces matching 24 dB/oct LR at 80 Hz HPF and 2500 Hz LPF on FL_Midbass
                    from backend.rew_bridge.models import DistortionData, FrequencyResponseData, MeasurementBundle, MeasurementSummary
                    from backend.session.models import TraceStage

                    freqs = 20.0 * np.power(2.0, np.arange(480) / 48.0)
                    lr24_hp = 20.0 * np.log10(((freqs / 80.0) ** 4) / (1.0 + (freqs / 80.0) ** 4) + 1e-6)
                    lr24_lp = 20.0 * np.log10(((2500.0 / freqs) ** 4) / (1.0 + (2500.0 / freqs) ** 4) + 1e-6)
                    mags_mb = 80.0 + lr24_hp + lr24_lp
                    store.save_trace(
                        session_id=sid,
                        channel_id="FL_Midbass",
                        stage=TraceStage.RAW,
                        bundle=MeasurementBundle(
                            summary=MeasurementSummary(id="m1", title="FL_Midbass_Raw"),
                            frequency_response=FrequencyResponseData(
                                frequencies_hz=freqs.tolist(),
                                magnitude_db=mags_mb.tolist(),
                                phase_deg=[0.0] * len(freqs),
                                start_freq_hz=20.0,
                                ppo=48,
                            ),
                        ),
                    )
                    store.save_trace(
                        session_id=sid,
                        channel_id="FL_Midbass",
                        stage=TraceStage.NEARFIELD_DISTORTION,
                        bundle=MeasurementBundle(
                            summary=MeasurementSummary(id="m2", title="FL_Midbass_NF"),
                            distortion=DistortionData(frequencies_hz=[30, 50, 80, 120, 200], thd_percent=[12.0, 4.5, 0.8, 0.4, 0.3]),
                        ),
                    )

                    r_lc = await client.post(f"/api/sessions/{sid}/solve/lower-crossovers", json={})
                    r_lc.raise_for_status()
                    mb_lc = next(a for a in r_lc.json()["analyses"] if a["pair_key"] == "midbass")
                    assert mb_lc["slopes_look_good"] is True
                    assert "Slopes look good" in (mb_lc["status_message"] or "")
                    assert mb_lc["electrical_hpf_hz"] == 80.0

                    r_uc = await client.post(f"/api/sessions/{sid}/solve/upper-crossovers")
                    r_uc.raise_for_status()
                    mb_uc = next(a for a in r_uc.json()["analyses"] if a["channel_id"] == "FL_Midbass")
                    assert mb_uc["slopes_look_good"] is True
                    assert mb_uc["electrical_lpf_hz"] == 2500.0

                    # Impulse TA delta reporting preserves imported delays cleanly
                    r_ta = await client.post(
                        f"/api/sessions/{sid}/solve/impulse-ta",
                        json={
                            "pass_number": 1,
                            "include_midbass": True,
                            "measured_peaks_ms": {"FL_Tweeter": 3.2, "FR_Tweeter": 3.4, "FL_Midbass": 3.5, "FR_Midbass": 3.6},
                        },
                    )
                    r_ta.raise_for_status()
                    ta_json = r_ta.json()
                    assert "FL_Tweeter" in ta_json["delay_deltas"]
                    assert ta_json["delay_deltas"]["FL_Tweeter"]["before_ms"] == 1.8
                    assert ta_json["delay_deltas"]["FL_Tweeter"]["after_ms"] == ta_json["delays_ms"]["FL_Tweeter"]

                    # Import PEQ and verify unified EQ route flag
                    peq_txt = "Filter  1: ON  PK       Fc   620.0 Hz  Gain  -5.00 dB  Q  4.00\n"
                    r_imp_peq = await client.post(
                        f"/api/sessions/{sid}/channels/FL_Midbass/import-peq",
                        json={"filename": "fl_mb.txt", "content": peq_txt},
                    )
                    r_imp_peq.raise_for_status()
                    r_eq = await client.post(
                        f"/api/sessions/{sid}/solve/eq",
                        json={"channel_id": "FL_Midbass"},
                    )
                    r_eq.raise_for_status()
                    assert r_eq.json()["used_imported_peq_subtraction"] is True

                    # 2. Preset Vault: 2 starred + 22 unstarred -> 20 unstarred kept, 2 oldest pruned, stars safe!
                    starred_ids: list[str] = []
                    for i in range(2):
                        b64 = base64.b64encode(f"STAR_PRESET_{i}".encode()).decode()
                        up = await client.post(
                            f"/api/sessions/{sid}/presets",
                            json={"title": f"Keeper {i}", "step_tag": "before_ta", "filename": f"keep_{i}.afpx", "content_base64": b64, "starred": True},
                        )
                        up.raise_for_status()
                        starred_ids.append(up.json()["snapshot_id"])

                    unstarred_ids: list[str] = []
                    for i in range(22):
                        b64 = base64.b64encode(f"AUTO_{i:02d}".encode()).decode()
                        up = await client.post(
                            f"/api/sessions/{sid}/presets",
                            json={"step_tag": "after_eq", "filename": f"auto_{i:02d}.xml", "content_base64": b64, "starred": False},
                        )
                        up.raise_for_status()
                        unstarred_ids.append(up.json()["snapshot_id"])

                    all_presets = (await client.get(f"/api/sessions/{sid}/presets")).json()
                    starred_only = (await client.get(f"/api/sessions/{sid}/presets?starred_only=true")).json()
                    assert len(starred_only) == 2
                    assert len(all_presets) == 22  # 20 unstarred + 2 starred
                    kept_ids = {p["snapshot_id"] for p in all_presets}
                    for sid_star in starred_ids:
                        assert sid_star in kept_ids
                    # First two unstarred should have been pruned
                    assert unstarred_ids[0] not in kept_ids
                    assert unstarred_ids[1] not in kept_ids

                    # Download & delete
                    dl = await client.get(f"/api/sessions/{sid}/presets/{starred_ids[0]}/download")
                    assert dl.status_code == 200
                    assert dl.content == b"STAR_PRESET_0"

                    d_del = await client.delete(f"/api/sessions/{sid}/presets/{unstarred_ids[-1]}")
                    assert d_del.status_code == 200
                    assert len((await client.get(f"/api/sessions/{sid}/presets")).json()) == 21
            finally:
                app = None
                gc.collect()
                close_diagnostics_handlers()
                if old_data is None:
                    os.environ.pop("UTT_DATA_DIR", None)
                else:
                    os.environ["UTT_DATA_DIR"] = old_data

    asyncio.run(_run())
