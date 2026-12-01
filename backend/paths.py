"""Frozen-executable-safe resource and user data path utilities."""

from __future__ import annotations

import os
import sys
from pathlib import Path

APP_DATA_DIR_NAME = "RewCarTuner"


def is_frozen() -> bool:
    """Return True when running from a PyInstaller (or similar) frozen bundle."""
    return bool(getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"))


def get_bundle_root() -> Path:
    """Return the root directory containing bundled read-only app assets."""
    if is_frozen():
        return Path(getattr(sys, "_MEIPASS")).resolve()
    return Path(__file__).resolve().parent.parent


def get_resource_path(*parts: str) -> Path:
    """Resolve a read-only resource path safely in both dev and frozen builds."""
    return get_bundle_root().joinpath(*parts)


def get_frontend_dist_dir() -> Path:
    """Return the path to the built React frontend static assets."""
    return get_resource_path("frontend", "dist")


def get_user_data_dir() -> Path:
    """Return the writable per-user app data directory (%LOCALAPPDATA%\\RewCarTuner).

    Respects UTT_DATA_DIR (or legacy REW_CAR_TUNER_DATA_DIR) so simulator/test runs
    stay completely sandboxed away from real user sessions and logs.
    """
    override = os.environ.get("UTT_DATA_DIR") or os.environ.get("REW_CAR_TUNER_DATA_DIR")
    if override:
        base = Path(override).expanduser().resolve()
    else:
        local_app_data = os.environ.get("LOCALAPPDATA")
        if local_app_data:
            base = Path(local_app_data) / APP_DATA_DIR_NAME
        else:
            base = Path.home() / f".{APP_DATA_DIR_NAME.lower()}"
    base.mkdir(parents=True, exist_ok=True)
    return base


def get_projects_dir() -> Path:
    """Return the directory where user vehicle tuning sessions/SQLite DBs live."""
    projects = get_user_data_dir() / "projects"
    projects.mkdir(parents=True, exist_ok=True)
    return projects


def get_logs_dir() -> Path:
    """Return the writable logs directory under user data."""
    logs = get_user_data_dir() / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    return logs


def get_config_file_path() -> Path:
    """Return the path to the persisted user settings JSON file."""
    return get_user_data_dir() / "config.json"
