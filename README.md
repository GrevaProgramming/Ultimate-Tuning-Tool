# REW Car Tuner

Guided Car Audio Tuning Wrapper for **Room EQ Wizard (REW)**.

## Architecture
- **Backend:** Python (FastAPI + NumPy/SciPy + `httpx` + `pywinauto` Win32/UIA bridge)
- **Frontend:** React + TypeScript + Vite (served directly from `frontend/dist` by FastAPI in production)
- **Desktop Shell:** PyWebView (Edge WebView2 on Windows), packaged with PyInstaller + Inno Setup
- **User Data:** Stored in `%LOCALAPPDATA%\RewCarTuner` (safe for `Program Files` installs)
- **REW Integration:** Hybrid REST API (`localhost:4735`, `-api` flag) + Windows UIA/hotkey trigger for Free-tier REW

## Development Setup
```bat
python -m venv .venv
.venv\Scripts\activate
pip install -e ".[dev]"
pytest
```

## Phase 1 Verification
Run the Phase 1 live bridge smoke test (auto-detects or launches `roomeqwizard.exe -api`):
```bat
.venv\Scripts\python.exe scripts\verify_phase1_bridge.py
```
