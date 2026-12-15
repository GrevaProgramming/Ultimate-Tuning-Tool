"""Async REST client for Room EQ Wizard (REW v5.40+ API on localhost:4735)."""

from __future__ import annotations

import asyncio
import html
import re
import time
from typing import Any, Optional

import httpx
import numpy as np

from backend.acoustic.timing import detect_first_arrival_ms
from backend.diagnostics import record_event
from backend.rew_bridge.codec import (
    build_frequency_axis,
    decode_base64_float32,
    parse_distortion_payload,
    parse_fft_length,
    resolve_rta_frequency_axis,
)
from backend.rew_bridge.models import (
    DistortionData,
    FrequencyResponseData,
    ImpulseResponseData,
    MeasurementBundle,
    MeasurementSummary,
    RewAudioDevicesStatus,
    SweepRequest,
    is_loopback_url,
)


class RewApiError(RuntimeError):
    """Base error for REW REST API failures."""

    def __init__(self, message: str, status_code: Optional[int] = None) -> None:
        super().__init__(message)
        self.status_code = status_code


class RewProRequiredError(RewApiError):
    """Raised when an API endpoint requires a REW Pro upgrade license."""


REW_OFFLINE_DETAIL = "Please launch REW first in the Setup tab."


class RewOfflineError(RewApiError):
    """Raised when REW's local REST server or window is unreachable / not running."""

    def __init__(self, message: str = REW_OFFLINE_DETAIL, status_code: int = 503) -> None:
        super().__init__(message, status_code=status_code)


_OFFLINE_MSG_NEEDLES = (
    "connection refused",
    "all connection attempts failed",
    "failed to establish a new connection",
    "could not find an open room eq wizard",
    "actively refused",
    "rew_not_running",
)


def is_rew_offline_error(exc: BaseException) -> bool:
    """Return True if exc (or its cause/context chain) indicates REW is offline/not running."""
    seen: set[int] = set()
    cur: Optional[BaseException] = exc
    while cur is not None and id(cur) not in seen:
        seen.add(id(cur))
        if isinstance(cur, (RewOfflineError, httpx.ConnectError, httpx.ConnectTimeout, ConnectionRefusedError)):
            return True
        low = str(cur).lower()
        if any(needle in low for needle in _OFFLINE_MSG_NEEDLES):
            return True
        cur = cur.__cause__ or cur.__context__
    return False


def _is_pro_error(response: httpx.Response) -> bool:
    if response.status_code in (401, 402, 403):
        return True
    try:
        text = response.text.lower()
    except Exception:
        return False
    return "pro" in text and ("license" in text or "upgrade" in text or "required" in text)


def sanitize_frequency_response(
    freqs: list[float],
    mags: list[float],
    phases: list[float],
) -> tuple[list[float], list[float], list[float], list[str]]:
    """Validate frequency axis & magnitude/phase payloads and repair isolated glitches."""
    n = min(len(freqs), len(mags))
    if n < 16 or freqs[0] <= 0.0 or (freqs[n - 1] / max(freqs[0], 1e-6)) < 2.0:
        raise RewApiError("Truncated or incomplete frequency axis received from REW.", status_code=422)

    f_arr = np.asarray(freqs[:n], dtype=np.float64)
    m_arr = np.asarray(mags[:n], dtype=np.float64)
    if not np.all(np.isfinite(f_arr)) or not np.all(np.diff(f_arr) > 0):
        raise RewApiError("Invalid non-monotonic or non-finite frequency axis received from REW.", status_code=422)

    warnings: list[str] = []
    finite_mask = np.isfinite(m_arr)
    non_finite_count = int(np.sum(~finite_mask))
    if non_finite_count > 0:
        if (non_finite_count / float(n)) > 0.25 or int(np.sum(finite_mask)) < 8:
            raise RewApiError("REW returned corrupted (NaN/Inf) measurement data.", status_code=422)
        m_arr = m_arr.copy()
        idx = np.arange(n, dtype=np.float64)
        m_arr[~finite_mask] = np.interp(idx[~finite_mask], idx[finite_mask], m_arr[finite_mask])
        warnings.append(f"Interpolated {non_finite_count} non-finite magnitude sample(s) from neighboring bins.")
        record_event(
            "rew_bridge",
            "trace_sanitized",
            {"non_finite_mag_count": non_finite_count, "points": n},
            level="WARN",
        )

    # Clamp extreme ultra-narrow bumped-mic transient spikes (> +22 dB above local 1/3-oct median across <= 4 bins)
    clamped_bins = 0
    local_med = np.empty_like(m_arr)
    inv_cbrt2 = 2.0 ** (-1.0 / 6.0)
    cbrt2 = 2.0 ** (1.0 / 6.0)
    for i in range(n):
        lo_idx = int(np.searchsorted(f_arr, f_arr[i] * inv_cbrt2, side="left"))
        hi_idx = int(np.searchsorted(f_arr, f_arr[i] * cbrt2, side="right"))
        if hi_idx - lo_idx < 3:
            lo_idx = max(0, i - 3)
            hi_idx = min(n, i + 4)
        local_med[i] = float(np.median(m_arr[lo_idx:hi_idx]))

    spike_mask = m_arr > (local_med + 22.0)
    if np.any(spike_mask):
        i = 0
        m_clean = m_arr.copy()
        while i < n:
            if not spike_mask[i]:
                i += 1
                continue
            j = i
            while j < n and spike_mask[j]:
                j += 1
            if (j - i) <= 4:
                m_clean[i:j] = local_med[i:j]
                clamped_bins += (j - i)
            i = j
        if clamped_bins > 0:
            m_arr = m_clean
            warnings.append(f"Clamped {clamped_bins} bumped-mic transient spike bin(s) (> +22 dB over local median).")
            record_event(
                "rew_bridge",
                "bumped_mic_spike_sanitized",
                {"clamped_bins": clamped_bins, "points": n},
                level="WARN",
            )

    out_phases: list[float] = []
    if len(phases) >= n:
        p_arr = np.asarray(phases[:n], dtype=np.float64)
        p_fin = np.isfinite(p_arr)
        p_bad = int(np.sum(~p_fin))
        if p_bad > 0:
            if (p_bad / float(n)) > 0.25 or int(np.sum(p_fin)) < 8:
                raise RewApiError("REW returned corrupted (NaN/Inf) phase data.", status_code=422)
            p_arr = p_arr.copy()
            idx = np.arange(n, dtype=np.float64)
            p_arr[~p_fin] = np.interp(idx[~p_fin], idx[p_fin], p_arr[p_fin])
        out_phases = p_arr.tolist()

    return f_arr.tolist(), m_arr.tolist(), out_phases, warnings


_BUILTIN_LAPTOP_MIC_HINTS = (
    "intel",
    "smart sound",
    "sst",
    "laptop mic",
    "built in",
    "built-in",
    "microphone array",
    "internal mic",
)


def clean_rew_warning_text(text: str) -> str:
    """Strip HTML wrappers and convert <br> breaks into clean single-spaced plain text."""
    raw = html.unescape(str(text or ""))
    cleaned = re.sub(r"(?i)<br\s*/?>", " ", raw)
    cleaned = re.sub(r"<[^>]+>", " ", cleaned)
    return re.sub(r"\s+", " ", cleaned).strip()


def _is_builtin_laptop_mic(name: str) -> bool:
    low = (name or "").lower()
    return any(hint in low for hint in _BUILTIN_LAPTOP_MIC_HINTS)


def read_rew_registry_input_level() -> Optional[float]:
    """Read REW's persisted Java input gain (lastinputlevel in [0.0, 1.0]) on Windows."""
    import os

    if os.name != "nt":
        return None
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\JavaSoft\Prefs\room eq wizard") as key:
            val, _ = winreg.QueryValueEx(key, "lastinputlevel")
            num = float(str(val).strip())
            if 0.0 <= num <= 1.0:
                return num
    except Exception:
        pass
    return None


def _normalize_device_tokens(name: str) -> tuple[str, set[str], bool]:
    """Normalize Windows/REW audio device names into clean string, token set, and WASAPI/EXCL hint."""
    low = name.lower()
    wants_excl = "excl:" in low or "exclusive" in low or "wasapi" in low
    s = low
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
    stop = {"microphone", "speakers", "speaker", "audio", "input", "output", "device", "driver"}
    words = [w for w in s.split() if w not in stop]
    return " ".join(words), set(words), wants_excl


def match_rew_audio_device(desired: Optional[str], available: list[str]) -> Optional[str]:
    """Deterministically match UTT's selected audio device string to REW's available device list."""
    if not desired or not desired.strip() or not available:
        return None
    desired_clean = desired.strip()
    for cand in available:
        if cand.strip().lower() == desired_clean.lower():
            return cand

    d_norm, d_tokens, d_excl = _normalize_device_tokens(desired_clean)
    if not d_norm:
        return None

    best_score = -1.0
    best_cand: Optional[str] = None
    for cand in available:
        c_norm, c_tokens, c_excl = _normalize_device_tokens(cand)
        if not c_norm:
            continue
        score = 0.0
        if c_norm == d_norm:
            score = 100.0
        elif d_norm in c_norm or c_norm in d_norm:
            shorter = min(len(d_norm), len(c_norm))
            longer = max(len(d_norm), len(c_norm))
            score = 80.0 + 15.0 * (shorter / max(1, longer))
        elif d_tokens and c_tokens:
            inter = d_tokens & c_tokens
            union = d_tokens | c_tokens
            jaccard = len(inter) / max(1, len(union))
            recall = len(inter) / max(1, len(d_tokens))
            if jaccard >= 0.5 or recall >= 0.67:
                score = 50.0 + 25.0 * jaccard + 10.0 * recall

        if score <= 0.0:
            continue
        if _is_builtin_laptop_mic(desired_clean) or _is_builtin_laptop_mic(cand):
            # Intel SST / built-in laptop mic arrays frequently capture silence under WASAPI EXCL:;
            # prefer the shared Java device name when available.
            if c_excl:
                score -= 4.0
            else:
                score += 2.0
        elif d_excl and c_excl:
            score += 4.0
        elif c_excl:
            score += 1.0
        if score > best_score:
            best_score = score
            best_cand = cand

    return best_cand


def extract_measurement_warnings(summary: MeasurementSummary) -> list[str]:
    """Extract REW-reported SNR, headroom, or clipping warnings from measurement notes/metadata."""
    found: list[str] = []
    meta = summary.raw_metadata or {}
    candidates: list[str] = []
    for key in ("warnings", "warning", "snrWarning", "headroomWarning", "message", "statusMessage", "notes"):
        val = meta.get(key)
        if isinstance(val, str) and val.strip():
            candidates.append(val.strip())
        elif isinstance(val, list):
            for item in val:
                if isinstance(item, str) and item.strip():
                    candidates.append(item.strip())
    if summary.notes and summary.notes.strip():
        candidates.append(summary.notes.strip())

    seen: set[str] = set()
    for raw_text in candidates:
        text = clean_rew_warning_text(raw_text)
        if not text:
            continue
        low = text.lower()
        if any(k in low for k in ("snr", "headroom", "clip", "too low", "too quiet", "overload")):
            if text not in seen:
                seen.add(text)
                found.append(text)
    return found


class RewApiClient:
    """Typed asynchronous wrapper around REW's local REST API."""

    def __init__(
        self,
        base_url: str = "http://127.0.0.1:4735",
        timeout: float = 10.0,
        transport: Optional[httpx.AsyncBaseTransport] = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self._transport = transport
        self._client: Optional[httpx.AsyncClient] = None
        self._last_rta_fft_length: Optional[int] = None
        self._last_sample_rate_hz: Optional[float] = None

    async def __aenter__(self) -> "RewApiClient":
        self._client = httpx.AsyncClient(
            base_url=self.base_url,
            timeout=self.timeout,
            transport=self._transport,
            trust_env=not is_loopback_url(self.base_url),
        )
        return self

    async def __aexit__(self, *args: object) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    @property
    def client(self) -> httpx.AsyncClient:
        if self._client is None:
            raise RuntimeError("RewApiClient must be used as an async context manager ('async with').")
        return self._client

    async def _get_with_retry(
        self,
        path: str,
        params: Optional[dict[str, Any]] = None,
        retries: int = 2,
    ) -> httpx.Response:
        """Issue an idempotent GET request with bounded retries on timeouts, disconnects, or HTTP 503."""
        backoff_s = 0.02 if self._transport is not None else 0.25
        last_exc: Optional[Exception] = None
        for attempt in range(retries + 1):
            try:
                resp = await self.client.get(path, params=params)
                if resp.status_code == 503 and attempt < retries:
                    record_event(
                        "rew_bridge",
                        "http_retry",
                        {"path": path, "attempt": attempt + 1, "reason": "http_503"},
                        level="WARN",
                    )
                    await asyncio.sleep(backoff_s * (attempt + 1))
                    continue
                return resp
            except (httpx.TimeoutException, httpx.ConnectError, httpx.RemoteProtocolError) as exc:
                last_exc = exc
                if attempt >= retries:
                    raise
                record_event(
                    "rew_bridge",
                    "http_retry",
                    {"path": path, "attempt": attempt + 1, "reason": type(exc).__name__},
                    level="WARN",
                )
                await asyncio.sleep(backoff_s * (attempt + 1))
        assert last_exc is not None
        raise last_exc

    async def get_version(self) -> dict[str, Any]:
        resp = await self._get_with_retry("/version")
        resp.raise_for_status()
        return dict(resp.json())

    async def get_openapi_spec(self) -> Optional[dict[str, Any]]:
        for path in ("/doc.json", "/openapi.json", "/swagger.json"):
            resp = await self._get_with_retry(path)
            if resp.status_code == 200:
                return dict(resp.json())
        return None

    async def list_measurements(self) -> list[MeasurementSummary]:
        resp = await self._get_with_retry("/measurements")
        resp.raise_for_status()
        payload = resp.json()

        results: list[MeasurementSummary] = []
        # REW 5.40 returns a dict keyed by measurement index: {"1": {"title": ..., "uuid": ...}, ...}
        if isinstance(payload, dict) and "measurements" not in payload:
            for key, item in payload.items():
                if not isinstance(item, dict):
                    continue
                idx_val = int(key) if str(key).isdigit() else item.get("index")
                results.append(
                    MeasurementSummary(
                        id=str(key),
                        uuid=item.get("uuid"),
                        index=idx_val,
                        title=str(item.get("title") or item.get("name") or ""),
                        notes=str(item.get("notes") or ""),
                        raw_metadata=item,
                    )
                )
            return results

        items = payload if isinstance(payload, list) else payload.get("measurements", [])
        for idx, item in enumerate(items):
            if isinstance(item, dict):
                mid = str(item.get("index") or item.get("id") or item.get("uuid") or (idx + 1))
                results.append(
                    MeasurementSummary(
                        id=mid,
                        uuid=item.get("uuid"),
                        index=item.get("index"),
                        title=str(item.get("title") or item.get("name") or ""),
                        notes=str(item.get("notes") or ""),
                        raw_metadata=item,
                    )
                )
        return results

    async def delete_measurement(self, measurement_id: str) -> bool:
        """Delete a temporary measurement from REW's sidebar so REW never prompts to save .mdat."""
        mid = (measurement_id or "").strip()
        if not mid or mid.startswith("rta_"):
            return False
        try:
            resp = await self.client.delete(f"/measurements/{mid}")
            if resp.status_code in (200, 204, 404):
                record_event(
                    "rew_bridge",
                    "rew_measurement_deleted",
                    {"measurement_id": mid, "status_code": resp.status_code},
                )
                return True
            record_event(
                "rew_bridge",
                "rew_measurement_delete_skipped",
                {"measurement_id": mid, "status_code": resp.status_code},
                level="WARN",
            )
            return False
        except Exception as exc:
            record_event(
                "rew_bridge",
                "rew_measurement_delete_skipped",
                {"measurement_id": mid, "error": str(exc)},
                level="WARN",
            )
            return False

    async def get_measurement(self, measurement_id: str) -> MeasurementSummary:
        resp = await self._get_with_retry(f"/measurements/{measurement_id}")
        resp.raise_for_status()
        item = resp.json()
        return MeasurementSummary(
            id=str(measurement_id),
            uuid=item.get("uuid") or item.get("id"),
            index=int(measurement_id) if str(measurement_id).isdigit() else item.get("index"),
            title=str(item.get("title") or item.get("name") or ""),
            notes=str(item.get("notes") or ""),
            raw_metadata=item,
        )

    async def update_measurement_metadata(
        self,
        measurement_id: str,
        title: Optional[str] = None,
        notes: Optional[str] = None,
    ) -> None:
        """Update measurement title/notes if supported by the REW API build."""
        body: dict[str, Any] = {}
        if title is not None:
            body["title"] = title
        if notes is not None:
            body["notes"] = notes
        if not body:
            return
        resp = await self.client.put(f"/measurements/{measurement_id}", json=body)
        if resp.status_code == 405:
            resp = await self.client.post(f"/measurements/{measurement_id}", json=body)
        if _is_pro_error(resp):
            record_event(
                "rew_bridge",
                "pro_required",
                {"endpoint": f"PUT /measurements/{measurement_id}", "status_code": resp.status_code},
                level="WARN",
            )
            raise RewProRequiredError("Updating measurement metadata requires REW Pro.", resp.status_code)
        resp.raise_for_status()

    async def delete_measurement(self, measurement_id: str) -> None:
        resp = await self.client.delete(f"/measurements/{measurement_id}")
        if _is_pro_error(resp):
            record_event(
                "rew_bridge",
                "pro_required",
                {"endpoint": f"DELETE /measurements/{measurement_id}", "status_code": resp.status_code},
                level="WARN",
            )
            raise RewProRequiredError("Deleting measurements via API requires REW Pro.", resp.status_code)
        resp.raise_for_status()

    async def get_frequency_response(
        self,
        measurement_id: str,
        smoothing: str = "None",
        unit: str = "SPL",
    ) -> FrequencyResponseData:
        """Fetch raw (default smoothing='None') magnitude and phase arrays."""
        params: dict[str, Any] = {"unit": unit, "smoothing": smoothing}
        resp = await self._get_with_retry(f"/measurements/{measurement_id}/frequency-response", params=params)
        resp.raise_for_status()
        data = resp.json()

        try:
            mag_b64 = data.get("magnitude") if "magnitude" in data else data.get("magnitudes")
            phase_b64 = data.get("phase") if "phase" in data else data.get("phases")
            magnitudes = decode_base64_float32(mag_b64)
            phases = decode_base64_float32(phase_b64)
        except Exception as exc:
            record_event(
                "rew_bridge",
                "fr_decode_error",
                {"measurement_id": measurement_id, "error": str(exc)},
                level="ERROR",
            )
            raise
        start_freq = float(data.get("startFreq", data.get("startFreqHz", 20.0)))
        ppo_raw = data.get("ppo")
        ppo = int(ppo_raw) if ppo_raw is not None else None
        freq_step_raw = data.get("freqStep", data.get("freqStepHz"))
        freq_step = float(freq_step_raw) if freq_step_raw is not None else None

        freqs, axis_mode = resolve_rta_frequency_axis(
            count=len(magnitudes),
            start_freq_hz=start_freq,
            ppo=ppo,
            freq_step_hz=freq_step,
            sample_rate_hz=self._last_sample_rate_hz,
            fft_length=self._last_rta_fft_length,
        )
        freqs, magnitudes, phases, _ = sanitize_frequency_response(freqs, magnitudes, phases)
        record_event(
            "rew_bridge",
            "rta_captured_meta",
            {
                "startFreq": start_freq,
                "ppo": ppo,
                "freqStep": freq_step,
                "axis_mode": axis_mode,
                "unit": str(data.get("unit") or "SPL"),
                "smoothing": str(data.get("smoothing") or "None"),
                "totalSamplesProcessed": data.get("totalSamplesProcessed"),
                "points": len(freqs),
                "f_min": round(float(freqs[0]), 3) if freqs else None,
                "f_max": round(float(freqs[-1]), 2) if freqs else None,
            },
        )
        return FrequencyResponseData(
            frequencies_hz=freqs,
            magnitude_db=magnitudes,
            phase_deg=phases,
            start_freq_hz=start_freq,
            ppo=ppo,
            freq_step_hz=freq_step,
            smoothing=str(data.get("smoothing") or smoothing),
            unit=str(data.get("unit") or unit),
        )

    async def get_impulse_response(
        self,
        measurement_id: str,
        unit: str = "percent",
        normalised: bool = False,
    ) -> ImpulseResponseData:
        """Fetch impulse response samples and timing metadata."""
        params = {"unit": unit, "normalised": str(normalised).lower()}
        resp = await self._get_with_retry(f"/measurements/{measurement_id}/impulse-response", params=params)
        resp.raise_for_status()
        data = resp.json()

        try:
            samples_b64 = data.get("data") if "data" in data else data.get("samples")
            samples = decode_base64_float32(samples_b64)
        except Exception as exc:
            record_event(
                "rew_bridge",
                "ir_decode_error",
                {"measurement_id": measurement_id, "error": str(exc)},
                level="ERROR",
            )
            raise
        sample_interval = float(data.get("sampleInterval", 1.0 / 48000.0))
        start_time = float(data.get("startTime", 0.0))
        sample_rate = data.get("sampleRate")

        peak_time_ms: Optional[float] = None
        arrival_method = "global_peak"
        if samples:
            peak_time_ms, arrival_method = detect_first_arrival_ms(samples, sample_interval, start_time)
            global_idx = int(np.argmax(np.abs(np.asarray(samples, dtype=np.float64))))
            global_peak_ms = (start_time + global_idx * sample_interval) * 1000.0
            if (
                arrival_method == "first_arrival"
                and peak_time_ms is not None
                and abs(global_peak_ms - peak_time_ms) > 0.15
            ):
                record_event(
                    "rew_bridge",
                    "ir_first_arrival_differs_from_peak",
                    {
                        "measurement_id": measurement_id,
                        "first_arrival_ms": round(peak_time_ms, 3),
                        "global_peak_ms": round(global_peak_ms, 3),
                    },
                )

        timing_offset_ms = data.get("timingOffset")
        if timing_offset_ms is None:
            timing_offset_ms = data.get("timingOffsetMs")
        if timing_offset_ms is None:
            timing_offset_ms = data.get("delay")
        return ImpulseResponseData(
            samples=samples,
            sample_interval_s=sample_interval,
            start_time_s=start_time,
            sample_rate_hz=int(sample_rate) if sample_rate is not None else None,
            peak_time_ms=peak_time_ms,
            arrival_method=arrival_method,
            timing_offset_ms=float(timing_offset_ms) if timing_offset_ms is not None else None,
            timing_reference=data.get("timingReference"),
            unit=str(data.get("unit") or unit),
        )

    async def get_distortion(
        self,
        measurement_id: str,
        unit: str = "percent",
        ppo: int = 12,
    ) -> DistortionData:
        """Fetch harmonic distortion table (THD and individual harmonics)."""
        params = {"unit": unit, "ppo": ppo}
        resp = await self._get_with_retry(f"/measurements/{measurement_id}/distortion", params=params)
        resp.raise_for_status()
        try:
            return parse_distortion_payload(resp.json())
        except Exception as exc:
            record_event(
                "rew_bridge",
                "distortion_parse_error",
                {"measurement_id": measurement_id, "error": str(exc)},
                level="ERROR",
            )
            raise

    async def get_sweep_configuration(self) -> Optional[dict[str, Any]]:
        """Query REW's current measurement sweep configuration, or None if unavailable."""
        try:
            resp = await self._get_with_retry("/measure/sweep/configuration")
            if resp.status_code == 200 and resp.content:
                data = resp.json()
                return dict(data) if isinstance(data, dict) else None
        except Exception:
            pass
        return None

    async def configure_measure_pre_sweep(self, request: SweepRequest) -> list[str]:
        """Configure sweep range, timing ref, level, notes, and naming on REW before sweep."""
        warnings: list[str] = []
        start_hz = float(max(10.0, request.start_freq_hz))
        end_hz = float(min(24000.0, max(request.end_freq_hz, start_hz + 10.0)))

        existing_cfg = await self.get_sweep_configuration()
        use_hz_keys = bool(existing_cfg and ("startFreqHz" in existing_cfg or "endFreqHz" in existing_cfg))
        sweep_cfg: dict[str, Any] = {
            ("startFreqHz" if use_hz_keys else "startFreq"): round(start_hz, 2),
            ("endFreqHz" if use_hz_keys else "endFreq"): round(end_hz, 2),
            "length": "256k",
        }
        try:
            cfg_resp = await self.client.post("/measure/sweep/configuration", json=sweep_cfg)
            if cfg_resp.status_code >= 400 or _is_pro_error(cfg_resp):
                detail = ""
                try:
                    detail = cfg_resp.text[:240]
                except Exception:
                    pass
                record_event(
                    "rew_bridge",
                    "sweep_config_rejected",
                    {"status_code": cfg_resp.status_code, "payload": sweep_cfg, "detail": detail},
                    level="WARN",
                )
                warnings.append(
                    f"REW rejected sweep configuration (HTTP {cfg_resp.status_code}) — verify REW sweep range {start_hz:.0f}–{end_hz:.0f} Hz manually."
                )
            else:
                record_event("rew_bridge", "sweep_configured", sweep_cfg)
        except Exception as exc:
            record_event(
                "rew_bridge",
                "sweep_config_error",
                {"payload": sweep_cfg, "error": str(exc)},
                level="WARN",
            )
            warnings.append(
                f"Could not push sweep range ({start_hz:.0f}–{end_hz:.0f} Hz) to REW: {exc}"
            )

        optional_posts: list[tuple[str, Any, str]] = [
            (
                "/measure/timing",
                {"timingReference": "Acoustic" if request.use_acoustic_timing_ref else "None"},
                "timing reference",
            ),
        ]
        if request.level_dbfs is not None:
            optional_posts.append(
                ("/measure/level", {"value": request.level_dbfs, "unit": "dBFS"}, "measurement level")
            )
        if request.notes:
            optional_posts.append(("/measure/notes", request.notes, "measurement notes"))
        if request.label:
            optional_posts.append(
                (
                    "/measure/naming",
                    {"title": request.label, "namingOption": "Use title only"},
                    "measurement naming",
                )
            )

        for path, body, label in optional_posts:
            try:
                resp = await self.client.post(path, json=body)
                if resp.status_code >= 400 or _is_pro_error(resp):
                    record_event(
                        "rew_bridge",
                        "pre_sweep_optional_rejected",
                        {"endpoint": path, "status_code": resp.status_code},
                        level="WARN",
                    )
                    warnings.append(f"REW did not apply {label} via {path} (HTTP {resp.status_code}).")
            except Exception as exc:
                record_event(
                    "rew_bridge",
                    "pre_sweep_optional_error",
                    {"endpoint": path, "error": str(exc)},
                    level="WARN",
                )
                warnings.append(f"Could not apply {label} via {path}: {exc}")
        return warnings

    async def run_measurement_command(
        self,
        measurement_id: str,
        command: str,
        parameters: Optional[dict[str, Any]] = None,
    ) -> dict[str, Any]:
        """Run a REW measurement command (e.g. Minimum phase version)."""
        payload = {"command": command, "parameters": parameters or {}}
        resp = await self.client.post(f"/measurements/{measurement_id}/command", json=payload)
        if _is_pro_error(resp):
            record_event(
                "rew_bridge",
                "pro_required",
                {"endpoint": f"POST /measurements/{measurement_id}/command", "command": command, "status_code": resp.status_code},
                level="WARN",
            )
            raise RewProRequiredError(f"Command '{command}' requires REW Pro.", resp.status_code)
        resp.raise_for_status()
        return dict(resp.json()) if resp.content else {}

    async def trigger_pro_sweep(self, request: SweepRequest) -> dict[str, Any]:
        """Attempt to start an SPL sweep measurement via REW's /measure/command API."""
        await self.configure_measure_pre_sweep(request)
        resp = await self.client.post("/measure/command", json={"command": "SPL"})
        if resp.status_code in (400, 422):
            resp = await self.client.post("/measure/command", json={"command": "Measure"})
        if _is_pro_error(resp) or resp.status_code == 405:
            record_event(
                "rew_bridge",
                "pro_required",
                {"endpoint": "POST /measure/command", "status_code": resp.status_code},
                level="WARN",
            )
            raise RewProRequiredError(
                "Automated sweep triggering via REST API requires REW Pro.",
                resp.status_code,
            )
        if resp.status_code == 409 or "maximum number of measurements" in (resp.text or "").lower():
            record_event(
                "rew_bridge",
                "max_measurements_limit",
                {"endpoint": "POST /measure/command", "status_code": resp.status_code},
                level="WARN",
            )
            raise RewApiError(
                "REW reached its maximum measurement limit. Clear old measurements in REW and retry.",
                status_code=409,
            )
        resp.raise_for_status()
        return dict(resp.json()) if resp.content else {}

    async def pull_measurement_bundle(
        self,
        measurement_id: str,
        include_impulse: bool = True,
        include_distortion: bool = True,
    ) -> MeasurementBundle:
        """Fetch metadata, raw unsmoothed FR ('None'), impulse response, and distortion."""
        t0 = time.perf_counter()
        summary = await self.get_measurement(measurement_id)
        fr = await self.get_frequency_response(measurement_id, smoothing="None", unit="SPL")

        impulse: Optional[ImpulseResponseData] = None
        if include_impulse:
            try:
                impulse = await self.get_impulse_response(measurement_id)
            except (httpx.HTTPStatusError, ValueError) as exc:
                record_event(
                    "rew_bridge",
                    "impulse_unavailable",
                    {"measurement_id": measurement_id, "error": str(exc)},
                    level="WARN",
                )
                impulse = None

        distortion: Optional[DistortionData] = None
        if include_distortion:
            try:
                distortion = await self.get_distortion(measurement_id)
            except (httpx.HTTPStatusError, ValueError) as exc:
                record_event(
                    "rew_bridge",
                    "distortion_unavailable",
                    {"measurement_id": measurement_id, "error": str(exc)},
                    level="WARN",
                )
                distortion = None

        duration_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        record_event(
            "rew_bridge",
            "bundle_pulled",
            {
                "measurement_id": measurement_id,
                "fr_points": len(fr.frequencies_hz),
                "has_impulse": impulse is not None,
                "arrival_method": impulse.arrival_method if impulse is not None else None,
                "has_distortion": distortion is not None,
                "duration_ms": duration_ms,
            },
        )
        return MeasurementBundle(
            summary=summary,
            frequency_response=fr,
            impulse_response=impulse,
            distortion=distortion,
        )

    async def get_input_calibration_status(self) -> str:
        """Query REW for active input mic calibration status: loaded_in_rew | not_loaded_in_rew | unknown."""
        try:
            resp = await self.client.get("/audio/input-cal")
            if _is_pro_error(resp) or resp.status_code in (404, 405, 501):
                return "unknown"
            if resp.status_code == 200:
                data = resp.json() if resp.content else {}
                if isinstance(data, dict):
                    has_file = bool(data.get("file") or data.get("filename") or data.get("calFile") or data.get("enabled"))
                    return "loaded_in_rew" if has_file else "not_loaded_in_rew"
        except Exception:
            pass
        return "unknown"

    async def push_input_calibration(self, cal_file_path: str) -> str:
        """Best-effort push of a local mic .cal file path into REW; returns status string."""
        try:
            resp = await self.client.post("/audio/input-cal", json={"file": cal_file_path})
            if 200 <= resp.status_code < 300:
                return "loaded_in_rew"
        except Exception:
            pass
        return await self.get_input_calibration_status()

    @staticmethod
    def _extract_device_name(payload: Any) -> Optional[str]:
        if isinstance(payload, str):
            val = payload.strip()
            return val or None
        if isinstance(payload, dict):
            for key in (
                "device",
                "name",
                "driver",
                "audioDriver",
                "inputDevice",
                "outputDevice",
                "selected",
                "value",
                "message",
            ):
                v = payload.get(key)
                if isinstance(v, str) and v.strip():
                    return v.strip()
        return None

    async def get_active_audio_devices(self) -> RewAudioDevicesStatus:
        """Query REW's active audio driver, sample rate, and input/output devices gracefully."""
        driver: Optional[str] = None
        in_dev: Optional[str] = None
        out_dev: Optional[str] = None
        sample_rate: Optional[float] = None
        reachable = False

        # Prefer REW v5.40 /audio/driver first, falling back to /audio if 404/405/empty
        try:
            drv_resp = await self._get_with_retry("/audio/driver", retries=0)
            if drv_resp.status_code == 200 and drv_resp.content:
                reachable = True
                try:
                    driver = self._extract_device_name(drv_resp.json())
                except Exception:
                    txt = (drv_resp.text or "").strip()
                    if txt:
                        driver = txt
        except Exception as exc:
            if is_rew_offline_error(exc):
                return RewAudioDevicesStatus(reachable=False)

        try:
            resp = await self._get_with_retry("/audio", retries=0)
            if resp.status_code == 200 and resp.content:
                reachable = True
                data = resp.json()
                if isinstance(data, dict):
                    drv = data.get("driver") or data.get("audioDriver")
                    if not driver and isinstance(drv, str) and drv.strip():
                        driver = drv.strip()
                    in_dev = in_dev or (data.get("inputDevice") if isinstance(data.get("inputDevice"), str) else None)
                    out_dev = out_dev or (data.get("outputDevice") if isinstance(data.get("outputDevice"), str) else None)
                    sr = data.get("sampleRate") or data.get("sampleRateHz")
                    if isinstance(sr, (int, float)) and sr > 0:
                        sample_rate = float(sr)
        except Exception as exc:
            if is_rew_offline_error(exc):
                return RewAudioDevicesStatus(reachable=False)

        if sample_rate is None:
            for sr_path in ("/audio/samplerate", "/audio/sample-rate"):
                try:
                    sr_resp = await self._get_with_retry(sr_path, retries=0)
                    if sr_resp.status_code == 200 and sr_resp.content:
                        reachable = True
                        sr_data = sr_resp.json()
                        if isinstance(sr_data, (int, float)) and sr_data > 0:
                            sample_rate = float(sr_data)
                        elif isinstance(sr_data, dict):
                            sr_val = sr_data.get("sampleRate") or sr_data.get("sampleRateHz") or sr_data.get("value")
                            if isinstance(sr_val, (int, float)) and sr_val > 0:
                                sample_rate = float(sr_val)
                        if sample_rate is not None:
                            break
                except Exception:
                    pass

        is_asio = bool(driver and "asio" in driver.lower())
        if is_asio:
            try:
                asio_resp = await self._get_with_retry("/audio/asio/device", retries=0)
                if asio_resp.status_code == 200 and asio_resp.content:
                    reachable = True
                    asio_dev = self._extract_device_name(asio_resp.json())
                    if asio_dev:
                        in_dev = in_dev or asio_dev
                        out_dev = out_dev or asio_dev
            except Exception as exc:
                if is_rew_offline_error(exc):
                    return RewAudioDevicesStatus(reachable=False)
            in_paths: tuple[str, ...] = ("/audio/asio/input-device",)
            out_paths: tuple[str, ...] = ("/audio/asio/output-device",)
        else:
            in_paths = ("/audio/java/input-device",)
            out_paths = ("/audio/java/output-device",)

        for path in in_paths:
            if in_dev:
                break
            try:
                resp = await self._get_with_retry(path, retries=0)
                if resp.status_code == 200 and resp.content:
                    reachable = True
                    in_dev = self._extract_device_name(resp.json())
            except Exception as exc:
                if is_rew_offline_error(exc):
                    return RewAudioDevicesStatus(reachable=False)

        for path in out_paths:
            if out_dev:
                break
            try:
                resp = await self._get_with_retry(path, retries=0)
                if resp.status_code == 200 and resp.content:
                    reachable = True
                    out_dev = self._extract_device_name(resp.json())
            except Exception as exc:
                if is_rew_offline_error(exc):
                    return RewAudioDevicesStatus(reachable=False)

        if sample_rate is not None:
            self._last_sample_rate_hz = float(sample_rate)
        return RewAudioDevicesStatus(
            reachable=reachable,
            driver=driver,
            input_device=in_dev,
            output_device=out_dev,
            sample_rate_hz=sample_rate,
        )

    async def get_application_info(self) -> Optional[dict[str, Any]]:
        """Query REW's /application endpoint gracefully for version, Pro status, and warnings."""
        try:
            resp = await self._get_with_retry("/application")
            if resp.status_code == 200 and resp.content:
                data = resp.json()
                return dict(data) if isinstance(data, dict) else None
        except Exception:
            pass
        return None

    @staticmethod
    def _texts_from_payload(payload: Any) -> list[str]:
        """Flatten REW warning/error payloads ({} / [] / {'message': ..} / [{'message': ..}] / ['..'])."""
        out: list[str] = []
        if isinstance(payload, str):
            if payload.strip():
                out.append(payload.strip())
        elif isinstance(payload, list):
            for item in payload:
                out.extend(RewApiClient._texts_from_payload(item))
        elif isinstance(payload, dict):
            for key in ("message", "warning", "warnings", "error", "text", "description", "statusMessage", "lastWarning"):
                if key in payload:
                    out.extend(RewApiClient._texts_from_payload(payload[key]))
        return out

    async def get_application_warnings(self) -> list[str]:
        """Collect SNR, headroom, clipping or level warnings from REW's real warning/error endpoints.

        Verified live on REW 5.40 beta 152 (API 0.9.9): GET /application/warnings, /application/last-warning,
        /application/errors and /application/last-error exist (empty [] / {} when idle); there is no bare
        GET /application endpoint (404).
        """
        texts: list[str] = []
        for path in (
            "/application/warnings",
            "/application/last-warning",
            "/application/errors",
            "/application/last-error",
        ):
            try:
                resp = await self._get_with_retry(path, retries=0)
                if resp.status_code == 200 and resp.content:
                    texts.extend(self._texts_from_payload(resp.json()))
            except Exception:
                pass

        app_info = await self.get_application_info()
        if isinstance(app_info, dict):
            texts.extend(self._texts_from_payload({k: app_info[k] for k in ("warnings", "warning", "messages") if k in app_info}))

        out: list[str] = []
        seen: set[str] = set()
        for raw_t in texts:
            t = clean_rew_warning_text(raw_t)
            if not t:
                continue
            low = t.lower()
            if any(k in low for k in ("snr", "headroom", "clip", "too low", "too quiet", "overload", "level")):
                if t not in seen:
                    seen.add(t)
                    out.append(t)
        return out

    @staticmethod
    def _extract_device_list(payload: Any) -> list[str]:
        items: list[Any] = []
        if isinstance(payload, list):
            items = payload
        elif isinstance(payload, dict):
            for key in ("devices", "inputDevices", "outputDevices", "items", "names"):
                val = payload.get(key)
                if isinstance(val, list):
                    items = val
                    break
        out: list[str] = []
        for item in items:
            if isinstance(item, str) and item.strip():
                out.append(item.strip())
            elif isinstance(item, dict):
                name = item.get("name") or item.get("device") or item.get("label")
                if isinstance(name, str) and name.strip():
                    out.append(name.strip())
        return out

    async def get_available_audio_devices(self, is_asio: bool = False) -> tuple[list[str], list[str]]:
        """Query REW's available input & output device lists cleanly."""
        if is_asio:
            asio_devs: list[str] = []
            for path in ("/audio/asio/devices", "/audio/asio/input-devices"):
                try:
                    resp = await self._get_with_retry(path, retries=0)
                    if resp.status_code == 200 and resp.content:
                        asio_devs = self._extract_device_list(resp.json())
                        if asio_devs:
                            break
                except Exception:
                    pass
            return asio_devs, asio_devs

        avail_in: list[str] = []
        avail_out: list[str] = []
        for target_list, path in ((avail_in, "/audio/java/input-devices"), (avail_out, "/audio/java/output-devices")):
            try:
                resp = await self._get_with_retry(path, retries=0)
                if resp.status_code == 200 and resp.content:
                    target_list.extend(self._extract_device_list(resp.json()))
            except Exception:
                pass
        return avail_in, avail_out

    async def set_active_audio_devices(
        self,
        input_device: Optional[str] = None,
        output_device: Optional[str] = None,
    ) -> tuple[bool, list[str]]:
        """Best-effort push of UTT's selected input/output devices to REW using fuzzy REW matching."""
        warnings: list[str] = []
        pushed_any = False
        cur = await self.get_active_audio_devices()
        use_asio = bool(cur.driver and "asio" in cur.driver.lower())
        avail_in, avail_out = await self.get_available_audio_devices(is_asio=use_asio)

        if use_asio:
            desired_asio = output_device or input_device
            asio_target = match_rew_audio_device(desired_asio, avail_in) or desired_asio
            if asio_target:
                try:
                    resp = await self.client.post("/audio/asio/device", json={"device": asio_target})
                    if 200 <= resp.status_code < 300:
                        pushed_any = True
                    else:
                        warnings.append(
                            f"REW did not switch ASIO device to '{asio_target}' (HTTP {resp.status_code})."
                        )
                except Exception as exc:
                    warnings.append(f"Could not push ASIO device '{asio_target}' to REW: {exc}")
            return pushed_any, warnings

        matched_in = match_rew_audio_device(input_device, avail_in) or input_device
        matched_out = match_rew_audio_device(output_device, avail_out) or output_device
        for kind, val in (("input", matched_in), ("output", matched_out)):
            if not val:
                continue
            path = f"/audio/java/{kind}-device"
            try:
                # Verified live on REW 5.40 beta 152 (/doc.json #/definitions/Device):
                # POST /audio/java/{input,output}-device expects {"device": "<exact string>"} -> 202 Accepted.
                resp = None
                for body in ({"device": val}, {"name": val}, val):
                    resp = await self.client.post(path, json=body)
                    if 200 <= resp.status_code < 300:
                        pushed_any = True
                        break
                    if resp.status_code == 400 and "validValues" in (resp.text or ""):
                        break
                    if resp.status_code not in (400, 415, 422):
                        break
                if resp is not None and not (200 <= resp.status_code < 300):
                    warnings.append(f"REW did not switch {kind} device to '{val}' (HTTP {resp.status_code}).")
            except Exception as exc:
                warnings.append(f"Could not push {kind} device '{val}' to REW: {exc}")
        return pushed_any, warnings

    async def sync_audio_devices(
        self,
        input_device: Optional[str] = None,
        output_device: Optional[str] = None,
        registry_level_fn: Optional[Any] = None,
    ) -> RewAudioDevicesStatus:
        """Fuzzy-match, apply, and verify active input/output devices in REW."""
        from backend.audio.devices import audio_device_names_match

        cur = await self.get_active_audio_devices()
        if not cur.reachable:
            return RewAudioDevicesStatus(
                reachable=False,
                sync_warnings=["REW is not running."],
                detail="REW API is offline",
            )
        use_asio = bool(cur.driver and "asio" in cur.driver.lower())
        avail_in, avail_out = await self.get_available_audio_devices(is_asio=use_asio)
        matched_in = match_rew_audio_device(input_device, avail_in) or input_device
        matched_out = match_rew_audio_device(output_device, avail_out) or output_device

        pushed, warnings = await self.set_active_audio_devices(
            input_device=matched_in,
            output_device=matched_out,
        )
        verified = await self.get_active_audio_devices()
        # REW returns 202 Accepted and switches audio devices asynchronously when blocking=false;
        # briefly re-read so slower drivers settle before flagging a mismatch.
        if pushed and self._transport is None:
            for _ in range(3):
                in_ok = not input_device or not verified.input_device or audio_device_names_match(input_device, verified.input_device)
                out_ok = not output_device or not verified.output_device or audio_device_names_match(output_device, verified.output_device)
                if in_ok and out_ok:
                    break
                await asyncio.sleep(0.15)
                verified = await self.get_active_audio_devices()
        if input_device and verified.input_device and not audio_device_names_match(input_device, verified.input_device):
            warnings.append(
                f"REW input remained '{verified.input_device}' after trying '{matched_in}'."
            )
        if output_device and verified.output_device and not audio_device_names_match(output_device, verified.output_device):
            warnings.append(
                f"REW output remained '{verified.output_device}' after trying '{matched_out}'."
            )

        if not use_asio:
            await self._ensure_java_io_channels_selected()

        if pushed and self._transport is None:
            try:
                await self.client.post("/input-levels/command", json={"command": "Stop"})
            except Exception:
                pass
            await asyncio.sleep(0.15)

        live_rms, live_peak = await self.probe_live_input_levels()
        level_source: Optional[str] = "rew_api" if (live_rms is not None or live_peak is not None) else None
        if live_rms is None and live_peak is None and self._transport is None and input_device:
            try:
                from backend.audio.monitor import probe_local_input_levels_dbfs

                loc_rms, loc_peak = await asyncio.to_thread(probe_local_input_levels_dbfs, input_device)
                if loc_rms is not None or loc_peak is not None:
                    live_rms, live_peak = loc_rms, loc_peak
                    level_source = "local_sounddevice"
            except Exception:
                pass

        verified.live_input_rms_dbfs = live_rms
        verified.live_input_peak_dbfs = live_peak
        if (live_peak is not None and live_peak <= -88.0) or (live_rms is not None and live_rms <= -90.0):
            lvl_num = live_peak if live_peak is not None else live_rms
            verified.live_input_dead = True
            verified.live_input_warning = (
                f"REW is receiving near-silence ({lvl_num:.1f} dBFS) on '{verified.input_device or matched_in or 'Input'}'. "
                "Check that the mic is unmuted, Windows Audio Enhancements / Noise Suppression are disabled, "
                "or try another mic input."
            )

        if not use_asio and (self._transport is None or registry_level_fn is not None):
            reg_level = (registry_level_fn or read_rew_registry_input_level)()
            if reg_level is not None and 0.0 <= reg_level <= 1.0:
                pct = int(round(reg_level * 100.0))
                verified.rew_input_level_pct = pct

        record_event(
            "rew_bridge",
            "device_sync_result",
            {
                "input_device": verified.input_device,
                "output_device": verified.output_device,
                "live_rms_dbfs": live_rms,
                "live_peak_dbfs": live_peak,
                "live_level_source": level_source,
                "live_input_dead": verified.live_input_dead,
                "rew_input_level_pct": verified.rew_input_level_pct,
                "warnings": warnings,
            },
        )

        verified.available_inputs = avail_in
        verified.available_outputs = avail_out
        verified.synced_input = matched_in
        verified.synced_output = matched_out
        verified.sync_warnings = warnings
        return verified

    async def probe_live_input_levels(self, sample_seconds: float = 0.45) -> tuple[Optional[float], Optional[float]]:
        """Start REW's input-level monitor briefly, read RMS/peak dBFS, then stop cleanly."""
        started = False
        try:
            resp = await self.client.post("/input-levels/command", json={"command": "Start"})
            if resp.status_code in (401, 402, 403, 404, 405):
                return None, None
            if 200 <= resp.status_code < 300:
                started = True
        except Exception:
            return None, None

        try:
            if started and self._transport is None and sample_seconds > 0:
                await asyncio.sleep(sample_seconds)
            lvls = await self.get_input_levels()
            return self._parse_input_levels_dbfs(lvls)
        finally:
            if started:
                try:
                    await self.client.post("/input-levels/command", json={"command": "Stop"})
                except Exception:
                    pass

    @staticmethod
    def _parse_input_levels_dbfs(lvls: Optional[dict[str, Any]]) -> tuple[Optional[float], Optional[float]]:
        if not isinstance(lvls, dict):
            return None, None
        rms_val: Optional[float] = None
        peak_val: Optional[float] = None

        raw_rms = lvls.get("rms")
        if isinstance(raw_rms, list):
            nums = [float(x) for x in raw_rms if isinstance(x, (int, float))]
            if nums:
                rms_val = round(max(nums), 2)
        elif isinstance(raw_rms, (int, float)):
            rms_val = round(float(raw_rms), 2)

        raw_peak = lvls.get("peak")
        if isinstance(raw_peak, list):
            nums = [float(x) for x in raw_peak if isinstance(x, (int, float))]
            if nums:
                peak_val = round(max(nums), 2)
        else:
            pk = lvls.get("inputPeakDbfs")
            if pk is None:
                pk = lvls.get("peakDbfs")
            if isinstance(pk, (int, float)):
                peak_val = round(float(pk), 2)

        return rms_val, peak_val

    async def _ensure_java_io_channels_selected(self) -> None:
        """Ensure REW Java input/output selector and channel >= 1 are active after device change."""
        try:
            in_opts_r = await self._get_with_retry("/audio/java/inputs", retries=0)
            in_opts = self._extract_device_list(in_opts_r.json()) if in_opts_r.status_code == 200 and in_opts_r.content else []
            if in_opts:
                cur_in_r = await self._get_with_retry("/audio/java/input", retries=0)
                cur_in_val = None
                if cur_in_r.status_code == 200 and cur_in_r.content:
                    data = cur_in_r.json()
                    cur_in_val = data.get("input") if isinstance(data, dict) else (data if isinstance(data, str) else None)
                if not cur_in_val or cur_in_val not in in_opts:
                    await self.client.post("/audio/java/input", json={"input": in_opts[0]})

            ch_r = await self._get_with_retry("/audio/java/input-channel", retries=0)
            if ch_r.status_code == 200 and ch_r.content:
                ch_data = ch_r.json()
                ch_val = ch_data.get("channel") if isinstance(ch_data, dict) else ch_data
                if not isinstance(ch_val, int) or ch_val < 1:
                    await self.client.post("/audio/java/input-channel", json={"channel": 1})
        except Exception:
            pass

        try:
            out_opts_r = await self._get_with_retry("/audio/java/outputs", retries=0)
            out_opts = self._extract_device_list(out_opts_r.json()) if out_opts_r.status_code == 200 and out_opts_r.content else []
            if out_opts:
                cur_out_r = await self._get_with_retry("/audio/java/output", retries=0)
                cur_out_val = None
                if cur_out_r.status_code == 200 and cur_out_r.content:
                    data = cur_out_r.json()
                    cur_out_val = data.get("output") if isinstance(data, dict) else (data if isinstance(data, str) else None)
                if not cur_out_val or cur_out_val not in out_opts:
                    await self.client.post("/audio/java/output", json={"output": out_opts[0]})
        except Exception:
            pass

    async def get_input_levels(self) -> Optional[dict[str, Any]]:
        """Query REW's live input peak/headroom telemetry (/input-levels/last-levels, fallback /input-levels)."""
        for path in ("/input-levels/last-levels", "/input-levels"):
            try:
                resp = await self._get_with_retry(path)
                if resp.status_code == 200 and resp.content:
                    data = resp.json()
                    if isinstance(data, dict):
                        return dict(data)
            except Exception:
                pass
        return None

    # ---- RTA / Moving Mic Method (MMM) endpoints ----

    async def get_rta_status(self) -> dict[str, Any]:
        resp = await self._get_with_retry("/rta/status")
        resp.raise_for_status()
        return dict(resp.json())

    async def configure_rta_mmm(self, averages: int = 50) -> dict[str, Any]:
        """Configure REW's RTA for Moving Mic Method (RTA 1/48 octave, 16k FFT, Hann, Forever)."""
        payload = {
            "mode": "RTA 1/48 octave",
            "smoothing": "None",
            "fftLength": "16k",
            "window": "Hann",
            "averaging": "Forever",
            "stopAt": True,
            "stopAtValue": int(max(10, averages)),
            "maximumOverlap": "93.75%",
        }
        resp = await self.client.post("/rta/configuration", json=payload)
        if _is_pro_error(resp):
            record_event(
                "rew_bridge",
                "pro_required",
                {"endpoint": "POST /rta/configuration", "status_code": resp.status_code},
                level="WARN",
            )
            raise RewProRequiredError("Configuring RTA requires REW Pro.", resp.status_code)

        if resp.status_code in (400, 422):
            try:
                modes_resp = await self._get_with_retry("/rta/configuration/modes", retries=0)
                if modes_resp.status_code == 200 and modes_resp.content:
                    modes_raw = modes_resp.json()
                    modes_list = [str(m) for m in modes_raw] if isinstance(modes_raw, list) else []
                    fallback_mode = next(
                        (m for m in modes_list if "rta 1/48" in m.lower()),
                        next((m for m in modes_list if "rta 1/24" in m.lower()), None),
                    )
                    if fallback_mode and fallback_mode != payload["mode"]:
                        payload["mode"] = fallback_mode
                        resp = await self.client.post("/rta/configuration", json=payload)
                        if _is_pro_error(resp):
                            raise RewProRequiredError("Configuring RTA requires REW Pro.", resp.status_code)
            except RewProRequiredError:
                raise
            except Exception:
                pass

        resp.raise_for_status()
        out = dict(resp.json()) if resp.content else dict(payload)
        out.setdefault("mode", payload["mode"])
        self._last_rta_fft_length = parse_fft_length(out.get("fftLength") or payload.get("fftLength"))
        return out

    async def run_rta_command(self, command: str) -> dict[str, Any]:
        """Issue an RTA command ('Start', 'Stop', 'Reset averaging', 'Save current', etc.)."""
        resp = await self.client.post("/rta/command", json={"command": command})
        if _is_pro_error(resp) or resp.status_code == 405:
            record_event(
                "rew_bridge",
                "pro_required",
                {"endpoint": "POST /rta/command", "command": command, "status_code": resp.status_code},
                level="WARN",
            )
            raise RewProRequiredError(f"RTA command '{command}' requires REW Pro.", resp.status_code)
        resp.raise_for_status()
        return dict(resp.json()) if resp.content else {}

    async def start_pink_noise_generator(
        self,
        level_dbfs: float = -20.0,
        highpass_hz: Optional[float] = None,
        lowpass_hz: float = 20000.0,
    ) -> bool:
        """Select, band-limit, level-set, and play REW's built-in pink noise generator."""
        try:
            sig_resp = await self.client.post("/generator/signal", json={"signal": "pinknoise"})
            if _is_pro_error(sig_resp) or sig_resp.status_code in (401, 402, 403, 404, 405):
                return False
            if not (200 <= sig_resp.status_code < 300):
                return False

            if highpass_hz is not None and float(highpass_hz) > 20.0:
                cfg_payload: dict[str, Any] = {
                    "type": "Custom",
                    "customLowCut": True,
                    "customLowCutFreq": int(round(highpass_hz)),
                    "customHighCut": True,
                    "customHighCutFreq": int(round(lowpass_hz)),
                    "customFilterOrder": 4,
                }
            else:
                cfg_payload = {"type": "Full range"}

            cfg_resp = await self.client.post("/generator/signals/pinknoise/configuration", json=cfg_payload)
            if _is_pro_error(cfg_resp) or not (200 <= cfg_resp.status_code < 300):
                return False

            lvl_resp = await self.client.post(
                "/generator/level",
                json={"value": float(min(level_dbfs, -6.0)), "unit": "dBFS"},
            )
            if _is_pro_error(lvl_resp) or not (200 <= lvl_resp.status_code < 300):
                return False

            play_resp = await self.client.post("/generator/command", json={"command": "Play"})
            return 200 <= play_resp.status_code < 300 and not _is_pro_error(play_resp)
        except Exception:
            return False

    async def stop_generator(self) -> None:
        """Best-effort stop of REW's built-in signal generator."""
        try:
            await self.client.post("/generator/command", json={"command": "Stop"})
        except Exception:
            pass

    async def get_rta_captured_data(self) -> Optional[FrequencyResponseData]:
        """Fetch latest RTA spectrum FR data, or None if REW reports no data yet."""
        resp = await self._get_with_retry("/rta/captured-data")
        resp.raise_for_status()
        data = resp.json()
        if not isinstance(data, dict):
            return None
        mag_b64 = data.get("magnitude") if "magnitude" in data else data.get("magnitudes")
        if not mag_b64:
            record_event("rew_bridge", "rta_empty_data", {}, level="WARN")
            return None
        phase_b64 = data.get("phase") if "phase" in data else data.get("phases")
        try:
            magnitudes = decode_base64_float32(mag_b64)
            phases = decode_base64_float32(phase_b64)
        except Exception as exc:
            record_event("rew_bridge", "rta_decode_error", {"error": str(exc)}, level="ERROR")
            raise
        start_freq = float(data.get("startFreq", data.get("startFreqHz", 20.0)))
        ppo_raw = data.get("ppo")
        ppo = int(ppo_raw) if ppo_raw is not None else None
        freq_step_raw = data.get("freqStep", data.get("freqStepHz"))
        freq_step = float(freq_step_raw) if freq_step_raw is not None else None

        freqs, axis_mode = resolve_rta_frequency_axis(
            count=len(magnitudes),
            start_freq_hz=start_freq,
            ppo=ppo,
            freq_step_hz=freq_step,
            sample_rate_hz=self._last_sample_rate_hz,
            fft_length=self._last_rta_fft_length,
        )
        freqs, magnitudes, phases, _ = sanitize_frequency_response(freqs, magnitudes, phases)
        record_event(
            "rew_bridge",
            "rta_captured_meta",
            {
                "startFreq": start_freq,
                "ppo": ppo,
                "freqStep": freq_step,
                "axis_mode": axis_mode,
                "unit": str(data.get("unit") or "SPL"),
                "smoothing": str(data.get("smoothing") or "None"),
                "totalSamplesProcessed": data.get("totalSamplesProcessed"),
                "points": len(freqs),
                "f_min": round(float(freqs[0]), 3) if freqs else None,
                "f_max": round(float(freqs[-1]), 2) if freqs else None,
            },
        )
        return FrequencyResponseData(
            frequencies_hz=freqs,
            magnitude_db=magnitudes,
            phase_deg=phases,
            start_freq_hz=start_freq,
            ppo=ppo,
            freq_step_hz=freq_step,
            smoothing=str(data.get("smoothing") or "None"),
            unit=str(data.get("unit") or "SPL"),
        )
