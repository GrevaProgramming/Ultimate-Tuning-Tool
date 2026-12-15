"""Audio interface/microphone enumeration and calibration file (.txt/.cal) validation."""

from __future__ import annotations

import ctypes
import ctypes.wintypes
import math
import os
import re
import threading
from typing import Any, Optional

import numpy as np
from pydantic import BaseModel

from backend.session.models import CalibrationFileInfo

_AUDIO_REFRESH_LOCK = threading.Lock()
_LAST_WINMM_FINGERPRINT: Optional[tuple[tuple[str, ...], tuple[str, ...]]] = None


class _WaveInCapsW(ctypes.Structure):
    _fields_ = [
        ("wMid", ctypes.wintypes.WORD),
        ("wPid", ctypes.wintypes.WORD),
        ("vDriverVersion", ctypes.wintypes.UINT),
        ("szPname", ctypes.c_wchar * 32),
        ("dwFormats", ctypes.wintypes.DWORD),
        ("wChannels", ctypes.wintypes.WORD),
        ("wReserved1", ctypes.wintypes.WORD),
    ]


class _WaveOutCapsW(ctypes.Structure):
    _fields_ = [
        ("wMid", ctypes.wintypes.WORD),
        ("wPid", ctypes.wintypes.WORD),
        ("vDriverVersion", ctypes.wintypes.UINT),
        ("szPname", ctypes.c_wchar * 32),
        ("dwFormats", ctypes.wintypes.DWORD),
        ("wChannels", ctypes.wintypes.WORD),
        ("wReserved1", ctypes.wintypes.WORD),
        ("dwSupport", ctypes.wintypes.DWORD),
    ]


def _get_windows_audio_fingerprint() -> Optional[tuple[tuple[str, ...], tuple[str, ...]]]:
    """Snapshot connected audio endpoint names via lightweight WinMM without re-initing PortAudio."""
    if os.name != "nt":
        return None
    try:
        winmm = ctypes.windll.winmm
        in_count = int(winmm.waveInGetNumDevs())
        out_count = int(winmm.waveOutGetNumDevs())
        ins: list[str] = []
        outs: list[str] = []
        for idx in range(max(0, in_count)):
            caps = _WaveInCapsW()
            if winmm.waveInGetDevCapsW(idx, ctypes.byref(caps), ctypes.sizeof(caps)) == 0:
                ins.append(str(caps.szPname).strip())
        for idx in range(max(0, out_count)):
            caps = _WaveOutCapsW()
            if winmm.waveOutGetDevCapsW(idx, ctypes.byref(caps), ctypes.sizeof(caps)) == 0:
                outs.append(str(caps.szPname).strip())
        return (tuple(ins), tuple(outs))
    except Exception:
        return None


def audio_devices_changed() -> bool:
    """Return True when the OS audio device list differs from the last enumeration."""
    global _LAST_WINMM_FINGERPRINT
    fp = _get_windows_audio_fingerprint()
    if fp is None:
        return False
    if _LAST_WINMM_FINGERPRINT is None:
        _LAST_WINMM_FINGERPRINT = fp
        return False
    return fp != _LAST_WINMM_FINGERPRINT

_CALIBRATED_MIC_KEYWORDS: tuple[tuple[str, str], ...] = (
    ("umik-2", "miniDSP UMIK-2"),
    ("umik-1", "miniDSP UMIK-1"),
    ("umik", "miniDSP UMIK"),
    ("umm-6", "Dayton Audio UMM-6"),
    ("emm-6", "Dayton Audio EMM-6"),
    ("imm-6", "Dayton Audio iMM-6"),
    ("cross-spectrum", "Cross-Spectrum Calibrated Mic"),
    ("earthworks", "Earthworks Measurement Mic"),
    ("m23", "Earthworks M23"),
    ("m30", "Earthworks M30"),
    ("ecm8000", "Behringer ECM8000"),
    ("xref20", "Sonarworks XREF20"),
    ("sonarworks", "Sonarworks Reference Mic"),
    ("audix tm1", "Audix TM1"),
    ("tm1", "Audix TM1"),
    ("dayton", "Dayton Audio Measurement Mic"),
    ("minidsp", "miniDSP Measurement Mic"),
)

_INTERFACE_KEYWORDS: tuple[tuple[str, str], ...] = (
    ("scarlett", "Focusrite Scarlett"),
    ("focusrite", "Focusrite Interface"),
    ("motu", "MOTU M-Series Interface"),
    ("audient", "Audient iD Interface"),
    ("id4", "Audient iD4"),
    ("id14", "Audient iD14"),
    ("audiobox", "PreSonus AudioBox"),
    ("presonus", "PreSonus Interface"),
    ("ur22", "Steinberg UR22"),
    ("steinberg", "Steinberg Interface"),
    ("umc202", "Behringer UMC202HD"),
    ("umc204", "Behringer UMC204HD"),
    ("behringer", "Behringer UMC Interface"),
    ("solid state logic", "SSL 2 / SSL Interface"),
    ("ssl 2", "SSL 2 Interface"),
    ("ssl2", "SSL 2 Interface"),
    ("volt", "Universal Audio Volt"),
)


def classify_driver_tier(name: str, hostapi: str = "") -> int:
    """Rank Windows driver backends: 0=WASAPI/Exclusive, 1=WDM-KS/ASIO, 2=DirectSound, 3=MME/other."""
    combined = f"{hostapi} {name}".lower()
    if "wasapi" in combined or "excl:" in combined:
        return 0
    if "wdm-ks" in combined or "wdm" in combined or "asio" in combined:
        return 1
    if "directsound" in combined or "primary sound capture" in combined:
        return 2
    return 3


def is_wasapi_exclusive_device(name: Optional[str], hostapi: str = "") -> bool:
    """Return True when a device string represents a WASAPI or exclusive-mode Windows endpoint."""
    if not name and not hostapi:
        return False
    combined = f"{hostapi} {name or ''}".lower()
    return "excl:" in combined or "exclusive" in combined or "wasapi" in combined


def audio_device_names_match(selected_name: Optional[str], rew_name: Optional[str]) -> bool:
    """Fuzzy device name comparison across Windows PortAudio vs REW labels."""
    if not selected_name or not rew_name:
        return True
    if re.match(r"^\s*default\s+(input|output)\s*$", rew_name, re.IGNORECASE):
        return True

    def _norm(val: str) -> str:
        s = val.lower()
        for tok in (
            "excl:",
            "wasapi:",
            "asio:",
            "(windows wasapi)",
            "(wasapi)",
            "(windows directsound)",
            "(directsound)",
            "(wdm-ks)",
            "(mme)",
        ):
            s = s.replace(tok, " ")
        s = re.sub(r"[^a-z0-9]+", " ", s)
        words = [w for w in s.split() if w not in ("microphone", "speakers", "audio")]
        return " ".join(words)

    a = _norm(selected_name)
    b = _norm(rew_name)
    if not a or not b:
        return True
    if a == b or a in b or b in a:
        return True
    _, rec_a = recognize_audio_input(selected_name)
    _, rec_b = recognize_audio_input(rew_name)
    if rec_a and rec_b:
        return rec_a == rec_b
    return False


def recognize_audio_input(name: str) -> tuple[int, Optional[str]]:
    """Return (priority_tier, label): 0=calibrated mic, 1=XLR interface, 2=other."""
    low = name.lower()
    for kw, label in _CALIBRATED_MIC_KEYWORDS:
        if kw in low:
            return 0, label
    for kw, label in _INTERFACE_KEYWORDS:
        if kw in low:
            return 1, label
    return 2, None


class AudioDeviceInfo(BaseModel):
    """Describes an available audio input or output device."""

    index: int
    name: str
    max_input_channels: int
    max_output_channels: int
    default_samplerate: float
    hostapi: str = ""
    driver_tier: int = 3
    recognized_device_type: Optional[str] = None
    is_default_input: bool = False
    is_default_output: bool = False
    is_recommended_mic: bool = False
    is_top_recommendation: bool = False
    recommendation_reason: Optional[str] = None


def rank_audio_inputs(inputs: list[AudioDeviceInfo]) -> list[AudioDeviceInfo]:
    """Rank enumerated input devices so WASAPI Exclusive recognized measurement mics appear first."""
    ranked: list[AudioDeviceInfo] = []
    for dev in inputs:
        tier = classify_driver_tier(dev.name, dev.hostapi)
        prio, rec_label = recognize_audio_input(dev.name)
        is_rec = prio <= 1
        reason: Optional[str] = None
        if rec_label:
            backend_note = (
                "WASAPI (bypasses Windows mixer/processing for bit-accurate sweeps)"
                if tier == 0
                else (
                    "WDM-KS/ASIO direct path"
                    if tier == 1
                    else "Standard Windows driver (prefer WASAPI if listed)"
                )
            )
            reason = f"Recognized {rec_label} via {backend_note}"
        ranked.append(
            dev.model_copy(
                update={
                    "driver_tier": tier,
                    "recognized_device_type": rec_label,
                    "is_recommended_mic": is_rec,
                    "is_top_recommendation": False,
                    "recommendation_reason": reason,
                }
            )
        )

    ranked.sort(
        key=lambda d: (
            recognize_audio_input(d.name)[0],
            d.driver_tier,
            not d.is_default_input,
            d.index,
        )
    )
    if ranked:
        top = ranked[0]
        if top.is_recommended_mic or top.driver_tier == 0:
            ranked[0] = top.model_copy(
                update={
                    "is_top_recommendation": True,
                    "recommendation_reason": top.recommendation_reason
                    or (
                        "WASAPI driver bypasses Windows mixer/audio enhancements."
                        if top.driver_tier == 0
                        else "System default capture device."
                    ),
                }
            )
    return ranked


def _dedupe_devices_by_name(devices: list[AudioDeviceInfo], *, default_flag: str) -> list[AudioDeviceInfo]:
    """Collapse duplicate Windows host-API entries sharing the exact same name, keeping highest-tier first."""
    kept: list[AudioDeviceInfo] = []
    idx_by_key: dict[str, int] = {}
    for dev in devices:
        key = dev.name.strip().lower()
        if key not in idx_by_key:
            idx_by_key[key] = len(kept)
            kept.append(dev)
        else:
            existing_pos = idx_by_key[key]
            if getattr(dev, default_flag, False) and not getattr(kept[existing_pos], default_flag, False):
                kept[existing_pos] = kept[existing_pos].model_copy(update={default_flag: True})
    return kept


def list_audio_devices(refresh: bool = False, sd_module: Any = None) -> dict[str, list[AudioDeviceInfo]]:
    """Enumerate Windows audio input and output devices via sounddevice, optionally forcing hot-plug refresh."""
    global _LAST_WINMM_FINGERPRINT
    inputs: list[AudioDeviceInfo] = []
    outputs: list[AudioDeviceInfo] = []
    with _AUDIO_REFRESH_LOCK:
        try:
            if sd_module is not None:
                sd = sd_module
            else:
                import sounddevice as sd  # type: ignore[import-untyped]

            if refresh:
                term_fn = getattr(sd, "_terminate", None)
                init_fn = getattr(sd, "_initialize", None)
                if callable(term_fn) and callable(init_fn):
                    try:
                        term_fn()
                    finally:
                        init_fn()

            devices = sd.query_devices()
            default_in, default_out = sd.default.device
            try:
                hostapis = sd.query_hostapis()
            except Exception:
                hostapis = []
        except Exception:
            return {"inputs": inputs, "outputs": outputs}

        fp = _get_windows_audio_fingerprint()
        if fp is not None:
            _LAST_WINMM_FINGERPRINT = fp

    for idx, dev in enumerate(devices):
        name = str(dev.get("name", f"Device {idx}"))
        max_in = int(dev.get("max_input_channels", 0))
        max_out = int(dev.get("max_output_channels", 0))
        sr = float(dev.get("default_samplerate", 48000.0))
        host_idx = dev.get("hostapi")
        host_name = ""
        if isinstance(host_idx, int) and 0 <= host_idx < len(hostapis):
            host_name = str(hostapis[host_idx].get("name", ""))

        info = AudioDeviceInfo(
            index=idx,
            name=name,
            max_input_channels=max_in,
            max_output_channels=max_out,
            default_samplerate=sr,
            hostapi=host_name,
            driver_tier=classify_driver_tier(name, host_name),
            is_default_input=(idx == default_in),
            is_default_output=(idx == default_out),
        )
        if max_in > 0:
            inputs.append(info)
        if max_out > 0:
            outputs.append(info)

    inputs = _dedupe_devices_by_name(rank_audio_inputs(inputs), default_flag="is_default_input")
    if inputs and inputs[0].is_top_recommendation is False and (inputs[0].is_recommended_mic or inputs[0].driver_tier == 0):
        inputs[0] = inputs[0].model_copy(update={"is_top_recommendation": True})
    outputs.sort(key=lambda d: (d.driver_tier, not d.is_default_output, d.index))
    outputs = _dedupe_devices_by_name(outputs, default_flag="is_default_output")
    return {"inputs": inputs, "outputs": outputs}


def parse_calibration_points(content: str) -> tuple[list[float], list[float], Optional[float]]:
    """Extract sorted (frequencies_hz, offsets_db, sens_offset_db) from a REW .cal/.txt string."""
    pts_by_freq: dict[float, float] = {}
    sens_offset: Optional[float] = None

    for raw_line in content.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if "sens factor" in line.lower():
            match = re.search(r"([+-]?\d+(?:\.\d+)?)\s*dB", line, re.IGNORECASE)
            if match:
                try:
                    val = float(match.group(1))
                    if math.isfinite(val) and abs(val) <= 40.0:
                        sens_offset = val
                except ValueError:
                    sens_offset = None
            continue
        if line.startswith(("*", "#", ";", '"', "//")):
            continue

        parts = re.split(r"[\s,;]+", line)
        if len(parts) < 2:
            continue
        try:
            freq = float(parts[0])
            db = float(parts[1])
            if (
                math.isfinite(freq)
                and math.isfinite(db)
                and 1.0 <= freq <= 100000.0
                and abs(db) <= 40.0
            ):
                pts_by_freq[freq] = db
        except ValueError:
            continue

    pts = sorted(pts_by_freq.items(), key=lambda p: p[0])
    return [p[0] for p in pts], [p[1] for p in pts], sens_offset


_CAL_90DEG_RE = re.compile(r"(?<![a-z0-9])90[_\s-]*(?:deg|°|degree)", re.IGNORECASE)
_CAL_0DEG_RE = re.compile(r"(?<![0-9])0[_\s-]*(?:deg|°|degree)", re.IGNORECASE)


def detect_cal_orientation(filename: str, content: str) -> str:
    """Detect '90deg', '0deg', or 'unknown' mic calibration orientation from filename & header comments."""
    fname = filename or ""
    if _CAL_90DEG_RE.search(fname) or "90deg" in fname.lower() or "90_deg" in fname.lower():
        return "90deg"
    if _CAL_0DEG_RE.search(fname) or "_0deg" in fname.lower() or "-0deg" in fname.lower() or fname.lower().startswith("0deg"):
        return "0deg"

    header_lines: list[str] = []
    for raw_line in (content or "").splitlines()[:20]:
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith(("*", "#", ";", '"', "//")) or not re.match(r"^\d", line):
            header_lines.append(line)
    header_text = "\n".join(header_lines)
    if _CAL_90DEG_RE.search(header_text):
        return "90deg"
    if _CAL_0DEG_RE.search(header_text):
        return "0deg"
    return "unknown"


def parse_calibration_file(content: str, filename: str = "mic.cal") -> CalibrationFileInfo:
    """Parse and validate a REW / UMIK / Dayton microphone calibration file (.txt/.cal)."""
    freqs, _offsets, sens_offset = parse_calibration_points(content)

    if len(freqs) < 2:
        raise ValueError(
            f"Calibration file '{filename}' must contain at least 2 valid 'freq dB' numeric rows."
        )

    min_f = min(freqs)
    max_f = max(freqs)
    if min_f > 200.0 or max_f < 5000.0:
        raise ValueError(
            f"Calibration file '{filename}' frequency table ({min_f:.1f}–{max_f:.1f} Hz) is out of range; expected coverage across at least 200 Hz–5000 Hz."
        )

    return CalibrationFileInfo(
        filename=filename,
        point_count=len(freqs),
        min_freq_hz=min_f,
        max_freq_hz=max_f,
        sensitivity_offset_db=sens_offset,
        cal_orientation=detect_cal_orientation(filename, content),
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


_HOSTAPI_PREFERENCE = ("windows wasapi", "windows directsound", "mme", "windows wdm-ks")


def resolve_sd_device(sd: Any, device: Optional[int | str], kind: str) -> Optional[int | str]:
    """Turn a device name into an unambiguous PortAudio index.

    Windows lists the same endpoint (e.g. 'Speaker (Realtek(R) Audio)') under MME, DirectSound and
    WASAPI, and sounddevice refuses a bare name that matches several host APIs ("Multiple output
    devices found") - which silently killed all UTT-generated audio. Prefer WASAPI, then
    DirectSound, then MME. Numeric ids, None and unknown names are passed through unchanged.
    """
    if device is None or isinstance(device, int):
        return device
    text = str(device).strip()
    if not text:
        return None
    if text.isdigit():
        return int(text)
    chan_key = "max_input_channels" if kind == "input" else "max_output_channels"
    try:
        hostapis = [str(h.get("name", "")).lower() for h in sd.query_hostapis()]
        matches: list[tuple[int, int]] = []
        for idx, info in enumerate(sd.query_devices()):
            if int(info.get(chan_key, 0) or 0) <= 0:
                continue
            name = str(info.get("name", ""))
            if name != text and not audio_device_names_match(text, name):
                continue
            host = hostapis[int(info.get("hostapi", 0))] if hostapis else ""
            rank = _HOSTAPI_PREFERENCE.index(host) if host in _HOSTAPI_PREFERENCE else len(_HOSTAPI_PREFERENCE)
            exact_bonus = 0 if name == text else 10
            matches.append((rank + exact_bonus, idx))
        if matches:
            matches.sort()
            return matches[0][1]
    except Exception:
        pass
    return text
