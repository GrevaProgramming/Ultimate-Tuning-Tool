"""Phase 1 verification script for the REW Bridge.

Usage:
  .venv\\Scripts\\python.exe scripts\\verify_phase1_bridge.py           # Check local REW install & API
  .venv\\Scripts\\python.exe scripts\\verify_phase1_bridge.py --mock    # Run full sweep + decode against Mock REW
  .venv\\Scripts\\python.exe scripts\\verify_phase1_bridge.py --sweep   # Trigger a live sweep in REW 5.40+
"""

from __future__ import annotations

import argparse
import asyncio
import sys
import threading
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

import uvicorn

from backend.config import TriggerMode, load_config
from backend.rew_bridge.automation import SweepCoordinator, SweepTriggerBackend
from backend.rew_bridge.client import RewApiClient
from backend.rew_bridge.launcher import check_rew_status, ensure_rew_running
from backend.rew_bridge.mock_rew import create_mock_rew_app
from backend.rew_bridge.models import SweepRequest


class _MockUiaTrigger(SweepTriggerBackend):
    def __init__(self, mock_app) -> None:
        self._mock_app = mock_app

    def trigger_rew_measure(self) -> None:
        self._mock_app.state.add_synthetic_measurement(title="FL_Midbass_Raw_Pass1")


async def _run_mock_demo() -> int:
    mock_app = create_mock_rew_app(pro_licensed=False)
    server_config = uvicorn.Config(mock_app, host="127.0.0.1", port=4739, log_level="warning")
    server = uvicorn.Server(server_config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()

    # Wait briefly for uvicorn loop to bind
    for _ in range(30):
        if server.started:
            break
        await asyncio.sleep(0.05)

    try:
        cfg = load_config()
        cfg.rew_host = "127.0.0.1"
        cfg.rew_port = 4739
        cfg.trigger_mode = TriggerMode.AUTO

        async with RewApiClient(base_url=cfg.rew_base_url) as client:
            ver = await client.get_version()
            print(f"[Mock REW] Connected: {ver}")
            coordinator = SweepCoordinator(
                client=client,
                config=cfg,
                uia_trigger=_MockUiaTrigger(mock_app),
                poll_interval_s=0.05,
            )
            result, bundle = await coordinator.capture_sweep(
                SweepRequest(label="FL_Midbass_Raw_Pass1"),
                on_status=lambda msg: print(f"[Status] {msg}"),
            )
            print(f"[SweepResult] {result.model_dump()}")
            assert bundle.frequency_response is not None
            assert bundle.impulse_response is not None
            assert bundle.distortion is not None
            fr = bundle.frequency_response
            ir = bundle.impulse_response
            dist = bundle.distortion
            print(
                f"[Decoded] FR points={len(fr.frequencies_hz)} "
                f"({fr.frequencies_hz[0]:.1f}-{fr.frequencies_hz[-1]:.1f} Hz), "
                f"IR samples={len(ir.samples)} peak={ir.peak_time_ms:.2f} ms, "
                f"Distortion rows={len(dist.frequencies_hz)}"
            )
        return 0
    finally:
        server.should_exit = True
        thread.join(timeout=2.0)


async def _run_live_check(trigger_sweep: bool) -> int:
    cfg = load_config()
    status = await check_rew_status(cfg)
    print("[First-Run REW Check]")
    print(status.model_dump_json(indent=2))

    if not status.found:
        print("\nREW was not found on this machine.")
        return 1

    if status.api_supported is False and not status.api_reachable:
        print(f"\n[Action Needed] {status.prompt_message}")
        return 2

    if not status.api_reachable:
        print("\nLaunching REW with -api...")
        status = await ensure_rew_running(cfg, launch_if_needed=True)

    async with RewApiClient(base_url=cfg.rew_base_url) as client:
        ver = await client.get_version()
        spec = await client.get_openapi_spec()
        measurements = await client.list_measurements()
        print(f"\n[Live REW] Version={ver}, Loaded measurements={len(measurements)}")
        if spec:
            paths = sorted(spec.get("paths", {}).keys())
            print(f"[Live REW] OpenAPI endpoints={len(paths)}")
            for p in paths[:20]:
                print(f"  {p}")
        else:
            print("[Live REW] OpenAPI /doc.json not served by this build (verified /version & /measurements directly).")

        if trigger_sweep:
            coordinator = SweepCoordinator(client=client, config=cfg)
            result, bundle = await coordinator.capture_sweep(
                SweepRequest(
                    label="Phase1_Live_Check",
                    level_dbfs=-35.0,
                    timeout_seconds=45.0,
                ),
                on_status=lambda msg: print(f"[Status] {msg}", flush=True),
            )
            print(f"\n[Live SweepResult] {result.model_dump()}", flush=True)
            if bundle.frequency_response:
                fr = bundle.frequency_response
                print(
                    f"FR points={len(fr.frequencies_hz)} ({fr.frequencies_hz[0]:.1f}-{fr.frequencies_hz[-1]:.1f} Hz), "
                    f"smoothing={fr.smoothing}, unit={fr.unit}, mag[0]={fr.magnitude_db[0]:.2f}"
                )
            if bundle.impulse_response:
                ir = bundle.impulse_response
                print(
                    f"IR samples={len(ir.samples)}, sample_rate={ir.sample_rate_hz}, "
                    f"peak_time_ms={ir.peak_time_ms}, unit={ir.unit}"
                )
            if bundle.distortion:
                dist = bundle.distortion
                print(f"Distortion rows={len(dist.frequencies_hz)}, headers={dist.headers}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Verify Phase 1 REW Bridge")
    parser.add_argument("--mock", action="store_true", help="Run end-to-end check against Mock REW server")
    parser.add_argument("--sweep", action="store_true", help="Trigger a live sweep against REW 5.40+")
    args = parser.parse_args()

    if args.mock:
        return asyncio.run(_run_mock_demo())
    return asyncio.run(_run_live_check(trigger_sweep=args.sweep))


if __name__ == "__main__":
    raise SystemExit(main())
