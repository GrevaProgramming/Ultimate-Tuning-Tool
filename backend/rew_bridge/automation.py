"""Hybrid Pro-API + Free-tier Windows Win32/Hotkey sweep automation bridge."""

from __future__ import annotations

import asyncio
import ctypes
import ctypes.wintypes
import os
import sys
import time
from typing import Callable, Optional, Protocol

from backend.audio.generator import SignalType, TestSignalPlayer
from backend.config import AppConfig, TriggerMode
from backend.diagnostics import record_event
from backend.rew_bridge.client import RewApiClient, RewProRequiredError
from backend.rew_bridge.models import MeasurementBundle, MeasurementSummary, SweepRequest, SweepResult

_WM_CLOSE = 0x0010
_VK_CONTROL = 0x11
_VK_SHIFT = 0x10
_VK_MENU = 0x12
_VK_RETURN = 0x0D
_VK_SPACE = 0x20
_VK_M = 0x4D
_VK_S = 0x53
_VK_T = 0x54
_KEYEVENTF_KEYUP = 0x0002
_SW_RESTORE = 9


class SweepTriggerBackend(Protocol):
    """Abstraction for OS-level UI/hotkey triggering so tests can mock it cleanly."""

    def trigger_rew_measure(self) -> None:
        """Focus REW, start a sweep via UI/hotkey, and restore previous foreground window."""

    def trigger_rew_rta(self, action: str = "toggle") -> None:
        """Focus REW's RTA window, trigger start/stop/save hotkey, and restore caller window."""

    def dismiss_blocking_dialogs(self) -> int:
        """Dismiss any blocking REW modal dialogs (e.g. Mic cal error, Audio device changed)."""


def _enum_visible_windows() -> list[tuple[int, int, str]]:
    """Return [(hwnd, pid, title)] for visible top-level Windows without touching the mouse."""
    if os.name != "nt":
        return []
    user32 = ctypes.windll.user32
    results: list[tuple[int, int, str]] = []

    @ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.wintypes.HWND, ctypes.wintypes.LPARAM)
    def _cb(hwnd: int, _lparam: int) -> bool:
        if not user32.IsWindowVisible(hwnd):
            return True
        length = user32.GetWindowTextLengthW(hwnd)
        title = ""
        if length > 0:
            buf = ctypes.create_unicode_buffer(length + 1)
            user32.GetWindowTextW(hwnd, buf, length + 1)
            title = buf.value
        pid = ctypes.wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        results.append((int(hwnd), int(pid.value), title))
        return True

    user32.EnumWindows(_cb, 0)
    return results


def _focus_hwnd(hwnd: int) -> bool:
    """Focus a window via Win32 AttachThreadInput + SetForegroundWindow (never moves mouse)."""
    if os.name != "nt" or not hwnd:
        return False
    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, _SW_RESTORE)
    fg = user32.GetForegroundWindow()
    if fg == hwnd:
        return True
    fg_tid = user32.GetWindowThreadProcessId(fg, None) if fg else 0
    cur_tid = kernel32.GetCurrentThreadId()
    target_tid = user32.GetWindowThreadProcessId(hwnd, None)
    if fg_tid and fg_tid != cur_tid:
        user32.AttachThreadInput(fg_tid, cur_tid, True)
    if target_tid and target_tid != cur_tid:
        user32.AttachThreadInput(target_tid, cur_tid, True)
    try:
        user32.SetForegroundWindow(hwnd)
        user32.BringWindowToTop(hwnd)
    finally:
        if target_tid and target_tid != cur_tid:
            user32.AttachThreadInput(target_tid, cur_tid, False)
        if fg_tid and fg_tid != cur_tid:
            user32.AttachThreadInput(fg_tid, cur_tid, False)
    return int(user32.GetForegroundWindow()) == hwnd


def _press_key(vk: int) -> None:
    user32 = ctypes.windll.user32
    user32.keybd_event(vk, 0, 0, 0)
    time.sleep(0.03)
    user32.keybd_event(vk, 0, _KEYEVENTF_KEYUP, 0)


def _press_combo(mod_vk: int, vk: int) -> None:
    user32 = ctypes.windll.user32
    user32.keybd_event(mod_vk, 0, 0, 0)
    time.sleep(0.03)
    user32.keybd_event(vk, 0, 0, 0)
    time.sleep(0.03)
    user32.keybd_event(vk, 0, _KEYEVENTF_KEYUP, 0)
    time.sleep(0.03)
    user32.keybd_event(mod_vk, 0, _KEYEVENTF_KEYUP, 0)


_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_TOKEN_QUERY = 0x0008
_TOKEN_ELEVATION = 20

REW_FREE_RTA_CHECKLIST = (
    "REW Free cannot configure RTA automatically — confirm in REW RTA: "
    "Spectrum · No Smoothing · 64k FFT · Forever Avg · 93.75% Overlap."
)

_BROWSER_EXES = ("chrome.exe", "msedge.exe", "firefox.exe", "brave.exe", "opera.exe", "explorer.exe")
_REW_EXE_HINTS = ("roomeqwizard", "rew", "javaw.exe", "java.exe")


def _get_process_image_name(pid: int) -> str:
    """Return lowercased executable basename for PID on Windows, or ''."""
    if os.name != "nt" or not pid:
        return ""
    kernel32 = ctypes.windll.kernel32
    handle = kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
    if not handle:
        return ""
    try:
        buf_len = ctypes.wintypes.DWORD(512)
        buf = ctypes.create_unicode_buffer(512)
        if kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(buf_len)):
            return os.path.basename(buf.value).lower()
    except Exception:
        return ""
    finally:
        kernel32.CloseHandle(handle)
    return ""


def _is_process_elevated(pid: int) -> Optional[bool]:
    """Return True if PID has an elevated Windows token, False if not, or None if unknown."""
    if os.name != "nt" or not pid:
        return None
    kernel32 = ctypes.windll.kernel32
    advapi32 = ctypes.windll.advapi32
    handle = kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
    if not handle:
        # Access denied on a non-system PID usually means target process has higher UIPI integrity
        return True
    try:
        token = ctypes.wintypes.HANDLE()
        if not advapi32.OpenProcessToken(handle, _TOKEN_QUERY, ctypes.byref(token)):
            return None
        try:
            elevated = ctypes.wintypes.DWORD(0)
            ret_len = ctypes.wintypes.DWORD(0)
            ok = advapi32.GetTokenInformation(
                token,
                _TOKEN_ELEVATION,
                ctypes.byref(elevated),
                ctypes.sizeof(elevated),
                ctypes.byref(ret_len),
            )
            return bool(elevated.value) if ok else None
        finally:
            kernel32.CloseHandle(token)
    finally:
        kernel32.CloseHandle(handle)


def _check_uipi_elevation_mismatch(rew_pid: int) -> None:
    """Raise an actionable RuntimeError when REW is elevated while UTT is not."""
    if os.name != "nt" or not rew_pid:
        return
    rew_elevated = _is_process_elevated(rew_pid)
    self_elevated = _is_process_elevated(os.getpid())
    if rew_elevated is True and self_elevated is False:
        raise RuntimeError(
            "REW is running as Administrator while UTT is running as a standard user — "
            "Windows UIPI blocks automated keystrokes between them. Restart REW normally "
            "(without Run as Administrator) or run UTT with matching privileges."
        )


def _is_rew_main_window(title: str, exe_name: str) -> bool:
    low = title.lower()
    if not ("rew v" in low or "room eq wizard" in low):
        return False
    if exe_name and exe_name in _BROWSER_EXES:
        return False
    if exe_name and not any(hint in exe_name for hint in _REW_EXE_HINTS):
        return False
    return True


def _discover_rew_windows(
    enum_fn: Optional[Callable[[], list[tuple[int, int, str]]]] = None,
    proc_name_fn: Optional[Callable[[int], str]] = None,
) -> tuple[Optional[int], set[int], list[tuple[int, int, str]]]:
    """Return (rew_main_hwnd, rew_pids, all_windows) scoped strictly to REW's process."""
    windows = (enum_fn or _enum_visible_windows)()
    get_exe = proc_name_fn or _get_process_image_name
    rew_hwnd: Optional[int] = None
    rew_pids: set[int] = set()
    for hwnd, pid, title in windows:
        exe_name = get_exe(pid)
        if _is_rew_main_window(title, exe_name):
            rew_pids.add(pid)
            if rew_hwnd is None:
                rew_hwnd = hwnd
    return rew_hwnd, rew_pids, windows


def _wait_for_pid_window(
    rew_pids: set[int],
    needle: str,
    timeout_s: float,
    enum_fn: Optional[Callable[[], list[tuple[int, int, str]]]] = None,
) -> Optional[int]:
    """Poll briefly for a window owned by rew_pids whose title contains needle."""
    deadline = time.monotonic() + max(0.05, timeout_s)
    fetcher = enum_fn or _enum_visible_windows
    while True:
        for hwnd, pid, title in fetcher():
            if pid in rew_pids and needle in title.lower():
                return hwnd
        if time.monotonic() >= deadline:
            return None
        time.sleep(0.06)


class WindowsUiaSweepTrigger:
    """PID-scoped Win32 / pywinauto UIA trigger for Free-tier REW without moving the mouse.

    Only interacts with windows belonging to REW's verified PID (never browsers or other tools),
    raises an actionable error on Windows UIPI elevation mismatches, and restores focus back to UTT.
    """

    def __init__(self, post_open_delay_s: float = 0.65, post_start_delay_s: float = 0.35) -> None:
        self.post_open_delay_s = post_open_delay_s
        self.post_start_delay_s = post_start_delay_s

    @staticmethod
    def _get_foreground_hwnd() -> Optional[int]:
        if os.name != "nt":
            return None
        hwnd = int(ctypes.windll.user32.GetForegroundWindow())
        return hwnd or None

    @staticmethod
    def _restore_foreground_hwnd(hwnd: Optional[int]) -> None:
        if os.name != "nt" or not hwnd:
            return
        _focus_hwnd(hwnd)

    def _find_rew_context(self) -> tuple[int, set[int]]:
        rew_hwnd, rew_pids, _windows = _discover_rew_windows()
        if rew_hwnd is None or not rew_pids:
            raise RuntimeError("Could not find an open Room EQ Wizard main window.")
        for pid in rew_pids:
            _check_uipi_elevation_mismatch(pid)
        return rew_hwnd, rew_pids

    def _try_pywinauto_invoke(self, pid: int, title_regex: str, button_titles: tuple[str, ...]) -> bool:
        """Best-effort UIA control invoke via pywinauto, scoped to REW's PID."""
        try:
            if getattr(sys, "frozen", False):
                try:
                    import comtypes.client  # type: ignore[import-untyped]

                    # Prevent comtypes from trying to write generated typelib modules into a read-only _internal dir
                    comtypes.client.gen_dir = None
                except Exception:
                    pass
            from pywinauto import Application  # type: ignore[import-untyped]

            app = Application(backend="uia").connect(process=pid, timeout=1.0)
            win = app.window(title_re=title_regex)
            if not win.exists(timeout=0.3):
                return False
            win.set_focus()
            for btn_title in button_titles:
                btn = win.child_window(title_re=f".*{btn_title}.*", control_type="Button")
                if btn.exists(timeout=0.15):
                    btn.invoke()
                    return True
        except Exception:
            return False
        return False

    def dismiss_blocking_dialogs(self) -> int:
        """Close non-sweep modal REW popups (device change, previous measurements, mic cal) scoped to REW PIDs."""
        if os.name != "nt":
            return 0
        user32 = ctypes.windll.user32
        _rew_hwnd, rew_pids, windows = _discover_rew_windows()
        closed = 0
        for hwnd, pid, title in windows:
            if rew_pids and pid not in rew_pids:
                continue
            low = title.lower()
            if any(
                needle in low
                for needle in (
                    "audio device list has changed",
                    "previous measurements found",
                    "mic cal error",
                )
            ):
                user32.PostMessageW(hwnd, _WM_CLOSE, 0, 0)
                closed += 1
        return closed

    def trigger_rew_measure(self) -> None:
        if os.name != "nt":
            raise RuntimeError("WindowsUiaSweepTrigger is only supported on Windows.")

        caller_hwnd = self._get_foreground_hwnd()
        try:
            if self.dismiss_blocking_dialogs():
                time.sleep(0.3)

            rew_hwnd, rew_pids = self._find_rew_context()
            rew_pid = next(iter(rew_pids))
            measure_hwnd = _wait_for_pid_window(rew_pids, "make a measurement", timeout_s=0.08)

            if measure_hwnd is None:
                _focus_hwnd(rew_hwnd)
                time.sleep(0.15)
                _press_combo(_VK_CONTROL, _VK_M)
                measure_hwnd = _wait_for_pid_window(rew_pids, "make a measurement", timeout_s=self.post_open_delay_s)

            if measure_hwnd is not None and self._try_pywinauto_invoke(rew_pid, "(?i).*make a measurement.*", ("Start",)):
                return

            target_hwnd = measure_hwnd or rew_hwnd
            _focus_hwnd(target_hwnd)
            time.sleep(0.15)
            _press_combo(_VK_MENU, _VK_S)
            time.sleep(self.post_start_delay_s)

            still_open = _wait_for_pid_window(rew_pids, "make a measurement", timeout_s=0.06) is not None
            if still_open:
                _press_key(_VK_SPACE)
                time.sleep(self.post_start_delay_s)
        finally:
            self._restore_foreground_hwnd(caller_hwnd)

    def trigger_rew_rta(self, action: str = "toggle") -> None:
        """Open REW's PID-scoped RTA window (Ctrl+Shift+T) and send Alt+T / Alt+S, then restore focus."""
        if os.name != "nt":
            raise RuntimeError("WindowsUiaSweepTrigger is only supported on Windows.")

        caller_hwnd = self._get_foreground_hwnd()
        try:
            self.dismiss_blocking_dialogs()
            rew_hwnd, rew_pids = self._find_rew_context()
            rew_pid = next(iter(rew_pids))
            rta_hwnd = (
                _wait_for_pid_window(rew_pids, "rta", timeout_s=0.06)
                or _wait_for_pid_window(rew_pids, "spectrum", timeout_s=0.06)
            )
            if rta_hwnd is None:
                _focus_hwnd(rew_hwnd)
                time.sleep(0.15)
                user32 = ctypes.windll.user32
                user32.keybd_event(_VK_CONTROL, 0, 0, 0)
                user32.keybd_event(_VK_SHIFT, 0, 0, 0)
                user32.keybd_event(_VK_T, 0, 0, 0)
                time.sleep(0.03)
                user32.keybd_event(_VK_T, 0, _KEYEVENTF_KEYUP, 0)
                user32.keybd_event(_VK_SHIFT, 0, _KEYEVENTF_KEYUP, 0)
                user32.keybd_event(_VK_CONTROL, 0, _KEYEVENTF_KEYUP, 0)
                rta_hwnd = (
                    _wait_for_pid_window(rew_pids, "rta", timeout_s=self.post_open_delay_s)
                    or _wait_for_pid_window(rew_pids, "spectrum", timeout_s=0.08)
                    or rew_hwnd
                )

            norm = action.strip().lower()
            btn_titles = ("Save",) if norm == "save" else ("Start", "Stop")
            if self._try_pywinauto_invoke(rew_pid, "(?i).*(rta|spectrum).*", btn_titles):
                return

            _focus_hwnd(rta_hwnd)
            time.sleep(0.15)
            if norm == "save":
                _press_combo(_VK_MENU, _VK_S)
            else:
                _press_combo(_VK_MENU, _VK_T)
            time.sleep(0.2)
        finally:
            self._restore_foreground_hwnd(caller_hwnd)


class SweepCoordinator:
    """Coordinates sweep triggering, measurement ID polling, and raw array retrieval."""

    def __init__(
        self,
        client: RewApiClient,
        config: AppConfig,
        uia_trigger: Optional[SweepTriggerBackend] = None,
        poll_interval_s: float = 0.5,
    ) -> None:
        self.client = client
        self.config = config
        self.uia_trigger = uia_trigger or WindowsUiaSweepTrigger()
        self.poll_interval_s = poll_interval_s

    async def capture_sweep(
        self,
        request: SweepRequest,
        on_status: Optional[Callable[[str], None]] = None,
    ) -> tuple[SweepResult, MeasurementBundle]:
        """Trigger a REW sweep (Pro API or Free UIA fallback) and return the resulting bundle."""
        start_time = time.monotonic()
        await asyncio.to_thread(self.uia_trigger.dismiss_blocking_dialogs)
        before = await self.client.list_measurements()
        known_ids = {m.id for m in before}

        trigger_method = "pro_api"
        if self.config.trigger_mode == TriggerMode.FREE_HOTKEY:
            trigger_method = "free_uia_hotkey"
            if on_status:
                on_status("Triggering sweep via Free-tier REW hotkey bridge...")
            await self.client.configure_measure_pre_sweep(request)
            await asyncio.to_thread(self.uia_trigger.trigger_rew_measure)
        else:
            try:
                if on_status:
                    on_status("Attempting REW Pro API sweep trigger...")
                await self.client.trigger_pro_sweep(request)
            except RewProRequiredError as exc:
                if self.config.trigger_mode == TriggerMode.PRO_API:
                    raise
                trigger_method = "free_uia_hotkey"
                record_event(
                    "rew_bridge",
                    "sweep_pro_fallback",
                    {"label": request.label, "status_code": exc.status_code},
                    level="WARN",
                )
                if on_status:
                    on_status("REW Pro unavailable — falling back to Free-tier hotkey trigger...")
                await asyncio.to_thread(self.uia_trigger.trigger_rew_measure)

        if on_status:
            on_status("Waiting for REW sweep measurement to finish...")

        timeout = request.timeout_seconds or self.config.sweep_timeout_seconds
        deadline = time.monotonic() + timeout
        new_id: Optional[str] = None
        new_title = request.label

        while time.monotonic() < deadline:
            await asyncio.to_thread(self.uia_trigger.dismiss_blocking_dialogs)
            current = await self.client.list_measurements()
            added = [m for m in current if m.id not in known_ids]
            if added:
                latest = added[-1]
                new_id = latest.id
                new_title = latest.title or request.label
                break
            await asyncio.sleep(self.poll_interval_s)

        if not new_id:
            record_event(
                "rew_bridge",
                "sweep_timeout",
                {"label": request.label, "timeout_s": timeout},
                level="ERROR",
            )
            raise TimeoutError(
                f"Timed out after {timeout:.1f}s waiting for a new REW measurement to appear."
            )

        if on_status:
            on_status(f"Pulling raw FR, impulse, and distortion arrays for '{new_id}'...")

        bundle = await self.client.pull_measurement_bundle(new_id)
        elapsed = round(time.monotonic() - start_time, 3)

        result = SweepResult(
            measurement_id=new_id,
            title=new_title,
            trigger_method=trigger_method,
            elapsed_seconds=elapsed,
            has_frequency_response=bundle.frequency_response is not None,
            has_impulse_response=bundle.impulse_response is not None,
            has_distortion=bundle.distortion is not None,
        )
        record_event(
            "rew_bridge",
            "sweep_complete",
            {
                "measurement_id": new_id,
                "label": new_title,
                "trigger_method": trigger_method,
                "elapsed_seconds": elapsed,
                "has_fr": result.has_frequency_response,
                "has_impulse": result.has_impulse_response,
                "has_distortion": result.has_distortion,
            },
        )
        return result, bundle


class MmmCoordinator:
    """Coordinates Moving Mic Method (MMM) pink-noise playback + REW RTA capture."""

    def __init__(
        self,
        client: RewApiClient,
        config: AppConfig,
        signal_player: Optional[TestSignalPlayer] = None,
        uia_trigger: Optional[SweepTriggerBackend] = None,
    ) -> None:
        self.client = client
        self.config = config
        self.signal_player = signal_player
        self.uia_trigger = uia_trigger or WindowsUiaSweepTrigger()

    async def capture_mmm(
        self,
        label: str,
        duration_s: float = 8.0,
        averages: int = 50,
        level_dbfs: float = -20.0,
        signal_type: SignalType = SignalType.PINK_MONO,
        output_device: Optional[int | str] = None,
        play_pink_noise: bool = True,
        highpass_hz: Optional[float] = None,
    ) -> tuple[SweepResult, MeasurementBundle]:
        """Configure RTA, play pink noise, capture MMM averages, and pull raw RTA spectrum."""
        start_time = time.monotonic()
        await asyncio.to_thread(self.uia_trigger.dismiss_blocking_dialogs)

        rew_free_manual_rta = False
        try:
            await self.client.configure_rta_mmm(averages=averages)
        except RewProRequiredError:
            rew_free_manual_rta = True
            record_event(
                "rew_bridge",
                "rta_config_pro_required",
                {"label": label, "averages": averages},
                level="WARN",
            )

        if play_pink_noise and self.signal_player is not None:
            try:
                self.signal_player.start(
                    signal_type=signal_type,
                    level_dbfs=level_dbfs,
                    output_device=output_device,
                    highpass_hz=highpass_hz,
                )
            except RuntimeError as exc:
                record_event(
                    "rew_bridge",
                    "mmm_audio_unavailable",
                    {"label": label, "error": str(exc)},
                    level="WARN",
                )
                # Allow RTA capture even if local audio output device is unavailable
                pass

        trigger_method = "pro_api"
        try:
            if self.config.trigger_mode == TriggerMode.FREE_HOTKEY:
                trigger_method = "free_uia_hotkey"
                await asyncio.to_thread(self.uia_trigger.trigger_rew_rta, "start")
            else:
                try:
                    await self.client.run_rta_command("Reset averaging")
                except RewProRequiredError:
                    pass
                try:
                    await self.client.run_rta_command("Start")
                except RewProRequiredError as exc:
                    if self.config.trigger_mode == TriggerMode.PRO_API:
                        raise
                    trigger_method = "free_uia_hotkey"
                    record_event(
                        "rew_bridge",
                        "mmm_pro_fallback",
                        {"label": label, "status_code": exc.status_code},
                        level="WARN",
                    )
                    await asyncio.to_thread(self.uia_trigger.trigger_rew_rta, "start")

            # Wait up to duration_s or until RTA stops after reaching target averages
            deadline = time.monotonic() + max(0.05, duration_s)
            while time.monotonic() < deadline:
                try:
                    status = await self.client.get_rta_status()
                    if status.get("running") is False and (time.monotonic() - start_time) >= min(1.0, duration_s * 0.5):
                        break
                except Exception:
                    pass
                await asyncio.sleep(min(0.25, max(0.02, duration_s / 4.0)))

            # Stop RTA cleanly
            if trigger_method == "pro_api":
                try:
                    await self.client.run_rta_command("Stop")
                except RewProRequiredError:
                    await asyncio.to_thread(self.uia_trigger.trigger_rew_rta, "stop")
            else:
                await asyncio.to_thread(self.uia_trigger.trigger_rew_rta, "stop")
        finally:
            if self.signal_player is not None:
                self.signal_player.stop()

        fr = await self.client.get_rta_captured_data()
        if fr is None:
            record_event("rew_bridge", "mmm_empty_spectrum", {"label": label}, level="ERROR")
            raise RuntimeError("REW RTA returned no captured spectrum data.")

        elapsed = round(time.monotonic() - start_time, 3)
        bundle = MeasurementBundle(
            summary=MeasurementSummary(id=f"rta_{int(time.time())}", title=label),
            frequency_response=fr,
        )
        result = SweepResult(
            measurement_id=bundle.summary.id,
            title=label,
            trigger_method=trigger_method,
            elapsed_seconds=elapsed,
            has_frequency_response=True,
            has_impulse_response=False,
            has_distortion=False,
            rew_free_manual_rta_required=rew_free_manual_rta,
            rew_free_rta_checklist=REW_FREE_RTA_CHECKLIST if rew_free_manual_rta else None,
        )
        record_event(
            "rew_bridge",
            "mmm_complete",
            {
                "label": label,
                "trigger_method": trigger_method,
                "elapsed_seconds": elapsed,
                "fr_points": len(fr.frequencies_hz),
            },
        )
        return result, bundle
