"""Uncorrelated stereo pink noise and ear-check click-train signal generator."""

from __future__ import annotations

from enum import Enum
import threading
from typing import Optional

import numpy as np

from backend.session.models import DriverType, SpeakerSide


class SignalType(str, Enum):
    UNCORRELATED_PINK = "uncorrelated_pink"
    PINK_LEFT = "pink_left"
    PINK_RIGHT = "pink_right"
    PINK_MONO = "pink_mono"
    IMPULSE_CLICK = "impulse_click"
    SINE_1KHZ = "sine_1khz"
    SINE_40HZ = "sine_40hz"
    SINE_50HZ = "sine_50hz"


MAX_SAFE_LEVEL_DBFS = -6.0
MAX_SINE_LEVEL_DBFS = 0.0

# Gain staging overlap math: lower -dBFS test tones mean MORE gain overlap
# (setting gain to clip on a -5 dBFS tone turns the gain +5 dB higher).
# Head unit, DSP, mids, and tweeters use 0 dBFS (zero overlap) to prevent clipping/damage;
# -5 dBFS (+5 dB overlap) is reserved strictly for subwoofers.
RECOMMENDED_GAIN_TONE_LEVELS_DBFS: dict[SignalType, float] = {
    SignalType.SINE_40HZ: -5.0,
    SignalType.SINE_50HZ: -5.0,
    SignalType.SINE_1KHZ: 0.0,
    SignalType.PINK_MONO: -6.0,
    SignalType.UNCORRELATED_PINK: -6.0,
    SignalType.PINK_LEFT: -6.0,
    SignalType.PINK_RIGHT: -6.0,
}


def get_recommended_gain_tone_level_dbfs(signal_type: SignalType | str) -> float:
    """Return the safe scientific default test-tone level (dBFS) for Step 0 gain staging."""
    st = signal_type if isinstance(signal_type, SignalType) else SignalType(signal_type)
    return RECOMMENDED_GAIN_TONE_LEVELS_DBFS.get(st, -6.0 if "pink" in st.value else 0.0)

_SINE_FREQS_HZ: dict[SignalType, float] = {
    SignalType.SINE_1KHZ: 1000.0,
    SignalType.SINE_40HZ: 40.0,
    SignalType.SINE_50HZ: 50.0,
}

# Band-limited pink noise high-pass floors for driver protection during Step 2 MMM
DRIVER_PINK_NOISE_HPF_HZ: dict[DriverType, float] = {
    DriverType.TWEETER: 1500.0,
    DriverType.MIDRANGE: 100.0,
    DriverType.MIDBASS: 40.0,
    DriverType.SUBWOOFER: 18.0,
    DriverType.FULL_RANGE: 40.0,
}

DRIVER_PINK_NOISE_MIN_HPF_HZ: dict[DriverType, float] = {
    DriverType.TWEETER: 600.0,
    DriverType.MIDRANGE: 100.0,
    DriverType.MIDBASS: 40.0,
    DriverType.SUBWOOFER: 15.0,
    DriverType.FULL_RANGE: 40.0,
}


def get_driver_pink_noise_hpf(driver_type: DriverType | str) -> float:
    """Return the default safe high-pass frequency (Hz) for band-limited pink noise."""
    dt = driver_type if isinstance(driver_type, DriverType) else DriverType(driver_type)
    return DRIVER_PINK_NOISE_HPF_HZ[dt]


def get_channel_id_pink_params(
    driver_type: DriverType | str,
    side: Optional[SpeakerSide | str] = None,
    active_hpf_hz: Optional[float] = None,
) -> tuple[SignalType, float, float]:
    """Return (SignalType, safe_highpass_hz, quiet_level_dbfs) for quiet channel-ID pink noise."""
    dt = driver_type if isinstance(driver_type, DriverType) else DriverType(driver_type)
    safe_hpf = max(get_driver_pink_noise_hpf(dt), float(active_hpf_hz or 0.0))
    if side is None:
        sig = SignalType.UNCORRELATED_PINK
    else:
        sp = side if isinstance(side, SpeakerSide) else SpeakerSide(side)
        if sp == SpeakerSide.LEFT:
            sig = SignalType.PINK_LEFT
        elif sp == SpeakerSide.RIGHT:
            sig = SignalType.PINK_RIGHT
        else:
            sig = SignalType.PINK_MONO
    return sig, safe_hpf, -26.0


def _make_pink_channel(
    frames: int,
    sample_rate: int,
    rng: np.random.Generator,
    highpass_hz: Optional[float] = None,
) -> np.ndarray:
    """Synthesize a crest-factor-safe band-limited (optionally LR4 high-passed) 1/f pink noise vector."""
    if frames <= 0:
        return np.zeros(0, dtype=np.float32)
    white = rng.standard_normal(frames)
    spectrum = np.fft.rfft(white)
    freqs = np.fft.rfftfreq(frames, d=1.0 / float(sample_rate))

    shaping = np.zeros_like(freqs)
    min_freq = 15.0 if (highpass_hz is not None and highpass_hz < 20.0) else 20.0
    passband = (freqs >= min_freq) & (freqs <= 20000.0)
    shaping[passband] = 1.0 / np.sqrt(freqs[passband])
    if highpass_hz is not None and highpass_hz > 0.0:
        r = freqs[passband] / float(highpass_hz)
        # 4th-order Linkwitz-Riley (24 dB/oct) high-pass attenuation for speaker safety
        shaping[passband] *= (r**4) / (1.0 + (r**4))
    pink = np.fft.irfft(spectrum * shaping, n=frames)

    rms = float(np.sqrt(np.mean(pink * pink)))
    peak = float(np.max(np.abs(pink)))
    if rms > 1e-12:
        # Preserve ~12-14 dB Gaussian crest-factor headroom so -6.0 dBFS playback never hard-clips
        # (10**(-6/20) * 1.95 = 0.977 < 0.99).
        denom = max(rms * 2.5, peak / 1.95)
        pink = pink / denom
    return pink.astype(np.float32)


def generate_signal_block(
    signal_type: SignalType,
    frames: int = 48000,
    sample_rate: int = 48000,
    level_dbfs: float = -20.0,
    rng: Optional[np.random.Generator] = None,
    highpass_hz: Optional[float] = None,
    allow_full_scale: bool = False,
) -> np.ndarray:
    """Generate a stereo (frames, 2) float32 test signal block at a safe RMS/peak level."""
    is_sine = signal_type in _SINE_FREQS_HZ
    max_db = MAX_SINE_LEVEL_DBFS if (is_sine and allow_full_scale) else MAX_SAFE_LEVEL_DBFS
    safe_db = min(float(level_dbfs), max_db)
    gain = float(10.0 ** (safe_db / 20.0))
    gen = rng or np.random.default_rng()

    stereo = np.zeros((frames, 2), dtype=np.float32)
    if is_sine:
        freq_hz = _SINE_FREQS_HZ[signal_type]
        # Snap effective cycles to an integer over the buffer duration for seamless looping
        dur_s = frames / float(sample_rate)
        cycles = max(1, int(round(freq_hz * dur_s)))
        eff_freq = cycles / dur_s
        t = np.arange(frames, dtype=np.float64) / float(sample_rate)
        wave = (np.sin(2.0 * np.pi * eff_freq * t) * gain).astype(np.float32)
        stereo[:, 0] = wave
        stereo[:, 1] = wave
        return np.clip(stereo, -0.999, 0.999)
    if signal_type == SignalType.UNCORRELATED_PINK:
        # Two completely independent random draws ensure true uncorrelated L/R pink noise
        stereo[:, 0] = _make_pink_channel(frames, sample_rate, gen, highpass_hz=highpass_hz) * gain
        stereo[:, 1] = _make_pink_channel(frames, sample_rate, gen, highpass_hz=highpass_hz) * gain
    elif signal_type == SignalType.PINK_LEFT:
        stereo[:, 0] = _make_pink_channel(frames, sample_rate, gen, highpass_hz=highpass_hz) * gain
    elif signal_type == SignalType.PINK_RIGHT:
        stereo[:, 1] = _make_pink_channel(frames, sample_rate, gen, highpass_hz=highpass_hz) * gain
    elif signal_type == SignalType.PINK_MONO:
        mono = _make_pink_channel(frames, sample_rate, gen, highpass_hz=highpass_hz) * gain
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
        self.active_highpass_hz: Optional[float] = None

    @property
    def is_playing(self) -> bool:
        return self._stream is not None

    def status(self) -> dict[str, object]:
        return {
            "playing": self.is_playing,
            "signal_type": self.active_signal.value if self.active_signal else None,
            "level_dbfs": self.active_level_dbfs if self.is_playing else None,
            "highpass_hz": self.active_highpass_hz if self.is_playing else None,
        }

    def start(
        self,
        signal_type: SignalType,
        level_dbfs: float = -20.0,
        output_device: Optional[int | str] = None,
        sample_rate: int = 48000,
        highpass_hz: Optional[float] = None,
        allow_full_scale: bool = False,
    ) -> dict[str, object]:
        self.stop()
        try:
            import sounddevice as sd  # type: ignore[import-untyped]
        except Exception as exc:
            raise RuntimeError(f"Audio playback unavailable: {exc}") from exc

        from backend.audio.devices import resolve_sd_device

        dev = resolve_sd_device(sd, output_device, "output")
        native_sr: Optional[int] = None
        try:
            dev_info = sd.query_devices(dev, kind="output")
            if isinstance(dev_info, dict) and dev_info.get("default_samplerate"):
                native_sr = int(round(float(dev_info["default_samplerate"])))
        except Exception:
            native_sr = None

        candidate_rates: list[int] = []
        for sr_cand in (int(sample_rate), native_sr, 48000, 44100):
            if sr_cand and sr_cand > 0 and sr_cand not in candidate_rates:
                candidate_rates.append(sr_cand)

        max_db = MAX_SINE_LEVEL_DBFS if (signal_type in _SINE_FREQS_HZ and allow_full_scale) else MAX_SAFE_LEVEL_DBFS
        with self._lock:
            self.active_signal = signal_type
            self.active_level_dbfs = min(float(level_dbfs), max_db)
            self.active_highpass_hz = highpass_hz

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

            last_exc: Optional[Exception] = None
            active_sr = candidate_rates[0]
            stream = None
            for sr_try in candidate_rates:
                buf = generate_signal_block(
                    signal_type=signal_type,
                    frames=sr_try * 4,
                    sample_rate=sr_try,
                    level_dbfs=level_dbfs,
                    highpass_hz=highpass_hz,
                    allow_full_scale=allow_full_scale,
                )
                self._buffer = buf
                self._cursor = 0
                try:
                    stream = sd.OutputStream(
                        samplerate=sr_try,
                        channels=2,
                        dtype="float32",
                        device=dev,
                        callback=_callback,
                    )
                    stream.start()
                    active_sr = sr_try
                    break
                except Exception as exc:
                    last_exc = exc
                    if stream is not None:
                        try:
                            stream.close()
                        except Exception:
                            pass
                        stream = None

            if stream is None:
                self._buffer = None
                self.active_signal = None
                raise RuntimeError(f"Could not open audio output stream ({candidate_rates}): {last_exc}")

            self._stream = stream

        return {
            "playing": True,
            "signal_type": signal_type.value,
            "level_dbfs": self.active_level_dbfs,
            "highpass_hz": self.active_highpass_hz,
            "sample_rate": active_sr,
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
