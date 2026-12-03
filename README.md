<div align="center">
  <img src="assets/rew-car-tuner.png" alt="Ultimate Tuning Tool (UTT)" width="112" />
  <h1>Ultimate Tuning Tool (UTT)</h1>
  <p><strong>A free guided Windows app powered by Room EQ Wizard that helps you tune your car's DSP step by step.</strong></p>
  <p>No twenty open forum tabs, no guesswork, and no blown tweeters — UTT walks you from raw speaker measurements to balanced sound.</p>

  <p>
    <a href="https://github.com/GrevaProgramming/Ultimate-Tuning-Tool/releases/latest">
      <img src="https://img.shields.io/github/v/release/GrevaProgramming/Ultimate-Tuning-Tool?label=Download&style=for-the-badge" alt="Latest Release" />
    </a>
    <img src="https://img.shields.io/badge/Windows-10%2F11%20x64-0ea5e9?style=for-the-badge" alt="Windows 10/11 x64" />
    <a href="LICENSE">
      <img src="https://img.shields.io/badge/License-MIT-fbbf24?style=for-the-badge" alt="MIT License" />
    </a>
  </p>

  <img src="assets/screenshots/utt-overview.png" alt="Ultimate Tuning Tool Interface" width="90%" />
</div>

---

## Quick Start

1. Download **`UTT-Setup-1.4.1.exe`** from **[Releases](https://github.com/GrevaProgramming/Ultimate-Tuning-Tool/releases/latest)** and run the installer.
2. Open **UTT** — if you don't have Room EQ Wizard yet, click **Auto-Install REW (1-Click)** inside the app (works with both REW Free and Pro).
3. Plug in your USB mic, load its 90° calibration file, and follow the steps. Built-in auto-updates keep you current.

---

## Why Use UTT?

- **Protects your speakers:** Walks you through starter crossovers and amp gain limits (stop at clipping *or* speaker strain, whichever hits first), and flags clipped mics, quiet sweeps, wrong mutes, or missing crossovers automatically.
- **Measures instead of guessing:** Finds each speaker's real low-end limit up close, levels channels automatically by cutting loud speakers, and locks in center-stage timing with a simple click-train ear check.
- **Smarter EQ, no clipping:** Averages multiple mic sweeps, ignores unfixable cabin dips so it won't waste headroom, checks for digital clipping with a 1-click fix, and includes 7 popular target curves (Audiofrog, ResoNix, Jazzi, Harman, RAW-Cat, Half-Whitledge) plus custom imports.
- **Up-front bass without phase math:** The Sub-to-Midbass Wizard walks you through delay and polarity checks so your sub blends right into the front stage—no messy phase graphs required.
- **Built for real-world tweaking:** Start fresh or load an existing DSP tune in Iterate Mode, save before/after snapshots in the Preset Vault, and use the **"Something doesn't sound right?"** troubleshooter when you want to dial in a specific fix.
- **Ready for your DSP:** Exports directly to **REW Generic PEQ (`.txt`)**, paste-ready **MiniDSP Biquads (`48/96 kHz` PEQ + XO/APF)**, **Helix DSP PC-Tool Pack** (`REW_PEQ.txt` + manual setup sheet), and **Equalizer APO (`.txt`)**, plus full-car `.zip` packs, printable tuning sheets, and portable `.utt.zip` car backups.

---

## The 11-Step Workflow

- **00 · Gain Staging** — Set starter crossovers, get a clean signal from your head unit/DSP, and dial in amp gains safely.
- **01 · Hardware & Mic** — Pick your USB mic, verify its `.cal` file, choose your speaker layout, and optionally enter an existing DSP tune.
- **02 · Cabin Noise & Raw Sweeps** — Check your cabin noise floor and capture baseline Moving Mic sweeps.
- **03 · Near-Field & Lower Crossovers** — Measure each speaker up close to find its real low-end limit and set safe high-pass crossovers.
- **04 · Ruler TA & Levels** — Enter tape-measure distances and auto-level your speakers to match the quietest channel.
- **05 · Impulse Time Alignment** — Fine-tune delays with acoustic impulse sweeps and verify a locked-in center image by ear.
- **06 · Target Curve & Upper Crossovers** — Pick a house curve, re-sweep with timing active, and set your upper crossovers.
- **07 · Multi-Average EQ** — Take 2+ averaged sweeps per speaker, build clean PEQ filters, and trim headroom to prevent digital clipping.
- **08 · Phase Alignment** — Check speaker-to-speaker phase and run the guided Sub-to-Midbass Wizard to bring bass up to the dash.
- **09 · All-Pass Filters (Optional)** — Add optional L/R all-pass filters if you want to fine-tune staging and phase further.
- **10 · Verify, Troubleshoot & Export** — Run a final full-system sweep, save before/after snapshots, fix any lingering sound issues, and export to your DSP.

---

## What You Need

- A Windows 10/11 (64-bit) laptop
- A car audio DSP (Helix, MiniDSP, Audison, JL, AudioControl, etc.)
- A calibrated USB measurement mic (like a miniDSP UMIK-1 or UMIK-2) with its 90° `.cal` file
- Room EQ Wizard (REW v5.40+) — installed automatically via UTT's 1-click button

---

## Build from Source (Developers)

Requires Python 3.11+ and Node.js 20+:

```bat
python -m venv .venv && .venv\Scripts\activate
pip install -e ".[dev,build]"
cd frontend && npm install && npm run build && cd ..
pytest -v && python desktop\main.py
```

Build the standalone EXE & Windows installer:
```powershell
powershell -ExecutionPolicy Bypass -File scripts\build_release.ps1
```

> `dev_sim/` is an isolated developer-only virtual car simulator and fuzz test harness excluded from release builds.

## License

[MIT](LICENSE)
