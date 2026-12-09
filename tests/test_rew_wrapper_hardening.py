"""Unit and integration tests for REW desktop wrapper hardening & sweep SNR/headroom diagnostics."""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
import httpx
import numpy as np
import pytest

from backend.acoustic.safety import evaluate_sweep_snr_and_headroom
from backend.app import create_app
from backend.config import AppConfig
from backend.rew_bridge.automation import SweepTriggerBackend
from backend.rew_bridge.client import (
    RewApiClient,
    extract_measurement_warnings,
    is_loopback_url,
    match_rew_audio_device,
)
from backend.rew_bridge.codec import build_frequency_axis, encode_base64_float32
from backend.rew_bridge.installer import RewAutoInstaller
from backend.rew_bridge.launcher import _clean_child_env, check_rew_status
from backend.rew_bridge.models import MeasurementSummary
from backend.rew_bridge.version_guard import (
    VERIFIED_REW_INSTALLER_SHA256,
    VERIFIED_REW_INSTALLER_URL,
    VERIFIED_REW_VERSION,
    evaluate_rew_version,
    verify_file_sha256,
)


def _build_sync_mock_rew(allow_switch: bool = True) -> FastAPI:
    app = FastAPI()
    state = {
        "driver": "Java",
        "in_list": ["Default Input", "Microphone Array (Realtek)", "EXCL: UMIK-1 Gain: 18dB"],
        "out_list": ["Default Output", "Speakers (Realtek High Definition Audio)", "EXCL: Helix DSP USB Audio"],
        "in_active": "Microphone Array (Realtek)",
        "out_active": "Speakers (Realtek High Definition Audio)",
    }

    @app.get("/version")
    def _ver():
        return {"version": VERIFIED_REW_VERSION}

    @app.get("/application")
    def _app_info():
        return {"version": VERIFIED_REW_VERSION, "proLicensed": True}

    @app.get("/audio/driver")
    def _drv():
        return {"driver": state["driver"]}

    @app.get("/audio/java/input-devices")
    def _in_devs():
        return {"devices": state["in_list"]}

    @app.get("/audio/java/output-devices")
    def _out_devs():
        return {"devices": state["out_list"]}

    @app.get("/audio/java/input-device")
    def _get_in():
        return {"device": state["in_active"]}

    @app.get("/audio/java/output-device")
    def _get_out():
        return {"device": state["out_active"]}

    @app.post("/audio/java/input-device")
    async def _set_in(req: Request):
        body = await req.json()
        if allow_switch:
            state["in_active"] = body["device"]
        return {"device": state["in_active"]}

    @app.post("/audio/java/output-device")
    async def _set_out(req: Request):
        body = await req.json()
        if allow_switch:
            state["out_active"] = body["device"]
        return {"device": state["out_active"]}

    return app


@pytest.mark.asyncio
async def test_fuzzy_device_matching_and_auto_sync_routes(monkeypatch, tmp_path: Path) -> None:
    """Fuzzy matcher maps Windows device names to REW exact strings and verifies sync via API."""
    avail_in = [
        "Default Input",
        "Microphone (Realtek(R) Audio)",
        "EXCL: UMIK-1 Gain: 18dB",
    ]
    avail_out = [
        "Default Output",
        "Speakers (Realtek(R) Audio)",
        "EXCL: Helix DSP PRO MK3 USB",
    ]
    assert match_rew_audio_device("Microphone (2- UMIK-1 Gain: 18dB) (Windows WASAPI)", avail_in) == "EXCL: UMIK-1 Gain: 18dB"
    assert match_rew_audio_device("Speakers (Helix DSP PRO MK3 USB) (WASAPI)", avail_out) == "EXCL: Helix DSP PRO MK3 USB"
    assert match_rew_audio_device("Nonexistent Thunderbolt Box", avail_in) is None

    mock_rew = _build_sync_mock_rew(allow_switch=True)
    async with RewApiClient(base_url="http://127.0.0.1:4735", transport=httpx.ASGITransport(app=mock_rew)) as client:
        synced = await client.sync_audio_devices(
            input_device="Microphone (2- UMIK-1 Gain: 18dB) (Windows WASAPI)",
            output_device="Speakers (Helix DSP USB Audio)",
        )
        assert synced.reachable is True
        assert synced.synced_input == "EXCL: UMIK-1 Gain: 18dB"
        assert synced.synced_output == "EXCL: Helix DSP USB Audio"
        assert synced.input_device == "EXCL: UMIK-1 Gain: 18dB"
        assert synced.output_device == "EXCL: Helix DSP USB Audio"
        assert synced.sync_warnings == []

    # Locked/refused REW switch reports actionable sync_warnings without crashing
    locked_rew = _build_sync_mock_rew(allow_switch=False)
    monkeypatch.setenv("UTT_DATA_DIR", str(tmp_path / "utt_sync"))
    app = create_app(AppConfig())
    app.state.rew_transport = httpx.ASGITransport(app=locked_rew)
    tc = TestClient(app)
    resp = tc.post(
        "/api/rew/audio-devices/sync",
        json={
            "input_device": "EXCL: UMIK-1 Gain: 18dB",
            "output_device": "EXCL: Helix DSP USB Audio",
        },
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["reachable"] is True
    assert len(body["sync_warnings"]) == 2


@pytest.mark.asyncio
async def test_sweep_warning_extraction_and_quiet_laptop_sweep_caught_without_ambient(
    monkeypatch, tmp_path: Path
) -> None:
    """Quiet sweep (low IR SNR + quiet peak + REW /application warning) is caught without prior ambient trace."""
    # 1) Direct unit tests for extract_measurement_warnings and evaluate_sweep_snr_and_headroom
    summary = MeasurementSummary(
        id="9",
        title="FL_Tweeter_Pass1",
        notes="SNR too low during measurement",
        raw_metadata={"warnings": ["Headroom too low (-2.1 dB)"]},
    )
    rew_warns = extract_measurement_warnings(summary)
    assert any("snr" in w.lower() for w in rew_warns)
    assert any("headroom" in w.lower() for w in rew_warns)

    # Low pre-arrival IR SNR (~12 dB) + quiet peak (-52 dBFS)
    sr = 48000
    n_ir = 1024
    rng = np.random.default_rng(7)
    quiet_ir = rng.normal(0.0, 0.25, size=n_ir)
    quiet_ir[300] += 1.0  # ~12 dB above pre-arrival RMS
    rep_quiet = evaluate_sweep_snr_and_headroom(
        channel_label="Front Left Tweeter",
        impulse_samples=quiet_ir.tolist(),
        peak_dbfs=-52.0,
        rew_warnings=["Sweep SNR too low (-11.0 dB)"],
    )
    assert rep_quiet.low_snr is True
    assert rep_quiet.ir_snr_db is not None and rep_quiet.ir_snr_db < 25.0
    assert rep_quiet.recommended_action == "turn_up"
    assert any("turn your volume up" in w.lower() for w in rep_quiet.warnings)

    # Near clipping / low headroom (> -3 dBFS)
    rep_hot = evaluate_sweep_snr_and_headroom(
        channel_label="Front Left Midbass",
        peak_dbfs=-1.4,
        headroom_db=1.4,
        clipped=False,
    )
    assert rep_hot.low_headroom_or_clipped is True
    assert rep_hot.recommended_action == "turn_down"
    assert any("turn your head unit / amp volume down" in w.lower() for w in rep_hot.warnings)

    # 2) End-to-end Step 5 listening-position sweep with NO ambient baseline caught via REW + IR telemetry
    rew_mock = FastAPI()
    meas_store: dict[str, dict[str, Any]] = {}
    freqs = build_frequency_axis(count=96, start_freq_hz=200.0, ppo=12)
    mags = [48.0] * len(freqs)
    phases = [0.0] * len(freqs)
    fr_b64 = encode_base64_float32(mags)
    ph_b64 = encode_base64_float32(phases)
    ir_b64 = encode_base64_float32(quiet_ir.tolist())

    @rew_mock.get("/application")
    def _get_app():
        return {"version": VERIFIED_REW_VERSION, "warnings": ["Sweep SNR too low (12 dB)"]}

    @rew_mock.get("/input-levels/last-levels")
    def _get_lvls():
        return {"inputPeakDbfs": -51.2, "headroomDb": 51.2, "clipped": False}

    @rew_mock.get("/measurements")
    def _list_meas():
        return meas_store

    @rew_mock.post("/measure/sweep/configuration")
    @rew_mock.post("/measure/timing")
    @rew_mock.post("/measure/level")
    @rew_mock.post("/measure/naming")
    def _ok():
        return {"ok": True}

    @rew_mock.post("/measure/command")
    def _trig():
        meas_store["1"] = {
            "title": "FL_Tweeter_LP_TA_Pass1",
            "index": 1,
            "notes": "Warning: SNR too low",
        }
        return {"started": True}

    @rew_mock.get("/measurements/{mid}")
    def _get_m(mid: str):
        return meas_store[mid]

    @rew_mock.get("/measurements/{mid}/frequency-response")
    def _get_fr(mid: str):
        return {"startFreq": 200.0, "ppo": 12, "magnitude": fr_b64, "phase": ph_b64}

    @rew_mock.get("/measurements/{mid}/impulse-response")
    def _get_ir(mid: str):
        return {"sampleInterval": 1.0 / sr, "startTime": 0.0, "sampleRate": sr, "data": ir_b64}

    @rew_mock.get("/measurements/{mid}/distortion")
    def _get_dist(mid: str):
        return {"headers": ["Freq", "THD (%)"], "data": []}

    class _NoopTrigger(SweepTriggerBackend):
        def dismiss_blocking_dialogs(self) -> int:
            return 0

        def trigger_rew_measure(self) -> None:
            pass

        def trigger_rew_rta(self, action: str = "toggle") -> None:
            pass

    monkeypatch.setenv("UTT_DATA_DIR", str(tmp_path / "utt_quiet_sweep"))
    app = create_app(AppConfig())
    app.state.rew_transport = httpx.ASGITransport(app=rew_mock)
    app.state.rew_uia_trigger = _NoopTrigger()
    tc = TestClient(app)

    sid = tc.post("/api/sessions", json={"name": "Quiet Laptop", "topology_preset": "2way_front_sub"}).json()[
        "session_id"
    ]
    # Note: zero ambient baseline captured on session!
    sw_resp = tc.post(
        f"/api/sessions/{sid}/measure/listening-position",
        json={
            "channel_id": "FL_Tweeter",
            "start_freq_hz": 2500.0,
            "end_freq_hz": 20000.0,
            "level_dbfs": -25.0,
            "pass_number": 1,
            "use_mock": False,
        },
    )
    assert sw_resp.status_code == 200
    body = sw_resp.json()
    assert body["sweep_level_warning"] is not None
    assert "snr" in body["sweep_level_warning"].lower()
    assert body["recommended_volume_action"] == "turn_up"
    assert body["snr_check"]["passed"] is False
    assert not any("sweep snr too low" in w.lower() or "rew reported:" in w.lower() for w in body["safety_warnings"])


@pytest.mark.asyncio
async def test_rew_version_pinning_sha256_verification_and_dismiss(monkeypatch, tmp_path: Path) -> None:
    """Version guard flags untested REW builds, enforces SHA-256 on rollback, and persists dismissal."""
    ok_v = evaluate_rew_version("5.40 beta 152")
    assert ok_v.mismatch is False

    old_v = evaluate_rew_version("5.31.3")
    assert old_v.mismatch is True
    assert "5.40" in (old_v.warning or "")

    future_v = evaluate_rew_version("5.41.0")
    assert future_v.mismatch is True
    assert "Newer REW updates can break API sweeps" in (future_v.warning or "")

    # Bad SHA-256 aborts installation safely before running installer
    bad_payload = b"MZ" + b"corrupted installer bytes" * 50
    dl_mock = FastAPI()

    @dl_mock.get("/installers/{filename}")
    def _serve_bad(filename: str):
        from fastapi.responses import Response

        return Response(content=bad_payload, media_type="application/octet-stream")

    @dl_mock.post("/application/command")
    def _shutdown():
        return {"ok": True}

    installer = RewAutoInstaller()
    cfg = AppConfig()
    res_bad = await installer.install_verified_pinned(
        cfg,
        download_dir=tmp_path / "dl_bad",
        transport=httpx.ASGITransport(app=dl_mock),
        skip_exec=True,
    )
    assert res_bad.state == "error"
    assert "sha-256" in (res_bad.error or "").lower()

    # Valid SHA-256 passes check cleanly
    good_file = tmp_path / "good_rew.exe"
    good_bytes = b"MZ_VERIFIED_MOCK_REW_INSTALLER"
    good_file.write_bytes(good_bytes)
    good_hash = hashlib.sha256(good_bytes).hexdigest()
    assert verify_file_sha256(good_file, good_hash) is True
    assert verify_file_sha256(good_file, VERIFIED_REW_INSTALLER_SHA256) is False

    monkeypatch.setattr("backend.rew_bridge.installer.VERIFIED_REW_INSTALLER_SHA256", good_hash)
    dl_good = FastAPI()

    @dl_good.get("/installers/{filename}")
    def _serve_good(filename: str):
        from fastapi.responses import Response

        return Response(
            content=good_bytes,
            headers={"content-length": str(len(good_bytes))},
            media_type="application/octet-stream",
        )

    @dl_good.post("/application/command")
    def _shutdown_good():
        return {"ok": True}

    res_good = await installer.install_verified_pinned(
        cfg,
        download_dir=tmp_path / "dl_good",
        transport=httpx.ASGITransport(app=dl_good),
        skip_exec=True,
    )
    assert res_good.state == "done"
    assert VERIFIED_REW_INSTALLER_URL.endswith("-api.exe")

    # End-to-end version warning + "Continue Anyway" persistence
    monkeypatch.setenv("UTT_DATA_DIR", str(tmp_path / "utt_ver"))
    newer_rew = FastAPI()

    @newer_rew.get("/version")
    def _new_ver():
        return {"version": "5.41.0"}

    @newer_rew.get("/application")
    def _new_app():
        return {"version": "5.41.0"}

    app = create_app(AppConfig())
    app.state.rew_transport = httpx.ASGITransport(app=newer_rew)
    tc = TestClient(app)

    st1 = tc.get("/api/rew/status").json()
    assert st1["version_mismatch"] is True
    assert st1["version_warning_dismissed"] is False
    assert st1["verified_rew_version"] == VERIFIED_REW_VERSION

    dis = tc.post("/api/rew/version-warning/dismiss", json={"version": "5.41.0"})
    assert dis.status_code == 200
    assert dis.json()["version_warning_dismissed"] is True

    st2 = tc.get("/api/rew/status").json()
    assert st2["version_mismatch"] is True
    assert st2["version_warning_dismissed"] is True


@pytest.mark.asyncio
async def test_loopback_proxy_bypass_trust_env_and_no_proxy(monkeypatch) -> None:
    """Localhost / 127.0.0.1 REW clients disable trust_env and _clean_child_env sets NO_PROXY."""
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:59999")
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:59999")

    assert is_loopback_url("http://127.0.0.1:4735") is True
    assert is_loopback_url("http://localhost:4735") is True
    assert is_loopback_url("http://example.com:4735") is False

    async with RewApiClient(base_url="http://127.0.0.1:4735") as local_client:
        assert local_client.client._trust_env is False

    async with RewApiClient(base_url="http://localhost:4735") as lh_client:
        assert lh_client.client._trust_env is False

    async with RewApiClient(base_url="http://example.com:4735") as remote_client:
        assert remote_client.client._trust_env is True

    cleaned = _clean_child_env()
    assert "127.0.0.1" in cleaned["NO_PROXY"]
    assert "localhost" in cleaned["NO_PROXY"]
