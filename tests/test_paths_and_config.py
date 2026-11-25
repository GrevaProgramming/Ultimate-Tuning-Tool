"""Tests for frozen-safe paths and %LOCALAPPDATA%\\RewCarTuner config persistence."""

from __future__ import annotations

import sys
from pathlib import Path

from backend import paths
from backend.config import AppConfig, TriggerMode, load_config, save_config


def test_user_data_dir_uses_localappdata_not_app_dir(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.delenv("REW_CAR_TUNER_DATA_DIR", raising=False)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "LocalAppData"))

    data_dir = paths.get_user_data_dir()
    assert data_dir == (tmp_path / "LocalAppData" / "RewCarTuner")
    assert data_dir.is_dir()
    assert paths.get_projects_dir() == data_dir / "projects"
    assert paths.get_logs_dir() == data_dir / "logs"


def test_frozen_resource_path_uses_meipass(monkeypatch, tmp_path: Path) -> None:
    bundle = tmp_path / "bundle"
    (bundle / "frontend" / "dist").mkdir(parents=True)
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", str(bundle), raising=False)

    assert paths.is_frozen() is True
    assert paths.get_bundle_root() == bundle.resolve()
    assert paths.get_frontend_dist_dir() == (bundle / "frontend" / "dist").resolve()


def test_config_roundtrip(tmp_path: Path) -> None:
    cfg_path = tmp_path / "RewCarTuner" / "config.json"
    cfg = AppConfig(
        rew_executable_path=r"C:\Program Files\REW\roomeqwizard.exe",
        rew_port=4740,
        trigger_mode=TriggerMode.FREE_HOTKEY,
    )
    save_config(cfg, path=cfg_path)
    loaded = load_config(path=cfg_path)

    assert loaded.rew_executable_path == cfg.rew_executable_path
    assert loaded.rew_port == 4740
    assert loaded.trigger_mode == TriggerMode.FREE_HOTKEY
    assert loaded.rew_base_url == "http://127.0.0.1:4740"
