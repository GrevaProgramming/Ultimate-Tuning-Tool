"""Typed data models for the REW Bridge."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Optional

from pydantic import BaseModel, Field

from backend.config import REW_DOWNLOAD_URL

MIN_REW_API_VERSION = (5, 40, 0)


class RewDetectionStatus(BaseModel):
    """First-run and runtime status of Room EQ Wizard."""

    found: bool
    executable_path: Optional[str] = None
    discovery_source: Optional[str] = None
    installed_version: Optional[str] = None
    api_supported: Optional[bool] = None
    api_reachable: bool = False
    api_url: str = "http://127.0.0.1:4735"
    rew_version: Optional[str] = None
    pro_license_detected: Optional[bool] = None
    download_url: str = REW_DOWNLOAD_URL
    prompt_message: Optional[str] = None


class MeasurementSummary(BaseModel):
    """Metadata for a single measurement loaded in REW."""

    id: str  # REW measurement index key (e.g. "1") or UUID
    uuid: Optional[str] = None
    index: Optional[int] = None
    title: str = ""
    notes: str = ""
    raw_metadata: dict[str, Any] = Field(default_factory=dict)


@dataclass(slots=True)
class FrequencyResponseData:
    """Raw (or smoothed) frequency response arrays decoded from REW."""

    frequencies_hz: list[float]
    magnitude_db: list[float]
    phase_deg: list[float]
    start_freq_hz: float
    ppo: Optional[int] = None
    freq_step_hz: Optional[float] = None
    smoothing: str = "None"
    unit: str = "SPL"


@dataclass(slots=True)
class ImpulseResponseData:
    """Impulse response array decoded from REW."""

    samples: list[float]
    sample_interval_s: float
    start_time_s: float
    sample_rate_hz: Optional[int] = None
    peak_time_ms: Optional[float] = None
    arrival_method: str = "global_peak"
    timing_offset_ms: Optional[float] = None
    timing_reference: Optional[str] = None
    unit: str = "percent"


@dataclass(slots=True)
class DistortionData:
    """Harmonic distortion traces (THD & individual harmonics) from REW."""

    frequencies_hz: list[float]
    fundamental_db: list[float] = field(default_factory=list)
    thd_percent: list[float] = field(default_factory=list)
    thd_db: list[float] = field(default_factory=list)
    harmonics_db: dict[str, list[float]] = field(default_factory=dict)
    headers: list[str] = field(default_factory=list)


@dataclass(slots=True)
class MeasurementBundle:
    """Complete measurement snapshot pulled from REW after a sweep."""

    summary: MeasurementSummary
    frequency_response: Optional[FrequencyResponseData] = None
    impulse_response: Optional[ImpulseResponseData] = None
    distortion: Optional[DistortionData] = None


class SweepRequest(BaseModel):
    """Parameters describing a requested REW sweep capture."""

    label: str = "Test_Sweep"
    notes: str = ""
    start_freq_hz: float = 20.0
    end_freq_hz: float = 20000.0
    level_dbfs: Optional[float] = None
    use_acoustic_timing_ref: bool = False
    timeout_seconds: float = 60.0


class RewAudioDevicesStatus(BaseModel):
    """Active audio driver and device names reported by REW's local REST API."""

    reachable: bool = False
    driver: Optional[str] = None
    input_device: Optional[str] = None
    output_device: Optional[str] = None
    sample_rate_hz: Optional[float] = None
    detail: Optional[str] = None


class SweepResult(BaseModel):
    """Result of triggering and pulling a new REW measurement."""

    measurement_id: str
    title: str
    trigger_method: str  # "pro_api" | "free_uia_hotkey"
    elapsed_seconds: float
    has_frequency_response: bool = False
    has_impulse_response: bool = False
    has_distortion: bool = False
    rew_free_manual_rta_required: bool = False
    rew_free_rta_checklist: Optional[str] = None
