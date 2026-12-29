"""Verified REW version pinning, SHA-256 verification, and graceful REW shutdown helpers."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
import hashlib
import os
from pathlib import Path
import re
from typing import Optional

import httpx

from backend.rew_bridge.models import is_loopback_url

VERIFIED_REW_VERSION = "5.40 beta 152"
VERIFIED_REW_MIN_BETA = 150
VERIFIED_REW_MAX_BETA = 155
VERIFIED_REW_INSTALLER_URL = (
    "https://www.roomeqwizard.com/installers/REW_windows-x64_5_40_beta_152-api.exe"
)
VERIFIED_REW_INSTALLER_SHA256 = (
    "fdacbad54636130ff922692dc82179d4b5e09a909fef33ecc439d4661745cdb2"
)


@dataclass(slots=True)
class RewVersionAssessment:
    """Comparison of detected REW version against UTT's pinned verified build."""

    verified_version: str
    detected_version: Optional[str]
    mismatch: bool
    dismissed: bool
    warning: Optional[str] = None


def _parse_nums(version_str: Optional[str]) -> Optional[tuple[int, ...]]:
    if not version_str:
        return None
    nums = [int(n) for n in re.findall(r"\d+", version_str)]
    return tuple(nums[:3]) if nums else None


def evaluate_rew_version(
    detected_version: Optional[str],
    dismissed_version: Optional[str] = None,
) -> RewVersionAssessment:
    """Flag REW versions outside the verified 5.40 beta 150-155 / 5.40.0+ window."""
    if not detected_version or not detected_version.strip():
        return RewVersionAssessment(
            verified_version=VERIFIED_REW_VERSION,
            detected_version=None,
            mismatch=False,
            dismissed=False,
            warning=None,
        )

    clean_ver = detected_version.strip()
    nums = _parse_nums(clean_ver)
    mismatch = False
    reason_tail = "Newer REW updates can break API sweeps."

    if nums:
        padded = nums + (0,) * max(0, 3 - len(nums))
        major, minor, third = padded[0], padded[1], padded[2]
        if (major, minor) < (5, 40):
            mismatch = True
            reason_tail = "Versions older than REW 5.40 lack the required REST API."
        elif (major, minor) > (5, 40):
            mismatch = True
        elif "beta" in clean_ver.lower() or third >= 100:
            if third < VERIFIED_REW_MIN_BETA or third > VERIFIED_REW_MAX_BETA:
                mismatch = True

    dismissed = bool(
        mismatch
        and dismissed_version
        and dismissed_version.strip().lower() == clean_ver.lower()
    )
    warning = (
        f"REW {clean_ver} detected — UTT is verified on REW v{VERIFIED_REW_VERSION}. {reason_tail}"
        if mismatch
        else None
    )
    return RewVersionAssessment(
        verified_version=VERIFIED_REW_VERSION,
        detected_version=clean_ver,
        mismatch=mismatch,
        dismissed=dismissed,
        warning=warning,
    )


def compute_file_sha256(file_path: Path) -> str:
    """Compute lowercase hexadecimal SHA-256 checksum for a file."""
    digest = hashlib.sha256()
    with file_path.open("rb") as fh:
        while True:
            chunk = fh.read(262144)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest().lower()


def verify_file_sha256(file_path: Path, expected_sha256: str) -> bool:
    """Return True if file_path exists and matches expected_sha256 (case-insensitive)."""
    if not file_path.is_file() or not expected_sha256:
        return False
    return compute_file_sha256(file_path) == expected_sha256.strip().lower()


async def close_running_rew_gracefully(
    base_url: str,
    transport: Optional[httpx.AsyncBaseTransport] = None,
    timeout_s: float = 4.0,
) -> bool:
    """Try shutting down a running REW instance via REST command and/or WM_CLOSE before reinstall."""
    closed_signal = False
    try:
        async with httpx.AsyncClient(
            base_url=base_url,
            timeout=2.0,
            transport=transport,
            trust_env=not is_loopback_url(base_url),
        ) as client:
            for endpoint, payload in (
                ("/application/command", {"command": "Shutdown"}),
                ("/application/shutdown", {}),
            ):
                try:
                    resp = await client.post(endpoint, json=payload)
                    if resp.status_code < 400:
                        closed_signal = True
                        break
                except Exception:
                    continue
    except Exception:
        pass

    if os.name == "nt" and transport is None:
        try:
            import ctypes
            from backend.rew_bridge.automation import _discover_rew_windows

            # Also covers REW launched outside UTT or with the REST shutdown command unavailable.
            _rew_hwnd, rew_pids, windows = _discover_rew_windows()
            if rew_pids:
                user32 = ctypes.windll.user32
                for hwnd, pid, _title in windows:
                    if pid in rew_pids:
                        user32.PostMessageW(hwnd, 0x0010, 0, 0)  # WM_CLOSE
                        closed_signal = True
        except Exception:
            pass

    if closed_signal and transport is None:
        await asyncio.sleep(min(1.5, timeout_s))
    return closed_signal


def rew_windows_open() -> bool:
    """True if any visible REW main window (any launch origin) is still open on Windows."""
    if os.name != "nt":
        return False
    try:
        from backend.rew_bridge.automation import _discover_rew_windows

        _hwnd, pids, _windows = _discover_rew_windows()
        return bool(pids)
    except Exception:
        return False


async def wait_for_rew_exit(timeout_s: float = 12.0, poll_s: float = 0.4) -> bool:
    """Poll until no REW window remains; returns True when REW has closed."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout_s
    while rew_windows_open():
        if loop.time() >= deadline:
            return False
        await asyncio.sleep(poll_s)
    return True
