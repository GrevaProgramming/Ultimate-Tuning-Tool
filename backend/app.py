"""FastAPI application for REW Car Tuner.

Serves both the JSON API (/api/*) and, in production / frozen builds, the built
React frontend from frontend/dist using frozen-executable-safe resource paths.
"""

from __future__ import annotations

import asyncio
import os
from contextlib import asynccontextmanager
from pathlib import Path
import time
from typing import Optional
from urllib.parse import urlparse

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from backend.audio.generator import TestSignalPlayer
from backend.audio.monitor import LiveMicMeter
from backend.config import AppConfig, load_config, save_config
from backend.diagnostics import (
    collect_environment_snapshot,
    diagnostic_context,
    export_diagnostic_bundle,
    extract_session_id_from_path,
    get_diagnostics_summary,
    query_events,
    record_crash,
    record_event,
)
from backend.paths import get_frontend_dist_dir, get_user_data_dir, is_frozen
from backend.rew_bridge.automation import RewBusyError, SweepCoordinator, WindowsUiaSweepTrigger
from backend.rew_bridge.client import REW_OFFLINE_DETAIL, RewApiClient, RewOfflineError, is_rew_offline_error
from backend.rew_bridge.installer import RewAutoInstaller, RewInstallProgress
from backend.rew_bridge.launcher import (
    RewNotFoundError,
    RewVersionUnsupportedError,
    check_rew_status,
    close_owned_rew,
    ensure_rew_running,
)
from backend.rew_bridge.models import MeasurementSummary, RewAudioDevicesStatus, RewDetectionStatus, SweepRequest, SweepResult
from backend.routes_phase2 import router as phase2_router
from backend.routes_phase3 import router as phase3_router
from backend.routes_phase4 import router as phase4_router
from backend.session.store import SessionStore
from backend.updater import (
    APP_VERSION,
    UpdateCheckResult,
    check_for_app_update,
    download_and_launch_update,
    schedule_process_exit,
)


class RewPathUpdateRequest(BaseModel):
    """Manual path override supplied by the user from the first-run picker."""

    executable_path: str


class RewDeviceSyncRequest(BaseModel):
    """Desired UTT audio input/output devices to match and apply inside REW."""

    input_device: Optional[str] = None
    output_device: Optional[str] = None


class RewVersionDismissRequest(BaseModel):
    """Persist user acknowledgment for a specific REW version mismatch."""

    version: str


class AppUpdateInstallRequest(BaseModel):
    installer_url: str
    asset_name: str = "UTT-Setup-update.exe"
    expected_sha256: Optional[str] = None


_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


def _extract_host_from_header(value: Optional[str], *, is_url: bool = False) -> Optional[str]:
    if not value or not value.strip():
        return None
    raw = value.strip()
    try:
        parsed = urlparse(raw if is_url else f"http://{raw}")
        host = parsed.hostname
        return host.strip().lower() if host else None
    except Exception:
        return None


def _validate_loopback_update_request(request: Request) -> None:
    host = _extract_host_from_header(request.headers.get("host"), is_url=False)
    if host not in _LOOPBACK_HOSTS:
        raise HTTPException(
            status_code=403,
            detail="Self-update install requires a loopback Host header (127.0.0.1, localhost, or [::1]).",
        )
    origin = request.headers.get("origin")
    if origin is not None:
        origin_host = _extract_host_from_header(origin, is_url=True)
        if origin_host not in _LOOPBACK_HOSTS:
            raise HTTPException(
                status_code=403,
                detail="Self-update install rejected: non-loopback Origin header.",
            )
    referer = request.headers.get("referer")
    if referer is not None:
        referer_host = _extract_host_from_header(referer, is_url=True)
        if referer_host not in _LOOPBACK_HOSTS:
            raise HTTPException(
                status_code=403,
                detail="Self-update install rejected: non-loopback Referer header.",
            )


class ClientErrorReport(BaseModel):
    kind: str = "error"
    message: str = ""
    source: Optional[str] = None
    lineno: Optional[int] = None
    colno: Optional[int] = None
    stack: Optional[str] = None
    url: Optional[str] = None


def create_app(config: Optional[AppConfig] = None) -> FastAPI:
    """Create and configure the FastAPI application instance."""

    @asynccontextmanager
    async def _lifespan(_app: FastAPI):
        try:
            yield
        finally:
            try:
                _app.state.signal_player.stop()
            except Exception:
                pass
            try:
                _app.state.mic_meter.stop()
            except Exception:
                pass
            close_owned_rew()

    app = FastAPI(title="Ultimate Tuning Tool (UTT)", version=APP_VERSION, lifespan=_lifespan)
    app.state.config = config or load_config()
    app.state.store = SessionStore()
    app.state.signal_player = TestSignalPlayer()
    app.state.mic_meter = LiveMicMeter()
    app.state.rew_installer = RewAutoInstaller()

    @app.exception_handler(RewOfflineError)
    async def handle_rew_offline_error(_request: Request, exc: RewOfflineError) -> JSONResponse:
        return JSONResponse(
            status_code=503,
            content={"detail": str(exc) or REW_OFFLINE_DETAIL, "rew_not_running": True},
        )

    record_event("startup", "app_initialized", collect_environment_snapshot(app.state.config))

    app.add_middleware(
        CORSMiddleware,
        allow_origins=["http://127.0.0.1:5173", "http://localhost:5173"],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.middleware("http")
    async def silent_request_logger(request: Request, call_next):  # type: ignore[no-untyped-def]
        path = request.url.path
        if not path.startswith("/api/"):
            return await call_next(request)
        scenario_id = request.headers.get("X-UTT-Scenario-Id")
        session_id = extract_session_id_from_path(path)
        t0 = time.perf_counter()
        with diagnostic_context(scenario_id=scenario_id, session_id=session_id):
            try:
                response = await call_next(request)
            except Exception as exc:
                duration_ms = round((time.perf_counter() - t0) * 1000.0, 2)
                record_crash(
                    "fastapi_http",
                    exc,
                    {
                        "method": request.method,
                        "path": path,
                        "duration_ms": duration_ms,
                        "session_id": session_id,
                    },
                )
                raise
            status_code = response.status_code
            skip_routine = status_code < 400 and (
                path == "/api/health"
                or path.startswith("/api/internal/diag/")
                or path.startswith("/api/audio/mic-meter")
            )
            if not skip_routine:
                duration_ms = round((time.perf_counter() - t0) * 1000.0, 2)
                level = "ERROR" if status_code >= 500 else ("WARN" if status_code >= 400 else "INFO")
                record_event(
                    "http",
                    f"{request.method} {path}",
                    {
                        "method": request.method,
                        "path": path,
                        "status_code": status_code,
                        "duration_ms": duration_ms,
                        "session_id": session_id,
                    },
                    level=level,
                )
            return response

    @app.get("/api/health")
    async def health() -> dict[str, object]:
        return {
            "status": "ok",
            "version": APP_VERSION,
            "frozen": is_frozen(),
            "user_data_dir": str(get_user_data_dir()),
        }

    @app.post("/api/internal/diag/client-error")
    async def post_internal_client_error(payload: ClientErrorReport) -> dict[str, bool]:
        record_event("client", payload.kind, payload.model_dump(), level="ERROR")
        return {"recorded": True}

    @app.get("/api/internal/diag/summary")
    async def get_internal_diag_summary() -> dict[str, object]:
        return get_diagnostics_summary(app.state.config)

    @app.get("/api/internal/diag/events")
    async def get_internal_diag_events(
        session_id: Optional[str] = None,
        scenario_id: Optional[str] = None,
        category: Optional[str] = None,
        level: Optional[str] = None,
        limit: int = 500,
    ) -> dict[str, object]:
        events = query_events(
            session_id=session_id,
            scenario_id=scenario_id,
            category=category,
            level=level,
            limit=limit,
        )
        return {"count": len(events), "events": events}

    @app.post("/api/internal/diag/bundle")
    async def post_internal_diag_bundle() -> dict[str, object]:
        bundle_path = export_diagnostic_bundle(store=app.state.store, config=app.state.config)
        return {"bundle_path": str(bundle_path), "size_bytes": bundle_path.stat().st_size}

    @app.get("/api/app/update-check", response_model=UpdateCheckResult)
    async def get_app_update_check() -> UpdateCheckResult:
        return await check_for_app_update(current_version=APP_VERSION)

    @app.post("/api/app/update-install")
    async def post_app_update_install(request: Request, payload: AppUpdateInstallRequest) -> dict[str, object]:
        _validate_loopback_update_request(request)
        transport = getattr(request.app.state, "update_transport", None)
        expected_sha256 = payload.expected_sha256
        if not expected_sha256 and transport is None:
            try:
                check_res = await check_for_app_update(current_version=APP_VERSION)
                if check_res.expected_sha256 and (
                    check_res.installer_url == payload.installer_url
                    or (
                        check_res.asset_name
                        and payload.installer_url.rstrip("/").endswith("/" + check_res.asset_name)
                    )
                ):
                    expected_sha256 = check_res.expected_sha256
            except Exception:
                pass
        try:
            res = await download_and_launch_update(
                installer_url=payload.installer_url,
                asset_name=payload.asset_name,
                launch=True,
                transport=transport,
                expected_sha256=expected_sha256,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=f"Auto-update rejected: {exc}") from exc
        except Exception as exc:
            raise HTTPException(status_code=502, detail=f"Auto-update failed: {exc}") from exc
        if is_frozen() and res.get("launched"):
            schedule_process_exit(delay_s=0.6)
        return res

    @app.get("/api/rew/status", response_model=RewDetectionStatus)
    async def get_rew_status() -> RewDetectionStatus:
        transport = getattr(app.state, "rew_transport", None)
        return await check_rew_status(app.state.config, transport=transport)

    @app.post("/api/rew/path", response_model=RewDetectionStatus)
    async def set_rew_path(payload: RewPathUpdateRequest) -> RewDetectionStatus:
        exe = Path(payload.executable_path).expanduser()
        if not exe.is_file():
            raise HTTPException(status_code=400, detail=f"Executable not found: {exe}")
        app.state.config.rew_executable_path = str(exe.resolve())
        save_config(app.state.config)
        transport = getattr(app.state, "rew_transport", None)
        return await check_rew_status(app.state.config, persist_if_discovered=False, transport=transport)

    @app.post("/api/rew/launch", response_model=RewDetectionStatus)
    async def launch_rew() -> RewDetectionStatus:
        transport = getattr(app.state, "rew_transport", None)
        try:
            return await ensure_rew_running(app.state.config, launch_if_needed=True, transport=transport)
        except RewNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except RewVersionUnsupportedError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except TimeoutError as exc:
            raise HTTPException(status_code=504, detail=str(exc)) from exc

    @app.post("/api/rew/auto-install", response_model=RewInstallProgress)
    async def start_rew_auto_install() -> RewInstallProgress:
        return app.state.rew_installer.start(app.state.config)

    @app.get("/api/rew/auto-install/status", response_model=RewInstallProgress)
    async def get_rew_auto_install_status() -> RewInstallProgress:
        return app.state.rew_installer.get_status()

    @app.post("/api/rew/install-verified", response_model=RewInstallProgress)
    async def start_rew_verified_install() -> RewInstallProgress:
        return app.state.rew_installer.start_verified(app.state.config)

    @app.post("/api/rew/version-warning/dismiss", response_model=RewDetectionStatus)
    async def dismiss_rew_version_warning(payload: RewVersionDismissRequest) -> RewDetectionStatus:
        app.state.config.dismissed_rew_version = payload.version.strip()
        save_config(app.state.config)
        transport = getattr(app.state, "rew_transport", None)
        return await check_rew_status(app.state.config, persist_if_discovered=False, transport=transport)

    @app.get("/api/rew/audio-devices", response_model=RewAudioDevicesStatus)
    async def get_rew_audio_devices() -> RewAudioDevicesStatus:
        transport = getattr(app.state, "rew_transport", None)
        base_url = "http://rew.sim" if transport is not None else app.state.config.rew_base_url
        try:
            async with RewApiClient(base_url=base_url, timeout=3.0, transport=transport) as client:
                return await client.get_active_audio_devices()
        except Exception as exc:
            return RewAudioDevicesStatus(reachable=False, detail=str(exc))

    @app.post("/api/rew/audio-devices/sync", response_model=RewAudioDevicesStatus)
    async def sync_rew_audio_devices(payload: RewDeviceSyncRequest) -> RewAudioDevicesStatus:
        store = getattr(app.state, "store", None)
        if store is not None:
            if payload.input_device and payload.input_device.strip():
                store.set_setting("last_input_device", payload.input_device)
            if payload.output_device and payload.output_device.strip():
                store.set_setting("last_output_device", payload.output_device)
        with app.state.mic_meter.suspended():
            transport = getattr(app.state, "rew_transport", None)
            base_url = "http://rew.sim" if transport is not None else app.state.config.rew_base_url
            try:
                if transport is None and os.name == "nt":
                    await asyncio.to_thread(WindowsUiaSweepTrigger().dismiss_blocking_dialogs)
                async with RewApiClient(base_url=base_url, timeout=3.0, transport=transport) as client:
                    return await client.sync_audio_devices(
                        input_device=payload.input_device,
                        output_device=payload.output_device,
                    )
            except Exception as exc:
                return RewAudioDevicesStatus(reachable=False, sync_warnings=[str(exc)], detail=str(exc))

    @app.get("/api/rew/measurements", response_model=list[MeasurementSummary])
    async def list_rew_measurements() -> list[MeasurementSummary]:
        transport = getattr(app.state, "rew_transport", None)
        base_url = "http://rew.sim" if transport is not None else app.state.config.rew_base_url
        try:
            async with RewApiClient(base_url=base_url, transport=transport) as client:
                return await client.list_measurements()
        except Exception as exc:
            if is_rew_offline_error(exc):
                raise RewOfflineError() from exc
            raise HTTPException(status_code=502, detail=f"Failed to list REW measurements: {exc}") from exc

    @app.post("/api/rew/sweep", response_model=SweepResult)
    async def trigger_sweep(request: SweepRequest) -> SweepResult:
        with app.state.mic_meter.suspended():
            transport = getattr(app.state, "rew_transport", None)
            base_url = "http://rew.sim" if transport is not None else app.state.config.rew_base_url
            uia_trigger = getattr(app.state, "rew_uia_trigger", None)
            try:
                async with RewApiClient(base_url=base_url, transport=transport) as client:
                    coordinator = SweepCoordinator(
                        client=client,
                        config=app.state.config,
                        uia_trigger=uia_trigger,
                        poll_interval_s=0.02 if transport is not None else 0.25,
                    )
                    result, _ = await coordinator.capture_sweep(request)
                    return result
            except HTTPException:
                raise
            except Exception as exc:
                if is_rew_offline_error(exc):
                    raise RewOfflineError() from exc
                if isinstance(exc, RewBusyError):
                    raise HTTPException(status_code=409, detail=str(exc)) from exc
                raise HTTPException(status_code=502, detail=f"REW sweep failed: {exc}") from exc

    app.include_router(phase2_router)
    app.include_router(phase3_router)
    app.include_router(phase4_router)

    if os.environ.get("UTT_DEV_SIM") == "1":
        from dev_sim.sim_bridge import attach_dev_sim

        attach_dev_sim(app)

    dist_dir = get_frontend_dist_dir()
    if dist_dir.is_dir():
        assets_dir = dist_dir / "assets"
        if assets_dir.is_dir():
            app.mount("/assets", StaticFiles(directory=str(assets_dir)), name="assets")

        index_html = dist_dir / "index.html"

        @app.get("/{full_path:path}")
        async def serve_spa(full_path: str) -> FileResponse:
            if full_path.startswith("api/"):
                raise HTTPException(status_code=404, detail="API endpoint not found")
            candidate = (dist_dir / full_path).resolve()
            if full_path and candidate.is_file() and candidate.is_relative_to(dist_dir.resolve()):
                return FileResponse(str(candidate))
            if index_html.is_file():
                return FileResponse(str(index_html))
            raise HTTPException(status_code=404, detail="Frontend build not found")

    return app


app = create_app()
