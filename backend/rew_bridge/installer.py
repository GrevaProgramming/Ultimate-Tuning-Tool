"""One-click download and silent installation of Room EQ Wizard (REW) v5.40+."""

from __future__ import annotations

import asyncio
import os
import re
import subprocess
import tempfile
from pathlib import Path
from typing import Optional

import httpx
from pydantic import BaseModel

from backend.config import AppConfig, save_config
from backend.paths import get_user_data_dir
from backend.rew_bridge.launcher import _clean_child_env, discover_rew_executable, ensure_rew_running
from backend.rew_bridge.version_guard import (
    VERIFIED_REW_INSTALLER_SHA256,
    VERIFIED_REW_INSTALLER_URL,
    VERIFIED_REW_VERSION,
    close_running_rew_gracefully,
    verify_file_sha256,
    wait_for_rew_exit,
)

FALLBACK_REW_VERSION = VERIFIED_REW_VERSION
FALLBACK_REW_INSTALLER_URL = VERIFIED_REW_INSTALLER_URL
REW_INSTALLER_INDEX_URLS = (
    "https://www.roomeqwizard.com/installers/",
    "https://www.roomeqwizard.com/",
)

_INSTALLER_RE = re.compile(
    r"""(?:https?://www\.roomeqwizard\.com)?(/installers/|)(REW_windows-x64_5_(\d+)[^\s"'<>]*\.exe)""",
    re.IGNORECASE,
)


def resolve_rew_install_dir(config: AppConfig) -> Path:
    """Reuse the existing REW install folder (saved or discovered) so no second copy appears."""
    candidates: list[Path] = []
    if config.rew_executable_path:
        candidates.append(Path(config.rew_executable_path))
    try:
        discovered, _ = discover_rew_executable(config.rew_executable_path)
        if discovered is not None:
            candidates.append(Path(discovered))
    except Exception:
        pass
    for exe in candidates:
        if exe.is_file():
            return exe.parent
    return Path(os.environ.get("LOCALAPPDATA", str(get_user_data_dir()))) / "Programs" / "REW"


def _dir_is_writable(path: Path) -> bool:
    try:
        path.mkdir(parents=True, exist_ok=True)
        probe = path / ".utt_write_probe"
        probe.write_text("x")
        probe.unlink()
        return True
    except Exception:
        return False


def build_uac_installer_command(installer_path: Path, target_dir: Path) -> str:
    """Build a PowerShell Start-Process -Verb RunAs command that preserves spaces in -dir."""
    safe_exe = str(installer_path).replace("'", "''")
    safe_dir = str(target_dir).replace('"', "").replace("'", "''")
    arg_list = f'-q -dir "{safe_dir}"'
    return (
        f"$p = Start-Process -FilePath '{safe_exe}' -ArgumentList '{arg_list}' "
        f"-Verb RunAs -Wait -PassThru; exit $p.ExitCode"
    )


def run_installer_with_uac_fallback(installer_path: Path, target_dir: Path, cwd: Path) -> int:
    """Run the install4j installer silently; elevate via UAC (runas) if the target is not writable."""
    args = ["-q", "-dir", str(target_dir)]
    if os.name == "nt" and not _dir_is_writable(target_dir):
        cmd = build_uac_installer_command(installer_path, target_dir)
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", cmd],
            cwd=str(cwd),
            env=_clean_child_env(),
            capture_output=True,
            timeout=600,
        )
        return proc.returncode
    proc = subprocess.run(
        [str(installer_path), *args],
        cwd=str(cwd),
        env=_clean_child_env(),
        capture_output=True,
        timeout=240,
    )
    return proc.returncode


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

    def start_verified(self, config: AppConfig) -> RewInstallProgress:
        if self._task is not None and not self._task.done():
            return self.get_status()
        self.progress = RewInstallProgress(
            state="downloading",
            progress_pct=5,
            version=VERIFIED_REW_VERSION,
            message=f"Closing REW and preparing verified REW v{VERIFIED_REW_VERSION} installer...",
        )
        self._task = asyncio.create_task(self.install_verified_pinned(config))
        return self.get_status()

    async def install_verified_pinned(
        self,
        config: AppConfig,
        download_dir: Optional[Path] = None,
        transport: Optional[httpx.AsyncBaseTransport] = None,
        skip_exec: bool = False,
    ) -> RewInstallProgress:
        """Close REW gracefully, download pinned REW installer into %TEMP%, verify SHA-256, and install."""
        try:
            await close_running_rew_gracefully(config.rew_base_url, transport=transport)
            if transport is None and not skip_exec and not await wait_for_rew_exit():
                raise RuntimeError(
                    "REW is still open. Please close Room EQ Wizard (including any save prompts) and try again."
                )
            dl_dir = download_dir or (Path(tempfile.gettempdir()) / "utt_rew_installers")
            dl_dir.mkdir(parents=True, exist_ok=True)
            installer_name = VERIFIED_REW_INSTALLER_URL.rsplit("/", 1)[-1]
            installer_path = dl_dir / installer_name

            self.progress = RewInstallProgress(
                state="downloading",
                progress_pct=15,
                version=VERIFIED_REW_VERSION,
                message=f"Downloading verified REW v{VERIFIED_REW_VERSION} installer...",
            )
            async with httpx.AsyncClient(
                timeout=300.0,
                follow_redirects=True,
                transport=transport,
                headers={"User-Agent": "UTT/1.5.0"},
            ) as client:
                async with client.stream("GET", VERIFIED_REW_INSTALLER_URL) as resp:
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
                                self.progress.progress_pct = 15 + int(min(1.0, received / total) * 50)

            if not verify_file_sha256(installer_path, VERIFIED_REW_INSTALLER_SHA256):
                raise RuntimeError(
                    f"SHA-256 checksum verification failed for '{installer_name}' — aborting installation for safety."
                )

            if not skip_exec:
                target_dir = resolve_rew_install_dir(config)
                self.progress = RewInstallProgress(
                    state="installing",
                    progress_pct=75,
                    version=VERIFIED_REW_VERSION,
                    message=f"Installing REW v{VERIFIED_REW_VERSION} into {target_dir} (Windows may ask for permission)...",
                )

                rc = await asyncio.to_thread(run_installer_with_uac_fallback, installer_path, target_dir, dl_dir)
                if rc != 0:
                    raise RuntimeError(f"REW silent installer exited with code {rc}.")

                rew_exe = target_dir / "roomeqwizard.exe"
                if not rew_exe.is_file():
                    discovered, _ = discover_rew_executable(None)
                    if discovered is None:
                        raise RuntimeError("REW installer finished, but roomeqwizard.exe was not found.")
                    rew_exe = discovered

                config.rew_executable_path = str(rew_exe.resolve())
                config.dismissed_rew_version = None
                save_config(config)

                self.progress = RewInstallProgress(
                    state="installing",
                    progress_pct=92,
                    version=VERIFIED_REW_VERSION,
                    installed_path=config.rew_executable_path,
                    message=f"Reconnecting UTT to REW v{VERIFIED_REW_VERSION}...",
                )
                try:
                    await ensure_rew_running(config, launch_if_needed=True, transport=transport)
                except Exception:
                    pass

            self.progress = RewInstallProgress(
                state="done",
                progress_pct=100,
                version=VERIFIED_REW_VERSION,
                installed_path=config.rew_executable_path,
                message=f"Verified REW v{VERIFIED_REW_VERSION} installed and ready!",
            )
            return self.get_status()
        except Exception as exc:
            self.progress = RewInstallProgress(
                state="error",
                progress_pct=0,
                version=VERIFIED_REW_VERSION,
                message="Verified REW installation failed.",
                error=str(exc),
            )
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
