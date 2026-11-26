"""One-click download and silent installation of Room EQ Wizard (REW) v5.40+."""

from __future__ import annotations

import asyncio
import os
import re
import subprocess
from pathlib import Path
from typing import Optional

import httpx
from pydantic import BaseModel

from backend.config import AppConfig, save_config
from backend.paths import get_user_data_dir
from backend.rew_bridge.launcher import _clean_child_env, discover_rew_executable

FALLBACK_REW_VERSION = "5.40 beta 152"
FALLBACK_REW_INSTALLER_URL = (
    "https://www.roomeqwizard.com/installers/REW_windows-x64_5_40_beta_152.exe"
)
REW_INSTALLER_INDEX_URLS = (
    "https://www.roomeqwizard.com/installers/",
    "https://www.roomeqwizard.com/",
)

_INSTALLER_RE = re.compile(
    r"""(?:https?://www\.roomeqwizard\.com)?(/installers/|)(REW_windows-x64_5_(\d+)[^\s"'<>]*\.exe)""",
    re.IGNORECASE,
)


class RewInstallProgress(BaseModel):
    """Live state for background REW v5.40+ download and silent installation."""

    state: str = "idle"  # "idle" | "downloading" | "installing" | "done" | "error"
    progress_pct: int = 0
    message: str = "Ready to install REW v5.40+."
    version: Optional[str] = None
    installed_path: Optional[str] = None
    error: Optional[str] = None


def extract_rew_installer_url(html: str) -> Optional[tuple[str, str]]:
    """Parse the newest REW v5.40+ 64-bit Windows installer URL and version tag from HTML."""
    matches: list[tuple[tuple[int, ...], str, str]] = []
    for _prefix, filename, minor_str in _INSTALLER_RE.findall(html or ""):
        minor = int(minor_str)
        if minor < 40:
            continue
        ver_tail = filename.split("x64_", 1)[-1]
        nums = tuple(int(n) for n in re.findall(r"\d+", ver_tail))
        ver_label = ".".join(str(x) for x in nums[:3]) if len(nums) >= 2 else filename
        if "beta" in filename.lower() and len(nums) >= 3:
            ver_label = f"{nums[0]}.{nums[1]} beta {nums[2]}"
        url = f"https://www.roomeqwizard.com/installers/{filename}"
        matches.append((nums, url, ver_label))

    if not matches:
        return None
    matches.sort(key=lambda item: item[0], reverse=True)
    _, best_url, best_ver = matches[0]
    return best_url, best_ver


async def discover_latest_rew_installer_url(
    transport: Optional[httpx.AsyncBaseTransport] = None,
) -> tuple[str, str]:
    """Fetch the newest REW v5.40+ Windows x64 installer URL with safe static fallback."""
    async with httpx.AsyncClient(
        timeout=8.0,
        follow_redirects=True,
        transport=transport,
        headers={"User-Agent": "UTT/1.1.0"},
    ) as client:
        for index_url in REW_INSTALLER_INDEX_URLS:
            try:
                resp = await client.get(index_url)
                if resp.status_code == 200 and resp.text:
                    found = extract_rew_installer_url(resp.text)
                    if found is not None:
                        return found
            except Exception:
                continue
    return FALLBACK_REW_INSTALLER_URL, FALLBACK_REW_VERSION


class RewAutoInstaller:
    """Downloads and silently runs the REW v5.40+ Windows installer into per-user AppData."""

    def __init__(self) -> None:
        self.progress = RewInstallProgress()
        self._task: Optional[asyncio.Task[None]] = None

    def get_status(self) -> RewInstallProgress:
        return self.progress.model_copy()

    def start(self, config: AppConfig) -> RewInstallProgress:
        if self._task is not None and not self._task.done():
            return self.get_status()
        self.progress = RewInstallProgress(
            state="downloading",
            progress_pct=5,
            message="Resolving latest REW v5.40+ Windows installer...",
        )
        self._task = asyncio.create_task(self._run_install(config))
        return self.get_status()

    async def _run_install(self, config: AppConfig) -> None:
        try:
            url, ver = await discover_latest_rew_installer_url()
            self.progress = RewInstallProgress(
                state="downloading",
                progress_pct=15,
                version=ver,
                message=f"Downloading REW {ver} installer...",
            )

            dl_dir = get_user_data_dir() / "installers"
            dl_dir.mkdir(parents=True, exist_ok=True)
            installer_name = url.rsplit("/", 1)[-1] or "REW_Setup.exe"
            installer_path = dl_dir / installer_name

            async with httpx.AsyncClient(
                timeout=300.0,
                follow_redirects=True,
                headers={"User-Agent": "UTT/1.1.0"},
            ) as client:
                async with client.stream("GET", url) as resp:
                    resp.raise_for_status()
                    total = int(resp.headers.get("content-length") or 0)
                    received = 0
                    with installer_path.open("wb") as fh:
                        async for chunk in resp.aiter_bytes(chunk_size=131072):
                            if not chunk:
                                continue
                            fh.write(chunk)
                            received += len(chunk)
                            if total > 0:
                                pct = 15 + int(min(1.0, received / total) * 55)
                                mb = received / (1024 * 1024)
                                tot_mb = total / (1024 * 1024)
                                self.progress.progress_pct = pct
                                self.progress.message = f"Downloading REW {ver} ({mb:.1f} / {tot_mb:.1f} MB)..."

            header = installer_path.read_bytes()[:2]
            if header != b"MZ":
                raise RuntimeError("Downloaded REW installer is invalid (missing PE MZ header).")

            target_dir = Path(os.environ.get("LOCALAPPDATA", str(get_user_data_dir()))) / "Programs" / "REW"
            target_dir.mkdir(parents=True, exist_ok=True)

            self.progress = RewInstallProgress(
                state="installing",
                progress_pct=78,
                version=ver,
                message=f"Running silent REW {ver} installation into {target_dir}...",
            )

            def _exec_installer() -> int:
                proc = subprocess.run(
                    [str(installer_path), "-q", "-dir", str(target_dir)],
                    cwd=str(dl_dir),
                    env=_clean_child_env(),
                    capture_output=True,
                    timeout=240,
                )
                return proc.returncode

            rc = await asyncio.to_thread(_exec_installer)
            if rc != 0:
                raise RuntimeError(f"REW silent installer exited with code {rc}.")

            rew_exe = target_dir / "roomeqwizard.exe"
            if not rew_exe.is_file():
                discovered, _ = discover_rew_executable(None)
                if discovered is None:
                    raise RuntimeError("REW installer finished, but roomeqwizard.exe was not found.")
                rew_exe = discovered

            config.rew_executable_path = str(rew_exe.resolve())
            save_config(config)

            self.progress = RewInstallProgress(
                state="done",
                progress_pct=100,
                version=ver,
                installed_path=config.rew_executable_path,
                message=f"REW {ver} installed cleanly! Click Launch REW (-api) or continue.",
            )
        except Exception as exc:
            self.progress = RewInstallProgress(
                state="error",
                progress_pct=0,
                message="Automatic REW installation failed.",
                error=str(exc),
            )
