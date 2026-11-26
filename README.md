# REW Car Tuner

A guided Windows desktop application sitting on top of **Room EQ Wizard (REW)** that walks car audio enthusiasts through a complete, speaker-safe, top-to-bottom tuning workflow.

> **Requirement:** **Room EQ Wizard (REW) v5.40 or newer** (Free or Pro) is required for REW's built-in local REST API (`localhost:4735`). Download REW from [https://www.roomeqwizard.com/](https://www.roomeqwizard.com/) (including the V5.40 beta builds linked on their site).

---

## Features

- **Steps 0–1 (Gain Staging & Calibration):** Signal-chain gain staging checklist, USB mic & calibration file (`.cal`/`.txt`) setup with REW sync check + double-calibration guardrail, and speaker topology presets (`2way_front`, `2way_front_sub`, `3way_front_sub`).
- **Step 2 (Ambient Baseline & Band-Limited MMM):** Captures a silent cabin ambient noise floor for automatic SNR validation on every subsequent measurement, followed by driver-protected Moving Mic Method (MMM ~30 avg) pink noise captures (`Tweeter ≥ 600 Hz`, `Midrange ≥ 100 Hz`, `Midbass ≥ 40 Hz`, `Subwoofer ≥ 15–20 Hz`) with persistent head-unit volume lock reminders.
- **Step 3 (Near-Field Distortion & Lower Crossovers):** Max clean volume THD floor discovery with automatic microphone clipping monitoring (`>= -0.5 dBFS` clip rejection + conservative crossover backoff), plus a `24 dB/oct` Linkwitz-Riley electrical-to-acoustic HPF solver with visual response charts.
- **Step 4 (Ruler TA & Level Matching):** Distance-derived baseline delays + uncorrelated stereo pink noise L/R balance check.
- **Step 5 (2-Pass Impulse TA):** Acoustic Timing Reference selector & explicit unmuted reference guidance, optional Midbass skip (with automatic reflection-blur detection), Subwoofer ruler-baseline preservation, and ear-check sanity loop.
- **Steps 6–7 (Target Curves, Upper Crossovers & Unsmoothed-Aware Batch EQ):** 7 real community house curves (`Audiofrog / Andy Wehmeyer`, `ResoNix "Accurate"`, `ResoNix "Laid Back"`, `Jazzi v2`, `Harman Car Audio Target`, `RAW-Cat`, `Half-Whitledge`) with sparklines + custom REW `.txt` curve import, `24 dB/oct` LR Low-Pass solver + plots, Unsmoothed-Aware EQ (cancellation null masking + surgical reflection cuts + frequency-weighted low-end boost restraint + weakest-speaker target leveling), 1-click **"Solve All Measured Channels"**, and Higher-Accuracy 2-trace power averaging.
- **Step 8 & Exports (Phase Alignment, PEQ `.txt`/`.zip` & Tuning Sheet):** Post-EQ Intra-Pair (`L vs R`) & Inter-Pair (`Sub ↔ Midbass` crossover amplitude summation) alignment, Manual DSP overrides, 1-click **REW Generic PEQ `.txt`/`.zip`** exports (compatible with Helix DSP PC-Tool, MiniDSP, Equalizer APO), and printable **Full-Car Tuning Sheet**.
- **Step 9 (Iteration Hub & Final Verification):** All-speakers-unmuted **Final Full-System Verification MMM** against the active target curve (with crossover-dip & L/R balance checks), Before/After delta comparisons, dependency-aware `"Needs Re-check"` flags, and Optional Advanced L/R All-Pass Filter (APF) optimizer.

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
