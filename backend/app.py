"""FastAPI application for REW Car Tuner.

Serves both the JSON API (/api/*) and, in production / frozen builds, the built
React frontend from frontend/dist using frozen-executable-safe resource paths.
"""

from __future__ import annotations

from pathlib import Path
from typing import Optional

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from backend.audio.generator import TestSignalPlayer
from backend.config import AppConfig, load_config, save_config
from backend.paths import get_frontend_dist_dir, get_user_data_dir, is_frozen
from backend.rew_bridge.automation import SweepCoordinator
from backend.rew_bridge.client import RewApiClient
from backend.rew_bridge.launcher import (
    RewNotFoundError,
    RewVersionUnsupportedError,
    check_rew_status,
    ensure_rew_running,
)
from backend.rew_bridge.models import MeasurementSummary, RewDetectionStatus, SweepRequest, SweepResult
from backend.routes_phase2 import router as phase2_router
from backend.routes_phase3 import router as phase3_router
from backend.routes_phase4 import router as phase4_router
from backend.session.store import SessionStore


class RewPathUpdateRequest(BaseModel):
    """Manual path override supplied by the user from the first-run picker."""

    executable_path: str


def create_app(config: Optional[AppConfig] = None) -> FastAPI:
    """Create and configure the FastAPI application instance."""
    app = FastAPI(title="REW Car Tuner", version="0.2.0")
    app.state.config = config or load_config()
    app.state.store = SessionStore()
    app.state.signal_player = TestSignalPlayer()

    app.add_middleware(
        CORSMiddleware,
        allow_origins=["http://127.0.0.1:5173", "http://localhost:5173"],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.get("/api/health")
    async def health() -> dict[str, object]:
        return {
            "status": "ok",
            "version": "0.2.0",
            "frozen": is_frozen(),
            "user_data_dir": str(get_user_data_dir()),
        }

    @app.get("/api/rew/status", response_model=RewDetectionStatus)
    async def get_rew_status() -> RewDetectionStatus:
        return await check_rew_status(app.state.config)

    @app.post("/api/rew/path", response_model=RewDetectionStatus)
    async def set_rew_path(payload: RewPathUpdateRequest) -> RewDetectionStatus:
        exe = Path(payload.executable_path).expanduser()
        if not exe.is_file():
            raise HTTPException(status_code=400, detail=f"Executable not found: {exe}")
        app.state.config.rew_executable_path = str(exe.resolve())
        save_config(app.state.config)
        return await check_rew_status(app.state.config, persist_if_discovered=False)

    @app.post("/api/rew/launch", response_model=RewDetectionStatus)
    async def launch_rew() -> RewDetectionStatus:
        try:
            return await ensure_rew_running(app.state.config, launch_if_needed=True)
        except RewNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except RewVersionUnsupportedError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except TimeoutError as exc:
            raise HTTPException(status_code=504, detail=str(exc)) from exc

    @app.get("/api/rew/measurements", response_model=list[MeasurementSummary])
    async def list_rew_measurements() -> list[MeasurementSummary]:
        async with RewApiClient(base_url=app.state.config.rew_base_url) as client:
            return await client.list_measurements()

    @app.post("/api/rew/sweep", response_model=SweepResult)
    async def trigger_sweep(request: SweepRequest) -> SweepResult:
        async with RewApiClient(base_url=app.state.config.rew_base_url) as client:
            coordinator = SweepCoordinator(client=client, config=app.state.config)
            result, _ = await coordinator.capture_sweep(request)
            return result

    app.include_router(phase2_router)
    app.include_router(phase3_router)
    app.include_router(phase4_router)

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
