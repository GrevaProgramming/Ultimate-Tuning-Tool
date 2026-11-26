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

1. Download **`UTT-Setup-1.2.0.exe`** from **[Releases](https://github.com/GrevaProgramming/Ultimate-Tuning-Tool/releases/latest)** and install.
2. Open **UTT** — if Room EQ Wizard isn't installed yet, click **Auto-Install REW (1-Click)** inside the app (REW Free & Pro supported).
3. **Auto-Updater** notifies you on startup whenever a newer version is available.

---

## Key Features

- **Speaker-Safe Measurements:** Band-limited LR4 pink noise floors, silent cabin SNR checks, live mic-clipping rejection, and `.cal` double-calibration guardrails.
- **Smart Crossovers & Alignment:** Near-field THD lower crossover solver, acoustic timing-reference impulse TA, click-train Ear Check, and post-EQ phase/polarity summation.
- **Null-Safe Batch EQ & 0 dBFS Headroom Check:** Masks cabin cancellation nulls, cuts reflection spikes first, restrains low-end boost, audits final EQ + gain for `0 dBFS` clipping risk with 1-click uniform trim, and includes 7 community house curves (Audiofrog, ResoNix, Jazzi, Harman, RAW-Cat, Half-Whitledge) + custom `.txt` import.
- **Beginner Safety Guardrails:** Warns on skipped prerequisites or bad distances, prevents inverted crossovers, and keeps double-clicks on TA/Phase solvers idempotent.
- **Direct DSP Exports:** Export **REW Generic PEQ (`.txt`)**, **MiniDSP Biquads (`48/96 kHz`)**, **Helix DSP (`.afpx`)**, full-car `.zip` packs, and printable tuning sheets.
- **Portable Backups:** Export/import complete vehicle sessions + `.npz` traces as `.utt.zip`.

---

## 10-Step Workflow

0. **Gain Staging** — Headroom checklist & max clean volume
1. **Hardware & Mic** — USB mic, `.cal` check, & speaker topology
2. **Ambient & Raw MMM** — Cabin noise floor + band-limited Moving Mic sweeps
3. **Near-Field & Lower Xover** — THD/clipping check + 24 dB/oct LR HPF solver
4. **Ruler TA & Levels** — Tape-measure delays & stereo center-image trim
5. **2-Pass Impulse TA** — Timing-ref impulse alignment & Ear Check
6. **Target Curve & Upper Xover** — House curve picker, post-TA MMM, & LPF solver
7. **Batch EQ Engine** — Weakest-speaker leveling + one-click PEQ solve
8. **Phase Alignment** — Intra/inter-pair polarity, delay tweaks, & summation plots
9. **Verify, Export & APF** — All-speakers verification MMM, DSP exports, & L/R APFs

---

## Build from Source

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

## License

[MIT](LICENSE)
