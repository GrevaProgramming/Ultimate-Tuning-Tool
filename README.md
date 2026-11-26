<div align="center">
  <img src="assets/rew-car-tuner.png" alt="Ultimate Tuning Tool (UTT) Logo" width="128" />
  <h1>Ultimate Tuning Tool (UTT)</h1>
  <p><strong>Guided, speaker-safe acoustic measurement &amp; car audio DSP tuning suite powered by Room EQ Wizard (REW).</strong></p>

  <p>
    <a href="https://github.com/GrevaProgramming/Ultimate-Tuning-Tool/releases/latest">
      <img src="https://img.shields.io/github/v/release/GrevaProgramming/Ultimate-Tuning-Tool?label=Latest%20Release&style=for-the-badge" alt="Latest Release" />
    </a>
    <img src="https://img.shields.io/badge/Platform-Windows%2010%2F11%20x64-0ea5e9?style=for-the-badge" alt="Windows 10/11 x64" />
    <img src="https://img.shields.io/badge/Requires-REW%20v5.40%2B-34d399?style=for-the-badge" alt="Requires REW v5.40+" />
    <a href="LICENSE">
      <img src="https://img.shields.io/badge/License-MIT-fbbf24?style=for-the-badge" alt="MIT License" />
    </a>
  </p>
</div>

---

> **Prerequisite:** Requires **[Room EQ Wizard (REW) v5.40 or newer](https://www.roomeqwizard.com/)** (Free or Pro) for its built-in REST API (`localhost:4735`). Both **REW Free** (via UTT's automated UI/hotkey bridge) and **REW Pro** (direct API triggering) work seamlessly.

---

## Why Ultimate Tuning Tool?

Most car audio tuning workflows force you to bounce between manual spreadsheet calculators, guesswork crossover slopes, and smoothed RTA guesses that waste amplifier headroom inside narrow cabin cancellations.

**UTT replaces guesswork with a structured, repeatable engineering workflow:**

- **Driver Protection Built In:** Band-limited LR4 pink noise high-pass floors (`Tweeter ≥ 600 Hz`, `Midrange ≥ 100 Hz`, `Midbass ≥ 40 Hz`, `Subwoofer ≥ 15–20 Hz`) protect raw speakers before crossovers exist.
- **Automatic Mic Clipping & Cabin SNR Guardrails:** Captures your silent cabin noise floor to flag low-SNR sweeps automatically, and monitors live microphone peak dBFS (`>= -0.5 dBFS`) during near-field distortion testing to reject clipped sweeps and apply conservative safety margins.
- **Double-Calibration Prevention:** Automatically pushes/checks REW `.cal` status and ensures software correction never double-applies calibration curves.
- **Unsmoothed-Aware EQ Engine:** Compares unsmoothed FR + phase against smoothed references to mask cancellation nulls (*never boost a null!*), surgically cut narrow reflection spikes first, restrain low-end sub boosts (`< 60 Hz ≤ 1.5 dB`), and level-anchor the system target curve to your weakest speaker.
- **One-Click DSP Export:** Generates standard **REW Generic PEQ `.txt` filter files** (per channel or whole-car `.zip`) compatible with **Helix DSP PC-Tool**, **MiniDSP**, and **Equalizer APO**, plus a copyable/printable **Full-Car Tuning Sheet**.

---

## Guided 10-Step Car Audio Tuning Workflow

| Step | Stage | What UTT Does |
| :--- | :--- | :--- |
| **Step 0** | **Gain Staging** | Signal-chain headroom checklist (head unit, DSP, amplifiers) + max clean volume record |
| **Step 1** | **Hardware & Calibration** | USB mic selection, `.cal`/`.txt` validation with double-cal guardrail, topology presets (`2-Way`, `2-Way + Sub`, `3-Way + Sub`) |
| **Step 2** | **Ambient Floor & Raw MMM** | Silent cabin noise floor capture for SNR checks + driver-safe band-limited pink noise Moving Mic Method (~30 averages) |
| **Step 3** | **Near-Field THD & Lower Xovers** | Near-field sweep at max clean volume with live mic-clipping detection + `24 dB/oct` Linkwitz-Riley electrical-to-acoustic HPF solver & plots |
| **Step 4** | **Ruler TA & Level Matching** | Tape-measure baseline delays + uncorrelated stereo pink noise center-image trim |
| **Step 5** | **2-Pass Impulse TA** | Acoustic Timing Reference selector & unmuted-ref guidance, blur-aware optional Midbass skip, Sub ruler preservation, and click-train Ear Check |
| **Step 6** | **House Curves, MMM & Upper Xovers** | Visual sparkline target picker, custom REW `.txt` curve import, post-TA MMM averaging, and `24 dB/oct` LR Low-Pass solver |
| **Step 7** | **Unsmoothed-Aware Batch EQ** | Null masking, surgical reflection cuts, low-end restraint, optional 2-trace power averaging, and one-click **"Solve All Measured Channels"** |
| **Step 8** | **Post-EQ Phase Alignment** | Intra-Pair (`L vs R`) & Inter-Pair (`Sub ↔ Midbass ↔ Midrange ↔ Tweeter`) polarity, delay tweaks, and crossover amplitude summation plots |
| **Step 9** | **Verification, Export & APF Hub** | **All-Speakers-Unmuted Verification MMM**, REW PEQ `.txt`/`.zip` & Tuning Sheet export, manual DSP overrides, Before/After deltas, & Optional L/R APF optimizer |

---

## Pre-Bundled Community House Curves

UTT includes 7 respected car audio target contours (plus custom REW `.txt` curve import):

| Rank | Curve | Signature |
| :---: | :--- | :--- |
| **1** | **Audiofrog / Andy Wehmeyer** | Classic balanced car target (`+8 dB` bass shelf tapering smoothly through the top end) |
| **2** | **ResoNix "Accurate"** | Modern reference — flat midrange, controlled bass tilt, crisp top-end accuracy |
| **3** | **ResoNix "Laid Back"** | Smoother, warmer top end designed for long listening sessions |
| **4** | **Jazzi v2** | Gentle 3 kHz / treble roll-off to tame reflective car cabins |
| **5** | **Harman Car Audio Target** | Research-backed warm bass shelf with smooth continuous downward tilt |
| **6** | **RAW-Cat** | Heavier sub-bass lift below `40 Hz` for a punchy, energetic tune |
| **7** | **Half-Whitledge** | Extra warmth around `200 Hz` and deeper bass weight over Audiofrog |

---

## Download & Install (Windows End Users)

No Python or Node.js installation is required:

1. **Install REW v5.40+:** Download and install **Room EQ Wizard (`v5.40` or newer)** from [roomeqwizard.com](https://www.roomeqwizard.com/).
2. **Download UTT:** Grab **`UTT-Setup-<version>.exe`** from **[GitHub Releases](https://github.com/GrevaProgramming/Ultimate-Tuning-Tool/releases/latest)**.
3. **Run Setup & Launch:**
   - Install cleanly to `Program Files`.
   - On first run, UTT automatically locates `roomeqwizard.exe` and offers a one-click **`Launch REW (-api)`** button.
   - All vehicle sessions, trace `.npz` payloads, and settings persist safely in `%LOCALAPPDATA%\RewCarTuner`.

---

## Developer Setup & Build

### Prerequisites
- Python 3.11+ (tested on Python 3.14)
- Node.js 20+ and npm

### Run in Development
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
This builds `frontend/dist`, freezes the desktop app via PyInstaller (`rew-car-tuner.spec`) into `dist\RewCarTuner\RewCarTuner.exe`, executes `--smoke-test`, and compiles `installer\Output\UTT-Setup-<version>.exe` via Inno Setup when `ISCC.exe` is present.

---

## License

Released under the [MIT License](LICENSE).
