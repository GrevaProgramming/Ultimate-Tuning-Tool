"""PyWebView Windows desktop launcher for REW Car Tuner.

Starts FastAPI (serving both /api/* and built frontend/dist) on an ephemeral local
port and opens a single native Edge WebView2 window.
"""

from __future__ import annotations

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


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def main() -> int:
    port = _find_free_port()
    app = create_app()
    server_config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning")
    server = uvicorn.Server(server_config)

    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()

    base_url = f"http://127.0.0.1:{port}"
    for _ in range(50):
        try:
            resp = httpx.get(f"{base_url}/api/health", timeout=0.5)
            if resp.status_code == 200:
                break
        except Exception:
            pass
        time.sleep(0.1)

    try:
        webview.create_window(
            title="REW Car Tuner",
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
