"""Tests for silent background diagnostics, isolation, query API, bridge telemetry, and math invariants."""

from __future__ import annotations

import json
from pathlib import Path
import zipfile

from fastapi import FastAPI
from fastapi.testclient import TestClient
import httpx
import pytest

from backend.app import create_app
from backend.config import AppConfig, TriggerMode
from backend.diagnostics import close_diagnostics_handlers, query_events, record_crash, record_event
from backend.rew_bridge.automation import SweepCoordinator, SweepTriggerBackend
from backend.rew_bridge.client import RewApiClient
from backend.rew_bridge.mock_rew import create_mock_rew_app
from backend.rew_bridge.models import SweepRequest


def test_utt_data_dir_isolation_overrides_real_and_legacy_dir(monkeypatch, tmp_path: Path) -> None:
    legacy_dir = tmp_path / "legacy_dir"
    isolated_dir = tmp_path / "sim_sandbox"
    monkeypatch.setenv("REW_CAR_TUNER_DATA_DIR", str(legacy_dir))
    monkeypatch.setenv("UTT_DATA_DIR", str(isolated_dir))
    close_diagnostics_handlers()

    try:
        app = create_app(AppConfig())
        client = TestClient(app)
        sess = client.post("/api/sessions", json={"name": "Sandboxed Sim Car"}).json()
        assert (isolated_dir / "sessions.db").is_file()
        assert (isolated_dir / "logs" / "utt_events.jsonl").is_file()
        assert not (legacy_dir / "sessions.db").exists()
        assert sess["session_id"]
    finally:
        close_diagnostics_handlers()


def test_diagnostics_jsonl_middleware_client_error_crash_and_bundle(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setenv("UTT_DATA_DIR", str(tmp_path / "RewCarTuner"))
    close_diagnostics_handlers()

    try:
        app = create_app(AppConfig())
        client = TestClient(app)

        # Routine /api/health 200 should succeed cleanly without cluttering JSONL log
        health = client.get("/api/health")
        assert health.status_code == 200

        # Trigger a normal API request + a 422 validation error + silent client error beacon
        sess = client.post("/api/sessions", json={"name": "Diag Car", "topology_preset": "2way_front_sub"}).json()
        sid = sess["session_id"]

        bad = client.patch(
            f"/api/sessions/{sid}/channels/FL_Tweeter/dsp",
            json={"hpf_hz": 100.0},
        )
        assert bad.status_code == 422

        ce = client.post(
            "/api/internal/diag/client-error",
            json={
                "kind": "window_error",
                "message": "Uncaught TypeError: test beacon",
                "source": "app.js",
                "lineno": 42,
            },
        )
        assert ce.status_code == 200
        assert ce.json()["recorded"] is True

        # Huge payload string gets sanitized/truncated safely
        record_event("test", "huge_blob", {"payload": "x" * 5000})

        # Unhandled crash forensic dump
        try:
            raise RuntimeError("simulated fatal dsp fault")
        except RuntimeError as exc:
            crash_file = record_crash("unit_test_crash", exc, {"step": 7})
        assert crash_file is not None and crash_file.is_file()

        # Verify structured JSONL contents
        log_file = tmp_path / "RewCarTuner" / "logs" / "utt_events.jsonl"
        assert log_file.is_file()
        entries = [json.loads(line) for line in log_file.read_text(encoding="utf-8").splitlines() if line.strip()]
        assert any(e["category"] == "startup" and e["event"] == "app_initialized" for e in entries)
        assert any(e["category"] == "http" and e["data"].get("status_code") == 422 and e["level"] == "WARN" for e in entries)
        assert any(e["category"] == "client" and e["event"] == "window_error" for e in entries)
        assert any(
            e["category"] == "test" and "<truncated:5000chars>" in str(e["data"].get("payload", ""))
            for e in entries
        )
        assert not any(e["category"] == "http" and e["data"].get("path") == "/api/health" for e in entries)

        # Internal summary & zip bundle export
        summary = client.get("/api/internal/diag/summary")
        assert summary.status_code == 200
        assert len(summary.json()["crash_files"]) == 1

        bundle_resp = client.post("/api/internal/diag/bundle")
        assert bundle_resp.status_code == 200
        bpath = Path(bundle_resp.json()["bundle_path"])
        assert bpath.is_file()

        with zipfile.ZipFile(bpath, "r") as zf:
            names = set(zf.namelist())
            assert "environment.json" in names
            assert "sessions_summary.json" in names
            assert "logs/utt_events.jsonl" in names
            assert f"crashes/{crash_file.name}" in names
            sessions_dump = json.loads(zf.read("sessions_summary.json"))
            assert len(sessions_dump) == 1
            assert sessions_dump[0]["session_id"] == sid
    finally:
        close_diagnostics_handlers()


def test_scenario_header_stamping_and_scoped_event_query_and_math_invariants(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setenv("UTT_DATA_DIR", str(tmp_path / "RewCarTuner"))
    close_diagnostics_handlers()

    try:
        client = TestClient(create_app(AppConfig()))

        # Two separate simulated scenarios with X-UTT-Scenario-Id headers
        s1 = client.post(
            "/api/sessions",
            json={"name": "Sim Car A", "topology_preset": "2way_front_sub"},
            headers={"X-UTT-Scenario-Id": "sim-car-A"},
        ).json()
        sid1 = s1["session_id"]

        s2 = client.post(
            "/api/sessions",
            json={"name": "Sim Car B", "topology_preset": "2way_front"},
            headers={"X-UTT-Scenario-Id": "sim-car-B"},
        ).json()
        sid2 = s2["session_id"]

        # Run Step 3, 6, 7, 8 on Sim Car A stamped with X-UTT-Scenario-Id: sim-car-A
        h1 = {"X-UTT-Scenario-Id": "sim-car-A"}
        client.post(f"/api/sessions/{sid1}/measure/nearfield", json={"channel_id": "FL_Midbass", "start_freq_hz": 40.0, "end_freq_hz": 20000.0, "level_dbfs": -15.0, "use_mock": True}, headers=h1)
        client.post(f"/api/sessions/{sid1}/solve/lower-crossovers", json={}, headers=h1)
        client.post(f"/api/sessions/{sid1}/measure/mmm", json={"channel_id": "FL_Midbass", "duration_s": 0.2, "averages": 10, "use_mock": True}, headers=h1)
        client.post(f"/api/sessions/{sid1}/solve/eq-all", json={}, headers=h1)
        for cid, lo in (("FL_Midbass", 80.0), ("FR_Midbass", 80.0)):
            client.post(f"/api/sessions/{sid1}/measure/phase", json={"channel_id": cid, "start_freq_hz": lo, "end_freq_hz": 20000.0, "use_mock": True}, headers=h1)
        client.post(f"/api/sessions/{sid1}/solve/phase", headers=h1)

        # Query events scoped exclusively to sim-car-A
        q_a = client.get("/api/internal/diag/events", params={"scenario_id": "sim-car-A"}).json()
        assert q_a["count"] >= 6
        assert all(e["scenario_id"] == "sim-car-A" for e in q_a["events"])
        assert not any(e.get("session_id") == sid2 for e in q_a["events"])

        # Query events scoped by session_id + category=solver and verify numerical math invariants
        solvers = client.get("/api/internal/diag/events", params={"session_id": sid1, "category": "solver"}).json()["events"]
        by_name = {e["event"]: e["data"] for e in solvers}

        assert by_name["lower_crossovers"]["any_below_min_safe"] is False
        assert by_name["lower_crossovers"]["min_hpf_margin_hz"] >= 0.0

        eq_d = by_name["solve_all_eq"]
        assert eq_d["total_null_overlap_count"] == 0
        assert eq_d["max_boost_db"] <= 6.0
        assert eq_d["low_end_max_boost_db"] <= 1.5
        assert eq_d["mean_rms_after_db"] <= eq_d["mean_rms_before_db"]
        assert "peak_dbfs" in eq_d and "headroom_safe" in eq_d

        ph_d = by_name["phase_alignment"]
        assert ph_d["any_phase_worsened"] is False
        assert ph_d["intra_phase_err_after_deg"]["midbass"] <= ph_d["intra_phase_err_before_deg"]["midbass"]
    finally:
        close_diagnostics_handlers()


class _FakeSweepTrigger(SweepTriggerBackend):
    def __init__(self, mock_app) -> None:
        self.mock_app = mock_app

    def dismiss_blocking_dialogs(self) -> int:
        return 0

    def trigger_rew_measure(self) -> None:
        self.mock_app.state.add_synthetic_measurement(title="Bridge_Fallback_Test")

    def trigger_rew_rta(self, action: str = "toggle") -> None:
        pass


@pytest.mark.asyncio
async def test_rew_bridge_telemetry_captures_pro_fallback_and_bad_base64(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setenv("UTT_DATA_DIR", str(tmp_path / "RewCarTuner"))
    close_diagnostics_handlers()

    try:
        mock_app = create_mock_rew_app(pro_licensed=False)
        transport = httpx.ASGITransport(app=mock_app)
        cfg = AppConfig(trigger_mode=TriggerMode.AUTO, sweep_timeout_seconds=2.0)

        async with RewApiClient(base_url="http://rew.mock", transport=transport) as client:
            coord = SweepCoordinator(client=client, config=cfg, uia_trigger=_FakeSweepTrigger(mock_app), poll_interval_s=0.01)
            res, _bundle = await coord.capture_sweep(SweepRequest(label="Bridge_Fallback_Test", start_freq_hz=80, end_freq_hz=20000))
            assert res.trigger_method == "free_uia_hotkey"

        bad_app = FastAPI()

        @bad_app.get("/measurements/bad_b64/frequency-response")
        def bad_fr() -> dict[str, object]:
            return {"magnitude": "not!valid!base64!!!", "phase": None, "startFreq": 20.0, "ppo": 48}

        async with RewApiClient(base_url="http://rew.bad", transport=httpx.ASGITransport(app=bad_app)) as bad_client:
            with pytest.raises(Exception):
                await bad_client.get_frequency_response("bad_b64")

        bridge_events = query_events(category="rew_bridge")
        names = [e["event"] for e in bridge_events]
        assert "pro_required" in names
        assert "sweep_pro_fallback" in names
        assert "bundle_pulled" in names
        assert "sweep_complete" in names
        assert "fr_decode_error" in names
    finally:
        close_diagnostics_handlers()
