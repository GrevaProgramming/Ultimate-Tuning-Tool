"""Dedicated Null, Cancellation & Resonance Premortem Suite for EQ (Step 7) & Phase/APF (Steps 8-9)."""

from __future__ import annotations

from pathlib import Path

import httpx
import numpy as np
import pytest

from backend.acoustic.crossovers import _filter_response_db
from backend.acoustic.eq_engine import (
    compute_system_headroom_plan,
    compute_weakest_speaker_target_shift,
    evaluate_channel_electrical_peak,
    fractional_octave_smooth,
    run_unsmoothed_eq_engine,
)
from backend.acoustic.phase import (
    first_order_apf_phase_deg,
    optimize_lr_apf,
    second_order_apf_phase_deg,
    solve_inter_pair_phase,
)
from backend.app import create_app
from backend.config import AppConfig, TriggerMode
from backend.session.models import ChannelConfig, DriverType, SpeakerSide
from dev_sim.faults import CabinAcousticsSpec, CabinNullSpec, HumanChaosSpec, SimScenarioConfig


def _log_freqs(n: int = 960, f0: float = 20.0, ppo: int = 96) -> np.ndarray:
    return f0 * np.power(2.0, np.arange(n, dtype=np.float64) / float(ppo))


# ---- 1. EQ Stage Torture Cases (Step 7) ----


def test_eq_comb_filtering_smooths_envelope_without_chasing_teeth() -> None:
    """Comb filtering (4-6 alternating peaks/dips in 1.5-8 kHz) should smooth envelope, not cut individual teeth."""
    freqs = _log_freqs()
    # Gentle +2.5 dB broad tilt plus 5 tightly spaced comb teeth across 1.5 - 8 kHz (delay ~0.95 ms)
    broad_tilt = 80.0 + 1.2 * np.log2(np.maximum(freqs, 20.0) / 1000.0)
    comb = np.zeros_like(freqs)
    hf_mask = (freqs >= 1400.0) & (freqs <= 8500.0)
    # Sum of 1 + 0.55*exp(-j*w*tau) produces alternating peaks (+3.8 dB) & deep notches (-7 dB) every ~1050 Hz
    delay_s = 0.00095
    h_comb = 1.0 + 0.55 * np.exp(-1j * 2.0 * np.pi * freqs * delay_s)
    comb_db = np.where(hf_mask, 20.0 * np.log10(np.maximum(np.abs(h_comb), 1e-4)), 0.0)
    mags = (broad_tilt + comb_db + comb).tolist()

    res = run_unsmoothed_eq_engine(
        frequencies_hz=freqs.tolist(),
        magnitude_db=mags,
        target_curve_id="audiofrog_wehmeyer",
        hpf_hz=1200.0,
        lpf_hz=18000.0,
        max_boost_db=4.5,
        max_bands=10,
    )

    comb_zone_surgical = [
        b for b in res.bands if b.role == "surgical_cut" and 1400.0 <= b.freq_hz <= 8500.0 and b.q >= 4.0
    ]
    assert len(comb_zone_surgical) <= 1, f"EQ chased comb teeth with surgical cuts: {comb_zone_surgical}"
    assert len(res.bands) <= 6, f"Filter count blew up on comb-filtered response: {len(res.bands)}"

    # Overall smoothed envelope RMS error in passband must improve
    f_arr = np.asarray(res.frequencies_hz)
    pb = (f_arr >= 1400.0) & (f_arr <= 15000.0)
    rms_bef = float(np.sqrt(np.mean((np.asarray(res.smoothed_db)[pb] - np.asarray(res.target_db)[pb]) ** 2)))
    pred_smooth_aft = fractional_octave_smooth(f_arr, np.asarray(res.predicted_db), fraction_oct=1.0 / 3.0)
    rms_aft = float(np.sqrt(np.mean((pred_smooth_aft[pb] - np.asarray(res.target_db)[pb]) ** 2)))
    assert rms_aft <= rms_bef


def test_eq_resonance_null_dipole_cuts_resonance_without_boosting_null() -> None:
    """High-Q +11 dB resonance adjacent (1/4 oct) to -20 dB null: cut resonance cleanly, 0 boost in null."""
    freqs = _log_freqs()
    res_freq = 800.0
    null_freq = 950.0  # ~1/4 octave above 800 Hz
    res_bw = res_freq / (2.355 * 8.0)  # Q=8
    null_bw = null_freq / (2.355 * 9.0)

    resonance = 11.0 * np.exp(-0.5 * ((freqs - res_freq) / res_bw) ** 2)
    null_dip = -20.0 * np.exp(-0.5 * ((freqs - null_freq) / null_bw) ** 2)
    mags = (80.0 + resonance + null_dip).tolist()

    res = run_unsmoothed_eq_engine(
        frequencies_hz=freqs.tolist(),
        magnitude_db=mags,
        target_curve_id="audiofrog_wehmeyer",
        hpf_hz=150.0,
        lpf_hz=4500.0,
        max_boost_db=4.5,
        max_bands=10,
    )

    cuts_near_res = [b for b in res.bands if b.gain_db <= -3.0 and abs(b.freq_hz - res_freq) / res_freq <= 0.10]
    assert cuts_near_res, f"Missing surgical cut for +11 dB resonance at {res_freq} Hz: {res.bands}"

    assert any(n.low_hz <= null_freq <= n.high_hz for n in res.null_masks), (
        f"Expected null mask covering {null_freq} Hz: {res.null_masks}"
    )

    for b in res.bands:
        if b.gain_db > 0:
            assert not any(n.low_hz <= b.freq_hz <= n.high_hz for n in res.null_masks), (
                f"Placed boost band {b} inside masked null: {res.null_masks}"
            )

    ch = ChannelConfig(
        id="FL_Midrange",
        label="Front Left Midrange",
        driver_type=DriverType.MIDRANGE,
        side=SpeakerSide.LEFT,
        pair_key="midrange",
        min_safe_hz=150.0,
    )
    band_dicts = [{"freq_hz": b.freq_hz, "gain_db": b.gain_db, "q": b.q, "role": b.role} for b in res.bands]
    hr = compute_system_headroom_plan([ch], {"FL_Midrange": band_dicts})
    assert hr.max_net_peak_db + hr.recommended_uniform_trim_db <= 0.05


def test_eq_asymmetric_lr_null_does_not_drag_weakest_anchor_or_boost_null() -> None:
    """Asymmetric L/R -18 dB narrow door null on Left must not drag target offset down or cause Left null boost."""
    freqs = _log_freqs()
    f_list = freqs.tolist()
    right_mags = np.full_like(freqs, 82.0).tolist()
    null_freq = 180.0
    null_bw = null_freq / (2.355 * 7.5)
    left_mags = (82.0 - 18.0 * np.exp(-0.5 * ((freqs - null_freq) / null_bw) ** 2)).tolist()

    specs = [
        ("FL_Midbass", "Front Left Midbass", f_list, left_mags, 80.0, 400.0),
        ("FR_Midbass", "Front Right Midbass", f_list, right_mags, 80.0, 400.0),
    ]
    plan = compute_weakest_speaker_target_shift(specs, target_curve_id="audiofrog_wehmeyer", max_boost_db=4.5)
    assert plan is not None
    assert plan.downward_shift_db <= 1.5, f"Narrow null dragged target anchor down by {plan.downward_shift_db} dB!"

    res_l = run_unsmoothed_eq_engine(
        frequencies_hz=f_list,
        magnitude_db=left_mags,
        target_curve_id="audiofrog_wehmeyer",
        hpf_hz=80.0,
        lpf_hz=400.0,
        max_boost_db=4.5,
        forced_target_offset_db=plan.system_offset_db,
    )
    assert any(n.low_hz <= null_freq <= n.high_hz for n in res_l.null_masks)
    for b in res_l.bands:
        if b.gain_db > 0:
            assert not any(n.low_hz <= b.freq_hz <= n.high_hz for n in res_l.null_masks)
            assert abs(b.freq_hz - null_freq) / null_freq > 0.12 or b.gain_db == 0.0


def test_eq_wide_shallow_dip_vs_narrow_deep_null() -> None:
    """Contrast wide shallow dip (-4.5 dB, Q=1.0) vs narrow deep null (-16 dB, Q=8.0)."""
    freqs = _log_freqs()
    # Wide dip at 350 Hz (Q=1.0 -> Gaussian sigma in log2 ~0.55 oct) + narrow null at 1200 Hz (Q=8.0)
    log2_ratio = np.log2(freqs / 350.0)
    wide_dip = -4.5 * np.exp(-0.5 * (log2_ratio / 0.55) ** 2)
    narrow_bw = 1200.0 / (2.355 * 8.0)
    narrow_null = -16.0 * np.exp(-0.5 * ((freqs - 1200.0) / narrow_bw) ** 2)
    mags = (80.0 + wide_dip + narrow_null).tolist()

    res = run_unsmoothed_eq_engine(
        frequencies_hz=freqs.tolist(),
        magnitude_db=mags,
        target_curve_id="harman_car",
        hpf_hz=120.0,
        lpf_hz=5000.0,
        max_boost_db=4.5,
        max_bands=10,
    )

    # Wide shallow dip near 350 Hz should be lifted gently within max_boost_db
    wide_lifts = [b for b in res.bands if b.gain_db >= 0.8 and 240.0 <= b.freq_hz <= 480.0]
    assert wide_lifts, f"Expected gentle boost on fixable wide/shallow 350 Hz dip: {res.bands}"
    assert all(b.gain_db <= 4.5 for b in wide_lifts)

    # Narrow null at 1200 Hz must be strictly masked with zero positive boost overlapping it
    assert any(n.low_hz <= 1200.0 <= n.high_hz for n in res.null_masks)
    for b in res.bands:
        if b.gain_db > 0:
            assert not any(n.low_hz <= b.freq_hz <= n.high_hz for n in res.null_masks)


def test_eq_subwoofer_cabin_mode_plus_trunk_cancellation() -> None:
    """Sub +12 dB cabin mode at 42 Hz adjacent to -15 dB notch at 70 Hz: clean cut, 0 notch boost, sub ceiling."""
    freqs = _log_freqs()
    mode_42 = 12.0 * np.exp(-0.5 * ((freqs - 42.0) / 4.2) ** 2)
    notch_70 = -15.0 * np.exp(-0.5 * ((freqs - 70.0) / 4.0) ** 2)
    mags = (84.0 + mode_42 + notch_70).tolist()

    res = run_unsmoothed_eq_engine(
        frequencies_hz=freqs.tolist(),
        magnitude_db=mags,
        target_curve_id="audiofrog_wehmeyer",
        hpf_hz=25.0,
        lpf_hz=100.0,
        max_boost_db=4.5,
        max_bands=10,
    )

    mode_cuts = [b for b in res.bands if b.gain_db <= -4.0 and 35.0 <= b.freq_hz <= 50.0]
    assert mode_cuts, f"Expected clean cut on +12 dB cabin mode at 42 Hz: {res.bands}"

    assert any(n.low_hz <= 70.0 <= n.high_hz for n in res.null_masks)
    for b in res.bands:
        if b.gain_db > 0:
            assert not any(n.low_hz <= b.freq_hz <= n.high_hz for n in res.null_masks)
            if b.freq_hz < 60.0:
                assert b.gain_db <= 1.5 + 1e-6
            elif b.freq_hz < 120.0:
                assert b.gain_db <= 3.0 + 1e-6


# ---- 2. Phase & All-Pass Stage Torture Cases (Steps 8 & 9) ----


def test_phase_non_min_phase_null_discontinuity_no_bogus_flip() -> None:
    """Abrupt 180 deg phase jump inside a deep geometric null at crossover must NOT fool Step 8 into polarity flip."""
    freqs = _log_freqs()
    f_list = freqs.tolist()
    xo_hz = 2500.0

    # Clean in-phase LR24 lower & upper magnitude + phase around 2500 Hz
    mag_lo = (82.0 + _filter_response_db(freqs, xo_hz, 24, "Linkwitz-Riley", "lpf")).tolist()
    null_freq = 2450.0
    null_bw = 110.0
    dip_shape = np.exp(-0.5 * ((freqs - null_freq) / null_bw) ** 2)
    mag_hi = (82.0 + _filter_response_db(freqs, xo_hz, 24, "Linkwitz-Riley", "hpf") - 18.0 * dip_shape).tolist()

    # Non-minimum-phase 180 deg phase discontinuity concentrated inside the null dip where magnitude collapses
    phase_lo = np.zeros_like(freqs)
    phase_hi = np.where(dip_shape > 0.35, -180.0, 0.0)

    inter = solve_inter_pair_phase(
        lower_label="front_midrange",
        upper_label="front_tweeter",
        crossover_hz=xo_hz,
        lower_freqs_hz=f_list,
        lower_phase_deg=phase_lo.tolist(),
        upper_freqs_hz=f_list,
        upper_phase_deg=phase_hi.tolist(),
        lower_channel_ids=["FL_Midrange", "FR_Midrange"],
        lower_mag_db=mag_lo,
        upper_mag_db=mag_hi,
    )
    assert inter is not None
    assert inter.geometric_null_detected is True
    assert inter.invert_lower_polarity is False
    assert abs(inter.recommended_delay_tweak_ms) <= 0.15


def test_phase_resonance_induced_phase_swing_near_crossover() -> None:
    """High-Q +10 dB resonance 1/3 oct above 300 Hz crossover must NOT stop Step 8 from catching 180 deg inversion."""
    freqs = _log_freqs()
    xo_hz = 300.0
    res_hz = 385.0  # ~1/3 oct above 300 Hz

    mag_lo = (82.0 + _filter_response_db(freqs, xo_hz, 24, "Linkwitz-Riley", "lpf")).tolist()
    res_shape = np.exp(-0.5 * ((freqs - res_hz) / 22.0) ** 2)
    mag_hi = (82.0 + _filter_response_db(freqs, xo_hz, 24, "Linkwitz-Riley", "hpf") + 10.0 * res_shape).tolist()

    # True 180 deg inversion on lower driver, while upper driver has localized steep phase swing around 385 Hz resonance
    phase_lo = np.full_like(freqs, -180.0)
    res_phase_swing = -140.0 / (1.0 + np.exp(-(freqs - res_hz) / 14.0)) - 20.0
    # Subtract nominal off-band step so at xo_hz=300 phase_hi ~ 0 deg while 385 Hz rotates steeply
    phase_hi = np.where(freqs >= 340.0, res_phase_swing + 20.0, 0.0)

    inter = solve_inter_pair_phase(
        lower_label="front_midbass",
        upper_label="front_midrange",
        crossover_hz=xo_hz,
        lower_freqs_hz=freqs.tolist(),
        lower_phase_deg=phase_lo.tolist(),
        upper_freqs_hz=freqs.tolist(),
        upper_phase_deg=phase_hi.tolist(),
        lower_channel_ids=["FL_Midbass", "FR_Midbass"],
        lower_mag_db=mag_lo,
        upper_mag_db=mag_hi,
    )
    assert inter is not None
    assert inter.invert_lower_polarity is True
    assert inter.phase_diff_after_deg < 35.0


@pytest.mark.asyncio
async def test_phase_single_side_crossover_null_sub_midbass_wizard(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Single-side FL_Midbass 80 Hz null must trigger Step 8 advisory while Sub-to-Midbass Wizard still converges."""
    monkeypatch.setenv("UTT_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("UTT_DEV_SIM", "1")
    monkeypatch.delenv("REW_CAR_TUNER_DATA_DIR", raising=False)

    app = create_app(AppConfig(trigger_mode=TriggerMode.AUTO, sweep_timeout_seconds=10.0))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://utt.sim") as client:
        sc = SimScenarioConfig(
            name="single_side_xo_null_wizard",
            topology_preset="2way_front_sub",
            cabin=CabinAcousticsSpec(
                ambient_noise_floor_db=40.0,
                nulls=[
                    CabinNullSpec(
                        freq_hz=80.0,
                        depth_db=18.0,
                        bandwidth_hz=5.0,
                        channel_ids=["FL_Midbass"],
                    )
                ],
            ),
            human_chaos=HumanChaosSpec(),
        )
        await client.post("/api/dev/sim/reset", json=sc.model_dump())
        sess = (await client.post("/api/sessions", json={"name": "SingleSideNull", "topology_preset": "2way_front_sub"})).json()
        sid = sess["session_id"]

        # Configure realistic 80 Hz sub/midbass crossovers
        for cid, hpf, lpf in (
            ("FL_Tweeter", 3200.0, None),
            ("FR_Tweeter", 3200.0, None),
            ("FL_Midbass", 80.0, 3200.0),
            ("FR_Midbass", 80.0, 3200.0),
            ("Subwoofer", 25.0, 80.0),
        ):
            payload = {"hpf_hz": hpf, "hpf_slope_db": 24, "hpf_type": "Linkwitz-Riley"}
            if lpf is not None:
                payload.update({"lpf_hz": lpf, "lpf_slope_db": 24, "lpf_type": "Linkwitz-Riley"})
            await client.patch(f"/api/sessions/{sid}/channels/{cid}/dsp", json=payload)

        # Ruler delays so Sub is near physical alignment with slight offset
        await client.post(
            f"/api/sessions/{sid}/ruler-ta",
            json={
                "distances_cm": {
                    "FL_Tweeter": 86.0,
                    "FR_Tweeter": 120.0,
                    "FL_Midbass": 104.0,
                    "FR_Midbass": 136.0,
                    "Subwoofer": 176.0,
                }
            },
        )
        await client.post("/api/dev/sim/sync-dsp", json={"session_id": sid})

        # Step 8 phase sweeps for all channels
        cur_chs = (await client.get(f"/api/sessions/{sid}")).json()["channels"]
        for ch in cur_chs:
            await client.post(
                f"/api/sessions/{sid}/measure/phase",
                json={
                    "channel_id": ch["id"],
                    "start_freq_hz": float(ch["min_safe_hz"]),
                    "end_freq_hz": 20000.0 if ch["driver_type"] != "subwoofer" else 500.0,
                    "level_dbfs": -24.0,
                    "use_acoustic_timing_ref": True,
                },
            )
        ph_solve = (await client.post(f"/api/sessions/{sid}/solve/phase")).json()
        assert any(ip.get("geometric_null_detected") for ip in ph_solve["inter_pair"])
        assert any("Geometric null detected in crossover range" in w for w in ph_solve["warnings"])

        # Now run BOTH Max Summation & Inverted Null Sub-to-Midbass Wizard on combined L+R+Sub
        for mode in ("max_summation", "inverted_null"):
            cur_s = (await client.get(f"/api/sessions/{sid}")).json()
            sub_ch = next(c for c in cur_s["channels"] if c["driver_type"] == "subwoofer")
            delay = float(sub_ch["dsp_state"]["delay_ms"])
            inv = mode == "inverted_null"
            history = []
            advice = None
            for _ in range(10):
                trial_chs = []
                for c in cur_s["channels"]:
                    cc = dict(c)
                    if cc["id"] == sub_ch["id"]:
                        cc["dsp_state"] = {**cc["dsp_state"], "delay_ms": delay, "inverted": inv}
                    trial_chs.append(cc)
                await client.post("/api/dev/sim/sync-dsp", json={"channels": trial_chs})
                await client.post("/api/dev/sim/rta-label", json={"label": f"{sub_ch['id']}_sub_align_{len(history) + 1}"})
                resp = (
                    await client.post(
                        f"/api/sessions/{sid}/phase/sub-align/measure",
                        json={"mode": mode, "trial_delay_ms": delay, "trial_inverted": inv, "history": history},
                    )
                ).json()
                history.append(resp["trial"])
                advice = resp["advice"]
                if advice["converged"]:
                    break
                delay = float(advice["recommended_delay_ms"])
                inv = bool(advice["recommended_inverted"])
            assert advice is not None
            assert advice["converged"] is True
            assert advice["out_of_cycle_guard"] is False
            assert abs(advice["crossover_hz"] - 80.0) < 0.5


def test_apf_true_positive_fixable_lr_mismatch() -> None:
    """Clean 2nd-order L/R all-pass asymmetry (850 Hz, Q=1.0) in 300-2500 Hz must be recovered accurately."""
    freqs = _log_freqs()
    # Suppose Right channel suffered a 2nd-order all-pass lag around 850 Hz relative to Left
    true_lag_deg = second_order_apf_phase_deg(freqs, 850.0, 1.0)
    p_left = np.zeros_like(freqs)
    p_right = ((true_lag_deg + 180.0) % 360.0) - 180.0

    rec = optimize_lr_apf(
        pair_key="front_midrange",
        left_channel_id="FL_Midrange",
        right_channel_id="FR_Midrange",
        left_freqs_hz=freqs.tolist(),
        left_phase_deg=p_left.tolist(),
        right_freqs_hz=freqs.tolist(),
        right_phase_deg=p_right.tolist(),
        passband_lo_hz=300.0,
        passband_hi_hz=2500.0,
    )
    assert rec is not None
    assert rec.beneficial is True
    assert rec.rms_phase_error_after_deg < rec.rms_phase_error_before_deg - 15.0
    assert rec.rms_phase_error_after_deg < 15.0
    assert rec.peak_group_delay_ms <= 12.0


def test_apf_true_negative_unfixable_null_resonance_chaos() -> None:
    """Abrupt cancellation jumps + ringing phase wraps must be rejected (beneficial=False, 0 ms extra GD)."""
    freqs = _log_freqs()
    p_right = np.zeros_like(freqs)
    jump1 = np.where((freqs >= 450.0) & (freqs <= 530.0), -170.0, 0.0)
    jump2 = np.where((freqs >= 1100.0) & (freqs <= 1280.0), 165.0, 0.0)
    ringing = 140.0 * np.sin(9.0 * np.log2(freqs / 300.0))
    p_left = ((jump1 + jump2 + ringing + 180.0) % 360.0) - 180.0

    rec = optimize_lr_apf(
        pair_key="front_midrange",
        left_channel_id="FL_Midrange",
        right_channel_id="FR_Midrange",
        left_freqs_hz=freqs.tolist(),
        left_phase_deg=p_left.tolist(),
        right_freqs_hz=freqs.tolist(),
        right_phase_deg=p_right.tolist(),
        passband_lo_hz=300.0,
        passband_hi_hz=2500.0,
    )
    assert rec is not None
    assert rec.beneficial is False
    assert rec.peak_group_delay_ms == 0.0
    assert rec.rms_phase_error_after_deg == rec.rms_phase_error_before_deg
