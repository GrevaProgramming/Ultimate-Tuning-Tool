"""Background microphone input peak level monitoring for automatic clip detection."""

from __future__ import annotations

from contextlib import contextmanager
import math
import threading
import time
from typing import Any, Iterator, Optional

from pydantic import BaseModel

CLIP_THRESHOLD_DBFS = -0.5
MIC_CLIP_WARNING = (
    "Your mic clipped at this volume—back your head unit down 1–2 clicks and re-measure."
)


class MicClipCheckResult(BaseModel):
    """Peak input headroom check captured during a near-field sweep."""

    monitored: bool
    peak_dbfs: Optional[float] = None
    clipped: bool = False
    threshold_dbfs: float = CLIP_THRESHOLD_DBFS
    warning: Optional[str] = None


def evaluate_peak_clipping(
    peak_dbfs: Optional[float],
    monitored: bool = True,
    threshold_dbfs: float = CLIP_THRESHOLD_DBFS,
    warning: Optional[str] = None,
) -> MicClipCheckResult:
    """Evaluate measured input peak (dBFS) against the clipping threshold."""
    if not monitored or peak_dbfs is None or not math.isfinite(peak_dbfs):
        return MicClipCheckResult(
            monitored=False,
            peak_dbfs=None,
            clipped=False,
            threshold_dbfs=float(threshold_dbfs),
            warning=warning,
        )

    clipped = float(peak_dbfs) >= float(threshold_dbfs)
    return MicClipCheckResult(
        monitored=True,
        peak_dbfs=round(float(peak_dbfs), 2),
        clipped=clipped,
        threshold_dbfs=float(threshold_dbfs),
        warning=MIC_CLIP_WARNING if clipped else warning,
    )


class MicPeakMonitor:
    """Non-blocking sounddevice input stream monitor that tracks peak dBFS."""

    def __init__(
        self,
        input_device: Optional[int | str] = None,
        sample_rate: int = 48000,
        threshold_dbfs: float = CLIP_THRESHOLD_DBFS,
    ) -> None:
        self.input_device = input_device
        self.sample_rate = sample_rate
        self.threshold_dbfs = float(threshold_dbfs)
        self._lock = threading.Lock()
        self._max_abs: float = 0.0
        self._stream: Any = None
        self._monitored: bool = False

    def __enter__(self) -> MicPeakMonitor:
        self.start()
        return self

    def __exit__(self, _exc_type: object, _exc: object, _tb: object) -> None:
        self.stop()

    def start(self) -> bool:
        """Start monitoring audio input; returns False cleanly if device cannot be opened."""
        try:
            import sounddevice as sd  # type: ignore[import-untyped]
        except Exception:
            self._monitored = False
            return False

        def _callback(indata: Any, _frames: int, _time_info: object, _status: object) -> None:
            try:
                import numpy as np

                peak = float(np.max(np.abs(indata)))
                with self._lock:
                    if peak > self._max_abs:
                        self._max_abs = peak
            except Exception:
                pass

        try:
            from backend.audio.devices import resolve_sd_device

            dev = resolve_sd_device(sd, self.input_device, "input")
            stream = sd.InputStream(
                samplerate=self.sample_rate,
                channels=1,
                dtype="float32",
                device=dev,
                callback=_callback,
            )
            stream.start()
            self._stream = stream
            self._monitored = True
            return True
        except Exception:
            self._stream = None
            self._monitored = False
            return False

    def stop(self) -> None:
        stream = self._stream
        self._stream = None
        if stream is not None:
            try:
                stream.stop()
                stream.close()
            except Exception:
                pass

    def result(self) -> MicClipCheckResult:
        """Return peak dBFS and clipping status observed while active."""
        with self._lock:
            peak_lin = self._max_abs
            monitored = self._monitored
        if not monitored:
            return evaluate_peak_clipping(
                None,
                monitored=False,
                threshold_dbfs=self.threshold_dbfs,
                warning=(
                    "Local mic clip monitor could not open the microphone stream "
                    "(likely held by REW WASAPI Exclusive) — watch REW's own input meter/clip indicator."
                ),
            )
        peak_db = 20.0 * math.log10(peak_lin) if peak_lin > 1e-12 else -120.0
        return evaluate_peak_clipping(peak_db, monitored=True, threshold_dbfs=self.threshold_dbfs)


def probe_local_input_levels_dbfs(
    input_device: Optional[int | str] = None,
    duration_s: float = 0.35,
    sample_rate: int = 48000,
) -> tuple[Optional[float], Optional[float]]:
    """Capture a short non-exclusive sounddevice sample and return (rms_dbfs, peak_dbfs)."""
    if input_device:
        from backend.audio.devices import is_wasapi_exclusive_device

        if is_wasapi_exclusive_device(str(input_device)):
            return None, None
    try:
        import numpy as np
        import sounddevice as sd  # type: ignore[import-untyped]
        from backend.audio.devices import resolve_sd_device
    except Exception:
        return None, None

    dev = resolve_sd_device(sd, input_device, "input")
    sq_sum = 0.0
    sample_count = 0
    max_abs = 0.0
    lock = threading.Lock()

    def _cb(indata: Any, _frames: int, _time_info: object, _status: object) -> None:
        nonlocal sq_sum, sample_count, max_abs
        try:
            arr = np.asarray(indata, dtype=np.float64)
            if arr.size == 0:
                return
            blk_peak = float(np.max(np.abs(arr)))
            blk_sq = float(np.sum(arr * arr))
            with lock:
                sq_sum += blk_sq
                sample_count += int(arr.size)
                if blk_peak > max_abs:
                    max_abs = blk_peak
        except Exception:
            pass

    stream = None
    for sr_try in (int(sample_rate), 48000, 44100):
        try:
            stream = sd.InputStream(
                samplerate=sr_try,
                channels=1,
                dtype="float32",
                device=dev,
                callback=_cb,
            )
            stream.start()
            time.sleep(max(0.1, float(duration_s)))
            break
        except Exception:
            if stream is not None:
                try:
                    stream.close()
                except Exception:
                    pass
                stream = None
    if stream is None:
        return None, None
    try:
        stream.stop()
        stream.close()
    except Exception:
        pass

    with lock:
        n = sample_count
        ss = sq_sum
        pk = max_abs
    if n <= 0:
        return None, None
    rms_lin = math.sqrt(ss / n)
    rms_db = round(20.0 * math.log10(rms_lin) if rms_lin > 1e-12 else -120.0, 2)
    peak_db = round(20.0 * math.log10(pk) if pk > 1e-12 else -120.0, 2)
    return rms_db, peak_db


class LiveMicMeter:
    """Thread-safe non-exclusive live mic dBFS meter with automatic idle shutdown."""

    def __init__(
        self,
        idle_timeout_s: float = 4.0,
        sample_rate: int = 48000,
        sd_module: Any = None,
    ) -> None:
        self.idle_timeout_s = max(0.5, float(idle_timeout_s))
        self.sample_rate = int(sample_rate)
        self._sd_module = sd_module
        self._lock = threading.RLock()
        self._stream: Any = None
        self._device_name: Optional[str] = None
        self._block_sq_sum: float = 0.0
        self._block_count: int = 0
        self._block_peak: float = 0.0
        self._last_rms_db: Optional[float] = None
        self._last_peak_db: Optional[float] = None
        self._last_poll_ts: float = 0.0
        self._idle_timer: Optional[threading.Timer] = None
        self._suspend_count: int = 0

    def _cancel_timer_locked(self) -> None:
        timer = self._idle_timer
        self._idle_timer = None
        if timer is not None:
            try:
                timer.cancel()
            except Exception:
                pass

    def _arm_idle_timer_locked(self) -> None:
        self._cancel_timer_locked()
        timer = threading.Timer(self.idle_timeout_s, self._on_idle_timeout)
        timer.daemon = True
        self._idle_timer = timer
        timer.start()

    def _on_idle_timeout(self) -> None:
        stream_to_close = None
        with self._lock:
            if self._stream is None:
                return
            if (time.monotonic() - self._last_poll_ts) < (self.idle_timeout_s * 0.9):
                self._arm_idle_timer_locked()
                return
            stream_to_close = self._detach_stream_locked()
        self._close_detached_stream(stream_to_close)

    def _detach_stream_locked(self) -> Any:
        self._cancel_timer_locked()
        stream = self._stream
        self._stream = None
        self._device_name = None
        self._block_sq_sum = 0.0
        self._block_count = 0
        self._block_peak = 0.0
        self._last_rms_db = None
        self._last_peak_db = None
        return stream

    @staticmethod
    def _close_detached_stream(stream: Any) -> None:
        if stream is not None:
            try:
                stream.stop()
            except Exception:
                pass
            try:
                stream.close()
            except Exception:
                pass

    def stop(self) -> None:
        """Immediately stop and release any open microphone stream."""
        with self._lock:
            stream_to_close = self._detach_stream_locked()
        self._close_detached_stream(stream_to_close)

    @property
    def is_active(self) -> bool:
        with self._lock:
            return self._stream is not None

    @property
    def is_suspended(self) -> bool:
        with self._lock:
            return self._suspend_count > 0

    @contextmanager
    def suspended(self) -> Iterator[None]:
        """Temporarily stop and prevent mic-meter acquisition while REW syncs or captures."""
        stream_to_close = None
        with self._lock:
            self._suspend_count += 1
            stream_to_close = self._detach_stream_locked()
        self._close_detached_stream(stream_to_close)
        try:
            yield
        finally:
            with self._lock:
                self._suspend_count = max(0, self._suspend_count - 1)

    def _ensure_stream_locked(self, device_name: Optional[str]) -> bool:
        target = (device_name or "").strip() or None
        if target:
            from backend.audio.devices import is_wasapi_exclusive_device

            if is_wasapi_exclusive_device(target):
                old = self._detach_stream_locked()
                self._close_detached_stream(old)
                return False

        if self._stream is not None and self._device_name == target:
            return True

        old = self._detach_stream_locked()
        self._close_detached_stream(old)
        try:
            if self._sd_module is not None:
                sd = self._sd_module
            else:
                import sounddevice as sd  # type: ignore[import-untyped]
            import numpy as np
            from backend.audio.devices import resolve_sd_device
        except Exception:
            return False

        try:
            dev = resolve_sd_device(sd, target, "input")
        except Exception:
            return False

        def _cb(indata: Any, _frames: int, _time_info: object, _status: object) -> None:
            try:
                arr = np.asarray(indata, dtype=np.float64)
                if arr.size == 0:
                    return
                blk_pk = float(np.max(np.abs(arr)))
                blk_sq = float(np.sum(arr * arr))
                with self._lock:
                    self._block_sq_sum += blk_sq
                    self._block_count += int(arr.size)
                    if blk_pk > self._block_peak:
                        self._block_peak = blk_pk
            except Exception:
                pass

        stream = None
        for sr_try in (self.sample_rate, 48000, 44100):
            try:
                stream = sd.InputStream(
                    samplerate=sr_try,
                    channels=1,
                    dtype="float32",
                    device=dev,
                    blocksize=1024,
                    callback=_cb,
                )
                stream.start()
                self._stream = stream
                self._device_name = target
                return True
            except Exception:
                if stream is not None:
                    try:
                        stream.close()
                    except Exception:
                        pass
                    stream = None
        return False

    def read(self, device_name: Optional[str] = None) -> dict[str, Any]:
        """Ensure non-exclusive meter stream is open and return current RMS/peak dBFS."""
        target = (device_name or "").strip() or None
        old_stream = None
        with self._lock:
            if self._suspend_count > 0:
                return {
                    "active": False,
                    "device": target,
                    "rms_dbfs": None,
                    "peak_dbfs": None,
                    "clipped": False,
                    "source": "suspended",
                }
            if self._stream is not None and self._device_name != target:
                old_stream = self._detach_stream_locked()
        self._close_detached_stream(old_stream)

        with self._lock:
            if self._suspend_count > 0:
                return {
                    "active": False,
                    "device": target,
                    "rms_dbfs": None,
                    "peak_dbfs": None,
                    "clipped": False,
                    "source": "suspended",
                }
            self._last_poll_ts = time.monotonic()
            if not self._ensure_stream_locked(target):
                return {
                    "active": False,
                    "device": target,
                    "rms_dbfs": None,
                    "peak_dbfs": None,
                    "clipped": False,
                    "source": "unavailable",
                }
            self._arm_idle_timer_locked()

            n = self._block_count
            ss = self._block_sq_sum
            pk = self._block_peak
            self._block_count = 0
            self._block_sq_sum = 0.0
            self._block_peak = 0.0

            if n > 0:
                rms_lin = math.sqrt(ss / n)
                rms_db = round(20.0 * math.log10(rms_lin) if rms_lin > 1e-12 else -100.0, 1)
                peak_db = round(20.0 * math.log10(pk) if pk > 1e-12 else -100.0, 1)
                self._last_rms_db = rms_db
                if self._last_peak_db is None or peak_db >= self._last_peak_db:
                    self._last_peak_db = peak_db
                else:
                    self._last_peak_db = round(max(peak_db, self._last_peak_db - 4.5), 1)
            else:
                rms_db = self._last_rms_db if self._last_rms_db is not None else -100.0
                if self._last_peak_db is not None:
                    self._last_peak_db = round(max(-100.0, self._last_peak_db - 4.5), 1)

            eff_peak = self._last_peak_db if self._last_peak_db is not None else rms_db
            return {
                "active": True,
                "device": target,
                "rms_dbfs": rms_db,
                "peak_dbfs": eff_peak,
                "clipped": bool(eff_peak is not None and eff_peak >= CLIP_THRESHOLD_DBFS),
                "source": "local_sounddevice",
            }


class MicSelfTestResult(BaseModel):
    """Quick 4-second ambient vs. 1 kHz tone vs. pink-noise diagnostic (catches Windows AEC/enhancements)."""

    status: str  # "ok" | "aec_suspected" | "low_signal" | "dead_mic" | "unavailable"
    ambient_rms_dbfs: Optional[float] = None
    tone_rms_dbfs: Optional[float] = None
    pink_rms_dbfs: Optional[float] = None
    tone_delta_db: Optional[float] = None
    pink_delta_db: Optional[float] = None
    summary: str
    recommendation: Optional[str] = None


def evaluate_mic_self_test(
    ambient_rms_dbfs: float,
    tone_rms_dbfs: float,
    pink_rms_dbfs: float,
) -> MicSelfTestResult:
    """Classify ambient, 1 kHz sine, and pink-noise RMS levels to flag Windows AEC/noise suppression."""
    amb = round(float(ambient_rms_dbfs), 1)
    tone = round(float(tone_rms_dbfs), 1)
    pink = round(float(pink_rms_dbfs), 1)
    tone_delta = round(tone - amb, 1)
    pink_delta = round(pink - amb, 1)

    if max(amb, tone, pink) <= -85.0:
        return MicSelfTestResult(
            status="dead_mic",
            ambient_rms_dbfs=amb,
            tone_rms_dbfs=tone,
            pink_rms_dbfs=pink,
            tone_delta_db=tone_delta,
            pink_delta_db=pink_delta,
            summary=f"Mic appears silent or muted ({max(amb, tone, pink):.1f} dBFS across all tests).",
            recommendation=(
                "Check mic mute switch/USB connection and verify Windows Privacy → Microphone allows desktop apps."
            ),
        )

    if (tone_delta >= 4.0 and pink_delta < 2.5) or (pink_delta <= -2.0):
        return MicSelfTestResult(
            status="aec_suspected",
            ambient_rms_dbfs=amb,
            tone_rms_dbfs=tone,
            pink_rms_dbfs=pink,
            tone_delta_db=tone_delta,
            pink_delta_db=pink_delta,
            summary=(
                f"Pink noise was attenuated/cancelled at the mic (1 kHz tone {tone_delta:+.1f} dB vs. ambient, "
                f"but pink noise {pink_delta:+.1f} dB)."
            ),
            recommendation=(
                "Open Windows Sound → Recording → Mic Properties → Advanced and UNCHECK 'Enable audio enhancements' "
                "(Windows AEC/Noise Suppression treats pink noise as background noise and cancels it)."
            ),
        )

    if (tone_delta < 4.0 and pink_delta < 4.0) or (pink_delta < 2.5):
        return MicSelfTestResult(
            status="low_signal",
            ambient_rms_dbfs=amb,
            tone_rms_dbfs=tone,
            pink_rms_dbfs=pink,
            tone_delta_db=tone_delta,
            pink_delta_db=pink_delta,
            summary=(
                f"No speaker/mic signal detected above room noise ({amb:.1f} dBFS; "
                f"tone {tone_delta:+.1f} dB, pink {pink_delta:+.1f} dB)."
            ),
            recommendation=(
                "Verify the selected Output device is playing to your speakers, check amp/volume and mic placement, then re-test."
            ),
        )

    return MicSelfTestResult(
        status="ok",
        ambient_rms_dbfs=amb,
        tone_rms_dbfs=tone,
        pink_rms_dbfs=pink,
        tone_delta_db=tone_delta,
        pink_delta_db=pink_delta,
        summary=(
            f"Mic passed! Room {amb:.1f} dBFS · 1 kHz tone {tone_delta:+.1f} dB · Pink noise {pink_delta:+.1f} dB."
        ),
        recommendation=None,
    )


def run_mic_self_test(
    signal_player: Any,
    input_device: Optional[str] = None,
    output_device: Optional[str] = None,
    level_dbfs: float = -20.0,
    probe_fn: Optional[Any] = None,
) -> MicSelfTestResult:
    """Play brief 1 kHz tone + band-limited pink noise (~4s total) and verify the mic picks up both."""
    prober = probe_fn or probe_local_input_levels_dbfs
    if input_device:
        from backend.audio.devices import is_wasapi_exclusive_device

        if is_wasapi_exclusive_device(str(input_device)) and probe_fn is None:
            return MicSelfTestResult(
                status="unavailable",
                summary="Live input self-test is skipped for WASAPI Exclusive ('EXCL:') inputs.",
                recommendation=(
                    "WASAPI Exclusive already bypasses Windows Audio Enhancements — test pink noise directly in REW or Step 2."
                ),
            )

    from backend.audio.generator import SignalType

    try:
        amb_rms, _ = prober(input_device, duration_s=0.9)
        if amb_rms is None:
            return MicSelfTestResult(
                status="unavailable",
                summary=f"Could not open microphone '{input_device or 'Default'}' for self-test.",
                recommendation="Close any app locking the mic (or pick a shared Windows input device) and retry.",
            )

        signal_player.start(
            signal_type=SignalType.SINE_1KHZ,
            level_dbfs=min(float(level_dbfs), -15.0),
            output_device=output_device,
            allow_full_scale=False,
        )
        time.sleep(0.25)
        tone_rms, _ = prober(input_device, duration_s=0.9)
        signal_player.stop()

        time.sleep(0.15)
        signal_player.start(
            signal_type=SignalType.PINK_MONO,
            level_dbfs=min(float(level_dbfs), -15.0),
            output_device=output_device,
            highpass_hz=300.0,
        )
        time.sleep(0.30)
        pink_rms, _ = prober(input_device, duration_s=1.1)
        signal_player.stop()
    except Exception as exc:
        return MicSelfTestResult(
            status="unavailable",
            summary=f"Mic self-test could not play/capture test audio: {exc}",
            recommendation="Check your selected Input and Output devices and retry.",
        )
    finally:
        try:
            signal_player.stop()
        except Exception:
            pass

    if tone_rms is None or pink_rms is None:
        return MicSelfTestResult(
            status="unavailable",
            summary="Mic stream dropped during the self-test.",
            recommendation="Verify your microphone connection and try again.",
        )

    return evaluate_mic_self_test(amb_rms, tone_rms, pink_rms)
