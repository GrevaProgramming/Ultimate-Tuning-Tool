"""Audio interface/microphone enumeration and calibration file (.txt/.cal) validation."""

from __future__ import annotations

import re
from typing import Optional

import numpy as np
from pydantic import BaseModel

from backend.session.models import CalibrationFileInfo

_CALIBRATED_MIC_KEYWORDS = (
    "umik-1",
    "umik-2",
    "umik",
    "umm-6",
    "emm-6",
    "ecm8000",
    "dayton",
    "minidsp",
    "cross-spectrum",
)


class AudioDeviceInfo(BaseModel):
    """Describes an available audio input or output device."""

    index: int
    name: str
    max_input_channels: int
    max_output_channels: int
    default_samplerate: float
    is_default_input: bool = False
    is_default_output: bool = False
    is_recommended_mic: bool = False


def list_audio_devices() -> dict[str, list[AudioDeviceInfo]]:
    """Enumerate Windows audio input and output devices via sounddevice."""
    inputs: list[AudioDeviceInfo] = []
    outputs: list[AudioDeviceInfo] = []
    try:
        import sounddevice as sd  # type: ignore[import-untyped]

        devices = sd.query_devices()
        default_in, default_out = sd.default.device
    except Exception:
        return {"inputs": inputs, "outputs": outputs}

    for idx, dev in enumerate(devices):
        name = str(dev.get("name", f"Device {idx}"))
        max_in = int(dev.get("max_input_channels", 0))
        max_out = int(dev.get("max_output_channels", 0))
        sr = float(dev.get("default_samplerate", 48000.0))
        low_name = name.lower()
        is_cal_mic = max_in > 0 and any(k in low_name for k in _CALIBRATED_MIC_KEYWORDS)

        info = AudioDeviceInfo(
            index=idx,
            name=name,
            max_input_channels=max_in,
            max_output_channels=max_out,
            default_samplerate=sr,
            is_default_input=(idx == default_in),
            is_default_output=(idx == default_out),
            is_recommended_mic=is_cal_mic,
        )
        if max_in > 0:
            inputs.append(info)
        if max_out > 0:
            outputs.append(info)

    inputs.sort(key=lambda d: (not d.is_recommended_mic, not d.is_default_input, d.index))
    outputs.sort(key=lambda d: (not d.is_default_output, d.index))
    return {"inputs": inputs, "outputs": outputs}


def parse_calibration_points(content: str) -> tuple[list[float], list[float], Optional[float]]:
    """Extract sorted (frequencies_hz, offsets_db, sens_offset_db) from a REW .cal/.txt string."""
    pts: list[tuple[float, float]] = []
    sens_offset: Optional[float] = None

    for raw_line in content.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if "sens factor" in line.lower():
            match = re.search(r"([+-]?\d+(?:\.\d+)?)\s*dB", line, re.IGNORECASE)
            if match:
                sens_offset = float(match.group(1))
            continue
        if line.startswith(("*", "#", ";", '"', "//")):
            continue

        parts = re.split(r"[\s,;]+", line)
        if len(parts) < 2:
            continue
        try:
            freq = float(parts[0])
            db = float(parts[1])
            if 1.0 <= freq <= 100000.0:
                pts.append((freq, db))
        except ValueError:
            continue

    pts.sort(key=lambda p: p[0])
    return [p[0] for p in pts], [p[1] for p in pts], sens_offset


def parse_calibration_file(content: str, filename: str = "mic.cal") -> CalibrationFileInfo:
    """Parse and validate a REW / UMIK / Dayton microphone calibration file (.txt/.cal)."""
    freqs, _offsets, sens_offset = parse_calibration_points(content)

    if len(freqs) < 2:
        raise ValueError(
            f"Calibration file '{filename}' must contain at least 2 valid 'freq dB' numeric rows."
        )

    return CalibrationFileInfo(
        filename=filename,
        point_count=len(freqs),
        min_freq_hz=min(freqs),
        max_freq_hz=max(freqs),
        sensitivity_offset_db=sens_offset,
        raw_content=content,
    )


def should_apply_software_cal(cal: Optional[CalibrationFileInfo]) -> bool:
    """Guardrail: only apply software .cal correction when REW is confirmed NOT using it."""
    if cal is None or not cal.raw_content.strip():
        return False
    if cal.rew_cal_status == "loaded_in_rew":
        return False
    if cal.rew_cal_status == "not_loaded_in_rew":
        return True
    # Unknown REW status (e.g., Free-tier API): only apply if user explicitly confirmed REW does NOT have it
    return cal.user_confirmed_loaded_in_rew is False


def apply_calibration_correction(
    frequencies_hz: list[float],
    magnitude_db: list[float],
    raw_cal_content: str,
) -> list[float]:
    """Subtract mic calibration offset curve (measured - cal_offset) on log-frequency axis."""
    if not frequencies_hz or not magnitude_db or len(frequencies_hz) != len(magnitude_db):
        return list(magnitude_db)
    cal_f, cal_off, _ = parse_calibration_points(raw_cal_content)
    if len(cal_f) < 2:
        return list(magnitude_db)

    log_cf = np.log10(np.asarray(cal_f, dtype=np.float64))
    c_off = np.asarray(cal_off, dtype=np.float64)
    log_q = np.log10(np.clip(np.asarray(frequencies_hz, dtype=np.float64), cal_f[0], cal_f[-1]))
    interp_off = np.interp(log_q, log_cf, c_off)
    corrected = np.asarray(magnitude_db, dtype=np.float64) - interp_off
    return np.round(corrected, 3).tolist()
