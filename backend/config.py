"""Application configuration persisted in %LOCALAPPDATA%\\RewCarTuner\\config.json."""

from __future__ import annotations

import json
from enum import Enum
from pathlib import Path
from typing import Optional

from pydantic import BaseModel, Field

from backend.paths import get_config_file_path

REW_DOWNLOAD_URL = "https://www.roomeqwizard.com/"


class TriggerMode(str, Enum):
    """How sweep measurements are initiated."""

    AUTO = "auto"  # Try API POST (Pro), fall back to UIA/hotkey (Free)
    FREE_HOTKEY = "free_hotkey"  # Always use UIA/hotkey automation
    PRO_API = "pro_api"  # Require REW Pro REST API measurement endpoint


class DriverSafetyLimits(BaseModel):
    """Hard-locked minimum safe sweep frequencies (Hz) before crossovers are set."""

    tweeter_min_hz: float = 800.0
    midrange_min_hz: float = 150.0
    midbass_min_hz: float = 40.0
    subwoofer_min_hz: float = 15.0
    full_range_min_hz: float = 80.0


class AppConfig(BaseModel):
    """Persisted user configuration."""

    rew_executable_path: Optional[str] = None
    rew_host: str = "127.0.0.1"
    rew_port: int = 4735
    trigger_mode: TriggerMode = TriggerMode.AUTO
    sweep_timeout_seconds: float = 60.0
    dismissed_rew_version: Optional[str] = None
    rew_pro_detected: Optional[bool] = None
    safety_limits: DriverSafetyLimits = Field(default_factory=DriverSafetyLimits)

    @property
    def rew_base_url(self) -> str:
        return f"http://{self.rew_host}:{self.rew_port}"


def load_config(path: Optional[Path] = None) -> AppConfig:
    """Load config from disk, returning defaults if missing or corrupt."""
    target = path or get_config_file_path()
    if not target.exists():
        return AppConfig()
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
        return AppConfig.model_validate(data)
    except Exception:
        return AppConfig()


def save_config(config: AppConfig, path: Optional[Path] = None) -> Path:
    """Persist config atomically to %LOCALAPPDATA%\\RewCarTuner\\config.json."""
    target = path or get_config_file_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(".tmp")
    tmp.write_text(config.model_dump_json(indent=2), encoding="utf-8")
    tmp.replace(target)
    return target
