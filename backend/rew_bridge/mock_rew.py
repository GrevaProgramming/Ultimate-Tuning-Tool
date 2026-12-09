"""Offline mock REW v5.40+ REST API server matching REW 5.40 Beta 152 schemas."""

from __future__ import annotations

import uuid
from typing import Any

import numpy as np
from fastapi import FastAPI, HTTPException, Query
from pydantic import BaseModel

from backend.acoustic.timing import detect_first_arrival_ms
from backend.rew_bridge.codec import encode_base64_float32


class MockMeasurementRecord(BaseModel):
    uuid: str
    index: int
    title: str
    notes: str = ""
    start_freq: float = 20.0
    ppo: int = 96
    point_count: int = 960


def _synthesize_car_driver_response(
    point_count: int = 960,
    start_freq: float = 20.0,
    ppo: int = 96,
) -> tuple[list[float], list[float], list[float], dict[str, Any]]:
    """Generate realistic synthetic car-audio midbass FR, phase, impulse, and distortion."""
    idx = np.arange(point_count, dtype=np.float64)
    freqs = start_freq * np.power(2.0, idx / float(ppo))

    lf_rolloff = -12.0 * np.maximum(0.0, np.log2(65.0 / np.maximum(freqs, 10.0)))
    hf_rolloff = -12.0 * np.maximum(0.0, np.log2(np.maximum(freqs, 10.0) / 3500.0))
    null_dip = -14.0 * np.exp(-0.5 * ((freqs - 185.0) / 9.0) ** 2)
    spike_peak = 8.5 * np.exp(-0.5 * ((freqs - 620.0) / 20.0) ** 2)

    mags = 78.0 + lf_rolloff + hf_rolloff + null_dip + spike_peak
    phases = (-180.0 * np.sin(np.log2(freqs / 100.0) * 1.4)).astype(np.float64)

    sample_rate = 48000.0
    n_samples = 2048
    peak_sample = int(0.0032 * sample_rate)
    t_rel = np.arange(n_samples) - peak_sample
    impulse = np.where(
        t_rel >= 0,
        95.0 * np.exp(-t_rel / 18.0) * np.cos(t_rel * 0.45),
        0.05 * np.sin(t_rel),
    )

    dist_rows: list[list[float]] = []
    for k in range(0, 120):
        f = 20.0 * (2.0 ** (k / 12.0))
        if f > 20000.0:
            break
        thd = 0.35 + (14.0 / (1.0 + (f / 55.0) ** 4))
        h2 = thd * 0.65
        h3 = thd * 0.45
        dist_rows.append(
            [
                round(f, 2),
                round(78.0 - max(0.0, 65.0 - f) * 0.2, 2),
                round(thd, 3),
                0.2,
                round(thd + 0.2, 3),
                round(h2, 3),
                round(h3, 3),
            ]
        )

    distortion = {
        "type": "TD+N",
        "columnHeaders": [
            "Frequency",
            "Fundamental (dB)",
            "THD (%)",
            "N (%)",
            "THD+N (%)",
            "H2 (%)",
            "H3 (%)",
        ],
        "data": dist_rows,
    }
    return mags.tolist(), phases.tolist(), impulse.tolist(), distortion


def create_mock_rew_app(pro_licensed: bool = False) -> FastAPI:
    """Create a FastAPI app mimicking REW 5.40 Beta 152 REST endpoints."""
    app = FastAPI(title="Mock REW API", version="5.40.0")
    measurements: dict[str, MockMeasurementRecord] = {}
    state: dict[str, Any] = {
        "title": "",
        "notes": "",
        "sweep_config": {
            "startFreq": 20.0,
            "endFreq": 20000.0,
            "length": "256k",
            "timingReference": "None",
        },
        "audio": {
            "driver": "Java",
            "inputDevice": "Default Input",
            "outputDevice": "Default Output",
            "sampleRate": 48000,
        },
    }

    def add_synthetic_measurement(title: str = "Mock_Midbass_Raw", notes: str = "") -> MockMeasurementRecord:
        next_idx = len(measurements) + 1
        rec = MockMeasurementRecord(
            uuid=str(uuid.uuid4()),
            index=next_idx,
            title=title or state["title"] or f"Sweep_{next_idx}",
            notes=notes or state["notes"],
        )
        measurements[str(next_idx)] = rec
        return rec

    app.state.add_synthetic_measurement = add_synthetic_measurement
    app.state.pro_licensed = pro_licensed

    @app.get("/version")
    def version() -> dict[str, Any]:
        return {"message": "5.40 Beta 152 API 0.9.9-mock"}

    @app.get("/doc.json")
    def doc_json() -> dict[str, Any]:
        return app.openapi()

    @app.get("/measurements")
    def list_measurements() -> dict[str, Any]:
        return {
            key: {
                "title": rec.title,
                "uuid": rec.uuid,
                "notes": rec.notes,
                "hasImpulseResponse": True,
                "hasMinimumPhase": False,
            }
            for key, rec in measurements.items()
        }

    def _find(measurement_id: str) -> tuple[str, MockMeasurementRecord]:
        if measurement_id in measurements:
            return measurement_id, measurements[measurement_id]
        for key, rec in measurements.items():
            if rec.uuid == measurement_id:
                return key, rec
        raise HTTPException(status_code=404, detail="Measurement not found")

    @app.get("/measurements/{measurement_id}")
    def get_measurement(measurement_id: str) -> dict[str, Any]:
        _, rec = _find(measurement_id)
        return {
            "title": rec.title,
            "uuid": rec.uuid,
            "notes": rec.notes,
            "hasImpulseResponse": True,
            "hasMinimumPhase": False,
        }

    @app.delete("/measurements/{measurement_id}")
    def delete_measurement(measurement_id: str) -> dict[str, Any]:
        key, _ = _find(measurement_id)
        measurements.pop(key, None)
        return {"deleted": True, "id": key}

    @app.get("/measurements/{measurement_id}/frequency-response")
    def get_fr(
        measurement_id: str,
        smoothing: str = Query(default="1/48"),
        unit: str = Query(default="SPL"),
    ) -> dict[str, Any]:
        _, rec = _find(measurement_id)
        mags, phases, _, _ = _synthesize_car_driver_response(rec.point_count, rec.start_freq, rec.ppo)
        return {
            "smoothing": smoothing,
            "unit": unit,
            "startFreq": rec.start_freq,
            "ppo": rec.ppo,
            "magnitude": encode_base64_float32(mags),
            "phase": encode_base64_float32(phases),
        }

    @app.get("/measurements/{measurement_id}/impulse-response")
    def get_ir(
        measurement_id: str,
        unit: str = Query(default="percent"),
        normalised: bool = Query(default=False),
    ) -> dict[str, Any]:
        _, rec = _find(measurement_id)
        _, _, impulse, _ = _synthesize_car_driver_response(rec.point_count, rec.start_freq, rec.ppo)
        arrival_ms, arrival_method = detect_first_arrival_ms(impulse, 1.0 / 48000.0, 0.0)
        return {
            "unit": unit,
            "sampleInterval": 1.0 / 48000.0,
            "sampleRate": 48000,
            "startTime": 0.0,
            "timingReference": "No timing ref",
            "timingOffset": round(arrival_ms, 3) if arrival_ms is not None else 3.2,
            "arrivalMethod": arrival_method,
            "data": encode_base64_float32(impulse),
        }

    @app.get("/measurements/{measurement_id}/distortion")
    def get_dist(
        measurement_id: str,
        unit: str = Query(default="percent"),
        ppo: int = Query(default=12),
    ) -> dict[str, Any]:
        _, rec = _find(measurement_id)
        _, _, _, distortion = _synthesize_car_driver_response(rec.point_count, rec.start_freq, rec.ppo)
        return distortion

    @app.post("/measure/level")
    def set_level(payload: dict[str, Any]) -> dict[str, Any]:
        if "value" not in payload:
            raise HTTPException(status_code=400, detail={"message": "No level value in request"})
        return {"message": "Level set"}

    @app.post("/measure/notes")
    def set_notes(payload: Any) -> dict[str, Any]:
        state["notes"] = str(payload)
        return {"message": "Notes set"}

    @app.post("/measure/naming")
    def set_naming(payload: dict[str, Any]) -> dict[str, Any]:
        state["title"] = str(payload.get("title", ""))
        return {"message": f"Options processed, next name: {state['title']}"}

    @app.get("/measure/sweep/configuration")
    def get_sweep_config() -> dict[str, Any]:
        return dict(state["sweep_config"])

    @app.post("/measure/sweep/configuration")
    def set_sweep_config(payload: dict[str, Any]) -> dict[str, Any]:
        state["sweep_config"].update(payload)
        return dict(state["sweep_config"])

    @app.post("/measure/timing")
    def set_timing_ref(payload: dict[str, Any]) -> dict[str, Any]:
        if "timingReference" in payload:
            state["sweep_config"]["timingReference"] = payload["timingReference"]
        return {"timingReference": state["sweep_config"].get("timingReference", "None")}

    @app.get("/audio")
    def get_audio_info() -> dict[str, Any]:
        return dict(state["audio"])

    @app.get("/audio/driver")
    def get_audio_driver() -> dict[str, Any]:
        return {"driver": state["audio"]["driver"]}

    @app.get("/audio/sample-rate")
    def get_audio_sample_rate() -> dict[str, Any]:
        return {"sampleRate": state["audio"]["sampleRate"]}

    @app.get("/audio/asio/device")
    def get_asio_device() -> dict[str, Any]:
        return {"device": state["audio"].get("asioDevice") or state["audio"]["outputDevice"]}

    @app.post("/audio/asio/device")
    def set_asio_device(payload: dict[str, Any]) -> dict[str, Any]:
        dev = str(payload.get("device") or payload.get("name") or "")
        if dev:
            state["audio"]["asioDevice"] = dev
            state["audio"]["inputDevice"] = dev
            state["audio"]["outputDevice"] = dev
        return {"device": state["audio"].get("asioDevice", "")}

    @app.get("/audio/java/input-device")
    def get_java_input() -> dict[str, Any]:
        return {"device": state["audio"]["inputDevice"]}

    @app.post("/audio/java/input-device")
    def set_java_input(payload: dict[str, Any]) -> dict[str, Any]:
        dev = str(payload.get("device") or payload.get("name") or "")
        if dev:
            state["audio"]["inputDevice"] = dev
        return {"device": state["audio"]["inputDevice"]}

    @app.get("/audio/java/output-device")
    def get_java_output() -> dict[str, Any]:
        return {"device": state["audio"]["outputDevice"]}

    @app.post("/audio/java/output-device")
    def set_java_output(payload: dict[str, Any]) -> dict[str, Any]:
        dev = str(payload.get("device") or payload.get("name") or "")
        if dev:
            state["audio"]["outputDevice"] = dev
        return {"device": state["audio"]["outputDevice"]}

    @app.get("/input-levels/last-levels")
    @app.get("/input-levels")
    def get_input_levels() -> dict[str, Any]:
        return {"inputPeakDbfs": -8.5, "clipped": False, "headroomDb": 8.5}

    @app.post("/measure/command", status_code=202)
    def trigger_measure_cmd(payload: dict[str, Any]) -> dict[str, Any]:
        if not app.state.pro_licensed:
            raise HTTPException(status_code=401, detail="A Pro upgrade license is required for this action")
        rec = add_synthetic_measurement(title=state["title"] or f"Pro_Sweep_{len(measurements) + 1}")
        return {"message": "Starting measurement", "uuid": rec.uuid}

    @app.post("/measurements/{measurement_id}/command")
    def measurement_command(measurement_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        _find(measurement_id)
        return {"status": "ok", "command": payload.get("command")}

    @app.delete("/measurements/{measurement_id}")
    def delete_measurement(measurement_id: str) -> dict[str, Any]:
        key, rec = _find(measurement_id)
        del measurements[key]
        return {"deleted": rec.uuid}

    rta_state: dict[str, Any] = {
        "running": False,
        "has_data": False,
        "config": {
            "mode": "Spectrum",
            "smoothing": "None",
            "fftLength": "64k",
            "window": "Rectangular",
            "averaging": "Forever",
            "stopAt": True,
            "stopAtValue": 50,
            "maximumOverlap": "93.75%",
        },
    }
    app.state.rta_state = rta_state

    @app.get("/rta/status")
    def rta_status() -> dict[str, Any]:
        return {"enabled": True, "running": rta_state["running"]}

    @app.get("/rta/commands")
    def rta_commands() -> list[str]:
        return ["Start", "Stop", "Reset averaging", "Save current", "Save peak", "Save both"]

    @app.get("/rta/configuration")
    def get_rta_config() -> dict[str, Any]:
        return dict(rta_state["config"])

    @app.post("/rta/configuration")
    def set_rta_config(payload: dict[str, Any]) -> dict[str, Any]:
        if not app.state.pro_licensed:
            raise HTTPException(status_code=401, detail="A Pro upgrade license is required for this action")
        rta_state["config"].update(payload)
        return dict(rta_state["config"])

    @app.post("/rta/command")
    def rta_command(payload: dict[str, Any]) -> dict[str, Any]:
        if not app.state.pro_licensed:
            raise HTTPException(status_code=401, detail="A Pro upgrade license is required for this action")
        cmd = str(payload.get("command", ""))
        if cmd == "Start":
            rta_state["running"] = True
            rta_state["has_data"] = True
        elif cmd == "Stop":
            rta_state["running"] = False
        elif cmd == "Reset averaging":
            rta_state["has_data"] = False
        return {"message": f"RTA {cmd} executed"}

    @app.get("/rta/captured-data")
    def rta_captured_data() -> dict[str, Any]:
        if not rta_state["has_data"]:
            return {"message": "There is no data"}
        mags, _, _, _ = _synthesize_car_driver_response(960, 20.0, 96)
        return {
            "smoothing": "None",
            "unit": "SPL",
            "startFreq": 20.0,
            "ppo": 96,
            "magnitude": encode_base64_float32(mags),
            "phase": "",
        }

    return app
