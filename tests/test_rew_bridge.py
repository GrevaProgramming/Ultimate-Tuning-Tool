"""Tests for the Phase 1 REW Bridge (codec, REST client, Pro/Free hybrid trigger, and detection)."""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request
import httpx
import pytest
from fastapi.testclient import TestClient

from backend.app import create_app
from backend.config import AppConfig, TriggerMode
from backend.rew_bridge.automation import SweepCoordinator, SweepTriggerBackend
from backend.rew_bridge.client import RewApiClient, RewProRequiredError
from backend.rew_bridge.codec import (
    build_frequency_axis,
    decode_base64_float32,
    encode_base64_float32,
    parse_distortion_payload,
)
from backend.rew_bridge.launcher import (
    check_rew_status,
    is_api_version_supported,
    parse_version_tuple,
)
from backend.rew_bridge.mock_rew import create_mock_rew_app
from backend.rew_bridge.models import SweepRequest


def test_base64_float32_big_endian_roundtrip() -> None:
    values = [75.25, -12.5, 0.0, 102.75]
    encoded = encode_base64_float32(values)
    decoded = decode_base64_float32(encoded)
    assert len(decoded) == len(values)
    for actual, expected in zip(decoded, values):
        assert math.isclose(actual, expected, rel_tol=1e-6)


def test_build_frequency_axis_log_and_linear() -> None:
    log_freqs = build_frequency_axis(count=4, start_freq_hz=20.0, ppo=1)
    assert [round(f, 3) for f in log_freqs] == [20.0, 40.0, 80.0, 160.0]

    lin_freqs = build_frequency_axis(count=3, start_freq_hz=100.0, freq_step_hz=50.0)
    assert lin_freqs == [100.0, 150.0, 200.0]


def test_parse_distortion_payload_matches_rew_5_40_headers() -> None:
    payload = {
        "type": "TD+N",
        "columnHeaders": ["Frequency", "Fundamental (dB)", "THD (%)", "N (%)", "THD+N (%)", "H2 (%)", "H3 (%)"],
        "data": [
            [40.0, 72.0, 8.5, 1.2, 8.6, 5.0, 4.0],
            [100.0, 80.0, 0.4, 0.2, 0.45, 0.3, 0.2],
        ],
    }
    dist = parse_distortion_payload(payload)
    assert dist.frequencies_hz == [40.0, 100.0]
    assert dist.fundamental_db == [72.0, 80.0]
    assert dist.thd_percent == [8.5, 0.4]
    assert dist.harmonics_db["H2 (%)"] == [5.0, 0.3]


def test_rew_version_support_check() -> None:
    assert parse_version_tuple("5.31.3") == (5, 31, 3)
    assert is_api_version_supported("5.31.3") is False
    assert is_api_version_supported("5.40") is True
    assert is_api_version_supported("5.40.1-beta") is True


@pytest.mark.asyncio
async def test_client_pulls_unsmoothed_fr_impulse_and_distortion() -> None:
    mock_app = create_mock_rew_app(pro_licensed=True)
    rec = mock_app.state.add_synthetic_measurement(title="FL_Midbass_Raw_Pass1")

    transport = httpx.ASGITransport(app=mock_app)
    async with RewApiClient(base_url="http://rew.test", transport=transport) as client:
        ver = await client.get_version()
        assert "5.40" in ver["message"]

        measurements = await client.list_measurements()
        assert len(measurements) == 1
        assert measurements[0].id == "1"
        assert measurements[0].uuid == rec.uuid

        bundle = await client.pull_measurement_bundle("1")
        assert bundle.frequency_response is not None
        assert bundle.frequency_response.smoothing == "None"
        assert bundle.frequency_response.unit == "SPL"
        assert len(bundle.frequency_response.frequencies_hz) == rec.point_count
        assert bundle.frequency_response.frequencies_hz[0] == pytest.approx(20.0)

        assert bundle.impulse_response is not None
        assert bundle.impulse_response.sample_rate_hz == 48000
        assert bundle.impulse_response.peak_time_ms == pytest.approx(3.2, abs=0.1)

        assert bundle.distortion is not None
        assert len(bundle.distortion.thd_percent) > 50
        assert bundle.distortion.thd_percent[0] > bundle.distortion.thd_percent[-1]


class _FakeUiaTrigger(SweepTriggerBackend):
    def __init__(self, mock_app, title: str) -> None:
        self.mock_app = mock_app
        self.title = title
        self.called = 0
        self.dismissed = 0

    def dismiss_blocking_dialogs(self) -> int:
        self.dismissed += 1
        return 0

    def trigger_rew_measure(self) -> None:
        self.called += 1
        self.mock_app.state.add_synthetic_measurement(title=self.title)


@pytest.mark.asyncio
async def test_hybrid_sweep_falls_back_from_pro_401_to_free_uia() -> None:
    mock_app = create_mock_rew_app(pro_licensed=False)
    fake_uia = _FakeUiaTrigger(mock_app, title="FL_Tweeter_Raw_Pass1")
    transport = httpx.ASGITransport(app=mock_app)
    cfg = AppConfig(trigger_mode=TriggerMode.AUTO, sweep_timeout_seconds=5.0)

    async with RewApiClient(base_url="http://rew.test", transport=transport) as client:
        coordinator = SweepCoordinator(
            client=client,
            config=cfg,
            uia_trigger=fake_uia,
            poll_interval_s=0.01,
        )
        result, bundle = await coordinator.capture_sweep(SweepRequest(label="FL_Tweeter_Raw_Pass1"))

    assert fake_uia.called == 1
    assert result.trigger_method == "free_uia_hotkey"
    assert result.measurement_id == "1"
    assert result.title == "FL_Tweeter_Raw_Pass1"
    assert result.has_frequency_response is True
    assert result.has_impulse_response is True
    assert result.has_distortion is True
    assert bundle.frequency_response is not None


@pytest.mark.asyncio
async def test_pro_mode_raises_when_license_missing() -> None:
    mock_app = create_mock_rew_app(pro_licensed=False)
    fake_uia = _FakeUiaTrigger(mock_app, title="ShouldNotRun")
    transport = httpx.ASGITransport(app=mock_app)
    cfg = AppConfig(trigger_mode=TriggerMode.PRO_API)

    async with RewApiClient(base_url="http://rew.test", transport=transport) as client:
        coordinator = SweepCoordinator(client=client, config=cfg, uia_trigger=fake_uia, poll_interval_s=0.01)
        with pytest.raises(RewProRequiredError):
            await coordinator.capture_sweep(SweepRequest(label="ProOnly"))

    assert fake_uia.called == 0


@pytest.mark.asyncio
async def test_first_run_missing_rew_returns_download_prompt(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setenv("REW_CAR_TUNER_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr("backend.rew_bridge.launcher.discover_rew_executable", lambda _: (None, None))
    async def _down(*args, **kwargs):
        return False, None
    monkeypatch.setattr("backend.rew_bridge.launcher.probe_rew_api", _down)

    status = await check_rew_status(AppConfig(), persist_if_discovered=False)
    assert status.found is False
    assert status.api_reachable is False
    assert "roomeqwizard.com" in status.download_url
    assert status.prompt_message is not None


def test_fastapi_serves_built_frontend_and_health(monkeypatch, tmp_path: Path) -> None:
    dist_dir = tmp_path / "frontend" / "dist"
    (dist_dir / "assets").mkdir(parents=True)
    (dist_dir / "index.html").write_text("<html><body>REW Car Tuner UI</body></html>", encoding="utf-8")
    (dist_dir / "assets" / "app.js").write_text("console.log('ok');", encoding="utf-8")

    monkeypatch.setenv("REW_CAR_TUNER_DATA_DIR", str(tmp_path / "userdata"))
    monkeypatch.setattr("backend.app.get_frontend_dist_dir", lambda: dist_dir)

    client = TestClient(create_app(AppConfig()))
    health = client.get("/api/health")
    assert health.status_code == 200
    assert health.json()["status"] == "ok"

    spa = client.get("/")
    assert spa.status_code == 200
    assert "REW Car Tuner UI" in spa.text

    asset = client.get("/assets/app.js")
    assert asset.status_code == 200
    assert "console.log('ok')" in asset.text


def test_clean_child_env_strips_pyinstaller_internal_paths(monkeypatch, tmp_path: Path) -> None:
    import os
    import sys
    from backend.rew_bridge.launcher import _clean_child_env

    meipass_dir = str(tmp_path / "dist" / "RewCarTuner" / "_internal")
    keep_dir = str(tmp_path / "Windows" / "System32")
    monkeypatch.setattr(sys, "_MEIPASS", meipass_dir, raising=False)
    monkeypatch.setenv("PATH", os.pathsep.join([meipass_dir, meipass_dir + os.sep + "sub", keep_dir]))
    monkeypatch.setenv("LD_LIBRARY_PATH", meipass_dir)
    monkeypatch.setenv("_MEIPASS2", meipass_dir)

    cleaned = _clean_child_env()
    assert meipass_dir not in cleaned["PATH"]
    assert "_internal" not in cleaned["PATH"].lower()
    assert keep_dir in cleaned["PATH"]
    assert "LD_LIBRARY_PATH" not in cleaned
    assert "_MEIPASS2" not in cleaned


@pytest.mark.asyncio
async def test_configure_measure_pre_sweep_sets_sweep_range_and_timing_ref() -> None:
    mock_app = create_mock_rew_app(pro_licensed=True)
    transport = httpx.ASGITransport(app=mock_app)
    async with RewApiClient(base_url="http://rew.test", transport=transport) as client:
        warnings = await client.configure_measure_pre_sweep(
            SweepRequest(
                label="FL_Tweeter_LP_TA_Pass1",
                start_freq_hz=2500.0,
                end_freq_hz=20000.0,
                level_dbfs=-18.0,
                use_acoustic_timing_ref=True,
            )
        )
        assert warnings == []
        cfg = await client.get_sweep_configuration()
        assert cfg is not None
        assert cfg["startFreq"] == pytest.approx(2500.0)
        assert cfg["endFreq"] == pytest.approx(20000.0)
        assert cfg["timingReference"] == "Acoustic"


@pytest.mark.asyncio
async def test_rew_active_audio_devices_and_fuzzy_mismatch_detection() -> None:
    from backend.audio.devices import audio_device_names_match

    mock_app = create_mock_rew_app(pro_licensed=True)
    transport = httpx.ASGITransport(app=mock_app)
    async with RewApiClient(base_url="http://rew.test", transport=transport) as client:
        pushed, warns = await client.set_active_audio_devices(
            input_device="Realtek Built-in Array Mic",
            output_device="Speakers (USB Audio)",
        )
        assert pushed is True
        assert warns == []
        active = await client.get_active_audio_devices()
        assert active.reachable is True
        assert active.input_device == "Realtek Built-in Array Mic"

    assert audio_device_names_match("EXCL: UMIK-1 Gain: 18dB", "Microphone (2- UMIK-1 Gain: 18dB)") is True
    assert audio_device_names_match("EXCL: UMIK-1", "Realtek Built-in Array Mic") is False


def test_test_signal_player_falls_back_from_48k_to_44100(monkeypatch) -> None:
    import types
    import sys
    from backend.audio.generator import SignalType, TestSignalPlayer

    attempted_rates: list[int] = []

    class _FakeOutputStream:
        def __init__(self, samplerate: int, **_kwargs):
            attempted_rates.append(int(samplerate))
            if int(samplerate) == 48000:
                raise ValueError("PaErrorCode -9997: Invalid sample rate 48000")

        def start(self) -> None:
            pass

        def stop(self) -> None:
            pass

        def close(self) -> None:
            pass

    fake_sd = types.SimpleNamespace(
        OutputStream=_FakeOutputStream,
        query_devices=lambda dev, kind=None: {"default_samplerate": 48000.0},
    )
    monkeypatch.setitem(sys.modules, "sounddevice", fake_sd)

    player = TestSignalPlayer()
    info = player.start(SignalType.SINE_1KHZ, level_dbfs=-10.0, sample_rate=48000)
    try:
        assert info["playing"] is True
        assert info["sample_rate"] == 44100
        assert attempted_rates == [48000, 44100]
    finally:
        player.stop()


def test_wasapi_exclusive_skips_local_mic_monitor_collision(monkeypatch, tmp_path: Path) -> None:
    from fastapi.testclient import TestClient
    from backend.audio.devices import is_wasapi_exclusive_device

    assert is_wasapi_exclusive_device("EXCL: UMIK-1 Gain: 18dB") is True
    assert is_wasapi_exclusive_device("Primary Sound Capture Driver") is False

    monkeypatch.setenv("UTT_DATA_DIR", str(tmp_path / "utt_wasapi"))
    app = create_app(AppConfig(trigger_mode=TriggerMode.PRO_API))
    mock_app = create_mock_rew_app(pro_licensed=True)
    app.state.rew_transport = httpx.ASGITransport(app=mock_app)

    monitor_started = {"count": 0}

    class _ExplodingMonitor:
        def __init__(self, **_kwargs):
            monitor_started["count"] += 1

        def start(self) -> bool:
            return False

        def stop(self) -> None:
            pass

        def result(self):
            raise AssertionError("MicPeakMonitor should not run when input_device is WASAPI Exclusive")

    monkeypatch.setattr("backend.routes_phase2.MicPeakMonitor", _ExplodingMonitor)

    client = TestClient(app)
    sess = client.post("/api/sessions", json={"name": "WASAPI Test"}).json()
    sid = sess["session_id"]
    client.patch(
        f"/api/sessions/{sid}/topology",
        json={
            "topology_preset": "2way_front_sub",
            "dsp_mode": "manual",
            "input_device": "EXCL: UMIK-1 Gain: 18dB",
            "output_device": "Speakers (USB DAC)",
        },
    )
    resp = client.post(
        f"/api/sessions/{sid}/measure/nearfield",
        json={"channel_id": "FL_Midbass", "start_freq_hz": 40.0, "end_freq_hz": 20000.0, "use_mock": False},
    )
    assert resp.status_code == 200
    assert monitor_started["count"] == 0
    clip = resp.json()["clip_check"]
    assert clip["monitored"] is True
    assert clip["clipped"] is False


def test_uia_pid_scoping_ignores_browser_rta_tabs_and_checks_uipi(monkeypatch) -> None:
    from backend.rew_bridge import automation

    fake_windows = [
        (101, 2001, "RTA Spectrum Analyzer - Google Chrome"),
        (102, 3001, "REW V5.40 beta 152 - Room EQ Wizard"),
        (103, 3001, "RTA (1/48 oct)"),
    ]
    fake_exes = {2001: "chrome.exe", 3001: "roomeqwizard.exe"}
    rew_hwnd, rew_pids, _ = automation._discover_rew_windows(
        enum_fn=lambda: fake_windows,
        proc_name_fn=lambda pid: fake_exes.get(pid, ""),
    )
    assert rew_hwnd == 102
    assert rew_pids == {3001}
    assert automation._wait_for_pid_window(rew_pids, "rta", 0.05, enum_fn=lambda: fake_windows) == 103

    monkeypatch.setattr(automation, "_is_process_elevated", lambda pid: True if pid == 3001 else False)
    with pytest.raises(RuntimeError, match="UIPI"):
        automation._check_uipi_elevation_mismatch(3001)


@pytest.mark.asyncio
async def test_mmm_coordinator_flags_rew_free_manual_rta_checklist() -> None:
    from backend.rew_bridge.automation import MmmCoordinator, REW_FREE_RTA_CHECKLIST

    mock_app = create_mock_rew_app(pro_licensed=False)
    mock_app.state.rta_state["has_data"] = True

    class _FakeRtaTrigger(SweepTriggerBackend):
        def dismiss_blocking_dialogs(self) -> int:
            return 0

        def trigger_rew_measure(self) -> None:
            pass

        def trigger_rew_rta(self, action: str = "toggle") -> None:
            if action == "start":
                mock_app.state.rta_state["running"] = True
                mock_app.state.rta_state["has_data"] = True
            elif action == "stop":
                mock_app.state.rta_state["running"] = False

    transport = httpx.ASGITransport(app=mock_app)
    cfg = AppConfig(trigger_mode=TriggerMode.AUTO)
    async with RewApiClient(base_url="http://rew.test", transport=transport) as client:
        coord = MmmCoordinator(client=client, config=cfg, signal_player=None, uia_trigger=_FakeRtaTrigger())
        res, bundle = await coord.capture_mmm(label="FL_Midbass_Raw", duration_s=0.05, play_pink_noise=False)

    assert res.trigger_method == "free_uia_hotkey"
    assert res.rew_free_manual_rta_required is True
    assert res.rew_free_rta_checklist == REW_FREE_RTA_CHECKLIST
    assert bundle.frequency_response is not None


@pytest.mark.asyncio
async def test_rew_5_40_rest_paths_and_graceful_404_405_fallback() -> None:
    import json

    # 1) Exact paths & payload keys against a strict REW v5.40 simulator
    seen: list[tuple[str, str, Any]] = []
    strict_rew = FastAPI()
    driver_mode = {"driver": "ASIO", "asio_device": "Focusrite USB ASIO", "java_in": "UMIK-1", "java_out": "DAC"}

    @strict_rew.get("/version")
    def _ver():
        return {"message": "5.40 Beta 152 API"}

    @strict_rew.get("/measure/sweep/configuration")
    def _get_swp():
        seen.append(("GET", "/measure/sweep/configuration", None))
        return {"startFreq": 20.0, "endFreq": 20000.0, "length": "256k"}

    @strict_rew.post("/measure/sweep/configuration")
    async def _post_swp(req: Request):
        body = await req.json()
        seen.append(("POST", "/measure/sweep/configuration", body))
        # Strict REW v5.40 schema must NOT receive timingReference inside /measure/sweep/configuration
        assert "timingReference" not in body
        return body

    @strict_rew.post("/measure/timing")
    async def _post_timing(req: Request):
        body = await req.json()
        seen.append(("POST", "/measure/timing", body))
        assert body == {"timingReference": "Acoustic"}
        return body

    @strict_rew.post("/measure/level")
    async def _post_lvl(req: Request):
        seen.append(("POST", "/measure/level", await req.json()))
        return {}

    @strict_rew.post("/measure/notes")
    async def _post_notes(req: Request):
        seen.append(("POST", "/measure/notes", await req.json()))
        return {}

    @strict_rew.post("/measure/naming")
    async def _post_naming(req: Request):
        seen.append(("POST", "/measure/naming", await req.json()))
        return {}

    @strict_rew.get("/audio/driver")
    def _get_drv():
        seen.append(("GET", "/audio/driver", None))
        return {"driver": driver_mode["driver"]}

    @strict_rew.get("/audio/sample-rate")
    def _get_sr():
        seen.append(("GET", "/audio/sample-rate", None))
        return {"sampleRate": 96000}

    @strict_rew.get("/audio/asio/device")
    def _get_asio():
        seen.append(("GET", "/audio/asio/device", None))
        return {"device": driver_mode["asio_device"]}

    @strict_rew.post("/audio/asio/device")
    async def _post_asio(req: Request):
        body = await req.json()
        seen.append(("POST", "/audio/asio/device", body))
        driver_mode["asio_device"] = body["device"]
        return body

    @strict_rew.get("/audio/java/input-device")
    def _get_jin():
        seen.append(("GET", "/audio/java/input-device", None))
        return {"device": driver_mode["java_in"]}

    @strict_rew.post("/audio/java/input-device")
    async def _post_jin(req: Request):
        body = await req.json()
        seen.append(("POST", "/audio/java/input-device", body))
        driver_mode["java_in"] = body["device"]
        return body

    @strict_rew.get("/audio/java/output-device")
    def _get_jout():
        seen.append(("GET", "/audio/java/output-device", None))
        return {"device": driver_mode["java_out"]}

    @strict_rew.post("/audio/java/output-device")
    async def _post_jout(req: Request):
        body = await req.json()
        seen.append(("POST", "/audio/java/output-device", body))
        driver_mode["java_out"] = body["device"]
        return body

    @strict_rew.get("/input-levels/last-levels")
    def _get_last_lvl():
        seen.append(("GET", "/input-levels/last-levels", None))
        return {"inputPeakDbfs": -7.2, "clipped": False, "headroomDb": 7.2}

    async with RewApiClient(base_url="http://rew.test", transport=httpx.ASGITransport(app=strict_rew)) as client:
        warns = await client.configure_measure_pre_sweep(
            SweepRequest(
                label="FL_Midbass_TA",
                start_freq_hz=60.0,
                end_freq_hz=8000.0,
                level_dbfs=-20.0,
                notes="Strict test",
                use_acoustic_timing_ref=True,
            )
        )
        assert warns == []

        # ASIO queries/sets /audio/asio/device
        asio_status = await client.get_active_audio_devices()
        assert asio_status.driver == "ASIO"
        assert asio_status.sample_rate_hz == 96000.0
        assert asio_status.input_device == "Focusrite USB ASIO"
        pushed, pw = await client.set_active_audio_devices(input_device="Motu M4 ASIO", output_device="Motu M4 ASIO")
        assert pushed is True and pw == []

        # Java queries/sets /audio/java/input-device + /audio/java/output-device
        driver_mode["driver"] = "Java"
        java_pushed, jw = await client.set_active_audio_devices(input_device="UMIK-2", output_device="Helix USB")
        assert java_pushed is True and jw == []
        java_status = await client.get_active_audio_devices()
        assert java_status.driver == "Java"
        assert java_status.input_device == "UMIK-2"
        assert java_status.output_device == "Helix USB"

        lvls = await client.get_input_levels()
        assert lvls is not None and lvls["inputPeakDbfs"] == pytest.approx(-7.2)

    paths_seen = {(m, p) for m, p, _ in seen}
    assert ("POST", "/measure/sweep/configuration") in paths_seen
    assert ("POST", "/measure/timing") in paths_seen
    assert ("GET", "/audio/driver") in paths_seen
    assert ("GET", "/audio/sample-rate") in paths_seen
    assert ("GET", "/audio/asio/device") in paths_seen
    assert ("POST", "/audio/asio/device") in paths_seen
    assert ("POST", "/audio/java/input-device") in paths_seen
    assert ("POST", "/audio/java/output-device") in paths_seen
    assert ("GET", "/input-levels/last-levels") in paths_seen

    # 2) Returning HTTP 404 / 405 on all optional endpoints degrades gracefully without breaking captures
    degraded_rew = FastAPI()

    @degraded_rew.api_route("/{full_path:path}", methods=["GET", "POST"])
    def _reject_all(full_path: str, req: Request):
        status = 405 if req.method == "POST" else 404
        raise HTTPException(status_code=status, detail=f"{status} for /{full_path}")

    async with RewApiClient(base_url="http://rew.test", transport=httpx.ASGITransport(app=degraded_rew)) as client:
        assert await client.get_sweep_configuration() is None
        pre_warns = await client.configure_measure_pre_sweep(
            SweepRequest(label="FallbackSweep", level_dbfs=-20.0, notes="n", use_acoustic_timing_ref=True)
        )
        assert len(pre_warns) >= 3  # warnings logged gracefully, zero uncaught exceptions

        dev_status = await client.get_active_audio_devices()
        assert dev_status.reachable is False
        assert dev_status.input_device is None

        pushed_fail, push_warns = await client.set_active_audio_devices(input_device="UMIK-1", output_device="DAC")
        assert pushed_fail is False
        assert len(push_warns) == 2

        assert await client.get_input_levels() is None
        assert json.dumps(pre_warns)  # sanity check serializable warnings

