"""Simulated REW REST server + dev-only /api/dev/sim/* control API (UTT_DEV_SIM=1 only)."""

from __future__ import annotations

from typing import Any, Optional
import uuid

from fastapi import APIRouter, FastAPI, HTTPException, Query, Request
import httpx
from pydantic import BaseModel, Field

from backend.acoustic.timing import detect_first_arrival_ms
from backend.diagnostics import record_event
from backend.rew_bridge.automation import SweepTriggerBackend
from backend.rew_bridge.codec import encode_base64_float32
from dev_sim.faults import (
    CabinNullSpec,
    FaultInjector,
    ProtocolFaultSpec,
    SimScenarioConfig,
    TraceOverrideSpec,
)
from dev_sim.virtual_car import VirtualCar


class SimMeasurementRecord(BaseModel):
    uuid: str
    index: int
    title: str
    notes: str = ""
    channel_id: Optional[str] = None
    stage: str = "raw_baseline"
    level_dbfs: float = -25.0
    use_acoustic_timing_ref: bool = False
    pass_number: int = 1
    payload: dict[str, Any] = Field(default_factory=dict)


class SimRewState:
    """Shared state connecting UTT's virtual REW API, VirtualCar physics, and FaultInjector."""

    def __init__(self, scenario: Optional[SimScenarioConfig] = None) -> None:
        cfg = scenario or SimScenarioConfig()
        self.scenario: SimScenarioConfig = cfg.model_copy(deep=True)
        self.car = VirtualCar(cfg)
        self.faults = FaultInjector(
            protocol=cfg.protocol_faults,
            trace_overrides=cfg.trace_overrides,
        )
        self.measurements: dict[str, SimMeasurementRecord] = {}
        self.pending: dict[str, Any] = {
            "title": "",
            "notes": "",
            "level_dbfs": -25.0,
        }
        self.sweep_config: dict[str, Any] = {
            "startFreq": 20.0,
            "endFreq": 20000.0,
            "length": "256k",
            "timingReference": "None",
        }
        self.audio_devices: dict[str, Any] = {
            "driver": "Java",
            "inputDevice": "Default Input",
            "outputDevice": "Default Output",
            "sampleRate": 48000,
        }
        self.rta: dict[str, Any] = {
            "running": False,
            "has_data": False,
            "last_label": "Full_System",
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
        self.loaded_cal_paths: list[str] = []

    def reset(self, scenario: Optional[SimScenarioConfig] = None) -> None:
        cfg = scenario or SimScenarioConfig()
        self.scenario = cfg.model_copy(deep=True)
        self.car.reset_from_scenario(cfg)
        self.faults.reset(protocol=cfg.protocol_faults, trace_overrides=cfg.trace_overrides)
        self.measurements.clear()
        self.pending = {"title": "", "notes": "", "level_dbfs": -25.0}
        self.rta["running"] = False
        self.rta["has_data"] = False
        self.rta["last_label"] = "Full_System"
        self.loaded_cal_paths.clear()
        self.sweep_config = {
            "startFreq": 20.0,
            "endFreq": 20000.0,
            "length": "256k",
            "timingReference": "None",
        }
        self.audio_devices = {
            "driver": "Java",
            "inputDevice": "Default Input",
            "outputDevice": "Default Output",
            "sampleRate": 48000,
        }

    def _infer_stage_from_title(self, title: str) -> str:
        low = title.lower()
        if "nearfield" in low or "nf_distortion" in low:
            return "nearfield_distortion"
        if "phase" in low:
            return "phase"
        if "mmm" in low:
            return "mmm_eq"
        if "lp_ta" in low or "listening_position" in low:
            pass_n = self._infer_pass_number(title)
            return "lp_ta_pass2" if pass_n >= 2 else "lp_ta_pass1"
        if "full_system" in low or "verify" in low:
            return "full_system_verify"
        return "raw"

    def _infer_pass_number(self, title: str) -> int:
        if "pass" in title.lower():
            for token in title.replace("_", " ").split():
                if token.lower().startswith("pass") and token[4:].isdigit():
                    return int(token[4:])
        return 1

    def trigger_sweep_measurement(self, title: Optional[str] = None) -> SimMeasurementRecord:
        next_idx = len(self.measurements) + 1
        meas_title = title or str(self.pending.get("title") or "") or f"Sim_Sweep_{next_idx}"
        cid = self.car._infer_channel_from_label(meas_title) or next(iter(self.car.drivers.keys()), "FL_Midbass")
        stage = self._infer_stage_from_title(meas_title)
        pass_num = self._infer_pass_number(meas_title)
        level_dbfs = float(self.pending.get("level_dbfs", -25.0))
        if "_sub_align_" in meas_title.lower():
            combined_ids = [
                d_id for d_id, drv in self.car.drivers.items() if drv.driver_type in ("subwoofer", "midbass")
            ]
            payload = self.car.measure_combined_sweep(
                combined_ids,
                level_dbfs=level_dbfs,
                stage="sub_align",
            )
            stage = "sub_align"
        else:
            overrides = self.faults.find_trace_overrides(cid, stage=stage, pass_number=pass_num)
            payload = self.car.measure_sweep(
                cid,
                level_dbfs=level_dbfs,
                stage=stage,
                use_acoustic_timing_ref=True,
                overrides=overrides,
            )
        rec = SimMeasurementRecord(
            uuid=str(uuid.uuid4()),
            index=next_idx,
            title=meas_title,
            notes=str(self.pending.get("notes") or ""),
            channel_id=cid,
            stage=stage,
            level_dbfs=level_dbfs,
            use_acoustic_timing_ref=True,
            pass_number=pass_num,
            payload=payload,
        )
        self.measurements[str(next_idx)] = rec
        return rec


class SimUiaTrigger(SweepTriggerBackend):
    """Virtual SweepTriggerBackend handling Free-tier UIA sweep & RTA hotkey fallbacks."""

    def __init__(self, state: SimRewState) -> None:
        self.state = state

    def trigger_rew_measure(self) -> None:
        self.state.trigger_sweep_measurement()

    def trigger_rew_rta(self, action: str = "toggle") -> None:
        act = action.lower()
        if act == "start":
            self.state.rta["running"] = True
            self.state.rta["has_data"] = True
        elif act == "stop":
            self.state.rta["running"] = False
        elif act in ("reset", "reset averaging"):
            self.state.rta["has_data"] = False
        else:
            self.state.rta["running"] = not bool(self.state.rta["running"])
            if self.state.rta["running"]:
                self.state.rta["has_data"] = True

    def dismiss_blocking_dialogs(self) -> int:
        return 0


def create_sim_rew_app(state: SimRewState) -> FastAPI:
    """Create the simulated REW 5.40+ REST server backed by SimRewState."""
    rew = FastAPI(title="Simulated REW 5.40 API", version="5.40.0-sim")

    def _guard_protocol(path: str) -> None:
        if path == "/version":
            if state.faults.check_startup_connect_refused():
                raise httpx.ConnectError("Simulated REW connection refused during startup")
            if state.faults.check_startup_503():
                raise HTTPException(status_code=503, detail="REW API starting up (503)")
        if state.faults.check_disconnect(path):
            raise httpx.RemoteProtocolError(f"Simulated mid-session disconnect on {path}")
        if state.faults.check_timeout(path):
            raise httpx.ReadTimeout(f"Simulated REW timeout on {path}")
        if state.faults.check_http_500(path):
            raise HTTPException(status_code=500, detail=f"Simulated REW 500 error on {path}")
        if state.faults.check_http_403(path):
            raise HTTPException(status_code=403, detail="Simulated REW 403 Pro upgrade required")

    def _find(measurement_id: str) -> tuple[str, SimMeasurementRecord]:
        if measurement_id in state.measurements:
            return measurement_id, state.measurements[measurement_id]
        for key, rec in state.measurements.items():
            if rec.uuid == measurement_id:
                return key, rec
        raise HTTPException(status_code=404, detail="Measurement not found")

    @rew.get("/version")
    def version() -> dict[str, Any]:
        _guard_protocol("/version")
        return {"message": "5.40 Beta 152 API 0.9.9-dev-sim"}

    @rew.get("/measurements")
    def list_measurements() -> dict[str, Any]:
        _guard_protocol("/measurements")
        return {
            key: {
                "title": rec.title,
                "uuid": rec.uuid,
                "notes": rec.notes,
                "hasImpulseResponse": True,
                "hasMinimumPhase": False,
                "clipped": bool(rec.payload.get("metadata", {}).get("clipped", False)),
                "headroom_db": float(rec.payload.get("metadata", {}).get("headroom_db", 6.5)),
            }
            for key, rec in state.measurements.items()
        }

    @rew.get("/measurements/{measurement_id}")
    def get_measurement(measurement_id: str) -> dict[str, Any]:
        _guard_protocol(f"/measurements/{measurement_id}")
        _, rec = _find(measurement_id)
        meta = rec.payload.get("metadata", {})
        return {
            "title": rec.title,
            "uuid": rec.uuid,
            "notes": rec.notes,
            "hasImpulseResponse": True,
            "hasMinimumPhase": False,
            "clipped": bool(meta.get("clipped", False)),
            "headroom_db": float(meta.get("headroom_db", 6.5)),
        }

    @rew.get("/measurements/{measurement_id}/frequency-response")
    def get_fr(
        measurement_id: str,
        smoothing: str = Query(default="1/48"),
        unit: str = Query(default="SPL"),
    ) -> dict[str, Any]:
        path = f"/measurements/{measurement_id}/frequency-response"
        _guard_protocol(path)
        _, rec = _find(measurement_id)
        if state.faults.check_malformed_base64(path):
            return {
                "smoothing": smoothing,
                "unit": unit,
                "startFreq": rec.payload["start_freq_hz"],
                "ppo": rec.payload["ppo"],
                "magnitude": "NOT_VALID_BASE64_!!!",
                "phase": "BAD",
            }
        return {
            "smoothing": smoothing,
            "unit": unit,
            "startFreq": rec.payload["start_freq_hz"],
            "ppo": rec.payload["ppo"],
            "magnitude": encode_base64_float32(rec.payload["magnitude_db"]),
            "phase": encode_base64_float32(rec.payload["phase_deg"]),
        }

    @rew.get("/measurements/{measurement_id}/impulse-response")
    def get_ir(
        measurement_id: str,
        unit: str = Query(default="percent"),
        normalised: bool = Query(default=False),
    ) -> dict[str, Any]:
        path = f"/measurements/{measurement_id}/impulse-response"
        _guard_protocol(path)
        _, rec = _find(measurement_id)
        if state.faults.check_malformed_base64(path):
            return {
                "unit": unit,
                "sampleInterval": 1.0 / 48000.0,
                "sampleRate": 48000,
                "startTime": 0.0,
                "timingOffset": rec.payload.get("peak_time_ms", 3.2),
                "data": "BAD_IR_B64!",
            }
        arrival_ms, arrival_method = detect_first_arrival_ms(rec.payload["impulse_samples"], 1.0 / 48000.0, 0.0)
        timing_ms = round(arrival_ms, 3) if arrival_ms is not None else rec.payload.get("peak_time_ms", 3.2)
        return {
            "unit": unit,
            "sampleInterval": 1.0 / 48000.0,
            "sampleRate": 48000,
            "startTime": 0.0,
            "timingReference": "Acoustic timing ref",
            "timingOffset": timing_ms,
            "arrivalMethod": arrival_method,
            "data": encode_base64_float32(rec.payload["impulse_samples"]),
        }

    @rew.get("/measurements/{measurement_id}/distortion")
    def get_dist(
        measurement_id: str,
        unit: str = Query(default="percent"),
        ppo: int = Query(default=12),
    ) -> dict[str, Any]:
        path = f"/measurements/{measurement_id}/distortion"
        _guard_protocol(path)
        _, rec = _find(measurement_id)
        if state.faults.protocol.missing_distortion_columns:
            return {"type": "TD+N", "columnHeaders": ["Frequency"], "data": [[100.0]]}
        return {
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
            "data": rec.payload["distortion_rows"],
        }

    @rew.post("/measure/level")
    def set_level(payload: dict[str, Any]) -> dict[str, Any]:
        _guard_protocol("/measure/level")
        if "value" not in payload:
            raise HTTPException(status_code=400, detail={"message": "No level value in request"})
        state.pending["level_dbfs"] = float(payload["value"])
        return {"message": "Level set"}

    @rew.post("/measure/notes")
    def set_notes(payload: Any) -> dict[str, Any]:
        _guard_protocol("/measure/notes")
        state.pending["notes"] = str(payload)
        return {"message": "Notes set"}

    @rew.post("/measure/naming")
    def set_naming(payload: dict[str, Any]) -> dict[str, Any]:
        _guard_protocol("/measure/naming")
        title = str(payload.get("title", ""))
        state.pending["title"] = title
        state.rta["last_label"] = title or state.rta.get("last_label", "Full_System")
        return {"message": f"Options processed, next name: {title}"}

    @rew.get("/measure/sweep/configuration")
    def get_sweep_config() -> dict[str, Any]:
        _guard_protocol("/measure/sweep/configuration")
        return dict(state.sweep_config)

    @rew.post("/measure/sweep/configuration")
    def set_sweep_config(payload: dict[str, Any]) -> dict[str, Any]:
        _guard_protocol("/measure/sweep/configuration")
        state.sweep_config.update(payload)
        return dict(state.sweep_config)

    @rew.post("/measure/timing")
    def set_timing_ref(payload: dict[str, Any]) -> dict[str, Any]:
        _guard_protocol("/measure/timing")
        if "timingReference" in payload:
            state.sweep_config["timingReference"] = payload["timingReference"]
        return {"timingReference": state.sweep_config.get("timingReference", "None")}

    @rew.get("/audio")
    def get_audio_info() -> dict[str, Any]:
        _guard_protocol("/audio")
        return dict(state.audio_devices)

    @rew.get("/audio/driver")
    def get_audio_driver() -> dict[str, Any]:
        _guard_protocol("/audio/driver")
        return {"driver": state.audio_devices["driver"]}

    @rew.get("/audio/sample-rate")
    def get_audio_sample_rate() -> dict[str, Any]:
        _guard_protocol("/audio/sample-rate")
        return {"sampleRate": state.audio_devices["sampleRate"]}

    @rew.get("/audio/asio/device")
    def get_asio_device() -> dict[str, Any]:
        _guard_protocol("/audio/asio/device")
        return {"device": state.audio_devices.get("asioDevice") or state.audio_devices["outputDevice"]}

    @rew.post("/audio/asio/device")
    def set_asio_device(payload: dict[str, Any]) -> dict[str, Any]:
        _guard_protocol("/audio/asio/device")
        dev = str(payload.get("device") or payload.get("name") or "")
        if dev:
            state.audio_devices["asioDevice"] = dev
            state.audio_devices["inputDevice"] = dev
            state.audio_devices["outputDevice"] = dev
        return {"device": state.audio_devices.get("asioDevice", "")}

    @rew.get("/audio/java/input-device")
    def get_java_input() -> dict[str, Any]:
        _guard_protocol("/audio/java/input-device")
        return {"device": state.audio_devices["inputDevice"]}

    @rew.post("/audio/java/input-device")
    def set_java_input(payload: dict[str, Any]) -> dict[str, Any]:
        _guard_protocol("/audio/java/input-device")
        dev = str(payload.get("device") or payload.get("name") or "")
        if dev:
            state.audio_devices["inputDevice"] = dev
        return {"device": state.audio_devices["inputDevice"]}

    @rew.get("/audio/java/output-device")
    def get_java_output() -> dict[str, Any]:
        _guard_protocol("/audio/java/output-device")
        return {"device": state.audio_devices["outputDevice"]}

    @rew.post("/audio/java/output-device")
    def set_java_output(payload: dict[str, Any]) -> dict[str, Any]:
        _guard_protocol("/audio/java/output-device")
        dev = str(payload.get("device") or payload.get("name") or "")
        if dev:
            state.audio_devices["outputDevice"] = dev
        return {"device": state.audio_devices["outputDevice"]}

    @rew.get("/input-levels/last-levels")
    @rew.get("/input-levels")
    def get_input_levels() -> dict[str, Any]:
        _guard_protocol("/input-levels")
        return {"inputPeakDbfs": -6.5, "clipped": False, "headroomDb": 6.5}

    @rew.post("/measure/command", status_code=202)
    def trigger_measure_cmd(payload: dict[str, Any]) -> dict[str, Any]:
        _guard_protocol("/measure/command")
        if not state.faults.protocol.pro_licensed:
            raise HTTPException(status_code=401, detail="A Pro upgrade license is required for this action")
        max_lim = state.faults.protocol.max_measurements_limit
        if max_lim is not None and len(state.measurements) >= int(max_lim):
            raise HTTPException(
                status_code=409,
                detail=f"Maximum number of measurements ({max_lim}) reached in REW.",
            )
        rec = state.trigger_sweep_measurement()
        return {"message": "Starting measurement", "uuid": rec.uuid}

    @rew.post("/measurements/{measurement_id}/command")
    def measurement_command(measurement_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        _guard_protocol(f"/measurements/{measurement_id}/command")
        _find(measurement_id)
        return {"status": "ok", "command": payload.get("command")}

    @rew.get("/audio/input-cal")
    def get_input_cal() -> dict[str, Any]:
        _guard_protocol("/audio/input-cal")
        if state.faults.protocol.rew_already_has_cal:
            return {"file": "umik1_rew_preloaded_90deg.cal", "enabled": True}
        if state.loaded_cal_paths:
            return {"file": state.loaded_cal_paths[-1], "enabled": True}
        return {"file": "", "enabled": False}

    @rew.post("/audio/input-cal")
    def set_input_cal(payload: dict[str, Any]) -> dict[str, Any]:
        _guard_protocol("/audio/input-cal")
        if state.faults.protocol.missing_cal_file_error:
            raise HTTPException(status_code=400, detail="Missing mic calibration file in REW")
        if not state.faults.protocol.pro_licensed:
            raise HTTPException(status_code=401, detail="A Pro upgrade license is required for this action")
        path = str(payload.get("file", ""))
        state.loaded_cal_paths.append(path)
        return {"message": f"Calibration loaded: {path}"}

    @rew.get("/rta/status")
    def rta_status() -> dict[str, Any]:
        _guard_protocol("/rta/status")
        return {"enabled": True, "running": state.rta["running"]}

    @rew.get("/rta/configuration")
    def get_rta_config() -> dict[str, Any]:
        _guard_protocol("/rta/configuration")
        return dict(state.rta["config"])

    @rew.post("/rta/configuration")
    def set_rta_config(payload: dict[str, Any]) -> dict[str, Any]:
        _guard_protocol("/rta/configuration")
        if not state.faults.protocol.pro_licensed:
            raise HTTPException(status_code=401, detail="A Pro upgrade license is required for this action")
        state.rta["config"].update(payload)
        return dict(state.rta["config"])

    @rew.post("/rta/command")
    def rta_command(payload: dict[str, Any]) -> dict[str, Any]:
        _guard_protocol("/rta/command")
        if not state.faults.protocol.pro_licensed:
            raise HTTPException(status_code=401, detail="A Pro upgrade license is required for this action")
        cmd = str(payload.get("command", ""))
        if cmd == "Start":
            state.rta["running"] = True
            state.rta["has_data"] = True
        elif cmd == "Stop":
            state.rta["running"] = False
        elif cmd == "Reset averaging":
            state.rta["has_data"] = False
        return {"message": f"RTA {cmd} executed"}

    @rew.get("/rta/captured-data")
    def rta_captured_data() -> dict[str, Any]:
        _guard_protocol("/rta/captured-data")
        if not state.rta["has_data"]:
            return {"message": "There is no data"}
        label = str(state.pending.get("title") or state.rta.get("last_label") or "Full_System")
        cid = "full_system" if "full_system" in label.lower() else (
            "cabin_ambient" if "ambient" in label.lower() else state.car._infer_channel_from_label(label)
        )
        stage = "ambient_baseline" if cid == "cabin_ambient" else (
            "full_system_verify" if cid == "full_system" else (
                "raw" if "_raw" in label.lower() else "mmm_eq"
            )
        )
        ovs = state.faults.find_trace_overrides(cid or "*", stage=stage, pass_number=None)
        if state.faults.check_malformed_base64("/rta/captured-data"):
            return {
                "smoothing": "None",
                "unit": "SPL",
                "startFreq": 20.0,
                "ppo": 96,
                "magnitude": "CORRUPTED_RTA_BASE64",
                "phase": "",
            }
        spec = state.car.measure_rta_spectrum(label, active_channel_id=cid, overrides=ovs)
        return {
            "smoothing": "None",
            "unit": "SPL",
            "startFreq": spec["start_freq_hz"],
            "ppo": spec["ppo"],
            "magnitude": encode_base64_float32(spec["magnitude_db"]),
            "phase": "",
        }

    return rew


# ---- Dev-Only /api/dev/sim/* Control Plane ----


class SyncDspRequest(BaseModel):
    session_id: Optional[str] = None
    channels: Optional[list[dict[str, Any]]] = None
    excluded_channels: Optional[list[str]] = None


class RtaLabelHintRequest(BaseModel):
    label: str
    clear_measurements: bool = False


def build_dev_sim_router(app: FastAPI) -> APIRouter:
    """Create the /api/dev/sim/* control router backed by app.state.sim_rew_state."""
    router = APIRouter(prefix="/api/dev/sim", tags=["dev-sim"])

    def _state() -> SimRewState:
        return app.state.sim_rew_state

    @router.post("/reset")
    async def sim_reset(scenario: Optional[SimScenarioConfig] = None) -> dict[str, Any]:
        st = _state()
        st.reset(scenario)
        record_event("dev_sim", "sim_reset", {"scenario": st.scenario.name, "topology": st.car.topology_preset})
        return {
            "status": "reset",
            "scenario": st.scenario.name,
            "topology_preset": st.car.topology_preset,
            "drivers": list(st.car.drivers.keys()),
        }

    @router.post("/sync-dsp")
    async def sim_sync_dsp(payload: SyncDspRequest) -> dict[str, Any]:
        st = _state()
        synced: list[str] = []
        if payload.session_id:
            session = app.state.store.get_session(payload.session_id)
            if session is None:
                raise HTTPException(status_code=404, detail=f"Session '{payload.session_id}' not found.")
            res = st.car.sync_from_session_channels(
                session.channels,
                peq_bands_by_channel=session.peq_bands_by_channel,
                apf_recommendations=session.apf_recommendations,
            )
            synced = list(res.keys())
        elif payload.channels:
            res = st.car.sync_from_session_channels(payload.channels)
            synced = list(res.keys())
        if payload.excluded_channels is not None:
            st.car.excluded_channels = set(payload.excluded_channels)
        record_event("dev_sim", "dsp_synced", {"synced_channels": synced, "excluded": sorted(st.car.excluded_channels)})
        return {
            "synced_channels": synced,
            "excluded_channels": sorted(st.car.excluded_channels),
            "dsp": {cid: ds.model_dump() for cid, ds in st.car.dsp.items()},
        }

    @router.post("/rta-label")
    async def sim_rta_label(payload: RtaLabelHintRequest) -> dict[str, Any]:
        """Set explicit RTA label hint when driving MmmCoordinator with non-Pro RTA fallback."""
        st = _state()
        st.rta["last_label"] = payload.label
        st.pending["title"] = payload.label
        if payload.clear_measurements:
            st.measurements.clear()
        return {"last_label": st.rta["last_label"]}

    @router.post("/faults")
    async def sim_set_faults(
        protocol: Optional[ProtocolFaultSpec] = None,
        trace_overrides: Optional[list[TraceOverrideSpec]] = None,
        append_overrides: bool = False,
    ) -> dict[str, Any]:
        st = _state()
        if protocol is not None:
            st.faults.protocol = protocol.model_copy(deep=True)
        if trace_overrides is not None:
            new_list = [o.model_copy(deep=True) for o in trace_overrides]
            if append_overrides:
                st.faults.trace_overrides.extend(new_list)
            else:
                st.faults.trace_overrides = new_list
        return {
            "protocol_faults": st.faults.protocol.model_dump(),
            "trace_overrides_count": len(st.faults.trace_overrides),
        }

    @router.post("/override-trace")
    async def sim_add_trace_override(override: TraceOverrideSpec) -> dict[str, Any]:
        st = _state()
        st.faults.trace_overrides.append(override.model_copy(deep=True))
        return {"trace_overrides_count": len(st.faults.trace_overrides)}

    @router.post("/add-null")
    async def sim_add_cabin_null(null_spec: CabinNullSpec) -> dict[str, Any]:
        st = _state()
        st.car.cabin.nulls.append(null_spec.model_copy(deep=True))
        return {"nulls_count": len(st.car.cabin.nulls)}

    @router.post("/clear-measurements")
    async def sim_clear_measurements() -> dict[str, Any]:
        st = _state()
        cleared = len(st.measurements)
        st.measurements.clear()
        return {"cleared": cleared}

    @router.get("/state")
    async def sim_get_state() -> dict[str, Any]:
        st = _state()
        return {
            "scenario": st.scenario.name,
            "topology_preset": st.car.topology_preset,
            "drivers": {cid: d.model_dump() for cid, d in st.car.drivers.items()},
            "dsp": {cid: d.model_dump() for cid, d in st.car.dsp.items()},
            "excluded_channels": sorted(st.car.excluded_channels),
            "measurements_count": len(st.measurements),
            "fault_log": st.faults.fault_log,
            "protocol_faults": st.faults.protocol.model_dump(),
        }

    return router


def attach_dev_sim(app: FastAPI, scenario: Optional[SimScenarioConfig] = None) -> SimRewState:
    """Attach the dev-only simulated REW bridge and /api/dev/sim/* endpoints onto app."""
    state = SimRewState(scenario)
    rew_app = create_sim_rew_app(state)
    app.state.sim_rew_state = state
    app.state.sim_rew_app = rew_app
    app.state.rew_transport = httpx.ASGITransport(app=rew_app)
    app.state.rew_uia_trigger = SimUiaTrigger(state)
    app.include_router(build_dev_sim_router(app))
    record_event("dev_sim", "attached", {"scenario": state.scenario.name})
    return state
