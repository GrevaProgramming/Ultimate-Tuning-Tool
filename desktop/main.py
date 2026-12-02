"""PyWebView Windows desktop launcher for REW Car Tuner.

Starts FastAPI (serving both /api/* and built frontend/dist) on an ephemeral local
port and opens a single native Edge WebView2 window (or runs --smoke-test headlessly).
"""

from __future__ import annotations

import argparse
import json
import socket
import sys
import threading
import time
from pathlib import Path

import httpx
import uvicorn
import webview

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from backend.app import create_app
from backend.config import load_config
from backend.diagnostics import export_diagnostic_bundle, install_global_exception_hooks
from backend.session.store import SessionStore


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def main(argv: list[str] | None = None) -> int:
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

    port = _find_free_port()
    app = create_app()
    server_config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning")
    server = uvicorn.Server(server_config)

    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()

    base_url = f"http://127.0.0.1:{port}"
    healthy = False
    for _ in range(80):
        try:
            resp = httpx.get(f"{base_url}/api/health", timeout=0.5)
            if resp.status_code == 200:
                healthy = True
                break
        except Exception:
            pass
        time.sleep(0.1)

    try:
        if not healthy:
            print("ERROR: Backend failed to respond on /api/health", file=sys.stderr)
            return 1

        if args.smoke_test:
            health_data = httpx.get(f"{base_url}/api/health", timeout=2.0).json()
            root_resp = httpx.get(f"{base_url}/", timeout=2.0)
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

        webview.create_window(
            title="Ultimate Tuning Tool (UTT)",
            url=base_url,
            width=1360,
            height=880,
            min_size=(1024, 700),
        )
        webview.start(gui="edgechromium")
    finally:
        try:
            app.state.signal_player.stop()
        except Exception:
            pass
        server.should_exit = True
        thread.join(timeout=2.0)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
