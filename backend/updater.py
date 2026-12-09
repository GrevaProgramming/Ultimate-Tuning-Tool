"""Application self-update check and silent installer launcher against GitHub Releases."""

from __future__ import annotations

import asyncio
import os
import re
import subprocess
from pathlib import Path
from typing import Any, Optional

import httpx
from pydantic import BaseModel

from backend.paths import get_user_data_dir
from backend.rew_bridge.launcher import _clean_child_env

APP_VERSION = "1.4.3"
GITHUB_REPO = "GrevaProgramming/Ultimate-Tuning-Tool"
GITHUB_RELEASES_LATEST_URL = f"https://api.github.com/repos/{GITHUB_REPO}/releases/latest"


class UpdateCheckResult(BaseModel):
    """Comparison of running UTT version against latest GitHub Release."""

    update_available: bool = False
    current_version: str = APP_VERSION
    latest_version: Optional[str] = None
    release_name: Optional[str] = None
    release_notes: str = ""
    release_url: Optional[str] = None
    installer_url: Optional[str] = None
    asset_name: Optional[str] = None
    error: Optional[str] = None


def parse_semver(version_str: Optional[str]) -> tuple[int, int, int]:
    """Extract numeric (major, minor, patch) from a version string or tag like 'v1.2.0'."""
    if not version_str:
        return (0, 0, 0)
    nums = [int(x) for x in re.findall(r"\d+", version_str)]
    while len(nums) < 3:
        nums.append(0)
    return (nums[0], nums[1], nums[2])


def _select_installer_asset(assets: list[dict[str, Any]]) -> tuple[Optional[str], Optional[str]]:
    exe_assets = [a for a in assets if str(a.get("name", "")).lower().endswith(".exe")]
    for a in exe_assets:
        if "utt-setup" in str(a.get("name", "")).lower():
            return str(a.get("browser_download_url")), str(a.get("name"))
    if exe_assets:
        first = exe_assets[0]
        return str(first.get("browser_download_url")), str(first.get("name"))
    return None, None


async def check_for_app_update(
    current_version: str = APP_VERSION,
    api_url: Optional[str] = None,
    transport: Optional[httpx.AsyncBaseTransport] = None,
) -> UpdateCheckResult:
    """Query GitHub Releases API for a newer version of Ultimate Tuning Tool."""
    url = api_url or GITHUB_RELEASES_LATEST_URL
    try:
        async with httpx.AsyncClient(
            timeout=4.0,
            follow_redirects=True,
            transport=transport,
            headers={"Accept": "application/vnd.github+json", "User-Agent": f"UTT/{current_version}"},
        ) as client:
            resp = await client.get(url)
            if resp.status_code == 404:
                return UpdateCheckResult(
                    update_available=False,
                    current_version=current_version,
                    latest_version=current_version,
                )
            resp.raise_for_status()
            data = resp.json()
    except Exception as exc:
        return UpdateCheckResult(
            update_available=False,
            current_version=current_version,
            error=str(exc),
        )

    tag = str(data.get("tag_name") or data.get("name") or "")
    latest_ver = tag.lstrip("vV").strip() or None
    installer_url, asset_name = _select_installer_asset(list(data.get("assets") or []))
    available = parse_semver(latest_ver) > parse_semver(current_version)

    return UpdateCheckResult(
        update_available=available,
        current_version=current_version,
        latest_version=latest_ver,
        release_name=str(data.get("name") or tag or ""),
        release_notes=str(data.get("body") or "")[:1200],
        release_url=str(data.get("html_url") or f"https://github.com/{GITHUB_REPO}/releases"),
        installer_url=installer_url,
        asset_name=asset_name,
    )


async def download_and_launch_update(
    installer_url: str,
    asset_name: str = "UTT-Setup-update.exe",
    launch: bool = True,
    transport: Optional[httpx.AsyncBaseTransport] = None,
) -> dict[str, Any]:
    """Download the Inno Setup installer to %LOCALAPPDATA%\\RewCarTuner\\updates and run it."""
    updates_dir = get_user_data_dir() / "updates"
    updates_dir.mkdir(parents=True, exist_ok=True)
    safe_name = "".join(c if c.isalnum() or c in "._-" else "_" for c in Path(asset_name).name)
    if not safe_name.lower().endswith(".exe"):
        safe_name = "UTT-Setup-update.exe"
    dest = updates_dir / safe_name

    async with httpx.AsyncClient(
        timeout=120.0,
        follow_redirects=True,
        transport=transport,
        headers={"User-Agent": f"UTT/{APP_VERSION}"},
    ) as client:
        resp = await client.get(installer_url)
        resp.raise_for_status()
        content = resp.content

    if len(content) < 2 or not content.startswith(b"MZ"):
        raise ValueError("Downloaded update file is not a valid Windows executable (missing MZ header).")

    dest.write_bytes(content)

    launched = False
    if launch and os.name == "nt":
        creationflags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        subprocess.Popen(
            [str(dest), "/SILENT", "/CLOSEAPPLICATIONS", "/RESTARTAPPLICATIONS"],
            cwd=str(updates_dir),
            env=_clean_child_env(),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=creationflags,
        )
        launched = True

    return {
        "downloaded": True,
        "installer_path": str(dest),
        "bytes": len(content),
        "launched": launched,
    }


def schedule_process_exit(delay_s: float = 0.6) -> None:
    """Exit the current process cleanly shortly after triggering self-update."""

    async def _exit_later() -> None:
        await asyncio.sleep(delay_s)
        os._exit(0)

    try:
        loop = asyncio.get_running_loop()
        loop.create_task(_exit_later())
    except RuntimeError:
        pass
