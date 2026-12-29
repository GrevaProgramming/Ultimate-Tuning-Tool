<div align="center">
  <img src="assets/rew-car-tuner.png" alt="Ultimate Tuning Tool (UTT)" width="112" />
  <h1>Ultimate Tuning Tool (UTT)</h1>
  <p><strong>A free guided Windows app powered by Room EQ Wizard that tunes your car audio DSP or desktop/room speakers step by step.</strong></p>
  <p>No twenty open forum tabs, no phase-math headaches, and no blown tweeters — UTT walks you from raw measurements to balanced, locked-in sound.</p>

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

1. Download **`UTT-Setup-2.0.0.exe`** from **[Releases](https://github.com/GrevaProgramming/Ultimate-Tuning-Tool/releases/latest)** and run the installer.
2. Open **UTT** — if you don't have Room EQ Wizard yet, click **Auto-Install REW (1-Click)** inside the app. It works with both REW Free and Pro and runs sweeps quietly in the background.
3. Choose **Car DSP Mode** or **EQ Only Mode**, plug in your USB mic with its `.cal` file, and follow the guided steps. Built-in auto-updates keep you current.

---

## Two Ways to Tune

| Mode | Best For | What You Get |
| :--- | :--- | :--- |
| **Car DSP Mode** *(11 Steps)* | Full car audio DSP builds (2-way, 3-way, sub) | Complete workflow from amp gains & crossovers to time alignment, EQ, phase, and sub-to-midbass blending — plus **Iterate Mode** to improve an existing tune |
| **EQ Only Mode** *(6 Steps)* | Desktop monitors, studio speakers & room setups (2.0 / 2.1) | Fast, streamlined flow from mic setup and room noise floor to ready-to-paste EQ presets for your PC or hardware DSP |

---

## Why Use UTT?

- **Protects your speakers automatically:** Guides you through starter crossovers and safe amp gain limits, detects each speaker's natural low-end roll-off with gentle subsonic protection, and flags clipped mics, quiet sweeps, or wrong mutes before anything goes wrong.
- **Smarter EQ without the clipping:** Averages multiple mic sweeps, ignores unfixable cabin or room dips so headroom isn't wasted, respects your DSP's exact band limit (**Max Bands / Ch**), offers **Cut-Only Mode** and optional L/R dip matching for centered vocals, and guards against digital clipping with 1-click headroom fixes.
- **Interactive charts you can actually read:** Color-coded, colorblind-friendly plots with live hover crosshairs, a persistent **Visual Guide** toggle for plain-English overlays (target bands, noise floor, alignment zones), and a fullscreen **Graph Inspector** to zoom and compare speakers side by side.
- **Up-front bass & locked-in staging:** Ear-accurate auto-leveling, acoustic time alignment verified with a simple click-train ear check, and the guided **Sub-to-Midbass Wizard** so bass blends right into the dash—no messy phase math required.
- **Built for real-world tweaking:** Save before/after snapshots in the **Preset Vault**, refine an existing tune in-place without starting over, and use the **"Something doesn't sound right?"** troubleshooter when you want to dial in a specific fix.
- **Quiet, hands-free REW integration:** Supports both **REW Free** and **REW Pro**, running sweeps in the background without stealing window focus—and shuts down cleanly when you're done.

---

## Exports & Target Curves

- **Car & Hardware DSPs:** Helix DSP PC-Tool Pack, MiniDSP (`48/96 kHz` PEQ, crossovers & APF), Goldhorn, REW Generic PEQ (`.txt`), Generic CSV, full-car `.zip` packs, printable tuning sheets, and portable `.utt.zip` backups.
- **Desktop & Room EQ Software:** Equalizer APO (`.txt`), Peace Equalizer (`.peace`), and Fletcher EQ (unified presets).
- **Built-in House Curves:** 7 popular targets (**Audiofrog**, **ResoNix**, **Jazzi**, **Harman**, **RAW-Cat**, **Half-Whitledge**, **Flat / Studio**) plus custom `.txt` imports.

---

## Inside the Workflow

<details>
<summary><strong>Car DSP Mode — The 11-Step Workflow (Steps 00–10)</strong></summary>

- **00 · Gain Staging** — Set starter crossovers, get a clean signal from your head unit/DSP, and dial in amp gains safely.
- **01 · Hardware & Mic** — Pick your USB mic, verify its `.cal` file, choose your speaker layout, and optionally load an existing DSP tune.
- **02 · Cabin Noise & Raw Sweeps** — Check your cabin noise floor and capture baseline Moving Mic sweeps.
- **03 · Near-Field & Lower Crossovers** — Measure each speaker up close (with harmonic breakdown views) to find its real low-end limit and set safe high-pass crossovers.
- **04 · Ruler TA & Levels** — Enter tape-measure distances and auto-level your speakers to match the quietest channel.
- **05 · Impulse Time Alignment** — Fine-tune delays with acoustic impulse sweeps and verify a locked-in center image by ear.
- **06 · Target Curve & Upper Crossovers** — Pick a house curve, re-sweep with timing active, and set your upper crossovers.
- **07 · Multi-Average EQ** — Take averaged sweeps per speaker, build clean PEQ filters within your band budget, and trim headroom to prevent clipping.
- **08 · Phase Alignment** — Check speaker-to-speaker phase and run the guided Sub-to-Midbass Wizard to bring bass up to the dash.
- **09 · All-Pass Filters (Optional)** — Add optional L/R all-pass filters with built-in crossover and timing guardrails.
- **10 · Verify, Troubleshoot & Export** — Run a final full-system sweep, save before/after snapshots, fix any lingering sound issues, and export to your DSP.

</details>

<details>
<summary><strong>EQ Only Mode — The 6-Step Workflow (Steps 00–05)</strong></summary>

- **00 · Setup** — Choose your mic, `.cal` file, output device, and Fresh or Iterate starting mode.
- **01 · Room Noise Floor** — Check background noise so EQ only corrects what's reliably above the room floor.
- **02 · Target & Layout** — Pick your speaker layout (`2.0 Full-Range`, `2.1`, etc.) and target curve.
- **03 · Current Crossovers** — Enter any active crossovers so EQ stays inside each speaker's safe range.
- **04 · Measure & EQ Loop** — Capture averaged sweeps, solve PEQ filters with optional Cut-Only and protective subsonic HPF, and refine in-place as needed.
- **05 · Export** — Export ready-to-use presets for Equalizer APO, Peace, Fletcher EQ, Helix, MiniDSP, Goldhorn, REW `.txt`, CSV, or a full `.zip` bundle.

</details>

---

## What You Need

- A Windows 10/11 (64-bit) laptop or desktop PC
- A car audio DSP (Helix, MiniDSP, Goldhorn, Audison, JL, AudioControl, etc.) **or** a Windows PC running Equalizer APO, Peace, or Fletcher EQ
- A calibrated USB measurement mic (like a miniDSP UMIK-1 or UMIK-2) with its `.cal` file
- Room EQ Wizard (REW v5.40+) — installed automatically via UTT's 1-click button

---

<details>
<summary><strong>Build from Source (Developers)</strong></summary>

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

</details>

## License

[MIT](LICENSE)
