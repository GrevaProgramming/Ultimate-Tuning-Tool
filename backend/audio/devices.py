"""Audio interface/microphone enumeration and calibration file (.txt/.cal) validation."""

from __future__ import annotations

import re
from typing import Optional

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


def parse_calibration_file(content: str, filename: str = "mic.cal") -> CalibrationFileInfo:
    """Parse and validate a REW / UMIK / Dayton microphone calibration file (.txt/.cal)."""
    freqs: list[float] = []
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
            _db = float(parts[1])
            if 1.0 <= freq <= 100000.0:
                freqs.append(freq)
        except ValueError:
            continue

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
