"""Tests for the Dev-Only Stateful Car Simulator, Fault Injector, Runner & Grader."""

from __future__ import annotations

import asyncio
import gc
import os
from pathlib import Path
import tempfile

import httpx
import numpy as np
import pytest

from backend.app import create_app
from backend.config import AppConfig
from backend.diagnostics import close_diagnostics_handlers
from dev_sim.faults import DspConstraintSpec, SimScenarioConfig
from dev_sim.runner import generate_fuzz_scenarios, list_builtin_scenarios, load_scenario, run_scenarios
from dev_sim.virtual_car import VirtualCar


def test_dev_sim_routes_disabled_by_default_in_production() -> None:
    """When UTT_DEV_SIM is unset, /api/dev/sim/* MUST NOT be mounted (404)."""
    async def _run() -> None:
        old_data = os.environ.get("UTT_DATA_DIR")
        old_sim = os.environ.pop("UTT_DEV_SIM", None)
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmpdir:
            close_diagnostics_handlers()
            os.environ["UTT_DATA_DIR"] = tmpdir
            try:
                app = create_app(config=AppConfig())
                assert not hasattr(app.state, "rew_transport") or app.state.rew_transport is None
                async with httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app),
                    base_url="http://utt.prod",
                ) as client:
                    r_state = await client.get("/api/dev/sim/state")
                    r_reset = await client.post("/api/dev/sim/reset", json={})
                    assert r_state.status_code == 404
                    assert r_reset.status_code in (404, 405)
            finally:
                app = None
                gc.collect()
                close_diagnostics_handlers()
                if old_data is None:
                    os.environ.pop("UTT_DATA_DIR", None)
                else:
                    os.environ["UTT_DATA_DIR"] = old_data
                if old_sim is not None:
                    os.environ["UTT_DEV_SIM"] = old_sim

    asyncio.run(_run())


def test_virtual_car_closed_loop_dsp_physics_and_quantization() -> None:
    """Verify RBJ PEQ, HPF crossover, delay, polarity inversion, phasor sum, and DSP quantization."""
    car = VirtualCar(
        SimScenarioConfig(
            topology_preset="2way_front_sub",
            dsp_constraints=DspConstraintSpec(freq_step_hz=5.0, delay_step_ms=0.1, gain_step_db=0.5),
        )
    )
    baseline = car.measure_sweep("FL_Midbass", stage="raw_baseline", use_acoustic_timing_ref=True)
    freqs = np.asarray(baseline["frequencies_hz"], dtype=np.float64)
    idx_500 = int(np.argmin(np.abs(freqs - 500.0)))
    idx_100 = int(np.argmin(np.abs(freqs - 100.0)))

    # Apply quantized HPF (83 -> 85 Hz), PEQ -6 dB at 500 Hz, +1.04 ms delay (-> 1.0 ms)
    st = car.sync_channel_dsp(
        "FL_Midbass",
        hpf_hz=83.0,
        hpf_slope="LR24",
        delay_ms=1.04,
        peq_bands=[{"freq_hz": 502.0, "gain_db": -6.1, "q": 3.0}],
    )
    assert st.hpf_hz == 85.0
    assert st.delay_ms == pytest.approx(1.0, abs=1e-6)
    assert st.peq_bands[0]["freq_hz"] == 500.0
    assert st.peq_bands[0]["gain_db"] == -6.0

    post = car.measure_sweep("FL_Midbass", stage="mmm", use_acoustic_timing_ref=True)
    # PEQ cut reduced magnitude near 500 Hz by ~6 dB
    delta_500 = post["magnitude_db"][idx_500] - baseline["magnitude_db"][idx_500]
    assert -7.0 < delta_500 < -4.5

    # HPF 85 Hz attenuated 100 Hz slightly and delay increased peak_time_ms by ~1.0 ms
    assert post["magnitude_db"][idx_100] < baseline["magnitude_db"][idx_100]
    assert post["peak_time_ms"] - baseline["peak_time_ms"] == pytest.approx(1.0, abs=0.1)

    # Full-system phasor sum drops sharply around crossover if one midbass is polarity-inverted
    sys_norm = car.measure_rta_spectrum("Full_System_Verify", active_channel_id="full_system")
    car.sync_channel_dsp("FR_Midbass", hpf_hz=85.0, delay_ms=0.0, inverted=True)
    sys_inv = car.measure_rta_spectrum("Full_System_Verify", active_channel_id="full_system")
    assert sys_inv["magnitude_db"][idx_500] != pytest.approx(sys_norm["magnitude_db"][idx_500], abs=0.2)


def test_builtin_starter_scenarios_all_pass_grader() -> None:
    """Every built-in scenario 01..08 must execute end-to-end and pass all hard invariants."""
    paths = list_builtin_scenarios()
    assert len(paths) >= 8
    scenarios = [load_scenario(p) for p in paths]
    batch = asyncio.run(run_scenarios(scenarios))
    failed_details = [(r.scenario_name, r.failed_invariants, r.metrics) for r in batch.results if not r.passed]
    assert batch.failed_count == 0, f"Failed scenarios: {failed_details}"


def test_seeded_fuzz_runs_pass_invariants() -> None:
    """Run a seeded 3-car randomized fuzz mini-batch through the autonomous runner & grader."""
    fuzz = generate_fuzz_scenarios(3, seed=1337)
    batch = asyncio.run(run_scenarios(fuzz))
    failed_details = [(r.scenario_name, r.failed_invariants) for r in batch.results if not r.passed]
    assert batch.failed_count == 0, f"Failed fuzz scenarios: {failed_details}"
