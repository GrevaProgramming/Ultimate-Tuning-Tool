"""Async REST client for Room EQ Wizard (REW v5.40+ API on localhost:4735)."""

from __future__ import annotations

import asyncio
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
)
from backend.rew_bridge.models import (
    DistortionData,
    FrequencyResponseData,
    ImpulseResponseData,
    MeasurementBundle,
    MeasurementSummary,
    RewAudioDevicesStatus,
    SweepRequest,
)


class RewApiError(RuntimeError):
    """Base error for REW REST API failures."""

    def __init__(self, message: str, status_code: Optional[int] = None) -> None:
        super().__init__(message)
        self.status_code = status_code


class RewProRequiredError(RewApiError):
    """Raised when an API endpoint requires a REW Pro upgrade license."""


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

    async def __aenter__(self) -> "RewApiClient":
        self._client = httpx.AsyncClient(
            base_url=self.base_url,
            timeout=self.timeout,
            transport=self._transport,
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

        freqs = build_frequency_axis(
            count=len(magnitudes),
            start_freq_hz=start_freq,
            ppo=ppo,
            freq_step_hz=freq_step,
        )
        freqs, magnitudes, phases, _ = sanitize_frequency_response(freqs, magnitudes, phases)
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
            drv_resp = await self._get_with_retry("/audio/driver")
            if drv_resp.status_code == 200 and drv_resp.content:
                reachable = True
                try:
                    driver = self._extract_device_name(drv_resp.json())
                except Exception:
                    txt = (drv_resp.text or "").strip()
                    if txt:
                        driver = txt
        except Exception:
            pass

        try:
            resp = await self._get_with_retry("/audio")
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
        except Exception:
            pass

        if sample_rate is None:
            try:
                sr_resp = await self._get_with_retry("/audio/sample-rate")
                if sr_resp.status_code == 200 and sr_resp.content:
                    reachable = True
                    sr_data = sr_resp.json()
                    if isinstance(sr_data, (int, float)) and sr_data > 0:
                        sample_rate = float(sr_data)
                    elif isinstance(sr_data, dict):
                        sr_val = sr_data.get("sampleRate") or sr_data.get("sampleRateHz") or sr_data.get("value")
                        if isinstance(sr_val, (int, float)) and sr_val > 0:
                            sample_rate = float(sr_val)
            except Exception:
                pass

        is_asio = bool(driver and "asio" in driver.lower())
        if is_asio:
            try:
                asio_resp = await self._get_with_retry("/audio/asio/device")
                if asio_resp.status_code == 200 and asio_resp.content:
                    reachable = True
                    asio_dev = self._extract_device_name(asio_resp.json())
                    if asio_dev:
                        in_dev = in_dev or asio_dev
                        out_dev = out_dev or asio_dev
            except Exception:
                pass
            in_paths: tuple[str, ...] = ("/audio/asio/input-device",)
            out_paths: tuple[str, ...] = ("/audio/asio/output-device",)
        else:
            in_paths = ("/audio/java/input-device",)
            out_paths = ("/audio/java/output-device",)

        for path in in_paths:
            if in_dev:
                break
            try:
                resp = await self._get_with_retry(path)
                if resp.status_code == 200 and resp.content:
                    reachable = True
                    in_dev = self._extract_device_name(resp.json())
            except Exception:
                pass

        for path in out_paths:
            if out_dev:
                break
            try:
                resp = await self._get_with_retry(path)
                if resp.status_code == 200 and resp.content:
                    reachable = True
                    out_dev = self._extract_device_name(resp.json())
            except Exception:
                pass

        return RewAudioDevicesStatus(
            reachable=reachable,
            driver=driver,
            input_device=in_dev,
            output_device=out_dev,
            sample_rate_hz=sample_rate,
        )

    async def set_active_audio_devices(
        self,
        input_device: Optional[str] = None,
        output_device: Optional[str] = None,
    ) -> tuple[bool, list[str]]:
        """Best-effort push of UTT's selected input/output devices to REW."""
        warnings: list[str] = []
        pushed_any = False
        cur = await self.get_active_audio_devices()
        use_asio = bool(cur.driver and "asio" in cur.driver.lower())

        if use_asio:
            asio_target = output_device or input_device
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

        for kind, val in (("input", input_device), ("output", output_device)):
            if not val:
                continue
            path = f"/audio/java/{kind}-device"
            try:
                resp = await self.client.post(path, json={"device": val})
                if 200 <= resp.status_code < 300:
                    pushed_any = True
                else:
                    warnings.append(f"REW did not switch {kind} device to '{val}' (HTTP {resp.status_code}).")
            except Exception as exc:
                warnings.append(f"Could not push {kind} device '{val}' to REW: {exc}")
        return pushed_any, warnings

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
        """Configure REW's RTA for Moving Mic Method (unsmoothed, Spectrum, Forever)."""
        payload = {
            "mode": "Spectrum",
            "smoothing": "None",
            "fftLength": "64k",
            "window": "Rectangular",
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
        resp.raise_for_status()
        return dict(resp.json()) if resp.content else payload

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

        freqs = build_frequency_axis(
            count=len(magnitudes),
            start_freq_hz=start_freq,
            ppo=ppo,
            freq_step_hz=freq_step,
        )
        freqs, magnitudes, phases, _ = sanitize_frequency_response(freqs, magnitudes, phases)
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
