"""Boot UTT FastAPI backend + built frontend/dist in UTT_DEV_SIM=1 for Playwright E2E."""

from __future__ import annotations

import os
from pathlib import Path
import sys
import tempfile

import uvicorn

ROOT_DIR = Path(__file__).resolve().parent.parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from backend.app import create_app
from backend.config import AppConfig


def main() -> None:
    tmp_dir = tempfile.mkdtemp(prefix="utt_playwright_")
    os.environ["UTT_DATA_DIR"] = tmp_dir
    os.environ["UTT_DEV_SIM"] = "1"
    cfg = AppConfig(sweep_timeout_seconds=10.0)
    app = create_app(config=cfg)
    uvicorn.run(app, host="127.0.0.1", port=18765, log_level="warning")


if __name__ == "__main__":
    main()
