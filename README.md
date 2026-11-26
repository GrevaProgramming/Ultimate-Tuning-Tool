# REW Car Tuner

A guided Windows desktop application sitting on top of **Room EQ Wizard (REW)** that walks car audio enthusiasts through a complete, speaker-safe, top-to-bottom tuning workflow.

> **Requirement:** **Room EQ Wizard (REW) v5.40 or newer** (Free or Pro) is required for REW's built-in local REST API (`localhost:4735`). Download REW from [https://www.roomeqwizard.com/](https://www.roomeqwizard.com/) (including the V5.40 beta builds linked on their site).

---

## Features

- **Steps 0–1:** Signal-chain gain staging walkthrough, USB mic & calibration file (`.cal`/`.txt`) setup, speaker topology presets
- **Step 2:** 100% raw driver sweeps with hard-locked driver safety frequency floors
- **Step 3:** Near-field THD distortion floor discovery + `24 dB/oct` Linkwitz-Riley electrical-to-acoustic lower crossover solver (HPF only)
- **Step 4:** Ruler baseline time alignment + uncorrelated stereo pink noise level matching
- **Step 5:** 2-pass listening-position impulse time alignment + ear-check sanity loop
- **Steps 6–8:** Ranked car audio target curve picker, Moving Mic Method (MMM) RTA capture, Unsmoothed-Aware EQ Engine (cancellation null masking + surgical reflection cuts), Upper Crossovers (LPF), and post-EQ Intra-/Inter-Pair Phase Alignment
- **Step 9:** Iteration Hub with Before/After delta comparisons, dependency-aware `"Needs Re-check"` flags, and Optional Advanced L/R All-Pass Filter (APF) optimizer

---

## Download & Install (Windows End Users)

No Python or Node.js installation is needed:

1. **Install REW v5.40+:** Download and install Room EQ Wizard (`v5.40` or newer) from [https://www.roomeqwizard.com/](https://www.roomeqwizard.com/).
   - Both **REW Free** (via automated UI/hotkey bridge) and **REW Pro** (direct API trigger) are supported.
2. **Download the Installer from GitHub Releases:**
   - Open the repository's **Releases** page on GitHub and download `RewCarTuner-Setup-<version>.exe` from the latest release.
3. **Run Setup & Launch:**
   - Run `RewCarTuner-Setup-<version>.exe` to install to `Program Files`.
   - On first launch, REW Car Tuner automatically detects your REW installation (Start Menu, Registry, `Program Files`, or `PATH`) and provides a one-click `Launch REW (-api)` button or manual path picker.
   - All vehicle tuning projects, trace files, and settings are stored safely in `%LOCALAPPDATA%\RewCarTuner`.

---

## Developer Setup

### Prerequisites
- Python 3.11+ (tested on Python 3.14)
- Node.js 20+ and npm

### Install & Run in Development
```bat
python -m venv .venv
.venv\Scripts\activate
pip install -e ".[dev,build]"

cd frontend
npm install
npm run build
cd ..

pytest -v
python desktop\main.py
```

### Build Standalone Windows Distribution & Installer
```powershell
powershell -ExecutionPolicy Bypass -File scripts\build_release.ps1
```
This builds `frontend/dist`, freezes the app via PyInstaller (`rew-car-tuner.spec`) into `dist\RewCarTuner\RewCarTuner.exe`, runs `--smoke-test`, and invokes Inno Setup (`installer\rew-car-tuner.iss`) to generate `installer\Output\RewCarTuner-Setup-<version>.exe` when `ISCC.exe` is installed.

---

## License

Licensed under the [MIT License](LICENSE).
