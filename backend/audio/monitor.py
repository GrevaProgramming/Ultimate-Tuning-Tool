"""Background microphone input peak level monitoring for automatic clip detection."""

from __future__ import annotations

import math
import threading
from typing import Any, Optional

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
            dev = int(self.input_device) if isinstance(self.input_device, str) and self.input_device.isdigit() else self.input_device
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
