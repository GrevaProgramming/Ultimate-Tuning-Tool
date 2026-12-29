"""PyWebView Windows desktop launcher for REW Car Tuner.

Starts FastAPI (serving both /api/* and built frontend/dist) on an ephemeral local
port and opens a single native Edge WebView2 window (or runs --smoke-test headlessly).
"""

from __future__ import annotations

import argparse
import ctypes
import ctypes.wintypes
import json
import os
import socket
import sys
import threading
import time
from pathlib import Path
from typing import Any, Optional

import httpx
import uvicorn
import webview

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from backend.app import create_app
from backend.config import load_config
from backend.diagnostics import export_diagnostic_bundle, install_global_exception_hooks, record_crash
from backend.rew_bridge.launcher import close_owned_rew
from backend.session.store import SessionStore

_SINGLE_INSTANCE_MUTEX_NAME = r"Local\UTT_RewCarTuner_SingleInstance"
_ERROR_ALREADY_EXISTS = 183
_MB_ICONERROR = 0x10
_MB_ICONINFORMATION = 0x40


def _is_dir_writable(path: Path) -> bool:
    """Return True if path is an existing directory writable by the current user."""
    if not path.is_dir():
        return False
    probe = path / f".utt_write_probe_{os.getpid()}"
    try:
        probe.write_text("", encoding="utf-8")
        probe.unlink(missing_ok=True)
        return True
    except OSError:
        try:
            probe.unlink(missing_ok=True)
        except OSError:
            pass
        return False


class DesktopJsApi:
    """JS bridge exposed via pywebview for native Windows Save File dialogs."""

    def __init__(self) -> None:
        self._window: webview.Window | None = None

    @staticmethod
    def _resolve_default_save_dir(default_dir: Optional[str], target_hint: Optional[str]) -> Path:
        candidates: list[Path] = []
        if default_dir:
            candidates.append(Path(default_dir))
        hint = (target_hint or "").strip().lower()
        eqapo_dir = Path("C:/Program Files/EqualizerAPO/config")
        if hint == "fletcher":
            appdata = os.environ.get("APPDATA", "")
            if appdata:
                fletcher_presets = Path(appdata) / "Fletcher" / "presets"
                if fletcher_presets.is_dir() or fletcher_presets.parent.is_dir():
                    try:
                        fletcher_presets.mkdir(parents=True, exist_ok=True)
                    except OSError:
                        pass
                if fletcher_presets.is_dir() and _is_dir_writable(fletcher_presets):
                    candidates.append(fletcher_presets)
        elif hint in ("eqapo", "peace") or (not hint and not default_dir):
            if os.name == "nt" and _is_dir_writable(eqapo_dir):
                candidates.append(eqapo_dir)
        downloads = Path.home() / "Downloads"
        if downloads.is_dir():
            candidates.append(downloads)
        return next((p for p in candidates if p.is_dir()), Path.home())

    @staticmethod
    def _file_types_for_filename(default_filename: str) -> tuple[str, ...]:
        ext = Path(default_filename).suffix.lower()
        if ext == ".peace":
            return ("Peace preset (*.peace)", "All files (*.*)")
        if ext == ".csv":
            return ("CSV table (*.csv)", "All files (*.*)")
        if ext == ".txt":
            return ("Text / Preset file (*.txt)", "All files (*.*)")
        return ("All files (*.*)",)

    def save_text_file(
        self,
        default_filename: str = "EqualizerAPO_UTT.txt",
        content: str = "",
        default_dir: Optional[str] = None,
        target_hint: Optional[str] = None,
    ) -> dict[str, Any]:
        if self._window is None:
            return {"saved": False, "cancelled": False, "error": "Desktop window handle is unavailable."}
        resolved_dir = str(self._resolve_default_save_dir(default_dir, target_hint))
        file_types = self._file_types_for_filename(default_filename or "EqualizerAPO_UTT.txt")
        dialog_type = getattr(getattr(webview, "FileDialog", None), "SAVE", getattr(webview, "SAVE_DIALOG", 30))
        try:
            selected = self._window.create_file_dialog(
                dialog_type,
                directory=resolved_dir,
                save_filename=default_filename or "EqualizerAPO_UTT.txt",
                file_types=file_types,
            )
        except Exception as exc:
            return {"saved": False, "cancelled": False, "error": str(exc)}
        if not selected:
            return {"saved": False, "cancelled": True}
        raw_path = selected[0] if isinstance(selected, (list, tuple)) else selected
        if not raw_path or not str(raw_path).strip():
            return {"saved": False, "cancelled": True}
        dest = Path(str(raw_path))
        try:
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(content, encoding="utf-8")
            return {"saved": True, "cancelled": False, "path": str(dest)}
        except PermissionError as exc:
            return {
                "saved": False,
                "cancelled": False,
                "permission_denied": True,
                "error": (
                    f"Permission denied writing to '{dest}' (folder requires Administrator privileges). "
                    f"Choose Downloads or another writable folder ({exc})."
                ),
            }
        except Exception as exc:
            return {"saved": False, "cancelled": False, "error": str(exc)}


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _ensure_loopback_no_proxy() -> None:
    existing = os.environ.get("NO_PROXY") or os.environ.get("no_proxy") or ""
    hosts = [h.strip() for h in existing.split(",") if h.strip()]
    for req in ("127.0.0.1", "localhost", "::1"):
        if req not in hosts:
            hosts.append(req)
    joined = ",".join(hosts)
    os.environ["NO_PROXY"] = joined
    os.environ["no_proxy"] = joined


def _show_error_dialog(title: str, message: str, icon: int = _MB_ICONERROR) -> None:
    """Display a native Windows MessageBox on startup/WebView2 errors (console=False safe)."""
    if os.name != "nt":
        return
    try:
        ctypes.windll.user32.MessageBoxW(0, str(message), str(title), int(icon))
    except Exception:
        pass


def _acquire_single_instance_mutex(
    mutex_name: str = _SINGLE_INSTANCE_MUTEX_NAME,
) -> tuple[Optional[int], bool]:
    """Acquire a per-user Windows named mutex; returns (handle, already_running)."""
    if os.name != "nt":
        return None, False
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.wintypes.BOOL, ctypes.c_wchar_p]
        kernel32.CreateMutexW.restype = ctypes.wintypes.HANDLE
        kernel32.CloseHandle.argtypes = [ctypes.wintypes.HANDLE]
        kernel32.CloseHandle.restype = ctypes.wintypes.BOOL
        handle = kernel32.CreateMutexW(None, False, mutex_name)
        err = ctypes.get_last_error()
        if not handle:
            return None, False
        if err == _ERROR_ALREADY_EXISTS:
            kernel32.CloseHandle(handle)
            return None, True
        return int(handle), False
    except Exception:
        return None, False


def _release_single_instance_mutex(handle: Optional[int]) -> None:
    """Release and close the Windows single-instance mutex handle."""
    if not handle or os.name != "nt":
        return
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CloseHandle.argtypes = [ctypes.wintypes.HANDLE]
        kernel32.CloseHandle.restype = ctypes.wintypes.BOOL
        kernel32.CloseHandle(ctypes.wintypes.HANDLE(handle))
    except Exception:
        pass


def main(argv: list[str] | None = None) -> int:
    _ensure_loopback_no_proxy()
    install_global_exception_hooks()
    parser = argparse.ArgumentParser(description="REW Car Tuner Desktop")
    parser.add_argument(
        "--smoke-test",
        action="store_true",
        help="Start backend, verify /api/health and built frontend/, then exit 0.",
    )
    parser.add_argument(
        "--diag-bundle",
        action="store_true",
        help="Export a forensic diagnostics zip bundle into user logs and exit 0.",
    )
    args = parser.parse_args(argv)

    if args.diag_bundle:
        bundle_path = export_diagnostic_bundle(store=SessionStore(), config=load_config())
        print(json.dumps({"bundle_path": str(bundle_path), "size_bytes": bundle_path.stat().st_size}))
        return 0

    mutex_handle: Optional[int] = None
    if not args.smoke_test:
        mutex_handle, already_running = _acquire_single_instance_mutex()
        if already_running:
            msg = "Ultimate Tuning Tool (UTT) is already running. Check your taskbar or existing window."
            print(msg, file=sys.stderr)
            _show_error_dialog("Ultimate Tuning Tool (UTT)", msg, icon=_MB_ICONINFORMATION)
            return 1

    port = _find_free_port()
    app = create_app()
    server_config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning")
    server = uvicorn.Server(server_config)

    server_errors: list[BaseException] = []

    def _run_server() -> None:
        try:
            server.run()
        except BaseException as exc:
            server_errors.append(exc)

    thread = threading.Thread(target=_run_server, daemon=True)
    thread.start()

    base_url = f"http://127.0.0.1:{port}"
    healthy = False
    with httpx.Client(trust_env=False) as local_http:
        for _ in range(80):
            if not thread.is_alive():
                break
            try:
                resp = local_http.get(f"{base_url}/api/health", timeout=0.5)
                if resp.status_code == 200:
                    healthy = True
                    break
            except Exception:
                pass
            if not thread.is_alive():
                break
            time.sleep(0.1)

    try:
        if not healthy:
            detail = (
                f"Backend failed to start on {base_url}: {server_errors[0]}"
                if server_errors
                else "Backend failed to respond on /api/health"
            )
            print(f"ERROR: {detail}", file=sys.stderr)
            record_crash(
                "desktop_backend_startup",
                server_errors[0] if server_errors else RuntimeError(detail),
                {"base_url": base_url, "smoke_test": bool(args.smoke_test)},
            )
            if not args.smoke_test:
                _show_error_dialog(
                    "Ultimate Tuning Tool — Startup Error",
                    f"Ultimate Tuning Tool could not start its local backend.\n\n{detail}",
                )
            return 1

        if args.smoke_test:
            with httpx.Client(trust_env=False) as local_http:
                health_data = local_http.get(f"{base_url}/api/health", timeout=2.0).json()
                root_resp = local_http.get(f"{base_url}/", timeout=2.0)
            if root_resp.status_code != 200 or "Ultimate Tuning Tool" not in root_resp.text:
                print(
                    f"ERROR: Frontend SPA not served cleanly (status={root_resp.status_code})",
                    file=sys.stderr,
                )
                return 2

            # Verify Win32/UIA automation + pywinauto/comtypes import cleanly in frozen mode without writing to _internal/
            is_frozen = bool(getattr(sys, "frozen", False))
            meipass = getattr(sys, "_MEIPASS", None)
            gen_dir_path = (Path(meipass) / "comtypes" / "gen") if (is_frozen and meipass) else None
            before_gen_files = (
                {p.name for p in gen_dir_path.iterdir()}
                if (gen_dir_path is not None and gen_dir_path.exists())
                else set()
            )
            import backend.rew_bridge.automation  # noqa: F401
            import comtypes.client as _comtypes_client  # type: ignore[import-untyped]

            if is_frozen:
                _comtypes_client.gen_dir = None
            from pywinauto import Application as _PywinautoApp  # type: ignore[import-untyped]  # noqa: F401

            if is_frozen and _comtypes_client.gen_dir is not None:
                print(
                    f"ERROR: Expected comtypes.client.gen_dir to be None when frozen, got {_comtypes_client.gen_dir}",
                    file=sys.stderr,
                )
                return 3
            if gen_dir_path is not None and gen_dir_path.exists():
                after_gen_files = {p.name for p in gen_dir_path.iterdir()}
                if after_gen_files != before_gen_files:
                    print(
                        f"ERROR: Frozen import wrote into _internal/comtypes/gen: {sorted(after_gen_files - before_gen_files)}",
                        file=sys.stderr,
                    )
                    return 4

            print(
                json.dumps(
                    {
                        "smoke_test": "passed",
                        "health": health_data,
                        "spa_bytes": len(root_resp.content),
                        "uia_import_ok": True,
                        "comtypes_gen_dir": None if _comtypes_client.gen_dir is None else str(_comtypes_client.gen_dir),
                    }
                )
            )
            return 0

        try:
            js_api = DesktopJsApi()
            win = webview.create_window(
                title="Ultimate Tuning Tool (UTT)",
                url=base_url,
                width=1360,
                height=880,
                min_size=(1024, 700),
                js_api=js_api,
            )
            js_api._window = win
            webview.start(gui="edgechromium")
        except Exception as exc:
            err_msg = (
                "Failed to open the UTT desktop window (ensure Microsoft Edge WebView2 Runtime is installed).\n\n"
                f"{exc}"
            )
            print(f"ERROR: {err_msg}", file=sys.stderr)
            record_crash("desktop_webview", exc, {"base_url": base_url})
            _show_error_dialog("Ultimate Tuning Tool — Window Error", err_msg)
            return 1
    finally:
        try:
            app.state.signal_player.stop()
        except Exception:
            pass
        try:
            close_owned_rew()
        except Exception:
            pass
        server.should_exit = True
        thread.join(timeout=2.0)
        _release_single_instance_mutex(mutex_handle)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
