"""Hybrid Pro-API + Free-tier Windows Win32/Hotkey sweep automation bridge."""

from __future__ import annotations

import asyncio
import ctypes
import ctypes.wintypes
import os
import re
import sys
import threading
import time
from contextlib import asynccontextmanager
from typing import Any, AsyncIterator, Callable, Optional, Protocol

from backend.audio.generator import SignalType, TestSignalPlayer
from backend.config import AppConfig, TriggerMode
from backend.diagnostics import record_event
from backend.rew_bridge.client import RewApiClient, RewProRequiredError, clean_rew_warning_text, extract_measurement_warnings
from backend.rew_bridge.models import MeasurementBundle, MeasurementSummary, SweepRequest, SweepResult

_WM_CLOSE = 0x0010
_WM_SYSCOMMAND = 0x0112
_SC_MINIMIZE = 0xF020
_VK_CONTROL = 0x11
_VK_SHIFT = 0x10
_VK_MENU = 0x12
_VK_RETURN = 0x0D
_VK_SPACE = 0x20
_VK_M = 0x4D
_VK_S = 0x53
_VK_T = 0x54
_KEYEVENTF_KEYUP = 0x0002
_SW_SHOWNOACTIVATE = 4
_SW_MINIMIZE = 6
_SW_SHOWMINNOACTIVE = 7
_SW_RESTORE = 9


class RewBusyError(RuntimeError):
    """Raised when a second REW capture is requested while one is still running."""


_CAPTURE_LOCKS: dict[int, asyncio.Lock] = {}


@asynccontextmanager
async def _capture_guard() -> AsyncIterator[None]:
    """Serialize REW-driving captures: reject (not queue) a duplicate while one is in flight."""
    loop_key = id(asyncio.get_running_loop())
    lock = _CAPTURE_LOCKS.setdefault(loop_key, asyncio.Lock())
    if lock.locked():
        raise RewBusyError(
            "Another REW measurement is still running — wait for it to finish, then try again."
        )
    async with lock:
        yield


def _run_bounded(fn: Callable[[], Any], timeout_s: float, default: Any) -> Any:
    """Run a possibly-hanging UIA call on a daemon thread so a stuck Java window can't stall a sweep."""
    box: list[Any] = [default]

    def _work() -> None:
        try:
            box[0] = fn()
        except Exception:
            box[0] = default

    th = threading.Thread(target=_work, daemon=True)
    th.start()
    th.join(max(0.05, float(timeout_s)))
    if th.is_alive():
        record_event("rew_bridge", "uia_call_timeout", {"timeout_s": timeout_s}, level="WARN")
        return default
    return box[0]

_UPDATE_DIALOG_NEEDLES = (
    "update available",
    "new version",
    "new rew version",
    "version available",
    "check for updates",
    "software update",
)
_SPL_CAL_NEEDLES = ("spl not calibrated",)
_LEVEL_WARNING_DIALOG_NEEDLES = (
    "very low signal",
    "signal level",
    "level too low",
    "low snr",
    "snr",
    "headroom",
    "clipping",
    "input level",
    "low level",
    "message",
    "warning",
)
_DEVICE_CHANGE_DIALOG_NEEDLES = (
    "audio device list has changed",
    "audio devices changed",
    "new audio device",
    "device list has changed",
    "soundcard",
)
_ERROR_DIALOG_NEEDLES = (
    "error",
    "failed",
    "unable to",
    "cannot ",
    "unavailable",
    "line unavailable",
    "timing reference",
    "no timing",
    "exception",
    "problem",
    "alert",
    "notice",
    "invalid",
    "calibration",
    "overload",
    "timeout",
    "not found",
    "not connected",
    "in use",
    "busy",
    "sample rate",
    "confirm",
    "information",
)
_OTHER_BLOCKING_DIALOG_NEEDLES = (
    "previous measurements found",
    "mic cal error",
)
_KNOWN_OPERATIONAL_WINDOW_NEEDLES = (
    "make a measurement",
    "measuring",
    "rta",
    "spectrum",
    "generator",
    "signal generator",
    "preferences",
    "eq",
    "spl meter",
    "scope",
    "overlays",
    "level meters",
)
_BLOCKING_DIALOG_NEEDLES = (
    _UPDATE_DIALOG_NEEDLES
    + _SPL_CAL_NEEDLES
    + _DEVICE_CHANGE_DIALOG_NEEDLES
    + _LEVEL_WARNING_DIALOG_NEEDLES
    + _ERROR_DIALOG_NEEDLES
    + _OTHER_BLOCKING_DIALOG_NEEDLES
)


def _get_window_class_name(hwnd: int) -> str:
    if os.name != "nt" or not hwnd:
        return ""
    try:
        user32 = ctypes.windll.user32
        if not hasattr(user32, "GetClassNameW"):
            return ""
        buf = ctypes.create_unicode_buffer(128)
        n = int(user32.GetClassNameW(hwnd, buf, 128))
        return str(buf.value[:n]) if n > 0 else ""
    except Exception:
        return ""


def _is_blocking_dialog_title(title: str, class_name: str = "") -> bool:
    low = (title or "").strip().lower()
    if not low:
        return False
    if "make a measurement" in low or low in ("measure", "measurement") or low.startswith("measuring"):
        return False
    if any(needle in low for needle in _UPDATE_DIALOG_NEEDLES):
        return True
    if "room eq wizard" in low or re.search(r"\brew\s+v\d", low):
        return False
    if any(needle in low for needle in _BLOCKING_DIALOG_NEEDLES):
        return True
    if class_name in ("SunAwtDialog", "#32770") and not any(op in low for op in _KNOWN_OPERATIONAL_WINDOW_NEEDLES):
        return True
    return False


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
    if any(needle in low for needle in _UPDATE_DIALOG_NEEDLES):
        return False
    if not (re.search(r"\brew\s+v\d", low) or "room eq wizard" in low):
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


def _default_minimize_hwnd(hwnd: int) -> None:
    user32 = ctypes.windll.user32
    if hasattr(user32, "PostMessageW"):
        user32.PostMessageW(hwnd, _WM_SYSCOMMAND, _SC_MINIMIZE, 0)
    if hasattr(user32, "ShowWindow"):
        user32.ShowWindow(hwnd, _SW_MINIMIZE)


def _show_no_activate(hwnd: int) -> None:
    """Reveal a minimized window strictly without activating or stealing foreground focus."""
    if os.name != "nt" or not hwnd:
        return
    user32 = ctypes.windll.user32
    if hasattr(user32, "ShowWindow"):
        user32.ShowWindow(hwnd, _SW_SHOWNOACTIVATE)


def minimize_rew_window(
    rew_hwnd: Optional[int] = None,
    *,
    retries: int = 3,
    delay_s: float = 0.12,
    ignore_non_blocking_dialogs: bool = False,
    discover_fn: Optional[Callable[[], tuple[Optional[int], set[int], list[tuple[int, int, str]]]]] = None,
    minimize_fn: Optional[Callable[[int], None]] = None,
    is_iconic_fn: Optional[Callable[[int], bool]] = None,
    sleep_fn: Optional[Callable[[float], None]] = None,
) -> bool:
    """Reliably minimize REW's main window without stealing foreground focus, confirming IsIconic."""
    if os.name != "nt" and minimize_fn is None:
        return False
    try:
        main_hwnd, rew_pids, windows = (discover_fn or _discover_rew_windows)()
        target = rew_hwnd or main_hwnd
        if not target:
            return False
        for hwnd, pid, title in windows:
            if pid in rew_pids and hwnd != target and title.strip():
                if not ignore_non_blocking_dialogs or _is_blocking_dialog_title(title):
                    return False

        do_min = minimize_fn or _default_minimize_hwnd
        check_iconic = is_iconic_fn or (
            lambda h: bool(ctypes.windll.user32.IsIconic(h)) if hasattr(ctypes.windll.user32, "IsIconic") else True
        )
        sleeper = sleep_fn or time.sleep

        for attempt in range(max(1, int(retries))):
            do_min(target)
            if delay_s > 0:
                sleeper(delay_s)
            if check_iconic(target):
                return True
            if attempt + 1 < max(1, int(retries)) and delay_s > 0:
                sleeper(delay_s * 0.5)
        return bool(check_iconic(target))
    except Exception:
        return False


def _safe_minimize_rew(rew_hwnd: int, ignore_non_blocking_dialogs: bool = False) -> bool:
    """Minimize REW's main window when no blocking REW dialog is still open."""
    if not rew_hwnd:
        return False
    return minimize_rew_window(rew_hwnd, ignore_non_blocking_dialogs=ignore_non_blocking_dialogs)


_VK_F24 = 0x87


def _window_title(hwnd: Optional[int]) -> str:
    if os.name != "nt" or not hwnd:
        return ""
    user32 = ctypes.windll.user32
    length = user32.GetWindowTextLengthW(hwnd)
    if length <= 0:
        return ""
    buf = ctypes.create_unicode_buffer(length + 1)
    user32.GetWindowTextW(hwnd, buf, length + 1)
    return buf.value


def _ensure_foreground(hwnd: int, attempts: int = 4) -> bool:
    """Bring hwnd to the foreground, retrying with the standard foreground-lock workaround.

    Without this a minimized REW is restored but never focused, so Ctrl+M / Alt+S keystrokes land in
    whatever window is on top (usually UTT) and the sweep silently never starts.
    """
    if os.name != "nt" or not hwnd:
        return False
    user32 = ctypes.windll.user32
    for _ in range(max(1, attempts)):
        if _focus_hwnd(hwnd) or int(user32.GetForegroundWindow()) == hwnd:
            return True
        _press_key(_VK_F24)  # harmless input event that lifts Windows' foreground lock
        try:
            if hasattr(user32, "AllowSetForegroundWindow"):
                user32.AllowSetForegroundWindow(-1)
            if hasattr(user32, "SwitchToThisWindow"):
                user32.SwitchToThisWindow(hwnd, True)
        except Exception:
            pass
        time.sleep(0.12)
    return int(user32.GetForegroundWindow()) == hwnd


def _find_measure_window(
    rew_pids: set[int],
    rew_main_hwnd: int,
    known_before: set[int],
    timeout_s: float,
    enum_fn: Optional[Callable[[], list[tuple[int, int, str]]]] = None,
) -> Optional[int]:
    """Find REW's Measure dialog by title ('Make a measurement' / 'Measure'), ignoring warning popups."""
    deadline = time.monotonic() + max(0.05, timeout_s)
    fetcher = enum_fn or _enum_visible_windows
    while True:
        fallback: Optional[int] = None
        for hwnd, pid, title in fetcher():
            if pid not in rew_pids or hwnd == rew_main_hwnd:
                continue
            if _is_blocking_dialog_title(title):
                continue
            low = title.lower()
            if "make a measurement" in low or ("measure" in low and "measured" not in low):
                return hwnd
            if hwnd not in known_before and title.strip() and fallback is None:
                fallback = hwnd
        if fallback is not None:
            return fallback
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
        self.last_dismissed_warnings: list[str] = []

    @staticmethod
    def _get_foreground_hwnd() -> Optional[int]:
        if os.name != "nt":
            return None
        hwnd = int(ctypes.windll.user32.GetForegroundWindow())
        return hwnd or None

    @staticmethod
    def _restore_foreground_hwnd(
        hwnd: Optional[int],
        *,
        foreground_hwnd_fn: Optional[Callable[[], Optional[int]]] = None,
        discover_fn: Optional[Callable[[], tuple[Optional[int], set[int], list[tuple[int, int, str]]]]] = None,
        focus_fn: Optional[Callable[[int], bool]] = None,
    ) -> bool:
        """Restore focus to UTT only if REW currently owns foreground — never interrupt another app."""
        if os.name != "nt" and focus_fn is None:
            return False
        if not hwnd:
            return False
        fg_getter = foreground_hwnd_fn or WindowsUiaSweepTrigger._get_foreground_hwnd
        cur_fg = fg_getter()
        if cur_fg and cur_fg != hwnd:
            _main, rew_pids, windows = (discover_fn or _discover_rew_windows)()
            fg_is_rew = any(h == cur_fg and pid in rew_pids for h, pid, _t in windows)
            if not fg_is_rew:
                return False
        focuser = focus_fn or _focus_hwnd
        return bool(focuser(hwnd))

    def _find_rew_context(self) -> tuple[int, set[int]]:
        rew_hwnd, rew_pids, _windows = _discover_rew_windows()
        if rew_hwnd is None or not rew_pids:
            raise RuntimeError("Could not find an open Room EQ Wizard main window.")
        for pid in rew_pids:
            _check_uipi_elevation_mismatch(pid)
        return rew_hwnd, rew_pids

    def _try_pywinauto_invoke(self, pid: int, title_regex: str, button_titles: tuple[str, ...]) -> bool:
        """Best-effort UIA control invoke via pywinauto, bounded so a busy Java window can't stall sweeps."""
        return bool(
            _run_bounded(
                lambda: self._pywinauto_invoke_impl(pid, title_regex, button_titles),
                timeout_s=3.0,
                default=False,
            )
        )

    def _pywinauto_invoke_impl(self, pid: int, title_regex: str, button_titles: tuple[str, ...]) -> bool:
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
            # Strictly non-activating InvokePattern so REW never enters the foreground
            for btn_title in button_titles:
                btn = win.child_window(title_re=f".*{btn_title}.*", control_type="Button")
                if btn.exists(timeout=0.15):
                    btn.invoke()
                    return True
        except Exception:
            return False
        return False

    def _invoke_with_minimized_fallback(
        self,
        pid: int,
        title_regex: str,
        button_titles: tuple[str, ...],
        hwnd: Optional[int],
    ) -> bool:
        """Invoke via UIA; if Java Swing fails while iconic, reveal via SW_SHOWNOACTIVATE and retry."""
        if self._try_pywinauto_invoke(pid, title_regex, button_titles):
            return True
        if os.name != "nt" or not hwnd:
            return False
        user32 = ctypes.windll.user32
        if hasattr(user32, "IsIconic") and bool(user32.IsIconic(hwnd)):
            _show_no_activate(hwnd)
            time.sleep(0.08)
            ok = self._try_pywinauto_invoke(pid, title_regex, button_titles)
            record_event(
                "rew_bridge",
                "uia_minimized_fallback",
                {"hwnd": hwnd, "title_re": title_regex, "buttons": list(button_titles), "succeeded": ok},
            )
            return ok
        return False

    def _try_dismiss_dialog_buttons(self, pid: int, title: str, button_titles: tuple[str, ...]) -> bool:
        """Click a safe dismiss button via UIA on REW's PID, bounded against hung Java windows."""
        return bool(
            _run_bounded(
                lambda: self._dismiss_dialog_buttons_impl(pid, title, button_titles),
                timeout_s=3.0,
                default=False,
            )
        )

    def _dismiss_dialog_buttons_impl(self, pid: int, title: str, button_titles: tuple[str, ...]) -> bool:
        """Click an exact safe dismiss button (e.g. Later/No/Skip/Cancel/Close) via UIA on REW's PID."""
        import re

        if not title or not button_titles:
            return False
        title_pat = f"(?i).*{re.escape(title.strip()[:40])}.*"
        for btn_title in button_titles:
            exact_pat = f"(?i)^{re.escape(btn_title)}$"
            try:
                if getattr(sys, "frozen", False):
                    try:
                        import comtypes.client  # type: ignore[import-untyped]

                        comtypes.client.gen_dir = None
                    except Exception:
                        pass
                from pywinauto import Application  # type: ignore[import-untyped]

                app = Application(backend="uia").connect(process=pid, timeout=0.6)
                win = app.window(title_re=title_pat)
                if not win.exists(timeout=0.2):
                    return False
                btn = win.child_window(title_re=exact_pat, control_type="Button")
                if btn.exists(timeout=0.12):
                    btn.invoke()
                    return True
            except Exception:
                continue
        return False

    def dismiss_blocking_dialogs(
        self,
        enum_fn: Optional[Callable[[], list[tuple[int, int, str]]]] = None,
        click_fn: Optional[Callable[[int, str, tuple[str, ...]], bool]] = None,
        accept_key_fn: Optional[Callable[[int], None]] = None,
        class_name_fn: Optional[Callable[[int], str]] = None,
    ) -> int:
        """Close non-sweep modal REW popups (update, SPL cal, device change, errors, SNR/headroom) scoped to REW PIDs."""
        if os.name != "nt":
            return 0
        user32 = ctypes.windll.user32
        _rew_hwnd, rew_pids, windows = _discover_rew_windows(enum_fn=enum_fn)
        dismiss_click = click_fn or self._try_dismiss_dialog_buttons
        get_cls = class_name_fn or _get_window_class_name

        def _accept_enter(target_hwnd: int) -> None:
            if accept_key_fn is not None:
                accept_key_fn(target_hwnd)
                return
            if _ensure_foreground(target_hwnd):
                time.sleep(0.05)
                _press_key(_VK_RETURN)

        def _wm_close_if_still_open(target_hwnd: int) -> bool:
            if accept_key_fn is None and hasattr(user32, "IsWindowVisible") and bool(user32.IsWindowVisible(target_hwnd)):
                time.sleep(0.08)
                if bool(user32.IsWindowVisible(target_hwnd)) and hasattr(user32, "PostMessageW"):
                    user32.PostMessageW(target_hwnd, _WM_CLOSE, 0, 0)
                    return True
            return False

        closed = 0
        for hwnd, pid, title in windows:
            if _rew_hwnd and hwnd == _rew_hwnd:
                continue
            if rew_pids and pid not in rew_pids:
                continue
            low = (title or "").lower()
            cls_name = get_cls(hwnd)
            if not _is_blocking_dialog_title(title, cls_name):
                continue

            if any(k in low for k in _UPDATE_DIALOG_NEEDLES):
                # Never click Download/Update/Yes; only safe postpone/close buttons or WM_CLOSE.
                used_uia = dismiss_click(pid, title, ("Later", "No", "Skip", "Close", "Cancel"))
                if not used_uia:
                    user32.PostMessageW(hwnd, _WM_CLOSE, 0, 0)
                record_event(
                    "rew_bridge",
                    "dialog_dismissed",
                    {"title": title, "kind": "update", "method": "uia" if used_uia else "wm_close"},
                )
                closed += 1
                continue

            if any(k in low for k in _DEVICE_CHANGE_DIALOG_NEEDLES):
                # Java Swing device-list prompt ignores WM_CLOSE; confirm Yes/OK/Reload or Enter first.
                used_uia = dismiss_click(pid, title, ("Yes", "OK", "Reload", "Continue"))
                method = "uia"
                if not used_uia:
                    _accept_enter(hwnd)
                    method = "enter+wm_close" if _wm_close_if_still_open(hwnd) else "enter"
                record_event(
                    "rew_bridge",
                    "dialog_dismissed",
                    {"title": title, "kind": "device_change", "method": method},
                )
                closed += 1
                continue

            if any(k in low for k in _SPL_CAL_NEEDLES):
                # Accept SPL warning cleanly with Continue/OK/Enter so REW does not abort sweep.
                used_uia = dismiss_click(pid, title, ("Continue", "OK"))
                if not used_uia:
                    _accept_enter(hwnd)
                record_event(
                    "rew_bridge",
                    "dialog_dismissed",
                    {"title": title, "kind": "spl_cal", "method": "uia" if used_uia else "enter"},
                )
                closed += 1
                continue

            if any(k in low for k in _LEVEL_WARNING_DIALOG_NEEDLES):
                cleaned = " ".join(title.split()).strip()
                if cleaned and cleaned not in self.last_dismissed_warnings:
                    self.last_dismissed_warnings.append(cleaned)
                # Post-sweep warning ("Very low signal level on measured" / Low SNR / Headroom):
                # click OK/Continue/Yes or press Enter — never WM_CLOSE/Cancel, which can discard the measurement!
                used_uia = dismiss_click(pid, title, ("OK", "Continue", "Yes"))
                if not used_uia:
                    _accept_enter(hwnd)
                record_event(
                    "rew_bridge",
                    "dialog_dismissed",
                    {"title": cleaned or title, "kind": "level_warning", "method": "uia" if used_uia else "enter"},
                )
                closed += 1
                continue

            if any(k in low for k in _ERROR_DIALOG_NEEDLES):
                cleaned = " ".join(title.split()).strip()
                if cleaned and cleaned not in self.last_dismissed_warnings:
                    self.last_dismissed_warnings.append(cleaned)
                used_uia = dismiss_click(pid, title, ("OK", "Continue", "Close", "Yes", "Dismiss", "Cancel"))
                method = "uia"
                if not used_uia:
                    _accept_enter(hwnd)
                    method = "enter+wm_close" if _wm_close_if_still_open(hwnd) else "enter"
                record_event(
                    "rew_bridge",
                    "dialog_dismissed",
                    {"title": cleaned or title, "kind": "error_dialog", "method": method},
                )
                closed += 1
                continue

            cleaned = " ".join(title.split()).strip()
            if cls_name in ("SunAwtDialog", "#32770") and cleaned and cleaned not in self.last_dismissed_warnings:
                self.last_dismissed_warnings.append(cleaned)
            used_uia = dismiss_click(pid, title, ("OK", "Close", "Yes", "Continue"))
            method = "uia"
            if not used_uia:
                _accept_enter(hwnd)
                method = "enter+wm_close" if _wm_close_if_still_open(hwnd) else "enter"
                if not used_uia and hasattr(user32, "PostMessageW") and accept_key_fn is None and method == "enter":
                    pass
            record_event(
                "rew_bridge",
                "dialog_dismissed",
                {"title": cleaned or title, "kind": "unknown_modal" if cls_name in ("SunAwtDialog", "#32770") else "other_blocker", "method": method},
            )
            closed += 1
        return closed

    def trigger_rew_measure(self) -> None:
        if os.name != "nt":
            raise RuntimeError("WindowsUiaSweepTrigger is only supported on Windows.")

        caller_hwnd = self._get_foreground_hwnd()
        rew_hwnd_to_minimize: Optional[int] = None
        brought_rew_forward = False
        try:
            if self.dismiss_blocking_dialogs():
                time.sleep(0.12)

            rew_hwnd, rew_pids = self._find_rew_context()
            rew_pid = next(iter(rew_pids))
            rew_hwnd_to_minimize = rew_hwnd
            was_iconic = bool(ctypes.windll.user32.IsIconic(rew_hwnd))
            known_before = {h for h, p, _t in _enum_visible_windows() if p in rew_pids and h != rew_hwnd}
            measure_hwnd = _find_measure_window(rew_pids, rew_hwnd, known_before, timeout_s=0.06)

            if measure_hwnd is None:
                # Try strictly non-activating UIA first; Java Swing without Access Bridge falls back to Ctrl+M.
                uia_opened = self._invoke_with_minimized_fallback(
                    rew_pid, "(?i).*(rew|room eq wizard).*", ("Measure",), rew_hwnd
                )
                poll_deadline = time.monotonic() + (max(self.post_open_delay_s, 1.5) if uia_opened else 0.25)
                while time.monotonic() < poll_deadline:
                    if self.dismiss_blocking_dialogs():
                        time.sleep(0.08)
                    measure_hwnd = _find_measure_window(rew_pids, rew_hwnd, known_before, timeout_s=0.08)
                    if measure_hwnd is not None:
                        break

                if measure_hwnd is None:
                    if not _ensure_foreground(rew_hwnd):
                        record_event(
                            "rew_bridge",
                            "free_trigger_failed",
                            {"step": "focus_main", "was_minimized": was_iconic},
                            level="ERROR",
                        )
                        raise RuntimeError(
                            "UTT could not bring REW forward to start the sweep (Windows blocked the focus change). "
                            "Click once on the REW window, then press Re-Sweep."
                        )
                    brought_rew_forward = True
                    time.sleep(0.08)
                    _press_combo(_VK_CONTROL, _VK_M)
                    hk_deadline = time.monotonic() + max(self.post_open_delay_s, 1.8)
                    while time.monotonic() < hk_deadline:
                        if self.dismiss_blocking_dialogs():
                            time.sleep(0.08)
                        measure_hwnd = _find_measure_window(rew_pids, rew_hwnd, known_before, timeout_s=0.08)
                        if measure_hwnd is not None:
                            break

            record_event(
                "rew_bridge",
                "free_trigger_step",
                {
                    "was_minimized": was_iconic,
                    "measure_window_found": measure_hwnd is not None,
                    "measure_window_title": _window_title(measure_hwnd) if measure_hwnd else None,
                    "used_hotkey_fallback": brought_rew_forward,
                },
            )

            if measure_hwnd is None:
                raise RuntimeError(
                    "Could not open REW's 'Make a measurement' dialog automatically. "
                    "Click 'Measure' once inside REW, verify settings, then click Re-Sweep."
                )

            invoked = self._invoke_with_minimized_fallback(
                rew_pid,
                "(?i).*(make a measurement|measure).*",
                ("Start Measuring", "Start"),
                measure_hwnd,
            )
            if not invoked:
                if not _ensure_foreground(measure_hwnd):
                    record_event(
                        "rew_bridge",
                        "free_trigger_failed",
                        {"step": "focus_measure", "measure_window_found": True},
                        level="ERROR",
                    )
                    raise RuntimeError(
                        "UTT could not focus REW's Measure window to press Start. "
                        "Click Start inside REW's Measure window."
                    )
                brought_rew_forward = True
                time.sleep(0.08)
                _press_combo(_VK_MENU, _VK_S)
                time.sleep(0.15)
                self.dismiss_blocking_dialogs()
                if _find_measure_window(rew_pids, rew_hwnd, known_before, timeout_s=0.06) is not None:
                    _press_key(_VK_SPACE)
                    time.sleep(0.12)
                    self.dismiss_blocking_dialogs()
            else:
                time.sleep(0.12)
                self.dismiss_blocking_dialogs()
        finally:
            if rew_hwnd_to_minimize:
                _safe_minimize_rew(rew_hwnd_to_minimize)
            if brought_rew_forward:
                self._restore_foreground_hwnd(caller_hwnd)

    def trigger_rew_rta(self, action: str = "toggle") -> None:
        """Trigger REW's RTA window via UIA InvokePattern, falling back to Swing hotkeys if needed."""
        if os.name != "nt":
            raise RuntimeError("WindowsUiaSweepTrigger is only supported on Windows.")

        caller_hwnd = self._get_foreground_hwnd()
        rew_hwnd_to_minimize: Optional[int] = None
        brought_rew_forward = False
        try:
            self.dismiss_blocking_dialogs()
            rew_hwnd, rew_pids = self._find_rew_context()
            rew_pid = next(iter(rew_pids))
            rew_hwnd_to_minimize = rew_hwnd
            rta_hwnd = (
                _wait_for_pid_window(rew_pids, "rta", timeout_s=0.06)
                or _wait_for_pid_window(rew_pids, "spectrum", timeout_s=0.06)
            )
            if rta_hwnd is None:
                uia_rta = self._invoke_with_minimized_fallback(rew_pid, "(?i).*(rew|room eq wizard).*", ("RTA",), rew_hwnd)
                rta_hwnd = (
                    _wait_for_pid_window(rew_pids, "rta", timeout_s=(self.post_open_delay_s if uia_rta else 0.25))
                    or _wait_for_pid_window(rew_pids, "spectrum", timeout_s=0.08)
                )
                if rta_hwnd is None:
                    if not _ensure_foreground(rew_hwnd):
                        raise RuntimeError("UTT could not bring REW forward to open RTA.")
                    brought_rew_forward = True
                    time.sleep(0.08)
                    user32 = ctypes.windll.user32
                    user32.keybd_event(_VK_CONTROL, 0, 0, 0)
                    user32.keybd_event(_VK_SHIFT, 0, 0, 0)
                    user32.keybd_event(_VK_T, 0, 0, 0)
                    time.sleep(0.03)
                    user32.keybd_event(_VK_T, 0, _KEYEVENTF_KEYUP, 0)
                    user32.keybd_event(_VK_SHIFT, 0, _KEYEVENTF_KEYUP, 0)
                    user32.keybd_event(_VK_CONTROL, 0, _KEYEVENTF_KEYUP, 0)
                    rta_hwnd = (
                        _wait_for_pid_window(rew_pids, "rta", timeout_s=max(self.post_open_delay_s, 1.5))
                        or _wait_for_pid_window(rew_pids, "spectrum", timeout_s=0.08)
                        or rew_hwnd
                    )

            norm = action.strip().lower()
            btn_titles = ("Save",) if norm == "save" else ("Start", "Stop")
            if self._invoke_with_minimized_fallback(rew_pid, "(?i).*(rta|spectrum).*", btn_titles, rta_hwnd):
                return
            if not _ensure_foreground(rta_hwnd):
                raise RuntimeError(f"Could not trigger REW RTA '{norm}' via background UIA or hotkey.")
            brought_rew_forward = True
            time.sleep(0.08)
            _press_combo(_VK_MENU, _VK_S if norm == "save" else _VK_T)
            time.sleep(0.15)
        finally:
            if rew_hwnd_to_minimize:
                _safe_minimize_rew(rew_hwnd_to_minimize)
            if brought_rew_forward:
                self._restore_foreground_hwnd(caller_hwnd)


class SweepCoordinator:
    """Coordinates sweep triggering, measurement ID polling, and raw array retrieval."""

    def __init__(
        self,
        client: RewApiClient,
        config: AppConfig,
        uia_trigger: Optional[SweepTriggerBackend] = None,
        poll_interval_s: float = 0.25,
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
        """Serialized REW sweep capture; a concurrent second request is rejected with RewBusyError."""
        async with _capture_guard():
            return await self._capture_sweep_locked(request, on_status)

    async def _capture_sweep_locked(
        self,
        request: SweepRequest,
        on_status: Optional[Callable[[str], None]] = None,
    ) -> tuple[SweepResult, MeasurementBundle]:
        """Trigger a REW sweep (Pro API or Free UIA fallback) and return the resulting bundle."""
        start_time = time.monotonic()
        if hasattr(self.uia_trigger, "last_dismissed_warnings"):
            self.uia_trigger.last_dismissed_warnings = []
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
        if self.client._transport is None and os.name == "nt":
            await asyncio.to_thread(minimize_rew_window, ignore_non_blocking_dialogs=True)

        timeout = request.timeout_seconds or self.config.sweep_timeout_seconds
        deadline = time.monotonic() + timeout
        new_id: Optional[str] = None
        new_title = request.label

        while time.monotonic() < deadline:
            await asyncio.to_thread(self.uia_trigger.dismiss_blocking_dialogs)
            if self.client._transport is None and os.name == "nt":
                await asyncio.to_thread(minimize_rew_window, ignore_non_blocking_dialogs=True)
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
                f"Timed out after {timeout:.1f}s waiting for REW to finish a sweep. "
                "Open REW's Measure window to verify it is not waiting on a prompt."
            )

        if on_status:
            on_status(f"Pulling raw FR, impulse, and distortion arrays for '{new_id}'...")

        await asyncio.to_thread(self.uia_trigger.dismiss_blocking_dialogs)
        if self.client._transport is None:
            await asyncio.to_thread(minimize_rew_window, ignore_non_blocking_dialogs=True)

        bundle = await self.client.pull_measurement_bundle(new_id)
        await asyncio.to_thread(self.uia_trigger.dismiss_blocking_dialogs)
        if self.client._transport is None:
            await asyncio.to_thread(minimize_rew_window, ignore_non_blocking_dialogs=True)

        app_warns = await self.client.get_application_warnings()
        meas_warns = extract_measurement_warnings(bundle.summary)
        dialog_warns = list(getattr(self.uia_trigger, "last_dismissed_warnings", []) or [])
        combined_rew_warns: list[str] = []
        for raw_msg in app_warns + meas_warns + dialog_warns:
            msg = clean_rew_warning_text(raw_msg)
            if msg and msg not in combined_rew_warns:
                combined_rew_warns.append(msg)

        lvls = await self.client.get_input_levels()
        raw_meta = bundle.summary.raw_metadata or {}
        in_peak = None
        in_headroom = raw_meta.get("headroom_db") or raw_meta.get("inputHeadroomDb")
        in_clipped = raw_meta.get("clipped")
        if isinstance(lvls, dict):
            pk = lvls.get("inputPeakDbfs")
            if pk is None:
                pk = lvls.get("peakDbfs")
            if pk is None and isinstance(lvls.get("peak"), list):
                nums = [float(x) for x in lvls["peak"] if isinstance(x, (int, float))]
                if nums:
                    pk = max(nums)
            if isinstance(pk, (int, float)):
                in_peak = float(pk)
            if in_headroom is None:
                hr = lvls.get("headroomDb") or lvls.get("headroom_db")
                if isinstance(hr, (int, float)):
                    in_headroom = float(hr)
            if in_clipped is None and isinstance(lvls.get("clipped"), bool):
                in_clipped = lvls.get("clipped")

        elapsed = round(time.monotonic() - start_time, 3)

        result = SweepResult(
            measurement_id=new_id,
            title=new_title,
            trigger_method=trigger_method,
            elapsed_seconds=elapsed,
            has_frequency_response=bundle.frequency_response is not None,
            has_impulse_response=bundle.impulse_response is not None,
            has_distortion=bundle.distortion is not None,
            rew_warnings=combined_rew_warns,
            input_peak_dbfs=in_peak,
            input_headroom_db=float(in_headroom) if isinstance(in_headroom, (int, float)) else None,
            input_clipped=bool(in_clipped) if isinstance(in_clipped, bool) else None,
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

    async def capture_mmm(self, *args: Any, **kwargs: Any) -> tuple[SweepResult, MeasurementBundle]:
        """Serialized MMM capture; a concurrent second request is rejected with RewBusyError."""
        async with _capture_guard():
            return await self._capture_mmm_locked(*args, **kwargs)

    async def _capture_mmm_locked(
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
        if hasattr(self.uia_trigger, "last_dismissed_warnings"):
            self.uia_trigger.last_dismissed_warnings = []
        await asyncio.to_thread(self.uia_trigger.dismiss_blocking_dialogs)

        rew_free_manual_rta = False
        rta_mode = "RTA 1/48 octave"
        try:
            rta_cfg = await self.client.configure_rta_mmm(averages=averages)
            if isinstance(rta_cfg, dict) and rta_cfg.get("mode"):
                rta_mode = str(rta_cfg["mode"])
        except RewProRequiredError:
            rew_free_manual_rta = True
            rta_mode = "REW Free (manual RTA)"
            record_event(
                "rew_bridge",
                "rta_config_pro_required",
                {"label": label, "averages": averages},
                level="WARN",
            )

        rew_gen_started = False
        local_started = False
        pink_source = "none"
        if play_pink_noise:
            # REW's built-in /generator does not enforce per-capture L/R routing or uncorrelated
            # stereo; route single-channel, uncorrelated, or band-limited (raw tweeter) playback
            # exclusively through local TestSignalPlayer, which applies exact LR4 24 dB/oct HPF.
            requires_local_routing = (
                signal_type in (SignalType.PINK_LEFT, SignalType.PINK_RIGHT, SignalType.UNCORRELATED_PINK)
                or (highpass_hz is not None and float(highpass_hz) > 20.0)
            )
            if not requires_local_routing:
                rew_gen_started = await self.client.start_pink_noise_generator(
                    level_dbfs=level_dbfs,
                    highpass_hz=highpass_hz,
                )
            if rew_gen_started:
                pink_source = "rew_generator"
            elif self.signal_player is not None:
                try:
                    self.signal_player.start(
                        signal_type=signal_type,
                        level_dbfs=level_dbfs,
                        output_device=output_device,
                        highpass_hz=highpass_hz,
                    )
                    local_started = True
                    pink_source = "local_sounddevice"
                except RuntimeError as exc:
                    record_event(
                        "rew_bridge",
                        "mmm_audio_unavailable",
                        {"label": label, "error": str(exc)},
                        level="WARN",
                    )
                    raise

        in_peak: Optional[float] = None
        in_headroom: Optional[float] = None
        in_clipped: Optional[bool] = None

        def _merge_input_levels(lvls_payload: Optional[dict[str, Any]]) -> None:
            nonlocal in_peak, in_headroom, in_clipped
            if not isinstance(lvls_payload, dict):
                return
            pk = lvls_payload.get("inputPeakDbfs")
            if pk is None:
                pk = lvls_payload.get("peakDbfs")
            if pk is None and isinstance(lvls_payload.get("peak"), list):
                nums = [float(x) for x in lvls_payload["peak"] if isinstance(x, (int, float))]
                if nums:
                    pk = max(nums)
            if isinstance(pk, (int, float)):
                val = float(pk)
                in_peak = val if in_peak is None else max(in_peak, val)
            hr = lvls_payload.get("headroomDb") or lvls_payload.get("headroom_db")
            if isinstance(hr, (int, float)):
                hr_val = float(hr)
                in_headroom = hr_val if in_headroom is None else min(in_headroom, hr_val)
            if isinstance(lvls_payload.get("clipped"), bool):
                in_clipped = bool(in_clipped) or bool(lvls_payload.get("clipped"))

        trigger_method = "pro_api"
        try:
            if (rew_gen_started or local_started) and self.client._transport is None:
                await asyncio.sleep(0.15)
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

            # Wait up to duration_s or until RTA stops after reaching target averages,
            # sampling input levels WHILE pink noise / RTA are active rather than after stop().
            deadline = time.monotonic() + max(0.05, duration_s)
            while time.monotonic() < deadline:
                await asyncio.sleep(min(0.25, max(0.02, duration_s / 4.0)))
                if self.client._transport is None and os.name == "nt":
                    await asyncio.to_thread(minimize_rew_window, ignore_non_blocking_dialogs=True)
                try:
                    _merge_input_levels(await self.client.get_input_levels())
                except Exception:
                    pass
                try:
                    status = await self.client.get_rta_status()
                    if status.get("running") is False and (time.monotonic() - start_time) >= min(1.0, duration_s * 0.5):
                        break
                except Exception:
                    pass

            if in_peak is None and in_headroom is None:
                try:
                    _merge_input_levels(await self.client.get_input_levels())
                except Exception:
                    pass

            # Stop RTA cleanly
            if trigger_method == "pro_api":
                try:
                    await self.client.run_rta_command("Stop")
                except RewProRequiredError:
                    await asyncio.to_thread(self.uia_trigger.trigger_rew_rta, "stop")
            else:
                await asyncio.to_thread(self.uia_trigger.trigger_rew_rta, "stop")
        finally:
            if rew_gen_started:
                await self.client.stop_generator()
            if self.signal_player is not None:
                self.signal_player.stop()

        fr = await self.client.get_rta_captured_data()
        if fr is None:
            record_event("rew_bridge", "mmm_empty_spectrum", {"label": label}, level="ERROR")
            raise RuntimeError("REW RTA returned no captured spectrum data.")

        await asyncio.to_thread(self.uia_trigger.dismiss_blocking_dialogs)
        if self.client._transport is None:
            await asyncio.to_thread(minimize_rew_window)
        app_warns = await self.client.get_application_warnings()
        dialog_warns = list(getattr(self.uia_trigger, "last_dismissed_warnings", []) or [])
        combined_warns: list[str] = []
        for msg in app_warns + dialog_warns:
            if msg and msg not in combined_warns:
                combined_warns.append(msg)
        if in_peak is None and in_headroom is None:
            _merge_input_levels(await self.client.get_input_levels())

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
            rew_warnings=combined_warns,
            input_peak_dbfs=in_peak,
            input_headroom_db=in_headroom,
            input_clipped=in_clipped,
        )
        band_medians_db: dict[str, Optional[float]] = {}
        try:
            import statistics

            for bname, lo_hz, hi_hz in (
                ("20_200", 20.0, 200.0),
                ("200_1500", 200.0, 1500.0),
                ("1500_5000", 1500.0, 5000.0),
                ("5000_20000", 5000.0, 20000.0),
            ):
                vals = [
                    float(m)
                    for f, m in zip(fr.frequencies_hz, fr.magnitude_db)
                    if lo_hz <= float(f) < hi_hz
                ]
                band_medians_db[bname] = round(statistics.median(vals), 2) if vals else None
        except Exception:
            band_medians_db = {}

        record_event(
            "rew_bridge",
            "mmm_complete",
            {
                "label": label,
                "trigger_method": trigger_method,
                "rta_mode": rta_mode,
                "pink_source": pink_source,
                "elapsed_seconds": elapsed,
                "fr_points": len(fr.frequencies_hz),
                "band_medians_db": band_medians_db,
            },
        )
        return result, bundle


def finalize_rew_startup_window(
    caller_hwnd: Optional[int] = None,
    *,
    restore_caller: bool = True,
) -> list[str]:
    """Log visible REW window titles, dismiss startup popups, minimize REW, and restore UTT once."""
    if os.name != "nt":
        return []
    rew_hwnd, rew_pids, windows = _discover_rew_windows()
    titles = [t for _h, pid, t in windows if pid in rew_pids and t.strip()]
    if titles:
        record_event("rew_bridge", "rew_startup_windows", {"titles": titles})
    WindowsUiaSweepTrigger().dismiss_blocking_dialogs()
    minimize_rew_window()
    if restore_caller and caller_hwnd:
        _focus_hwnd(caller_hwnd)
    return titles


def minimize_rew_and_restore_caller(caller_hwnd: Optional[int] = None) -> bool:
    """Backwards-compatible wrapper around finalize_rew_startup_window."""
    finalize_rew_startup_window(caller_hwnd)
    return os.name == "nt"
