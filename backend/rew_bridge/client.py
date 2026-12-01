"""Async REST client for Room EQ Wizard (REW v5.40+ API on localhost:4735)."""

from __future__ import annotations

import time
from typing import Any, Optional

import httpx
import numpy as np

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

    async def get_version(self) -> dict[str, Any]:
        resp = await self.client.get("/version")
        resp.raise_for_status()
        return dict(resp.json())

    async def get_openapi_spec(self) -> Optional[dict[str, Any]]:
        for path in ("/doc.json", "/openapi.json", "/swagger.json"):
            resp = await self.client.get(path)
            if resp.status_code == 200:
                return dict(resp.json())
        return None

    async def list_measurements(self) -> list[MeasurementSummary]:
        resp = await self.client.get("/measurements")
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
        resp = await self.client.get(f"/measurements/{measurement_id}")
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
        resp = await self.client.get(f"/measurements/{measurement_id}/frequency-response", params=params)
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
        resp = await self.client.get(f"/measurements/{measurement_id}/impulse-response", params=params)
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
        if samples:
            peak_idx = int(np.argmax(np.abs(np.asarray(samples, dtype=np.float64))))
            peak_time_ms = (start_time + peak_idx * sample_interval) * 1000.0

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
        resp = await self.client.get(f"/measurements/{measurement_id}/distortion", params=params)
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

    async def configure_measure_pre_sweep(self, request: SweepRequest) -> None:
        """Best-effort configuration of level/notes/naming on REW before sweep."""
        if request.level_dbfs is not None:
            r = await self.client.post("/measure/level", json={"value": request.level_dbfs, "unit": "dBFS"})
            if r.status_code >= 400 and not _is_pro_error(r):
                r.raise_for_status()
        if request.notes:
            await self.client.post("/measure/notes", json=request.notes)
        if request.label:
            await self.client.post(
                "/measure/naming",
                json={"title": request.label, "namingOption": "Use title only"},
            )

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

    # ---- RTA / Moving Mic Method (MMM) endpoints ----

    async def get_rta_status(self) -> dict[str, Any]:
        resp = await self.client.get("/rta/status")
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
        resp = await self.client.get("/rta/captured-data")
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
