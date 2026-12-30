"""Application self-update check and silent installer launcher against GitHub Releases."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import os
import re
import subprocess
import uuid
from pathlib import Path
from typing import Any, Optional
from urllib.parse import urljoin, urlparse

import httpx
from pydantic import BaseModel

from backend.paths import get_user_data_dir
from backend.rew_bridge.launcher import _clean_child_env

APP_VERSION = "2.0.1"
GITHUB_REPO = "GrevaProgramming/Ultimate-Tuning-Tool"
GITHUB_RELEASES_LATEST_URL = f"https://api.github.com/repos/{GITHUB_REPO}/releases/latest"
ALLOWED_RELEASE_DOWNLOAD_PREFIX = f"https://github.com/{GITHUB_REPO}/releases/download/"
_SHA256_HEX_RE = re.compile(r"^[0-9a-fA-F]{64}$")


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
    expected_sha256: Optional[str] = None
    error: Optional[str] = None


def parse_semver(version_str: Optional[str]) -> tuple[int, int, int]:
    """Extract numeric (major, minor, patch) from a version string or tag like 'v1.2.0'."""
    if not version_str:
        return (0, 0, 0)
    nums = [int(x) for x in re.findall(r"\d+", version_str)]
    while len(nums) < 3:
        nums.append(0)
    return (nums[0], nums[1], nums[2])


def _normalize_sha256(raw: Optional[str]) -> Optional[str]:
    if not raw:
        return None
    text = str(raw).strip()
    if text.lower().startswith("sha256:"):
        text = text.split(":", 1)[1].strip()
    if _SHA256_HEX_RE.fullmatch(text):
        return text.lower()
    return None


def _extract_asset_sha256(asset: dict[str, Any], release_body: str = "") -> Optional[str]:
    digest = _normalize_sha256(asset.get("digest"))
    if digest:
        return digest
    if not release_body:
        return None
    asset_name = str(asset.get("name") or "").strip()
    if asset_name:
        for line in release_body.splitlines():
            if asset_name.lower() in line.lower():
                m = re.search(r"\b([0-9a-fA-F]{64})\b", line)
                if m:
                    return m.group(1).lower()
    m = re.search(r"sha-?256[:\s`]+([0-9a-fA-F]{64})\b", release_body, re.IGNORECASE)
    return m.group(1).lower() if m else None


def _select_installer_asset(
    assets: list[dict[str, Any]],
    release_body: str = "",
) -> tuple[Optional[str], Optional[str], Optional[str]]:
    exe_assets = [a for a in assets if str(a.get("name", "")).lower().endswith(".exe")]
    for a in exe_assets:
        if "utt-setup" in str(a.get("name", "")).lower():
            return (
                str(a.get("browser_download_url")),
                str(a.get("name")),
                _extract_asset_sha256(a, release_body=release_body),
            )
    if exe_assets:
        first = exe_assets[0]
        return (
            str(first.get("browser_download_url")),
            str(first.get("name")),
            _extract_asset_sha256(first, release_body=release_body),
        )
    return None, None, None


def _is_allowed_release_url(url: str) -> bool:
    if not url or any(ch.isspace() for ch in url):
        return False
    if not url.startswith(ALLOWED_RELEASE_DOWNLOAD_PREFIX):
        return False
    parsed = urlparse(url)
    return parsed.scheme == "https" and (parsed.hostname or "").lower() == "github.com"


def _is_allowed_redirect_url(url: str) -> bool:
    if not url or any(ch.isspace() for ch in url):
        return False
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    if parsed.scheme != "https" or not host:
        return False
    return host == "github.com" or host.endswith(".githubusercontent.com")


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
    body = str(data.get("body") or "")
    installer_url, asset_name, expected_sha256 = _select_installer_asset(
        list(data.get("assets") or []),
        release_body=body,
    )
    available = parse_semver(latest_ver) > parse_semver(current_version)

    return UpdateCheckResult(
        update_available=available,
        current_version=current_version,
        latest_version=latest_ver,
        release_name=str(data.get("name") or tag or ""),
        release_notes=body[:1200],
        release_url=str(data.get("html_url") or f"https://github.com/{GITHUB_REPO}/releases"),
        installer_url=installer_url,
        asset_name=asset_name,
        expected_sha256=expected_sha256,
    )


async def download_and_launch_update(
    installer_url: str,
    asset_name: str = "UTT-Setup-update.exe",
    launch: bool = True,
    transport: Optional[httpx.AsyncBaseTransport] = None,
    expected_sha256: Optional[str] = None,
) -> dict[str, Any]:
    """Download the Inno Setup installer to %LOCALAPPDATA%\\RewCarTuner\\updates and run it."""
    if transport is None and not _is_allowed_release_url(installer_url):
        raise ValueError(
            f"Update installer URL must start with '{ALLOWED_RELEASE_DOWNLOAD_PREFIX}'."
        )

    normalized_expected: Optional[str] = None
    if expected_sha256 is not None and str(expected_sha256).strip():
        normalized_expected = _normalize_sha256(expected_sha256)
        if normalized_expected is None:
            raise ValueError("Invalid expected_sha256 format (must be 64 hexadecimal characters).")

    updates_dir = get_user_data_dir() / "updates"
    updates_dir.mkdir(parents=True, exist_ok=True)
    safe_name = "".join(c if c.isalnum() or c in "._-" else "_" for c in Path(asset_name).name)
    if not safe_name.lower().endswith(".exe"):
        safe_name = "UTT-Setup-update.exe"
    dest = updates_dir / safe_name

    if transport is not None:
        async with httpx.AsyncClient(
            timeout=120.0,
            follow_redirects=True,
            transport=transport,
            headers={"User-Agent": f"UTT/{APP_VERSION}"},
        ) as client:
            resp = await client.get(installer_url)
            resp.raise_for_status()
            content = resp.content
    else:
        async with httpx.AsyncClient(
            timeout=120.0,
            follow_redirects=False,
            headers={"User-Agent": f"UTT/{APP_VERSION}"},
        ) as client:
            current_url = installer_url
            resp = None
            for _ in range(6):
                resp = await client.get(current_url)
                if resp.is_redirect:
                    loc = resp.headers.get("location")
                    if not loc:
                        raise ValueError("Update download returned a redirect without a Location header.")
                    next_url = urljoin(current_url, loc)
                    if not _is_allowed_redirect_url(next_url):
                        raise ValueError(f"Update download redirected to disallowed host: {next_url}")
                    current_url = next_url
                    continue
                break
            else:
                raise ValueError("Update download exceeded maximum redirect limit.")
            assert resp is not None
            resp.raise_for_status()
            content = resp.content

    if len(content) < 2 or not content.startswith(b"MZ"):
        dest.unlink(missing_ok=True)
        raise ValueError("Downloaded update file is not a valid Windows executable (missing MZ header).")

    actual_sha256 = hashlib.sha256(content).hexdigest().lower()
    if normalized_expected is not None and not hmac.compare_digest(actual_sha256, normalized_expected):
        dest.unlink(missing_ok=True)
        raise ValueError(
            f"Downloaded update SHA-256 mismatch (expected {normalized_expected}, got {actual_sha256})."
        )

    tmp_dest = updates_dir / f".{safe_name}.{uuid.uuid4().hex}.tmp"
    try:
        tmp_dest.write_bytes(content)
        os.replace(tmp_dest, dest)
    except Exception:
        tmp_dest.unlink(missing_ok=True)
        raise

    launched = False
    if launch and os.name == "nt":
        creationflags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        subprocess.Popen(
            [str(dest), "/SILENT", "/CLOSEAPPLICATIONS", "/RESTARTAPPLICATIONS", "/relaunch=1"],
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
        "sha256": actual_sha256,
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
