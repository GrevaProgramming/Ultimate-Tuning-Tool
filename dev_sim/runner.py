"""Autonomous Step 0 -> Step 9 CLI & programmatic test runner for dev_sim."""

from __future__ import annotations

import argparse
import asyncio
import gc
import json
import os
from pathlib import Path
import random
import sys
import tempfile
import time
from typing import Any, Literal, Optional
import uuid

import httpx

from backend.acoustic.targets import list_target_curves
from backend.config import AppConfig, TriggerMode
from backend.diagnostics import close_diagnostics_handlers
from dev_sim.faults import (
    CabinAcousticsSpec,
    CabinNullSpec,
    CabinSpikeSpec,
    DspConstraintSpec,
    HumanChaosSpec,
    ProtocolFaultSpec,
    SimScenarioConfig,
    TraceOverrideSpec,
)
from dev_sim.grader import BatchGradeReport, GradeReport, evaluate_scenario
from dev_sim.virtual_car import _default_drivers_for_topology

SCENARIOS_DIR = Path(__file__).resolve().parent / "scenarios"


def load_scenario(path: str | Path) -> SimScenarioConfig:
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    return SimScenarioConfig.model_validate(raw)


def _sweep_bounds(ch: dict[str, Any]) -> tuple[float, float]:
    """Compute safe sweep start/end frequencies honoring channel.min_safe_hz."""
    dtype = str(ch.get("driver_type", "midbass"))
    min_safe = float(ch.get("min_safe_hz") or 40.0)
    if dtype == "tweeter":
        return min_safe, 20000.0
    if dtype == "midrange":
        return min_safe, 20000.0
    if dtype == "midbass":
        return min_safe, 12000.0
    if dtype == "subwoofer":
        return max(18.0, min_safe), 500.0
    return min_safe, 20000.0


def list_builtin_scenarios() -> list[Path]:
    return sorted(SCENARIOS_DIR.glob("*.json"))


def generate_fuzz_scenarios(count: int, seed: int = 42) -> list[SimScenarioConfig]:
    """Generate deterministic randomized vehicle, cabin, DSP, and adversarial chaos configs."""
    rng = random.Random(seed)
    topologies = ("3way_front_sub", "2way_front_sub", "2way_front")
    target_curves = tuple(c.id for c in list_target_curves())
    sub_xo_choices: list[Optional[float]] = [None, 50.0, 80.0, 120.0]
    cal_modes: tuple[
        Literal[
            "valid_90deg",
            "comma_delimited",
            "corrupt_sens",
            "out_of_range",
            "malformed",
            "double_cal_rew",
        ],
        ...,
    ] = (
        "valid_90deg",
        "comma_delimited",
        "corrupt_sens",
        "out_of_range",
        "malformed",
        "double_cal_rew",
    )
    scenarios: list[SimScenarioConfig] = []

    for i in range(count):
        topo = topologies[i % len(topologies)]
        curve_id = target_curves[i % len(target_curves)]
        drivers = _default_drivers_for_topology(topo)
        extreme_ta = rng.random() < 0.25

        for drv in drivers:
            if extreme_ta and drv.driver_type == "tweeter" and drv.side == "left":
                drv.distance_cm = round(rng.uniform(48.0, 68.0), 1)
            elif extreme_ta and drv.driver_type == "subwoofer":
                drv.distance_cm = round(rng.uniform(210.0, 265.0), 1)
            else:
                drv.distance_cm = round(max(45.0, drv.distance_cm + rng.uniform(-18.0, 18.0)), 1)

            drv.sensitivity_db = round(drv.sensitivity_db + rng.uniform(-4.5, 4.5), 1)

            # Non-standard natural roll-off limits within realistic physical bounds
            if drv.driver_type == "midbass":
                scale = rng.uniform(0.85, 1.30)
                drv.fs_hz = round(drv.fs_hz * scale, 1)
                drv.natural_lf_hz = round(drv.natural_lf_hz * scale, 1)
                drv.thd_fs_knee_hz = round((drv.thd_fs_knee_hz or 70.0) * scale, 1)
                drv.natural_hf_hz = round(drv.natural_hf_hz * rng.uniform(0.82, 1.22), 1)
            elif drv.driver_type == "tweeter":
                t_scale = rng.uniform(0.90, 1.25)
                drv.natural_lf_hz = round(drv.natural_lf_hz * t_scale, 1)
                drv.thd_fs_knee_hz = round((drv.thd_fs_knee_hz or 1700.0) * t_scale, 1)

            if rng.random() < 0.20:
                drv.polarity_inverted = True

        # Dedicated inverted sub or midbass polarity adversity (35%)
        if rng.random() < 0.35:
            low_drvs = [d for d in drivers if d.driver_type in ("subwoofer", "midbass")]
            if low_drvs:
                rng.choice(low_drvs).polarity_inverted = True

        # Severe L/R SPL imbalance (35%): 6 to 11.5 dB mismatch on a stereo pair
        if rng.random() < 0.35:
            pair_choices = [d for d in drivers if d.side in ("left", "right")]
            if pair_choices:
                imbal_drv = rng.choice(pair_choices)
                imbal_drv.sensitivity_db = round(imbal_drv.sensitivity_db - rng.uniform(6.0, 11.5), 1)

        # Optional randomized weak speaker
        if rng.random() < 0.40 and drivers:
            weak = rng.choice(drivers)
            weak.sensitivity_db -= round(rng.uniform(3.5, 6.5), 1)

        noise_floor = rng.choice([38.0, 44.0, 52.0, 62.0, 72.0, 76.0])
        nulls = [
            CabinNullSpec(
                freq_hz=round(rng.uniform(110.0, 900.0), 1),
                depth_db=round(rng.uniform(10.0, 18.0), 1),
                bandwidth_hz=round(rng.uniform(6.0, 14.0), 1),
            )
        ]
        # Deep crossover cancellation nulls (40%)
        if rng.random() < 0.40:
            xo_null_hz = rng.choice([75.0, 90.0, 280.0, 340.0, 2400.0, 3100.0])
            nulls.append(
                CabinNullSpec(
                    freq_hz=round(xo_null_hz * rng.uniform(0.92, 1.08), 1),
                    depth_db=round(rng.uniform(14.0, 22.0), 1),
                    bandwidth_hz=round(rng.uniform(8.0, 16.0), 1),
                )
            )
        spikes = [
            CabinSpikeSpec(
                freq_hz=round(rng.uniform(350.0, 3200.0), 1),
                gain_db=round(rng.uniform(6.0, 12.0), 1),
                bandwidth_hz=round(rng.uniform(12.0, 24.0), 1),
            )
        ]

        # High-Q panel resonance (+8 to +14 dB, Q 6-12) adjacent to tight -15 to -24 dB null (35%)
        if rng.random() < 0.35:
            res_freq = round(rng.uniform(420.0, 2600.0), 1)
            res_q = rng.uniform(6.0, 12.0)
            res_bw = round(max(12.0, res_freq / (2.355 * res_q)), 1)
            spikes.append(
                CabinSpikeSpec(
                    freq_hz=res_freq,
                    gain_db=round(rng.uniform(8.0, 14.0), 1),
                    bandwidth_hz=res_bw,
                )
            )
            nulls.append(
                CabinNullSpec(
                    freq_hz=round(res_freq * rng.uniform(1.08, 1.14), 1),
                    depth_db=round(rng.uniform(15.0, 24.0), 1),
                    bandwidth_hz=round(max(6.0, res_bw * 0.75), 1),
                )
            )

        quant = DspConstraintSpec(
            freq_step_hz=5.0 if rng.random() < 0.35 else None,
            delay_step_ms=0.1 if rng.random() < 0.35 else None,
        )
        overrides: list[TraceOverrideSpec] = []
        expected: dict[str, Any] = {"expect_null_masked": False}
        if rng.random() < 0.20 and drivers:
            mb = next((d for d in drivers if d.driver_type == "midbass"), drivers[0])
            overrides.append(
                TraceOverrideSpec(
                    channel_id=mb.channel_id,
                    stage="nearfield_distortion",
                    pass_number=1,
                    clip_nearfield=True,
                )
            )
            expected["expect_nearfield_clip"] = True

        # Bumped-mic transient spikes & isolated NaN/Inf glitches during MMM sweeps (25%)
        if rng.random() < 0.25 and drivers:
            glitch_drv = rng.choice(drivers)
            overrides.append(
                TraceOverrideSpec(
                    channel_id=glitch_drv.channel_id,
                    stage="mmm_eq",
                    bumped_mic_spike=True,
                    inject_nan=(i % 2 == 0),
                    inject_inf=(i % 2 == 1),
                )
            )

        # Geometry-induced single-driver crossover null (~35%; measurable above noise floor when <= 55 dB)
        if rng.random() < 0.35:
            geo_target = "midbass" if (i % 2 == 0) else "tweeter"
            expected["inject_geo_xo_null_target"] = geo_target
            if noise_floor <= 55.0:
                expected["expect_geometric_xo_null"] = True

        # Non-minimum-phase multi-wrap APF chaos (~25%) vs clean fixable APF mismatch (~15%)
        apf_chaos_chs: list[str] = []
        apf_fix_ch: Optional[str] = None
        apf_fix_fc = 850.0
        if rng.random() < 0.25 and drivers:
            chaos_drv = next((d for d in drivers if d.side == "left"), drivers[0])
            apf_chaos_chs.append(chaos_drv.channel_id)
            expected["expect_apf_no_harm"] = True
        elif rng.random() < 0.30 and drivers:
            fix_drv = next(
                (d for d in drivers if d.driver_type == "midrange" and d.side == "right"),
                None,
            )
            if fix_drv is not None:
                apf_fix_ch = fix_drv.channel_id
                apf_fix_fc = round(rng.uniform(600.0, 1400.0), 0)
            else:
                fix_mb = next(
                    (d for d in drivers if d.driver_type == "midbass" and d.side == "right"),
                    None,
                )
                if fix_mb is not None:
                    apf_fix_ch = fix_mb.channel_id
                    apf_fix_fc = round(rng.uniform(240.0, 480.0), 0)

        # Asymmetric single-side L/R door null (~25%)
        if rng.random() < 0.25 and drivers:
            asym_mb = next((d for d in drivers if d.driver_type == "midbass" and d.side == "left"), None)
            if asym_mb is not None:
                asym_hz = round(rng.uniform(140.0, 320.0), 1)
                nulls.append(
                    CabinNullSpec(
                        freq_hz=asym_hz,
                        depth_db=round(rng.uniform(15.0, 20.0), 1),
                        bandwidth_hz=round(asym_hz / 16.0, 1),
                        channel_ids=[asym_mb.channel_id],
                    )
                )

        # Comb filtering (~20%), HF reflection bump (~20%), & louder early reflection (~20%)
        comb_ms: Optional[float] = None
        comb_chs: list[str] = []
        if rng.random() < 0.20:
            comb_ms = round(rng.uniform(0.75, 1.35), 2)
            comb_chs = [d.channel_id for d in drivers if d.driver_type in ("tweeter", "midrange")]

        hf_bump_chs: list[str] = []
        if rng.random() < 0.20:
            hf_bump_chs = [d.channel_id for d in drivers if d.driver_type == "tweeter"][:1]

        louder_refl_chs: list[str] = []
        if rng.random() < 0.20:
            cand_refl = next((d for d in drivers if d.driver_type in ("tweeter", "midrange")), None)
            if cand_refl is not None:
                louder_refl_chs.append(cand_refl.channel_id)

        apf_collat_chs: list[str] = []
        if not apf_chaos_chs and apf_fix_ch is None and rng.random() < 0.15:
            col_mb = next((d for d in drivers if d.driver_type == "midbass" and d.side == "right"), None)
            if col_mb is not None:
                apf_fix_ch = col_mb.channel_id
                apf_fix_fc = 240.0
                apf_collat_chs = [col_mb.channel_id]

        # Subwoofer cabin mode + adjacent trunk cancellation (~25% of sub scenarios)
        sub_mode_hz: Optional[float] = None
        sub_mode_gain = 11.5
        if any(d.driver_type == "subwoofer" for d in drivers) and rng.random() < 0.25:
            sub_mode_hz = round(rng.uniform(38.0, 50.0), 1)
            sub_mode_gain = round(rng.uniform(9.5, 13.0), 1)

        # Staged REW handshake chaos & transient GET timeout/disconnect (~25%)
        rew_handshake_chaos = rng.random() < 0.25
        protocol_faults = ProtocolFaultSpec()
        if rew_handshake_chaos:
            protocol_faults.startup_connect_refused_count = rng.randint(1, 2)
            protocol_faults.startup_503_count = rng.randint(1, 2)
            if i % 2 == 0:
                protocol_faults.timeout_endpoints = {"/measurements": 1}
            else:
                protocol_faults.disconnect_endpoints = {"/rta/captured-data": 1}

        cal_fuzz_mode = cal_modes[i % len(cal_modes)]
        if cal_fuzz_mode == "double_cal_rew":
            protocol_faults.rew_already_has_cal = True
            expected["expect_no_double_cal"] = True
        elif cal_fuzz_mode in ("out_of_range", "malformed"):
            expected["expect_cal_rejected"] = True

        has_sub_and_mb = any(d.driver_type == "subwoofer" for d in drivers) and any(
            d.driver_type == "midbass" for d in drivers
        )
        sub_mode: Optional[Literal["max_summation", "inverted_null"]] = None
        sub_xo_override: Optional[float] = None
        if has_sub_and_mb:
            sub_mode = "inverted_null" if (i % 2 == 1) else "max_summation"
            sub_xo_override = sub_xo_choices[i % len(sub_xo_choices)]
            if sub_xo_override is not None:
                expected["expect_sub_align_xo_hz"] = sub_xo_override

        skip_hpf = rng.random() < 0.15
        if skip_hpf and noise_floor <= 55.0:
            expected["expect_missing_starter_hpf"] = True

        has_tweeter = any(d.driver_type == "tweeter" for d in drivers)
        wrong_spk = has_tweeter and (rng.random() < 0.15)
        if wrong_spk:
            expected["expect_wrong_speaker"] = True

        step7_avgs = 2 if (i % 2 == 0) else 3
        chaos = HumanChaosSpec(
            step4_mic_level_check=True,
            step7_multi_avg_count=step7_avgs,
            sub_align_mode=sub_mode,
            sub_align_xo_override_hz=sub_xo_override,
            skip_starter_hpf=skip_hpf,
            wrong_speaker_mute_test=wrong_spk,
            cal_fuzz_mode=cal_fuzz_mode,
            rew_handshake_chaos=rew_handshake_chaos,
        )

        scenarios.append(
            SimScenarioConfig(
                name=f"fuzz_{seed}_{i + 1:03d}_{topo}",
                description=f"Seeded fuzz scenario {i + 1} ({topo}, curve={curve_id}, seed={seed})",
                fuzz_seed=seed,
                fuzz_index=i + 1,
                topology_preset=topo,
                target_curve_id=curve_id,
                drivers=drivers,
                cabin=CabinAcousticsSpec(
                    ambient_noise_floor_db=noise_floor,
                    nulls=nulls,
                    reflection_spikes=spikes,
                    louder_early_reflection_channels=louder_refl_chs,
                    hf_reflection_bump_channels=hf_bump_chs,
                    apf_phase_chaos_channels=apf_chaos_chs,
                    comb_filter_delay_ms=comb_ms,
                    comb_filter_channels=comb_chs,
                    sub_cabin_mode_hz=sub_mode_hz,
                    sub_cabin_mode_gain_db=sub_mode_gain,
                    apf_fixable_shift_channel=apf_fix_ch,
                    apf_fixable_shift_fc_hz=apf_fix_fc,
                    apf_collateral_risk_channels=apf_collat_chs,
                ),
                dsp_constraints=quant,
                trace_overrides=overrides,
                protocol_faults=protocol_faults,
                human_chaos=chaos,
                expected=expected,
            )
        )
    return scenarios


async def _run_scenario_inside_app(scenario: SimScenarioConfig) -> GradeReport:
    """Boot UTT inside an isolated temp UTT_DATA_DIR with UTT_DEV_SIM=1 and drive Step 0->9."""
    from backend.app import create_app

    scenario_id = f"sim_{scenario.name}_{uuid.uuid4().hex[:8]}"
    t0 = time.perf_counter()

    obs: dict[str, Any] = {
        "warnings": [],
        "trigger_methods": [],
        "guardrail_422_count": 0,
        "idempotency_checks": {},
        "snr_warnings_count": 0,
        "comb_filter_active": bool(scenario.cabin.comb_filter_delay_ms),
        "sub_mode_notch_active": bool(scenario.cabin.sub_cabin_mode_hz),
        "apf_fixable_active": bool(scenario.cabin.apf_fixable_shift_channel),
        "asymmetric_null_active": any(bool(n.channel_ids) for n in scenario.cabin.nulls),
    }
    current_step = "init_reset"
    session_data: Optional[dict[str, Any]] = None
    events: list[dict[str, Any]] = []

    old_data_dir = os.environ.get("UTT_DATA_DIR")
    old_dev_sim = os.environ.get("UTT_DEV_SIM")

    with tempfile.TemporaryDirectory(prefix="utt_sim_", ignore_cleanup_errors=True) as tmpdir:
        close_diagnostics_handlers()
        os.environ["UTT_DATA_DIR"] = tmpdir
        os.environ["UTT_DEV_SIM"] = "1"
        app = None
        try:
            cfg = AppConfig(
                trigger_mode=TriggerMode.PRO_API if scenario.protocol_faults.pro_licensed else TriggerMode.AUTO,
                sweep_timeout_seconds=10.0,
            )
            app = create_app(config=cfg)
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url="http://utt.sim",
                headers={"X-UTT-Scenario-Id": scenario_id},
                timeout=20.0,
            ) as client:
                # Initialize virtual car + faults cleanly
                reset_resp = await client.post("/api/dev/sim/reset", json=scenario.model_dump())
                reset_resp.raise_for_status()

                async def _sync_dsp(sid: str) -> None:
                    r = await client.post(
                        "/api/dev/sim/sync-dsp",
                        json={
                            "session_id": sid,
                            "excluded_channels": scenario.human_chaos.exclude_channels,
                        },
                    )
                    r.raise_for_status()

                async def _rta_label(label: str) -> None:
                    r = await client.post("/api/dev/sim/rta-label", json={"label": label})
                    r.raise_for_status()

                # Create session
                sess_resp = await client.post(
                    "/api/sessions",
                    json={"name": f"Sim: {scenario.name}", "vehicle": "VirtualCar"},
                )
                sess_resp.raise_for_status()
                session_data = sess_resp.json()
                sid = session_data["session_id"]

                # Step 1: Topology (set preset early so channels match VirtualCar)
                topo_resp = await client.patch(
                    f"/api/sessions/{sid}/topology",
                    json={"topology_preset": scenario.topology_preset, "dsp_mode": scenario.dsp_mode},
                )
                topo_resp.raise_for_status()
                session_data = topo_resp.json()
                channels = session_data["channels"]
                ch_ids = [c["id"] for c in channels]

                # Step 0: Gain Staging (or chaos skip test)
                current_step = "step0_gain_staging"
                if scenario.human_chaos.skip_step0_gain_staging:
                    chk = await client.patch(
                        f"/api/sessions/{sid}/gain-staging",
                        json={
                            "hu_max_clean_volume": 32,
                            "amps_set_to_minimum": False,
                            "eq_bass_boost_defeated": True,
                        },
                    )
                    if chk.status_code in (400, 422):
                        obs["guardrail_422_count"] += 1
                        obs["step0_skip_rejected_or_flagged"] = True
                    else:
                        d_chk = chk.json()
                        if 0 not in d_chk.get("completed_steps", []):
                            obs["step0_skip_rejected_or_flagged"] = True
                gs_resp = await client.patch(
                    f"/api/sessions/{sid}/gain-staging",
                    json={
                        "hu_max_clean_volume": 32,
                        "amps_set_to_minimum": True,
                        "eq_bass_boost_defeated": True,
                    },
                )
                gs_resp.raise_for_status()

                # Step 1a: Optional REW handshake recovery verification (staged 503 + connection refused)
                if scenario.human_chaos.rew_handshake_chaos:
                    launch_resp = await client.post("/api/rew/launch")
                    launch_resp.raise_for_status()
                    if launch_resp.json().get("api_reachable"):
                        obs["rew_handshake_recovered"] = True

                # Step 1: Mic calibration (including malformed / out-of-range / double-cal chaos)
                if not scenario.skip_cal_file:
                    cal_mode = scenario.human_chaos.cal_fuzz_mode or "valid_90deg"
                    obs["cal_fuzz_mode"] = cal_mode
                    cal_payloads = {
                        "valid_90deg": (
                            "umik1_90deg_sim.cal",
                            "Sens Factor = -0.45 dB\n* 90 deg calibration\n10.0 -1.2\n100.0 0.0\n1000.0 0.1\n10000.0 -1.6\n20000.0 -3.2\n",
                        ),
                        "comma_delimited": (
                            "umik1_csv.cal",
                            "20.0,-1.5\n100.0,0.0\n1000.0,0.5\n12000.0,-2.0\n",
                        ),
                        "corrupt_sens": (
                            "corrupt_sens.cal",
                            "Sens Factor = GARBAGE dB\n20.0 -0.5\n500.0 0.1\n10000.0 -1.0\n",
                        ),
                        "out_of_range": (
                            "narrow_band.cal",
                            "20.0 0.0\n500.0 0.2\n1200.0 -0.3\n",
                        ),
                        "malformed": (
                            "malformed.cal",
                            "* broken cal\nbad line here\n100.0 NaN\n1000.0 95.0\n",
                        ),
                        "double_cal_rew": (
                            "umik1_double_guard.cal",
                            "Sens Factor = -0.45 dB\n20.0 -0.4\n100.0 0.0\n1000.0 0.0\n10000.0 -0.8\n20000.0 -1.8\n",
                        ),
                    }
                    c_name, c_body = cal_payloads.get(cal_mode, cal_payloads["valid_90deg"])
                    cal_resp = await client.post(
                        f"/api/sessions/{sid}/calibration",
                        json={"filename": c_name, "content": c_body},
                    )
                    if cal_resp.status_code in (400, 422):
                        obs["cal_rejected_invalid"] = True
                        obs["guardrail_422_count"] += 1
                        cal_resp = await client.post(
                            f"/api/sessions/{sid}/calibration",
                            json={"filename": "umik1_sim.txt", "content": cal_payloads["valid_90deg"][1]},
                        )
                    cal_resp.raise_for_status()
                    if cal_mode == "double_cal_rew":
                        from backend.audio.devices import should_apply_software_cal
                        from backend.session.models import CalibrationFileInfo

                        cal_model = CalibrationFileInfo.model_validate(cal_resp.json())
                        if cal_model.rew_cal_status == "loaded_in_rew" and not should_apply_software_cal(cal_model):
                            obs["double_cal_prevented"] = True
                            obs["double_cal_applied"] = False
                        else:
                            obs["double_cal_applied"] = True

                    await client.patch(
                        f"/api/sessions/{sid}/calibration/rew-status",
                        json={"user_confirmed_loaded_in_rew": True},
                    )

                # Step 2: Ambient baseline + raw sweeps
                current_step = "step2_ambient_and_raw"
                await _rta_label("Ambient_Noise_Floor")
                amb_resp = await client.post(
                    f"/api/sessions/{sid}/measure/ambient",
                    json={"duration_s": 0.06, "averages": 8, "use_mock": False},
                )
                if amb_resp.status_code == 502:
                    obs["rew_protocol_fault_recovered"] = True
                    amb_resp = await client.post(
                        f"/api/sessions/{sid}/measure/ambient",
                        json={"duration_s": 0.06, "averages": 8, "use_mock": False},
                    )
                amb_resp.raise_for_status()
                obs["trigger_methods"].append(amb_resp.json().get("trigger_method", ""))

                if scenario.human_chaos.wrong_speaker_mute_test:
                    tw_ch = next((c for c in channels if c["driver_type"] == "tweeter"), None)
                    if tw_ch is not None:
                        tw_id = tw_ch["id"]
                        await client.post(
                            "/api/dev/sim/faults",
                            json={
                                "trace_overrides": [
                                    TraceOverrideSpec(
                                        channel_id=tw_id,
                                        stage="raw",
                                        custom_magnitude_db=[82.0] * 960,
                                    ).model_dump()
                                ],
                                "append_overrides": False,
                            },
                        )
                        await _rta_label(f"{tw_id}_Raw")
                        ws_resp = await client.post(
                            f"/api/sessions/{sid}/measure/raw",
                            json={
                                "channel_id": tw_id,
                                "duration_s": 0.06,
                                "averages": 8,
                                "play_pink_noise": False,
                                "use_mock": False,
                            },
                        )
                        if ws_resp.is_success and ws_resp.json().get("wrong_speaker_suspected"):
                            obs["wrong_speaker_detected"] = True
                        await client.post(
                            "/api/dev/sim/faults",
                            json={
                                "trace_overrides": [o.model_dump() for o in scenario.trace_overrides],
                                "append_overrides": False,
                            },
                        )

                for ch in channels:
                    cid = ch["id"]
                    await _rta_label(f"{cid}_Raw")
                    raw_resp = await client.post(
                        f"/api/sessions/{sid}/measure/raw",
                        json={
                            "channel_id": cid,
                            "duration_s": 0.06,
                            "averages": 8,
                            "play_pink_noise": False,
                            "use_mock": False,
                        },
                    )
                    if raw_resp.status_code == 502:
                        obs["rew_protocol_fault_recovered"] = True
                        raw_resp = await client.post(
                            f"/api/sessions/{sid}/measure/raw",
                            json={
                                "channel_id": cid,
                                "duration_s": 0.06,
                                "averages": 8,
                                "play_pink_noise": False,
                                "use_mock": False,
                            },
                        )
                    raw_resp.raise_for_status()
                    r_json = raw_resp.json()
                    obs["trigger_methods"].append(r_json.get("trigger_method", ""))
                    snr_chk = r_json.get("snr_check") or {}
                    if snr_chk.get("baseline_available") and not snr_chk.get("passed", True):
                        obs["snr_warnings_count"] += 1

                # Step 3: Near-field sweeps + lower crossovers (with automatic clip rejection + retry recovery)
                current_step = "step3_nearfield_xover"
                if not scenario.human_chaos.skip_step3_nearfield:
                    from backend.acoustic.safety import STARTER_HPF_HZ
                    from backend.session.models import DriverType

                    async def _apply_starter_hpfs() -> None:
                        starter_payload = []
                        for c in channels:
                            starter_hz = STARTER_HPF_HZ.get(DriverType(c["driver_type"]), 80.0)
                            c_copy = dict(c)
                            dsp_copy = dict(c.get("dsp_state") or {})
                            dsp_copy["hpf_hz"] = starter_hz
                            dsp_copy["hpf_slope_db"] = 24
                            dsp_copy["hpf_type"] = "Linkwitz-Riley"
                            c_copy["dsp_state"] = dsp_copy
                            starter_payload.append(c_copy)
                        r_st = await client.post("/api/dev/sim/sync-dsp", json={"channels": starter_payload})
                        r_st.raise_for_status()

                    if not scenario.human_chaos.skip_starter_hpf:
                        await _apply_starter_hpfs()

                    for ch in channels:
                        cid = ch["id"]
                        sw_lo, sw_hi = _sweep_bounds(ch)
                        nf_resp = await client.post(
                            f"/api/sessions/{sid}/measure/nearfield",
                            json={
                                "channel_id": cid,
                                "start_freq_hz": sw_lo,
                                "end_freq_hz": sw_hi,
                                "level_dbfs": -12.0,
                                "use_mock": False,
                            },
                        )
                        if nf_resp.status_code == 502:
                            obs["rew_protocol_fault_recovered"] = True
                            nf_resp = await client.post(
                                f"/api/sessions/{sid}/measure/nearfield",
                                json={
                                    "channel_id": cid,
                                    "start_freq_hz": sw_lo,
                                    "end_freq_hz": sw_hi,
                                    "level_dbfs": -12.0,
                                    "use_mock": False,
                                },
                            )
                        nf_resp.raise_for_status()
                        nf_json = nf_resp.json()
                        obs["trigger_methods"].append(nf_json.get("trigger_method", ""))
                        if nf_json.get("missing_starter_hpf"):
                            obs["missing_starter_hpf_detected"] = True
                        if not nf_json.get("saved", True) and (nf_json.get("clip_check") or {}).get("clipped"):
                            obs["nearfield_clip_rejected"] = True
                            # Backoff level & capture clean pass 2
                            nf2 = await client.post(
                                f"/api/sessions/{sid}/measure/nearfield",
                                json={
                                    "channel_id": cid,
                                    "start_freq_hz": sw_lo,
                                    "end_freq_hz": sw_hi,
                                    "level_dbfs": -20.0,
                                    "pass_number": 2,
                                    "use_mock": False,
                                },
                            )
                            nf2.raise_for_status()

                    lc_resp = await client.post(f"/api/sessions/{sid}/solve/lower-crossovers", json={})
                    if lc_resp.status_code == 422 and scenario.human_chaos.skip_starter_hpf:
                        obs["guardrail_422_count"] += 1
                        obs["missing_starter_hpf_detected"] = True
                        # Recover as a user would: apply conservative starter HPFs, re-measure, and solve
                        await _apply_starter_hpfs()
                        for ch in channels:
                            sw_lo, sw_hi = _sweep_bounds(ch)
                            nf_fix = await client.post(
                                f"/api/sessions/{sid}/measure/nearfield",
                                json={
                                    "channel_id": ch["id"],
                                    "start_freq_hz": sw_lo,
                                    "end_freq_hz": sw_hi,
                                    "level_dbfs": -12.0,
                                    "pass_number": 2,
                                    "use_mock": False,
                                },
                            )
                            nf_fix.raise_for_status()
                        lc_resp = await client.post(f"/api/sessions/{sid}/solve/lower-crossovers", json={})

                    lc_resp.raise_for_status()
                    lc_json = lc_resp.json()
                    if any(a.get("mic_clipped_backoff") for a in lc_json.get("analyses", [])):
                        obs["mic_clipped_backoff_applied"] = True
                    await _sync_dsp(sid)

                # Step 4: Ruler TA (+ optional inches-in-cm chaos test + automated mic leveling)
                current_step = "step4_ruler_ta_and_mic_levels"
                sim_state = (await client.get("/api/dev/sim/state")).json()
                drivers_map = sim_state.get("drivers", {})
                if scenario.human_chaos.inches_entered_in_cm_field:
                    # Feed inches (~18-24) directly first to test cm guardrail warning/422
                    inch_dist = {cid: round(drivers_map[cid]["distance_cm"] / 2.54, 1) for cid in ch_ids if cid in drivers_map}
                    # Force one < 25 cm to guarantee inch detector triggers
                    first_k = next(iter(inch_dist))
                    inch_dist[first_k] = min(inch_dist[first_k], 18.5)
                    rta_inch = await client.post(
                        f"/api/sessions/{sid}/ruler-ta",
                        json={"distances_cm": inch_dist},
                    )
                    if rta_inch.status_code == 422:
                        obs["guardrail_422_count"] += 1
                        obs["inch_warning_fired"] = True
                    elif rta_inch.is_success:
                        warns = rta_inch.json().get("warnings", [])
                        if any("inch" in w.lower() or "25 cm" in w.lower() for w in warns):
                            obs["inch_warning_fired"] = True

                    # Also test out-of-range invalid distance -> must trigger 422 guardrail
                    bad_rta = await client.post(
                        f"/api/sessions/{sid}/ruler-ta",
                        json={"distances_cm": {ch_ids[0]: -5.0}},
                    )
                    if bad_rta.status_code == 422:
                        obs["guardrail_422_count"] += 1

                valid_distances = {cid: float(drivers_map[cid]["distance_cm"]) for cid in ch_ids if cid in drivers_map}
                rta_resp = await client.post(f"/api/sessions/{sid}/ruler-ta", json={"distances_cm": valid_distances})
                rta_resp.raise_for_status()
                await _sync_dsp(sid)

                if scenario.human_chaos.step4_mic_level_check:
                    for ch in channels:
                        cid = ch["id"]
                        await _rta_label(f"{cid}_LevelMatch")
                        lv_resp = await client.post(
                            f"/api/sessions/{sid}/measure/level",
                            json={
                                "channel_id": cid,
                                "duration_s": 0.06,
                                "averages": 8,
                                "play_pink_noise": False,
                                "use_mock": False,
                            },
                        )
                        if lv_resp.status_code == 502:
                            obs["rew_protocol_fault_recovered"] = True
                            lv_resp = await client.post(
                                f"/api/sessions/{sid}/measure/level",
                                json={
                                    "channel_id": cid,
                                    "duration_s": 0.06,
                                    "averages": 8,
                                    "play_pink_noise": False,
                                    "use_mock": False,
                                },
                            )
                        lv_resp.raise_for_status()
                    solve_lv = await client.post(f"/api/sessions/{sid}/solve/mic-levels")
                    solve_lv.raise_for_status()
                    slv_json = solve_lv.json()
                    obs["mic_levels_solved"] = True
                    sess_chs = (slv_json.get("session") or {}).get("channels", channels)
                    channels = sess_chs
                    obs["mic_level_session_gains_db"] = {
                        c["id"]: float((c.get("dsp_state") or {}).get("gain_db", 0.0)) for c in sess_chs
                    }
                    await _sync_dsp(sid)

                # Step 5: Listening-position sweeps & 2-pass Impulse TA
                current_step = "step5_impulse_ta"
                ta_channels = [c for c in channels if c["driver_type"] != "subwoofer"]
                blurred_midbass = False
                for ch in ta_channels:
                    sw_lo, sw_hi = _sweep_bounds(ch)
                    lp1 = await client.post(
                        f"/api/sessions/{sid}/measure/listening-position",
                        json={
                            "channel_id": ch["id"],
                            "start_freq_hz": sw_lo,
                            "end_freq_hz": sw_hi,
                            "level_dbfs": -24.0,
                            "pass_number": 1,
                            "use_acoustic_timing_ref": True,
                            "use_mock": False,
                        },
                    )
                    if lp1.status_code == 502:
                        obs["rew_protocol_fault_recovered"] = True
                        lp1 = await client.post(
                            f"/api/sessions/{sid}/measure/listening-position",
                            json={
                                "channel_id": ch["id"],
                                "start_freq_hz": sw_lo,
                                "end_freq_hz": sw_hi,
                                "level_dbfs": -24.0,
                                "pass_number": 1,
                                "use_acoustic_timing_ref": True,
                                "use_mock": False,
                            },
                        )
                    lp1.raise_for_status()
                    lp1_json = lp1.json()
                    if lp1_json.get("impulse_blurred") and ch["driver_type"] == "midbass":
                        blurred_midbass = True
                        obs["blurred_impulse_detected"] = True

                include_mb = not blurred_midbass
                if not include_mb:
                    obs["midbass_excluded_from_impulse_ta"] = True

                ta1 = await client.post(
                    f"/api/sessions/{sid}/solve/impulse-ta",
                    json={"pass_number": 1, "include_midbass": include_mb},
                )
                ta1.raise_for_status()
                ta1_delays = ta1.json().get("delays_ms", {})

                if scenario.human_chaos.double_click_solve_ta:
                    ta1_dup = await client.post(
                        f"/api/sessions/{sid}/solve/impulse-ta",
                        json={"pass_number": 1, "include_midbass": include_mb},
                    )
                    ta1_dup.raise_for_status()
                    obs["idempotency_checks"]["solve_impulse_ta"] = (ta1_dup.json().get("delays_ms") == ta1_delays)

                await _sync_dsp(sid)

                # Pass 2 verification sweeps
                for ch in ta_channels:
                    if not include_mb and ch["driver_type"] == "midbass":
                        continue
                    sw_lo, sw_hi = _sweep_bounds(ch)
                    lp2 = await client.post(
                        f"/api/sessions/{sid}/measure/listening-position",
                        json={
                            "channel_id": ch["id"],
                            "start_freq_hz": sw_lo,
                            "end_freq_hz": sw_hi,
                            "level_dbfs": -24.0,
                            "pass_number": 2,
                            "use_acoustic_timing_ref": True,
                            "use_mock": False,
                        },
                    )
                    lp2.raise_for_status()
                ta2 = await client.post(
                    f"/api/sessions/{sid}/solve/impulse-ta",
                    json={"pass_number": 2, "include_midbass": include_mb},
                )
                ta2.raise_for_status()
                await _sync_dsp(sid)

                if scenario.human_chaos.contradictory_ear_check:
                    first_pair = next((c["pair_key"] for c in ta_channels), "midrange")
                    ec_resp = await client.post(
                        f"/api/sessions/{sid}/ear-check",
                        json={"pair_key": first_pair, "perception": scenario.human_chaos.contradictory_ear_check},
                    )
                    ec_resp.raise_for_status()

                # Step 6–7: Target curve, Upper XO, MMM & Auto-EQ
                current_step = "step6_target_and_lpf"
                await client.patch(
                    f"/api/sessions/{sid}/target-curve",
                    json={"target_curve_id": scenario.target_curve_id, "max_boost_db": 4.5},
                )
                uxo_resp = await client.post(f"/api/sessions/{sid}/solve/upper-crossovers")
                uxo_resp.raise_for_status()
                await _sync_dsp(sid)

                geo_target = scenario.expected.get("inject_geo_xo_null_target")
                if geo_target:
                    cur_s = (await client.get(f"/api/sessions/{sid}")).json()
                    cur_chs = cur_s.get("channels", [])
                    target_ch = next((c for c in cur_chs if c.get("driver_type") == geo_target), None)
                    if target_ch is not None:
                        has_sub_ch = any(c.get("driver_type") == "subwoofer" for c in cur_chs)
                        if geo_target == "midbass" and not has_sub_ch:
                            # 2way_front has no subwoofer below midbass; midbass's inter-pair crossover is its upper LPF
                            tw_peer = next((c for c in cur_chs if c.get("driver_type") in ("midrange", "tweeter")), None)
                            xo_hz = float(
                                ((tw_peer or {}).get("dsp_state") or {}).get("hpf_hz")
                                or (target_ch.get("dsp_state") or {}).get("lpf_hz")
                                or 2900.0
                            )
                        else:
                            xo_hz = float((target_ch.get("dsp_state") or {}).get("hpf_hz") or (80.0 if geo_target == "midbass" else 3000.0))
                        null_hz = round(xo_hz * 1.04, 1)
                        bw_hz = round(max(4.0, null_hz * 0.055), 1)
                        await client.post(
                            "/api/dev/sim/add-null",
                            json={
                                "freq_hz": null_hz,
                                "depth_db": 17.5,
                                "bandwidth_hz": bw_hz,
                                "channel_ids": [target_ch["id"]],
                            },
                        )

                current_step = "step7_mmm_and_eq"
                step7_avgs = max(1, int(scenario.human_chaos.step7_multi_avg_count or 1))
                obs["step7_avg_count"] = step7_avgs
                for ch in channels:
                    cid = ch["id"]
                    for _avg_idx in range(step7_avgs):
                        await _rta_label(f"{cid}_MMM")
                        mmm_resp = await client.post(
                            f"/api/sessions/{sid}/measure/mmm",
                            json={
                                "channel_id": cid,
                                "duration_s": 0.06,
                                "averages": 8,
                                "play_pink_noise": False,
                                "use_mock": False,
                            },
                        )
                        if mmm_resp.status_code == 502:
                            obs["rew_protocol_fault_recovered"] = True
                            mmm_resp = await client.post(
                                f"/api/sessions/{sid}/measure/mmm",
                                json={
                                    "channel_id": cid,
                                    "duration_s": 0.06,
                                    "averages": 8,
                                    "play_pink_noise": False,
                                    "use_mock": False,
                                },
                            )
                        mmm_resp.raise_for_status()

                eq_all = await client.post(
                    f"/api/sessions/{sid}/solve/eq-all",
                    json={
                        "target_curve_id": scenario.target_curve_id,
                        "higher_accuracy": step7_avgs >= 2,
                        "power_averages": step7_avgs,
                        "use_weakest_speaker_leveling": True,
                    },
                )
                eq_all.raise_for_status()
                eq_json = eq_all.json()
                obs["limiting_channel_id"] = eq_json.get("limiting_channel_id")
                obs["target_shift_db"] = eq_json.get("target_shift_db")
                results_list = eq_json.get("results", []) or []
                obs["masked_nulls_count"] = sum(len(r.get("null_masks", [])) for r in results_list)
                obs["reflection_spikes_cut"] = sum(len(r.get("reflection_spikes", [])) for r in results_list)

                if scenario.human_chaos.double_click_solve_eq:
                    eq_all_dup = await client.post(
                        f"/api/sessions/{sid}/solve/eq-all",
                        json={"target_curve_id": scenario.target_curve_id, "use_weakest_speaker_leveling": True},
                    )
                    eq_all_dup.raise_for_status()
                    dup_list = eq_all_dup.json().get("results", []) or []
                    obs["idempotency_checks"]["solve_all_eq"] = (
                        {r.get("channel_id"): r.get("bands") for r in results_list}
                        == {r.get("channel_id"): r.get("bands") for r in dup_list}
                    )

                # If Scenario 8 tests overlapping PEQ boost causing digital >0 dBFS peak before trim
                if scenario.human_chaos.overlapping_peq_boost_test and ch_ids:
                    ov_ch = ch_ids[0]
                    await client.patch(
                        f"/api/sessions/{sid}/channels/{ov_ch}/dsp",
                        json={"gain_db": 4.0},
                    )

                await _sync_dsp(sid)

                # Step 8: Phase Alignment (+ Sub-to-Midbass Guided Wizard)
                current_step = "step8_phase_and_sub_align"
                for ch in channels:
                    sw_lo, sw_hi = _sweep_bounds(ch)
                    ph_resp = await client.post(
                        f"/api/sessions/{sid}/measure/phase",
                        json={
                            "channel_id": ch["id"],
                            "start_freq_hz": sw_lo,
                            "end_freq_hz": sw_hi,
                            "level_dbfs": -24.0,
                            "use_acoustic_timing_ref": True,
                            "use_mock": False,
                        },
                    )
                    ph_resp.raise_for_status()

                sp_resp = await client.post(f"/api/sessions/{sid}/solve/phase")
                sp_resp.raise_for_status()
                sp_json = sp_resp.json()
                if any(ip.get("geometric_null_detected") for ip in sp_json.get("inter_pair", [])):
                    obs["geometric_xo_null_detected"] = True
                if scenario.human_chaos.double_click_solve_phase:
                    sp_dup = await client.post(f"/api/sessions/{sid}/solve/phase")
                    sp_dup.raise_for_status()
                    dup_j = sp_dup.json()
                    first_dsp = {
                        c["id"]: (c["dsp_state"]["delay_ms"], c["dsp_state"]["inverted"])
                        for c in (sp_json.get("session") or {}).get("channels", [])
                    }
                    second_dsp = {
                        c["id"]: (c["dsp_state"]["delay_ms"], c["dsp_state"]["inverted"])
                        for c in (dup_j.get("session") or {}).get("channels", [])
                    }
                    obs["idempotency_checks"]["solve_phase"] = (
                        first_dsp == second_dsp
                        and len(dup_j.get("intra_pair", [])) == len(sp_json.get("intra_pair", []))
                    )

                await _sync_dsp(sid)

                sub_ch = next((c for c in channels if c["driver_type"] == "subwoofer"), None)
                mb_chs = [c for c in channels if c["driver_type"] == "midbass"]
                sa_mode = scenario.human_chaos.sub_align_mode
                if sub_ch is not None and mb_chs and sa_mode is not None:
                    cur_sess = (await client.get(f"/api/sessions/{sid}")).json()
                    cur_channels = cur_sess.get("channels", channels)
                    cur_sub = next((c for c in cur_channels if c["id"] == sub_ch["id"]), sub_ch)
                    sa_delay = float((cur_sub.get("dsp_state") or {}).get("delay_ms", 0.0))
                    sa_inv = sa_mode == "inverted_null"
                    sa_history: list[dict[str, Any]] = []
                    sa_advice: Optional[dict[str, Any]] = None

                    for _sa_step in range(16):
                        # Push current trial delay/polarity onto VirtualCar's DSP state
                        # (mirroring apply_sub_midbass_align when sa_delay < 0.0)
                        shift_ms = round(abs(sa_delay), 2) if sa_delay < 0.0 else 0.0
                        trial_channels = []
                        for c in cur_channels:
                            cc = dict(c)
                            if cc["id"] == cur_sub["id"]:
                                ds = dict(cc.get("dsp_state") or {})
                                ds["delay_ms"] = 0.0 if sa_delay < 0.0 else sa_delay
                                ds["inverted"] = sa_inv
                                cc["dsp_state"] = ds
                            elif shift_ms > 0.0 and cc.get("driver_type") != "subwoofer":
                                ds = dict(cc.get("dsp_state") or {})
                                ds["delay_ms"] = round(float(ds.get("delay_ms", 0.0)) + shift_ms, 2)
                                cc["dsp_state"] = ds
                            trial_channels.append(cc)
                        r_trial_sync = await client.post("/api/dev/sim/sync-dsp", json={"channels": trial_channels})
                        r_trial_sync.raise_for_status()

                        await _rta_label(f"{cur_sub['id']}_sub_align_{len(sa_history) + 1}")
                        sa_resp = await client.post(
                            f"/api/sessions/{sid}/phase/sub-align/measure",
                            json={
                                "mode": sa_mode,
                                "trial_delay_ms": sa_delay,
                                "trial_inverted": sa_inv,
                                "history": sa_history,
                                "crossover_hz_override": scenario.human_chaos.sub_align_xo_override_hz,
                                "use_mock": False,
                            },
                        )
                        sa_resp.raise_for_status()
                        sa_body = sa_resp.json()
                        sa_history.append(sa_body["trial"])
                        sa_advice = sa_body["advice"]
                        if sa_advice.get("converged"):
                            break
                        sa_delay = float(sa_advice["recommended_delay_ms"])
                        sa_inv = bool(sa_advice["recommended_inverted"])

                    if sa_advice is not None:
                        final_inv = (
                            (not sa_advice["best_inverted"])
                            if sa_advice.get("must_flip_polarity_back")
                            else bool(sa_advice["best_inverted"])
                        )
                        sa_apply = await client.post(
                            f"/api/sessions/{sid}/phase/sub-align/apply",
                            json={"delay_ms": sa_advice["best_delay_ms"], "inverted": final_inv},
                        )
                        sa_apply.raise_for_status()
                        obs["sub_align_ran"] = True
                        obs["sub_align_mode"] = sa_mode
                        obs["sub_align_crossover_hz"] = sa_advice["crossover_hz"]
                        obs["sub_align_half_cycle_ms"] = sa_advice["half_cycle_ms"]
                        obs["sub_align_trials"] = len(sa_history)
                        obs["sub_align_converged"] = bool(sa_advice.get("converged"))
                        applied_channels = (sa_apply.json().get("session") or {}).get("channels", channels)
                        applied_sub = next(
                            (c for c in applied_channels if c.get("id") == cur_sub["id"]),
                            None,
                        )
                        obs["sub_align_applied_delay_ms"] = (
                            float((applied_sub.get("dsp_state") or {}).get("delay_ms", 0.0))
                            if applied_sub is not None
                            else max(0.0, float(sa_advice["best_delay_ms"]))
                        )
                        channels = applied_channels
                        await _sync_dsp(sid)

                # Step 9: Full-system verification, Headroom 0 dBFS safety trim, and APF
                current_step = "step9_verify_trim_apf"
                await _rta_label("Full_System_Verify")
                vf_resp = await client.post(
                    f"/api/sessions/{sid}/verify/full-system",
                    json={"duration_s": 0.06, "averages": 8, "play_pink_noise": False, "use_mock": False},
                )
                vf_resp.raise_for_status()
                vf_json = vf_resp.json()
                obs["verify_rms_error_db"] = vf_json.get("target_rms_db", vf_json.get("rms_error_db"))

                trim_resp = await client.post(f"/api/sessions/{sid}/headroom/apply-trim")
                trim_resp.raise_for_status()
                trim_json = trim_resp.json()
                obs["headroom_trim_applied_db"] = trim_json.get("applied_trim_db", 0.0)
                obs["headroom_after"] = trim_json.get("headroom") or trim_json.get("headroom_after")
                await _sync_dsp(sid)

                apf_resp = await client.post(f"/api/sessions/{sid}/solve/apf", json={})
                apf_resp.raise_for_status()
                apf_recs = apf_resp.json().get("recommendations", []) or []
                obs["apf_beneficial_count"] = sum(1 for r in apf_recs if r.get("beneficial"))
                obs["apf_max_group_delay_ms"] = max(
                    (float(r.get("peak_group_delay_ms", 0.0) or 0.0) for r in apf_recs if r.get("beneficial")),
                    default=0.0,
                )
                chaos_set = set(scenario.cabin.apf_phase_chaos_channels)
                if chaos_set:
                    chaos_pairs = {c.get("pair_key") for c in channels if c.get("id") in chaos_set}
                    obs["apf_chaos_beneficial_count"] = sum(
                        1 for r in apf_recs if r.get("beneficial") and r.get("pair_key") in chaos_pairs
                    )

                # Pull final session + scoped telemetry events
                session_data = (await client.get(f"/api/sessions/{sid}")).json()
                diag_resp = await client.get(
                    "/api/internal/diag/events",
                    params={"scenario_id": scenario_id, "limit": 2000},
                )
                diag_resp.raise_for_status()
                events = diag_resp.json().get("events", [])
                if any(e.get("event") in ("bumped_mic_spike_sanitized", "trace_sanitized") for e in events):
                    obs["bumped_mic_spike_sanitized"] = True
        except Exception as exc:
            obs["failing_step"] = current_step
            obs["unhandled_exception"] = f"{type(exc).__name__}: {exc}"
        finally:
            app = None
            gc.collect()
            close_diagnostics_handlers()
            if old_data_dir is None:
                os.environ.pop("UTT_DATA_DIR", None)
            else:
                os.environ["UTT_DATA_DIR"] = old_data_dir
            if old_dev_sim is None:
                os.environ.pop("UTT_DEV_SIM", None)
            else:
                os.environ["UTT_DEV_SIM"] = old_dev_sim

    duration_ms = (time.perf_counter() - t0) * 1000.0
    return evaluate_scenario(
        scenario_name=scenario.name,
        scenario_id=scenario_id,
        expected=scenario.expected,
        session=session_data,
        events=events,
        observations=obs,
        duration_ms=duration_ms,
    )


async def run_scenarios(scenarios: list[SimScenarioConfig]) -> BatchGradeReport:
    t0 = time.perf_counter()
    results: list[GradeReport] = []
    for sc in scenarios:
        results.append(await _run_scenario_inside_app(sc))
    passed = sum(1 for r in results if r.passed)
    summary_keys = (
        "comb_filter_active",
        "sub_mode_notch_active",
        "apf_fixable_active",
        "asymmetric_null_active",
        "geometric_xo_null_detected",
        "rew_handshake_recovered",
        "cal_rejected_invalid",
        "double_cal_prevented",
        "bumped_mic_spike_sanitized",
        "wrong_speaker_detected",
        "missing_starter_hpf_detected",
        "sub_align_converged",
        "mic_levels_solved",
    )
    edge_case_summary = {
        k: sum(1 for r in results if bool(r.metrics.get(k)))
        for k in summary_keys
    }
    edge_case_summary["apf_beneficial_scenarios"] = sum(
        1 for r in results if (r.metrics.get("apf_beneficial_count") or 0) > 0
    )
    return BatchGradeReport(
        total=len(results),
        passed_count=passed,
        failed_count=len(results) - passed,
        duration_ms=round((time.perf_counter() - t0) * 1000.0, 2),
        edge_case_summary=edge_case_summary,
        results=results,
    )


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="UTT Dev-Only Stateful Car Simulator & Fuzz Runner")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--all", action="store_true", help="Run all built-in starter scenarios")
    group.add_argument("--scenario", type=str, help="Run a single scenario JSON file")
    group.add_argument("--fuzz", type=int, help="Generate and run N randomized fuzz scenarios")
    parser.add_argument("--seed", type=int, default=42, help="PRNG seed for --fuzz runs")
    parser.add_argument("--fuzz-index", type=int, default=None, help="Replay only a single 1-based fuzz scenario index")
    args = parser.parse_args(argv)

    if args.all:
        scenarios = [load_scenario(p) for p in list_builtin_scenarios()]
    elif args.scenario:
        scenarios = [load_scenario(args.scenario)]
    else:
        scenarios = generate_fuzz_scenarios(args.fuzz, seed=args.seed)
        if args.fuzz_index is not None:
            idx = int(args.fuzz_index)
            if idx < 1 or idx > len(scenarios):
                raise SystemExit(f"--fuzz-index must be between 1 and {len(scenarios)}")
            scenarios = [scenarios[idx - 1]]

    report = asyncio.run(run_scenarios(scenarios))
    if args.fuzz and report.failed_count > 0:
        reports_dir = Path(__file__).resolve().parent / "reports"
        reports_dir.mkdir(parents=True, exist_ok=True)
        out_path = reports_dir / f"fuzz_failures_seed{args.seed}.json"
        sc_by_name = {s.name: s for s in scenarios}
        failures_out: list[dict[str, Any]] = []
        for res in report.results:
            if res.passed:
                continue
            sc = sc_by_name.get(res.scenario_name)
            f_idx = sc.fuzz_index if sc else None
            car_summary = (
                {
                    "topology_preset": sc.topology_preset,
                    "target_curve_id": sc.target_curve_id,
                    "ambient_noise_floor_db": sc.cabin.ambient_noise_floor_db,
                    "nulls": [n.model_dump() for n in sc.cabin.nulls],
                    "reflection_spikes": [sp.model_dump() for sp in sc.cabin.reflection_spikes],
                    "human_chaos": sc.human_chaos.model_dump(),
                    "drivers": [
                        {
                            "id": d.channel_id,
                            "distance_cm": d.distance_cm,
                            "sensitivity_db": d.sensitivity_db,
                            "natural_lf_hz": d.natural_lf_hz,
                            "natural_hf_hz": d.natural_hf_hz,
                            "polarity_inverted": d.polarity_inverted,
                        }
                        for d in sc.drivers
                    ],
                }
                if sc
                else None
            )
            failures_out.append(
                {
                    "seed": args.seed,
                    "fuzz_index": f_idx,
                    "scenario_name": res.scenario_name,
                    "replay_cmd": f".venv\\Scripts\\python.exe -m dev_sim.runner --fuzz {args.fuzz} --seed {args.seed} --fuzz-index {f_idx}",
                    "failing_step": res.failing_step,
                    "failed_invariants": res.failed_invariants,
                    "car_parameters": car_summary,
                    "metrics": res.metrics,
                }
            )
        out_path.write_text(
            json.dumps(
                {
                    "seed": args.seed,
                    "total": report.total,
                    "passed_count": report.passed_count,
                    "failed_count": report.failed_count,
                    "failures": failures_out,
                },
                indent=2,
            ),
            encoding="utf-8",
        )
        print(f"Fuzz failure report written to: {out_path}", file=sys.stderr)

    print(report.model_dump_json(indent=2))
    return 0 if report.failed_count == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
