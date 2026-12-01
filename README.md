<div align="center">
  <img src="assets/rew-car-tuner.png" alt="Ultimate Tuning Tool (UTT)" width="112" />
  <h1>Ultimate Tuning Tool (UTT)</h1>
  <p><strong>Guided, speaker-safe car audio DSP tuning suite powered by REW.</strong></p>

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

1. Download **`UTT-Setup-1.3.0.exe`** from **[Releases](https://github.com/GrevaProgramming/Ultimate-Tuning-Tool/releases/latest)** and install.
2. Open **UTT** — if Room EQ Wizard isn't installed yet, click **Auto-Install REW (1-Click)** inside the app (REW v5.40+ Free & Pro supported with `-api`).
3. **Auto-Updater** notifies you on startup whenever a newer version is available.

---

## Key Features

- **Fresh vs. Iterate Mode & DSP Preset Snapshot Vault:** Start a fresh tune or import an existing DSP baseline (delays, levels, crossovers), save Before/After DSP preset snapshots at any milestone, and delete old sessions safely behind an explicit confirmation modal.
- **Step 0 Gain Staging Safety Gate & Amplifier Golden Rule:** Mandatory Conservative Starter HPF checklist before running tones, accurate `0 dBFS` mids/highs vs. `-5 dBFS` sub tone defaults, upstream clean-signal setup, and an Amplifier-only Golden Rule stopping at electrical clipping *or* mechanical/acoustic speaker breakup (whichever hits first).
- **Automatic Sweep Safety Detectors & 15 dB SNR Guard:** Band-limited LR4 pink noise floors, automatic 15 dB SNR validation against the cabin noise floor, live mic-clipping rejection, `.cal` double-calibration guardrails, and automatic detection of missing starter HPFs, wrong-speaker mutes, and bypassed crossovers.
- **Automated Cut-Only Mic Leveling & Smart Crossovers:** Near-field THD lower crossover solver, Step 4 automated cut-only mic leveling using uncorrelated stereo pink noise, acoustic timing-reference 2-pass impulse TA, and click-train Ear Check.
- **Multi-Average (`2+`) Unsmoothed-Aware EQ & 0 dBFS Headroom Check:** Multi-average (`1/2`, `2/2`, `3/3+`) captures with per-channel reset, null-safe batch EQ engine with reflection-spike cutting and low-end boost restraint, `0 dBFS` clipping audit with 1-click uniform trim, and 7 community house curves (Audiofrog, ResoNix, Jazzi, Harman, RAW-Cat, Half-Whitledge) + custom `.txt` import.
- **Sub-to-Midbass Guided Phase Wizard (Dynamic XO & Cycle Guard):** Post-EQ intra/inter-pair phase alignment plus a dedicated Guided Summation & Inverted-Null Wizard that automatically pulls the session's active sub-to-midbass crossover frequency and enforces a dynamic Cycle Guard window (±500 / f_xo ms).
- **Interactive Troubleshooting Hub, Direct DSP Exports & Portable Backups:** Step 10's `"Something doesn't sound right?"` guided iteration hub, direct exports for **REW Generic PEQ (`.txt`)**, **MiniDSP Biquads (`48/96 kHz`)**, **Helix DSP (`.afpx`)**, full-car `.zip` packs, printable tuning sheets, and portable `.utt.zip` vehicle session backups.

---

## 11-Step Workflow (Steps 00–10)

00. **Gain Staging** — Conservative starter HPF gate, upstream clean-signal setup, & final amp Golden Rule
01. **Setup** — USB mic, `.cal` verification, Cabin & Power Prep, speaker topology, & optional Existing DSP Baseline
02. **Ambient & Raw MMM** — Cabin noise floor (15 dB SNR check) + band-limited Moving Mic sweeps
03. **Near-Field & HPF** — THD/clipping check + 24 dB/oct LR lower crossover solver
04. **Ruler TA & Levels** — Tape-measure delays & automated cut-only mic leveling (uncorrelated stereo pink noise)
05. **Impulse TA** — Acoustic timing-reference 2-pass impulse alignment & click-train Ear Check
06. **Target Curve & LPF** — House curve picker, post-TA MMM, & upper crossover LPF solver
07. **Unsmoothed EQ** — Multi-average (`2+`) captures, unsmoothed-aware null-safe PEQ engine, & `0 dBFS` headroom trim
08. **Phase Alignment** — Post-EQ intra/inter-pair phase alignment & Sub-to-Midbass Guided Summation / Inverted-Null Wizard
09. **APF Filters (Optional)** — Standalone optional L/R All-Pass Filter stage for phase/center-image refinement
10. **Verification, Iteration & Export Hub** — All-speakers verification MMM, Before/After Vault snapshots, interactive `"Something doesn't sound right?"` troubleshooting hub, & DSP exports

---

## Prerequisites & Build from Source

**Runtime Prerequisites:**
- **OS:** Windows 10/11 x64
- **REW:** Room EQ Wizard v5.40+ running with `-api` enabled (or use UTT's 1-click Auto-Install REW)
- **Measurement Microphone:** Calibrated USB measurement mic (e.g., miniDSP UMIK-1 / UMIK-2) with its 90° `.cal` calibration file

**Build from Source (Python 3.11+ and Node.js 20+):**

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

> **Note (`dev_sim/`):** `dev_sim/` is an isolated, developer-only virtual car acoustic simulator and adversarial fuzz harness used for automated regression testing. It is excluded from release binaries built by `scripts\build_release.ps1`.

---

## License

[MIT](LICENSE)
