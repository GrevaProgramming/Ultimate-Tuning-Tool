"""Uncorrelated stereo pink noise and ear-check click-train signal generator."""

from __future__ import annotations

from enum import Enum
import threading
from typing import Optional

import numpy as np


class SignalType(str, Enum):
    UNCORRELATED_PINK = "uncorrelated_pink"
    PINK_LEFT = "pink_left"
    PINK_RIGHT = "pink_right"
    PINK_MONO = "pink_mono"
    IMPULSE_CLICK = "impulse_click"


MAX_SAFE_LEVEL_DBFS = -6.0


def _make_pink_channel(
    frames: int,
    sample_rate: int,
    rng: np.random.Generator,
) -> np.ndarray:
    """Synthesize a unit-RMS band-limited (20 Hz - 20 kHz) 1/f pink noise vector."""
    if frames <= 0:
        return np.zeros(0, dtype=np.float32)
    white = rng.standard_normal(frames)
    spectrum = np.fft.rfft(white)
    freqs = np.fft.rfftfreq(frames, d=1.0 / float(sample_rate))

    shaping = np.zeros_like(freqs)
    passband = (freqs >= 20.0) & (freqs <= 20000.0)
    shaping[passband] = 1.0 / np.sqrt(freqs[passband])
    pink = np.fft.irfft(spectrum * shaping, n=frames)

    rms = float(np.sqrt(np.mean(pink * pink)))
    if rms > 1e-12:
        pink = pink / rms
    return pink.astype(np.float32)


def generate_signal_block(
    signal_type: SignalType,
    frames: int = 48000,
    sample_rate: int = 48000,
    level_dbfs: float = -20.0,
    rng: Optional[np.random.Generator] = None,
) -> np.ndarray:
    """Generate a stereo (frames, 2) float32 test signal block at a safe RMS level."""
    safe_db = min(float(level_dbfs), MAX_SAFE_LEVEL_DBFS)
    gain = float(10.0 ** (safe_db / 20.0))
    gen = rng or np.random.default_rng()

    stereo = np.zeros((frames, 2), dtype=np.float32)
    if signal_type == SignalType.UNCORRELATED_PINK:
        # Two completely independent random draws ensure true uncorrelated L/R pink noise
        stereo[:, 0] = _make_pink_channel(frames, sample_rate, gen) * gain
        stereo[:, 1] = _make_pink_channel(frames, sample_rate, gen) * gain
    elif signal_type == SignalType.PINK_LEFT:
        stereo[:, 0] = _make_pink_channel(frames, sample_rate, gen) * gain
    elif signal_type == SignalType.PINK_RIGHT:
        stereo[:, 1] = _make_pink_channel(frames, sample_rate, gen) * gain
    elif signal_type == SignalType.PINK_MONO:
        mono = _make_pink_channel(frames, sample_rate, gen) * gain
        stereo[:, 0] = mono
        stereo[:, 1] = mono
    elif signal_type == SignalType.IMPULSE_CLICK:
        # 2 Hz band-limited 2.5 kHz Hann-windowed click train for center-image ear checks
        t = np.arange(frames, dtype=np.float64) / float(sample_rate)
        period = int(0.5 * sample_rate)
        pulse_len = max(32, int(0.004 * sample_rate))
        win = np.hanning(pulse_len)
        carrier = np.sin(2.0 * np.pi * 2500.0 * t[:pulse_len]) * win
        mono = np.zeros(frames, dtype=np.float32)
        for offset in range(0, frames - pulse_len, max(1, period)):
            mono[offset : offset + pulse_len] = (carrier * gain * 2.5).astype(np.float32)
        stereo[:, 0] = mono
        stereo[:, 1] = mono

    return np.clip(stereo, -0.99, 0.99)


class TestSignalPlayer:
    """Thread-safe non-blocking stereo test signal player using sounddevice."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._stream: object | None = None
        self._buffer: Optional[np.ndarray] = None
        self._cursor = 0
        self.active_signal: Optional[SignalType] = None
        self.active_level_dbfs: float = -20.0

    @property
    def is_playing(self) -> bool:
        return self._stream is not None

    def start(
        self,
        signal_type: SignalType,
        level_dbfs: float = -20.0,
        output_device: Optional[int | str] = None,
        sample_rate: int = 48000,
    ) -> dict[str, object]:
        self.stop()
        # Pre-generate 4 seconds of seamless stereo signal
        buf = generate_signal_block(
            signal_type=signal_type,
            frames=sample_rate * 4,
            sample_rate=sample_rate,
            level_dbfs=level_dbfs,
        )
        with self._lock:
            self._buffer = buf
            self._cursor = 0
            self.active_signal = signal_type
            self.active_level_dbfs = min(float(level_dbfs), MAX_SAFE_LEVEL_DBFS)

            try:
                import sounddevice as sd  # type: ignore[import-untyped]
            except Exception as exc:
                raise RuntimeError(f"Audio playback unavailable: {exc}") from exc

            def _callback(outdata: np.ndarray, frames: int, _time_info: object, _status: object) -> None:
                local_buf = self._buffer
                if local_buf is None or len(local_buf) == 0:
                    outdata.fill(0)
                    return
                n = len(local_buf)
                idx = self._cursor
                end = idx + frames
                if end <= n:
                    outdata[:] = local_buf[idx:end]
                    self._cursor = end % n
                else:
                    first = n - idx
                    outdata[:first] = local_buf[idx:]
                    rem = frames - first
                    outdata[first:] = local_buf[:rem]
                    self._cursor = rem % n

            stream = sd.OutputStream(
                samplerate=sample_rate,
                channels=2,
                dtype="float32",
                device=output_device,
                callback=_callback,
            )
            stream.start()
            self._stream = stream

        return {
            "playing": True,
            "signal_type": signal_type.value,
            "level_dbfs": self.active_level_dbfs,
        }

    def stop(self) -> dict[str, object]:
        with self._lock:
            stream = self._stream
            self._stream = None
            self.active_signal = None
            self._buffer = None
            self._cursor = 0
        if stream is not None:
            try:
                stream.stop()  # type: ignore[attr-defined]
                stream.close()  # type: ignore[attr-defined]
            except Exception:
                pass
        return {"playing": False}
