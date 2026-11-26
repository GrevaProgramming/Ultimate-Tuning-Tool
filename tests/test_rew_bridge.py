"""Tests for the Phase 1 REW Bridge (codec, REST client, Pro/Free hybrid trigger, and detection)."""

from __future__ import annotations

import math
from pathlib import Path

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
