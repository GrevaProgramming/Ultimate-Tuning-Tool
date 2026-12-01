"""First-run REW executable discovery, version verification, launch (-api), and health checks."""

from __future__ import annotations

import asyncio
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Optional

import httpx

from backend.config import AppConfig, REW_DOWNLOAD_URL, save_config
from backend.rew_bridge.models import MIN_REW_API_VERSION, RewDetectionStatus


class RewNotFoundError(FileNotFoundError):
    """Raised when Room EQ Wizard cannot be located on the system."""


class RewVersionUnsupportedError(RuntimeError):
    """Raised when the installed REW version predates the v5.40 REST API."""


def _clean_child_env() -> dict[str, str]:
    """Return process env with PyInstaller _MEIPASS/_internal stripped so REW never locks app DLLs."""
    env = os.environ.copy()
    meipass = getattr(sys, "_MEIPASS", None)
    meipass_norm = os.path.normcase(os.path.normpath(str(meipass))) if meipass else None

    path_val = env.get("PATH", "")
    if path_val:
        kept: list[str] = []
        for entry in path_val.split(os.pathsep):
            if not entry:
                continue
            norm = os.path.normcase(os.path.normpath(entry))
            if meipass_norm and (norm == meipass_norm or norm.startswith(meipass_norm + os.sep)):
                continue
            if norm.endswith(os.sep + "_internal") or os.path.basename(norm) == "_internal":
                continue
            kept.append(entry)
        env["PATH"] = os.pathsep.join(kept)

    for var in ("LD_LIBRARY_PATH", "_MEIPASS", "_MEIPASS2"):
        env.pop(var, None)
    return env


def parse_version_tuple(version_str: Optional[str]) -> Optional[tuple[int, ...]]:
    """Extract numeric version tuple like (5, 40, 0) from a version string."""
    if not version_str:
        return None
    nums = [int(part) for part in re.findall(r"\d+", version_str)]
    return tuple(nums[:3]) if nums else None


def is_api_version_supported(version_str: Optional[str]) -> Optional[bool]:
    """Return True if version_str >= 5.40.0, False if older, None if unknown."""
    parsed = parse_version_tuple(version_str)
    if not parsed:
        return None
    padded = parsed + (0,) * max(0, 3 - len(parsed))
    return padded[:3] >= MIN_REW_API_VERSION


def get_windows_exe_version(exe_path: Path) -> Optional[str]:
    """Read FileVersion / ProductVersion from a Windows executable."""
    if os.name != "nt" or not exe_path.is_file():
        return None
    try:
        import win32api  # type: ignore[import-untyped]

        info = win32api.GetFileVersionInfo(str(exe_path), "\\")
        ms = info["FileVersionMS"]
        ls = info["FileVersionLS"]
        return f"{ms >> 16}.{ms & 0xFFFF}.{ls >> 16}"
    except Exception:
        return None


def _resolve_windows_shortcut(lnk_path: Path) -> Optional[Path]:
    """Resolve a Windows .lnk shortcut target without spawning external shells."""
    if os.name != "nt" or not lnk_path.exists():
        return None
    try:
        import win32com.client  # type: ignore[import-untyped]

        shell = win32com.client.Dispatch("WScript.Shell")
        shortcut = shell.CreateShortcut(str(lnk_path))
        target = Path(shortcut.TargetPath)
        if target.exists() and target.is_file():
            return target
    except Exception:
        pass
    return None


def _scan_windows_registry() -> Optional[Path]:
    """Check Windows Registry Uninstall keys for REW."""
    if os.name != "nt":
        return None
    try:
        import winreg
    except ImportError:
        return None

    uninstall_roots = [
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall"),
        (winreg.HKEY_CURRENT_USER, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
    ]
    for hive, subkey_path in uninstall_roots:
        try:
            with winreg.OpenKey(hive, subkey_path) as root:
                count = winreg.QueryInfoKey(root)[0]
                for idx in range(count):
                    try:
                        name = winreg.EnumKey(root, idx)
                        with winreg.OpenKey(root, name) as item:
                            display_name, _ = winreg.QueryValueEx(item, "DisplayName")
                            dn = str(display_name).strip().lower()
                            if "room eq wizard" in dn or dn == "rew":
                                for value_name in ("InstallLocation", "DisplayIcon"):
                                    try:
                                        val, _ = winreg.QueryValueEx(item, value_name)
                                        cand = Path(str(val).strip('"').split(",")[0])
                                        if cand.is_dir():
                                            exe = cand / "roomeqwizard.exe"
                                            if exe.exists():
                                                return exe
                                        elif cand.is_file() and "roomeqwizard" in cand.name.lower():
                                            return cand
                                    except OSError:
                                        continue
                    except OSError:
                        continue
        except OSError:
            continue
    return None


def discover_rew_executable(configured_path: Optional[str] = None) -> tuple[Optional[Path], Optional[str]]:
    """Locate roomeqwizard.exe across config, PATH, Start Menu shortcuts, Registry, and standard folders."""
    if configured_path:
        p = Path(configured_path).expanduser()
        if p.is_file():
            return p.resolve(), "user_config"

    which_path = shutil.which("roomeqwizard") or shutil.which("roomeqwizard.exe")
    if which_path:
        return Path(which_path).resolve(), "path"

    if os.name == "nt":
        start_menu_dirs = [
            Path(os.environ.get("ProgramData", r"C:\ProgramData")) / "Microsoft" / "Windows" / "Start Menu" / "Programs",
            Path(os.environ.get("APPDATA", "")) / "Microsoft" / "Windows" / "Start Menu" / "Programs",
        ]
        for sm_dir in start_menu_dirs:
            if not sm_dir.exists():
                continue
            for candidate_lnk in (
                sm_dir / "REW" / "REW.lnk",
                sm_dir / "REW.lnk",
            ):
                resolved = _resolve_windows_shortcut(candidate_lnk)
                if resolved and resolved.name.lower() == "roomeqwizard.exe":
                    return resolved.resolve(), "start_menu_shortcut"
            for lnk in sm_dir.rglob("*REW*.lnk"):
                if "uninstall" in lnk.name.lower():
                    continue
                resolved = _resolve_windows_shortcut(lnk)
                if resolved and resolved.name.lower() == "roomeqwizard.exe":
                    return resolved.resolve(), "start_menu_shortcut"

        reg_path = _scan_windows_registry()
        if reg_path:
            return reg_path.resolve(), "windows_registry"

        standard_candidates = [
            Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "REW" / "roomeqwizard.exe",
            Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "REW" / "roomeqwizard.exe",
            Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "REW" / "roomeqwizard.exe",
        ]
        for cand in standard_candidates:
            if cand.is_file():
                return cand.resolve(), "standard_dir"

    return None, None


async def probe_rew_api(
    base_url: str,
    timeout: float = 1.5,
    transport: Optional[httpx.AsyncBaseTransport] = None,
) -> tuple[bool, Optional[str]]:
    """Check if REW's REST API is responding and return (reachable, version)."""
    try:
        async with httpx.AsyncClient(base_url=base_url, timeout=timeout, transport=transport) as client:
            resp = await client.get("/version")
            if resp.status_code == 200:
                data = resp.json()
                version = data.get("version") or data.get("rewVersion") or data.get("message") or str(data)
                return True, str(version)
    except Exception:
        pass
    return False, None


async def wait_for_rew_api(
    base_url: str,
    timeout_s: float = 10.0,
    poll_interval_s: float = 0.1,
    transport: Optional[httpx.AsyncBaseTransport] = None,
) -> tuple[bool, Optional[str]]:
    """Poll REW's /version endpoint across transient startup 503/connection-refused/timeout errors."""
    deadline = asyncio.get_running_loop().time() + max(0.05, float(timeout_s))
    while True:
        reachable, version = await probe_rew_api(base_url, timeout=min(1.5, max(0.2, timeout_s)), transport=transport)
        if reachable:
            return True, version
        if asyncio.get_running_loop().time() >= deadline:
            return False, None
        await asyncio.sleep(max(0.01, float(poll_interval_s)))


async def check_rew_status(
    config: AppConfig,
    persist_if_discovered: bool = True,
    transport: Optional[httpx.AsyncBaseTransport] = None,
) -> RewDetectionStatus:
    """Run first-run REW detection, version check, and API reachability check."""
    exe_path, source = discover_rew_executable(config.rew_executable_path)
    if exe_path and persist_if_discovered and config.rew_executable_path != str(exe_path):
        config.rew_executable_path = str(exe_path)
        save_config(config)

    installed_version = get_windows_exe_version(exe_path) if exe_path else None
    probe_url = "http://rew.sim" if transport is not None else config.rew_base_url
    reachable, api_version = await probe_rew_api(probe_url, transport=transport)

    effective_version = api_version or installed_version
    api_supported = True if reachable else is_api_version_supported(effective_version)

    prompt_message = None
    if not exe_path and not reachable:
        prompt_message = (
            "Room EQ Wizard (REW) was not detected on this PC. "
            f"Download and install REW 5.40+ from {REW_DOWNLOAD_URL} or select roomeqwizard.exe manually."
        )
    elif api_supported is False and not reachable:
        prompt_message = (
            f"Detected REW {installed_version} at '{exe_path}', which predates REW's built-in REST API "
            f"(introduced in REW 5.40). Please update REW from {REW_DOWNLOAD_URL} to v5.40 or newer."
        )

    return RewDetectionStatus(
        found=bool(exe_path or reachable),
        executable_path=str(exe_path) if exe_path else None,
        discovery_source=source,
        installed_version=installed_version,
        api_supported=api_supported,
        api_reachable=reachable,
        api_url=probe_url,
        rew_version=api_version,
        download_url=REW_DOWNLOAD_URL,
        prompt_message=prompt_message,
    )


async def ensure_rew_running(
    config: AppConfig,
    launch_if_needed: bool = True,
    startup_timeout_seconds: float = 40.0,
    transport: Optional[httpx.AsyncBaseTransport] = None,
    poll_interval_s: Optional[float] = None,
) -> RewDetectionStatus:
    """Ensure REW is running with its REST API enabled; launch with -api if needed."""
    status = await check_rew_status(config, transport=transport)
    if status.api_reachable:
        return status

    if transport is not None:
        reachable, version = await wait_for_rew_api(
            "http://rew.sim",
            timeout_s=min(float(startup_timeout_seconds), 5.0),
            poll_interval_s=poll_interval_s or 0.02,
            transport=transport,
        )
        if reachable:
            status.found = True
            status.api_reachable = True
            status.api_supported = True
            status.rew_version = version
            return status
        raise TimeoutError("Simulated REW REST API did not become reachable in time.")

    if not launch_if_needed:
        return status

    if not status.executable_path:
        raise RewNotFoundError(
            "Room EQ Wizard (REW) executable not found. "
            f"Please install REW 5.40+ from {REW_DOWNLOAD_URL} or configure its path."
        )

    if status.api_supported is False:
        raise RewVersionUnsupportedError(
            status.prompt_message
            or f"REW {status.installed_version} does not support the REST API (requires v5.40+)."
        )

    exe = Path(status.executable_path)
    args = [str(exe), "-api", "-port", str(config.rew_port)]
    if config.rew_host not in ("127.0.0.1", "localhost"):
        args.extend(["-host", config.rew_host])

    creationflags = 0
    if os.name == "nt":
        creationflags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)

    subprocess.Popen(
        args,
        cwd=str(exe.parent),
        env=_clean_child_env(),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=creationflags,
    )

    reachable, version = await wait_for_rew_api(
        config.rew_base_url,
        timeout_s=startup_timeout_seconds,
        poll_interval_s=poll_interval_s or 0.5,
    )
    if reachable:
        status.api_reachable = True
        status.api_supported = True
        status.rew_version = version
        return status

    raise TimeoutError(
        f"Launched REW from {exe}, but REST API at {config.rew_base_url} did not respond within {startup_timeout_seconds:.0f}s."
    )
