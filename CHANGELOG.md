# Changelog

All notable changes to **Ultimate Tuning Tool (UTT)** are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [2.0.1] - 2026-12-30

### Fixes
- **Auto-Relaunch After Silent In-App Updates (`installer/rew-car-tuner.iss`, `backend/updater.py`):** Added a conditional `runasoriginaluser` post-install `[Run]` entry (`ShouldRelaunchAfterSilentUpdate`) triggered when running silently with `/RESTARTAPPLICATIONS` or `/relaunch=1`, and passed `/relaunch=1` from `download_and_launch_update()` so UTT relaunches automatically after installing an update (while keeping automated `/VERYSILENT` tests headless).
- **GitHub Actions CI Release Workflow (`pyproject.toml`, `.github/workflows/release.yml`):** Added `[tool.setuptools.packages.find]` (`include = ["backend*", "desktop*"]`) to fix flat-layout discovery during `pip install -e ".[dev,build]"` and pointed artifact/release uploads to `dist/installer/UTT-Setup-*.exe`.

## [2.0.0] - 2026-12-29

### DSP, Phase, Crossover & Headroom Math Accuracy
- **Session Persistence & Headroom Sync (`routes_phase2.py`, `eq_engine.py`, `routes_phase3.py`, `routes_phase4.py`, `exporter.py`):** Added `rolloff_protection`, `protective_hpf_enabled`, `protective_hpf_hz`, and `protective_hpf_slope_db` (with `null` reset support) to `UpdateSessionRequest`; included active protective HPFs in `enforce_lr_eq_divergence_guardrail()`, `recompute_predicted_eq_curve()`, `/headroom`, `/headroom/apply-trim`, and full-car tuning sheets so Step 7, Step 10, and exports match.
- **Crossover & Exporter Accuracy (`crossovers.py`, `exporter.py`):** Fixed `BW36` (true 6th-order), `BW48` (true 8th-order), `LR36`/`LR48`, and `LR12` (`-6.02 dB` at `fc`); replaced invalid Equalizer APO `Filter: ON AP` with exact direct-form `Filter: ON IIR Order 1/2 Coefficients` plus an explicit `48 kHz` sample-rate note when APF IIR lines are emitted; preserved `6`/`18 dB/oct` protective HPFs using 1st-order `HP` syntax; excluded omitted subwoofer trims from Fletcher `2.1` mains' `Preamp:` (splitting L/R `Preamp:` when unequal) and documented per-channel trims in Peace INI headers.
- **Phase Alignment, 3-Way Ordering & Step 9 APF (`routes_phase3.py`, `phase.py`):** Fixed `solve_phase_alignment` so negative delay tweaks shift reference/other channels positively, propagate cumulatively across 3-way+ `ordered_bands`, normalize globally `>= 0.0 ms`, and report true post-normalization residuals; enabled negative relative Sub offsets from a `0.0 ms` baseline in `evaluate_sub_midbass_step`; fixed `2×` DC peak group-delay underreporting at `Q=0.5` and applied `_duplex_itd_weights` in `optimize_lr_apf`.
- **Signal, Averaging & Safety Fixes (`routes_phase3.py`, `generator.py`, `distortion.py`, `phase.py`, `safety.py`):** Prioritized `RAW` over `MMM_EQ` in `solve_upper_crossovers`; fixed pink-noise scaling (`0` clipped samples at `-6.0 dBFS`); added `NaN`/non-finite guards; switched `average_fr_traces` to circular phasor averaging; unified `STARTER_HPF_HZ[TWEETER] = 2500.0`.

### REW Bridge, Session Store, Security & Desktop Lifecycle
- **Security & Archive Integrity (`routes_phase4.py`, `store.py`, `app.py`, `updater.py`):** Hardened `equalizer-apo/save` with allowed-directory checks (`403`), traversal/null-byte validation (`400`), `_sanitize_export_filename`, and `PermissionError` → `403`; sanitized `download_preset_snapshot` `Content-Disposition`; blocked ZipSlip/traversal in `.utt.zip` import while preserving all 5 previously dropped trace columns, `tuning_mode`, `preset_snapshots`, and `calibrations/`; hardened `/api/app/update-install` with loopback `Host`/`Origin`/`Referer` validation (`403`), strict GitHub Release URL + HTTPS redirect allowlist (`400`), and SHA-256 digest verification when present.
- **REW Bridge & Codec (`client.py`, `mock_rew.py`, `version_guard.py`, `codec.py`, `launcher.py`, `automation.py`):** Resolved shadowed `RewApiClient.delete_measurement` for clean REW Free cleanup; accepted official `5.40.1+` releases; guarded `parse_distortion_payload` against `None`/non-numeric harmonic cells; added `_launch_lock` around `ensure_rew_running`; surfaced `signal_player.start` `RuntimeError` in `MmmCoordinator._capture_mmm_locked`.
- **Session Store Concurrency & Mode Isolation (`store.py`, `routes_phase2.py`):** Enabled SQLite WAL + `busy_timeout=5000` + `threading.RLock()` + atomic writes; stopped read-only `GET` mutation of intentional `stereo_2_0`/`stereo_2_1` Normal sessions; isolated all mode-specific fields in `mode_snapshots` and traces (including legacy `NULL`-mode rows) across `Normal ↔ EQ Only`; removed duplicate `DELETE /api/sessions/{session_id}` route; added `min_safe_hz` and `hpf_hz > lpf_hz` (`422`) validation.
- **Desktop & Installer (`desktop/main.py`, `installer/rew-car-tuner.iss`):** Enabled `RestartApplications=yes`; added Windows single-instance named mutex (`Local\UTT_RewCarTuner_SingleInstance` with `use_last_error=True`, bypassed by `--smoke-test`), `thread.is_alive()` startup polling, and native error dialogs.

### Frontend, Docs & Test Hardening
- **Frontend (`App.tsx`, `client.ts`, `UpdateBanner.tsx`, `Step2RawSweeps.tsx`, `Step6TargetAndMmm.tsx`, `EqOnlyWorkflow.tsx`, `Step10VerificationHub.tsx`, `AcousticChart.tsx`):** Added `key={activeSession.session_id}` on active step views; locked `★ Vault` / step 10 in `eq_only`; fixed `apiFetch` single-read error parsing and added `clear_hpf` / `expected_sha256` plumbing; preserved custom HPF/hidden-channel edits in Step 2; passed `passbandHz` in Step 6; prevented offline MMM trace wipes and duplicate `ambientPlot` in EQ Only; added `±180°` wrap segmentation in `mode="delta"`.
- **README & Tests:** Refreshed `README.md` as a product-focused guide covering both Car DSP and EQ Only modes; fixed Node `v22.14.0` `.ts` import compatibility; added 23 regression tests in `tests/test_audit_fixes_regression.py`; tightened `dev_sim/grader.py` thresholds.

## [1.9.0] - 2026-12-17

### Chart-Craft Foundation, Toggleable Psychoacoustic Visual Guides, Acoustic Summation, Blauert Group Delay & Harmonic Breakdown
- **Chart-Craft Foundation (`AcousticChart.tsx`, `peqCurves.ts`, `Step8PhaseAlignment.tsx`):** Unified `PAD_LEFT = 48` margins, crisp Y-axes, gridlines, taller `260px` inline aspect ratio, and bottom legend bars across all `AcousticChart` modes plus `SubAlignChart`; added continuous frequency hover crosshairs across FR, SNR, Phase, APF Delta, Distortion, Crossover, Target Compare, Phase Summation, and Pair Targets; adopted a colorblind-safe Okabe-Ito channel palette with semantic `#e2e8f0` Target curves (separated from Speaker 0 `#38bdf8`), `#64748b` Ambient, and Rose-dashed vs. Emerald-solid Before/After alignment curves; enabled fullscreen Graph Inspector (`5 dB/div (REW)` + drag zoom) on Steps 02, 06, 10, and EQ Only Step 01.
- **Toggleable Psychoacoustic Visual Guides (`visualGuidePref.ts`, `AcousticChart.tsx`):** Added a `localStorage`-persisted **`Visual Guide: ON/OFF`** toggle across charts—overlaying `±2.5 dB` Target corridors, `+8 dB` SNR masking bands, `350 Hz` Cabin Modal lines, LF roll-off/protective HPF markers, Olive & Toole (1989) ETC audibility curves with Haas/Precedence bands & path-length distance ticks (`1m`–`5m`), Duplex Theory ITD zones (`200–1200 Hz`), and `±30°` inaudible APF phase bands.
- **Step 08 Acoustic Summation & Step 09 Blauert Group Delay (`phase.py`, `routes_phase3.py`, `routes_phase4.py`, `Step8PhaseAlignment.tsx`, `Step9ApfOptional.tsx`):** Added individual aligned `driver_a_db` / `driver_b_db` reference skirts behind Before/Aligned curves on `phase_sum` and analytical APF Group Delay vs. Blauert & Laws (1978) audibility ceiling plots (`mode="group_delay"`) on Step 09.
- **Step 03 Harmonic Breakdown (`H2`/`H3`/`H5`) & Step 04 L/R Balance Bar (`store.py`, `routes_phase2.py`, `Step3NearfieldCrossover.tsx`, `Step4RulerAndLevels.tsx`):** Persisted `dist_h2_pct`/`dist_h3_pct`/`dist_h5_pct` (handling `%`, `dBr`/`rel`, and `dB SPL` formats) with legacy `.npz` backward compatibility, added toggleable `H2`/`H3`/`H5` harmonic plots with a `1.0%` H3 stress threshold on Step 03, and added live K-weighted **L vs. R Passband SPL Balance** bars on Step 04.

## [1.8.0] - 2026-12-16

### Natural Roll-Off Awareness, Default-ON Conservative Protective HPF, Fletcher Unified Presets & EQ UX Polish
- **Natural Roll-Off Awareness & Boost Guard (`eq_engine.py`, `routes_phase3.py`, `models.py`):** Automatically detects sustained LF roll-off knees (`>= 6 dB` drop, `>= 8 dB/oct` slope) and HF cliffs (`>= 10 dB/oct` slope) on uncrossed speakers (ignoring recoverable SBIR nulls and subwoofers), tapers targets outside physical limits, and enforces zero net PEQ boost past roll-off boundaries (`rolloff_protection = True`).
- **Default-ON Conservative Protective Subsonic HPF & L/R Matching (`eq_engine.py`, `routes_phase3.py`, `exporter.py`, `MaxBandsControl.tsx`):** Enabled `protective_hpf_enabled = True` (`12 dB/oct` default, `24 dB/oct` optional in `⚙ EQ Settings`), places Auto HPF conservatively further down the roll-off (`~0.55–0.82×` the `-6 dB` knee near `-11 dB`), matches stereo L/R Auto HPF frequencies (`max(L, R)`), preserves Pass 1 knees and active HPFs across Pass 2 in-place refinement, isolates settings inside `mode_snapshots`, and exports across all PC/DSP targets (`1` `HPQ` / `FilterType=7` biquad at `12 dB/oct`; `2` cascaded `Q=0.7071` biquads at `24 dB/oct`).
- **Unified Fletcher EQ Preset & Target-Aware Save Dialogs (`exporter.py`, `routes_phase4.py`, `desktop/main.py`, `EqOnlyExportPanel.tsx`):** Switched Fletcher EQ export to the combined `Channel: all` / `Channel: L` / `Channel: R` + `Preamp:` preset syntax saved directly into `%APPDATA%\Fletcher\presets\` with target-aware Save-As directory routing (`desktop/main.py` / `/export/save-text`).
- **Measurement Removal & Pass 2 Refinement Clarity (`routes_phase3.py`, `EqOnlyWorkflow.tsx`, `Step7UnsmoothedEq.tsx`):** Added `Remove` / `Remove All Measurements` buttons that clear stale EQ Only uniform trims, roll-off/HPF state, and re-lock `05 Export`, surfaced `Pass 2 — Refinement` badges with unambiguous `Re-solve Pass 2 (Refine)` actions, and removed duplicate export buttons from Step 04.
- **Clickable Preamp/Trim Popover & Collapsible Tables (`PreampTrimBadge.tsx`, `HeadroomBar.tsx`, `ManualDspCard.tsx`):** Replaced inline `"What is this?"` / `"I don't see this"` buttons with a clickable `Preamp / Trim` badge + integrated Cut-Only switch, and collapsed **Output Gain Trims** and **Manual DSP: PEQ Filters** into compact accordions by default.
- **Persistent Audio Device Selection (`store.py`, `routes_phase2.py`, `app.py`, `Step1HardwareSetup.tsx`):** Persisted the user's last chosen input/output audio devices in SQLite `app_settings` so restarts and new sessions restore their selected mic (only falling back to auto-recommendation when absent or disconnected).

## [1.7.1] - 2026-12-16

### EQ Only `05 Export` Workflow (PC Software EQ & Hardware DSP Presets)
- **Dedicated `05 Export` Step (`App.tsx`, `EqOnlyWorkflow.tsx`, `EqOnlyExportPanel.tsx`):** Added Step 05 Export to EQ Only Mode (locked cleanly until solved PEQ bands exist, with a `Go to Export →` CTA on Step 04 and mode-switching clamping guards).
- **PC & Software EQ Exports (`exporter.py`, `routes_phase4.py`):**
  - **Equalizer APO (`.txt`):** Consolidated session export preserving the `-1.5 dB` Windows `CAudioLimiter`/ISP margin without double-trimming persisted channel gains.
  - **Peace Equalizer (`.peace`):** Valid INI preset format (`[General]` `PreAmp=`, `[Speakers]`, and per-channel 1-based `[Frequencies]` / `[Gains]` / `[Qualities]` / `[FilterTypes]` sections) with `-1.5 dB` ISP protection.
  - **Fletcher EQ (`.txt`):** Clean per-channel standard REW Filter Settings `.txt` files (`FL_Main_Fletcher_REW_PEQ.txt`, `FR_Main_Fletcher_REW_PEQ.txt`, etc.) for separate Left/Right import (Fletcher v0.7.0+).
- **Car & Hardware DSP Exports (`exporter.py`, `routes_phase4.py`):** Added Goldhorn tab-separated Freq/Gain/Q manual entry sheets, combined REW session `.txt`, and `generic_peq.csv` exports alongside existing Helix DSP PC-Tool and MiniDSP (`48 kHz` / `96 kHz`) biquad exports, all excluding `"removed"` in-place PEQ bands and bundled in `.zip`.
- **Save-Text Security & Test Isolation (`routes_phase4.py`, `tests/test_eq_only_exports.py`):** Added strict Windows-safe filename sanitization (blocking `..`, path separators, illegal characters, and reserved device names) and directory containment validation on `POST /export/save-text`.

## [1.7.0] - 2026-12-16

### Psychoacoustic Variable Smoothing, Duplex Phase Weighting, K-Weighted Level Matching & ISP Headroom
- **Variable EQ Smoothing, Unsmoothed Null/Spike Detection & Dynamic Null Widths (`eq_engine.py`, `smoothing.ts`, `AcousticChart.tsx`):** Switched internal EQ tonal shaping (`smooth_db` / `cur_smooth`) to variable resolution (`1/24 oct` below `400 Hz` blending to `1/6 oct` in the midrange and `1/3 oct` in treble) with continuous ear-sensitivity weights (`1.45x` across `500 Hz–4 kHz`), while keeping null & reflection-spike detection strictly on the unsmoothed `raw_db` trace and dynamically sizing null masks (`0.06–0.35 oct` per side) from `raw_db` vs surrounding shoulders. Added **`Variable (1/24–1/3)`** and **`Psychoacoustic`** display-only options to the Graph Inspector's `Visual Smoothing` selector.
- **Duplex Theory Phase Weighting & Blauert/Laws APF Guard (`phase.py`):** Weighted `solve_intra_pair_phase()` toward `200–1200 Hz` carrier ITD localization (with `±0.15 ms` edge-anchored polarity detection on `>= 2 kHz` tweeters) and enforced the frequency-dependent Blauert & Laws peak group-delay ceiling (`12.0 ms <= 100 Hz`, `4.0 ms @ 500 Hz`, `2.0 ms @ 1.5 kHz`, `1.5 ms >= 2.5 kHz`) in `optimize_lr_apf()`.
- **K-Weighted Level Matching & Target Anchoring (`targets.py`, `eq_engine.py`, `routes_phase2.py`):** Implemented ITU-R BS.1770-4 `k_weighting_db()` and `compute_k_weighted_energy_spl()` for Step 4 passband level matching and target-curve anchoring with `< 8.0 dB` ambient noise-floor masking, while keeping `20–80 Hz` subwoofers unweighted so the 38 Hz K-weighting HPF never penalizes bass SPL.
- **Numerical Acoustic `-6 dB` Crossover Fit & Ambient Slope Mask (`crossovers.py`, `eq_engine.py`, `routes_phase2.py`, `routes_phase3.py`):** Added `_optimize_acoustic_lr24_corner()` to numerically align upper LPF acoustic `-6 dB` handoffs, tightened HPF natural roll-off fit windows (`[0.40 * fc, 0.92 * fc]`), masked `< 8.0 dB` ambient noise before crossover/EQ fitting, and fixed `average_fr_traces()` to divide by `len(cleaned)`.
- **True-Peak / ISP Headroom Margin (`exporter.py`, `eq_engine.py`, `routes_phase3.py`, `routes_phase4.py`, `HeadroomBar.tsx`):** Added automatic `-1.5 dB` Equalizer APO `isp_headroom_db` margin to clear Windows WASAPI `CAudioLimiter` without double-trimming persisted gains, and `recommended_isp_margin_db()` (`1.0 dB` ISP margin when trimming boost+cut EQ; strictly `0.0 dB` / `safe=True` on Cut-Only Mode for hardware car DSPs).

## [1.6.1] - 2026-12-15

### Mid-Anchored EQ Only Target, Total Channel Gain Trims & Spare-Band Peak Taming
- **Mid-Anchored EQ Only Target & Spare-Band Peak Taming (`eq_engine.py`, `routes_phase3.py`):** Anchored EQ Only auto targets cleanly near the middle of each usable passband (with boost + cut enabled by default and `target_level_offset_db` manual shifting), and relaxed redundant-cut suppression for remaining `> +3 dB` peaks (`HARD_MAX_CUT_DB = 12.0`) so unused band budget finishes taming large resonant peaks.
- **0 dBFS Preamp / Cut-Only Mode & Queued Re-Solving (`exporter.py`, `MaxBandsControl.tsx`, `ManualDspCard.tsx`, `Step7UnsmoothedEq.tsx`, `EqOnlyWorkflow.tsx`):** Added **`Target Level`** stepper + `⚙` **EQ Settings** cog (`Cut-Only Mode <= 0 dB` + `Append Additive Pass`), **`What is this?`** / **`I don't see this`** Preamp / Level Trim helpers on `ManualDspCard` and the Equalizer APO bar, automatic Equalizer APO headroom `Preamp:` export trimming without double-counting, and latest-wins queued `Max Bands` re-solving across all measured channels.
- **Persisted Total Channel Gains Table & Cross-Mode Isolation (`HeadroomBar.tsx`, `routes_phase2.py`, `routes_phase3.py`, `routes_phase4.py`, `models.py`):** Moved `<HeadroomBar />` directly below the EQ graph and above the PEQ table, derived persisted per-channel **Total Channel Gain** instructions from `headroom.channels` across restarts, cleared/unwound stale uniform headroom trims on Cut-Only or EQ Only re-solve while preserving Normal Mode Step 4 level-matching gains, and isolated `applied_headroom_trim_db`, `cut_only`, and `target_level_offset_db` inside `mode_snapshots`.

## [1.6.0] - 2026-12-15

### Max Bands / Ch, In-Place PEQ Refinement, Graph Inspector & Ambient Masking
- **Configurable `Max Bands / Ch` & Resonance/Null-Aware Simplify (`eq_engine.py`, `MaxBandsControl.tsx`, `Step7UnsmoothedEq.tsx`, `EqOnlyWorkflow.tsx`, `routes_phase3.py`):** Added persisted per-channel band budgets (`5`, `8`, `10`, `15`, `20`, `Full`, plus custom `1–31` input) with queued, sequence-guarded re-solving across all measured channels, reserving capacity for prominent high-Q resonant peak cuts and preventing broad boosts from leaking into masked acoustic nulls even down to 3 bands.
- **True In-Place PEQ Refinement & Manual DSP Tabs (`eq_engine.py`, `manual_dsp.py`, `ManualDspCard.tsx`):** Replaced blind pass stacking on Re-measure & Refine with consolidated slot-preserving refinement (`unchanged`, `adjusted`, `added`, `removed` status badges and before/after diffs) plus clickable color-coded speaker switcher tabs directly at the top of the Manual DSP PEQ table.
- **Consistent Per-Speaker Color Families & Summed PEQ Overlays (`peqCurves.ts`, `AcousticChart.tsx`):** Locked each speaker into a consistent color family (solid Raw, micro-dashed `3 2` Estimated After-EQ, summed net PEQ transfer curve with hover markers) that remains visible together across both single-speaker and multi-speaker views, with passband-aware Y-axis scaling including explicit subwoofer `hpfHz`/`lpfHz` bounds (`eqChartUtils.ts`).
- **Ambient Noise-Floor EQ Masking & Overlay (`eq_engine.py`, `routes_phase3.py`, `AcousticChart.tsx`):** Excluded frequency bins with `< 6.0 dB` SNR over the session's `ambient_baseline` from PEQ optimization and resonant-spike detection, and added an **`Ambient Floor`** overlay toggle on EQ charts.
- **Fullscreen Graph Inspector & Interactive Annotations (`AcousticChart.tsx`, `smoothing.ts`):** Added **`Expand / Inspect`** modal (`95vw × 90vh`) with `Full 20–20k` / `Bass 20–300` / `Mid 200–4k` / `Highs 2k–20k` presets, `Min`/`Max Hz` inputs, click-and-drag frequency zoom marquee, `Min`/`Max dB` overrides, display-only fractional-octave smoothing (`Unsmoothed` to `1/3 oct`), and fixed top-layer Null Mask / Reflection Spike hover hitboxes.

## [1.5.1] - 2026-12-15

### Multi-Select Graph Toggles, Persistent SNR Badges & Crossover Summation Overhaul
- **Multi-Select Speaker Graph Toggles (`channelVisibility.ts`, `ChannelLegendBar.tsx`, `Step2RawSweeps.tsx`, `Step5ImpulseTa.tsx`, `Step7UnsmoothedEq.tsx`, `Step8PhaseAlignment.tsx`, `EqOnlyWorkflow.tsx`):** Replaced single-speaker isolation with multi-select visibility pills across all graph steps (all measured speakers shown by default, single-click toggle ON/OFF, double-click solo, **`Show All`** restore button, **`All speakers hidden — click Show All`** empty state, session/channel reset hygiene, and Y-axis auto-scaling to the currently visible subset).
- **Persistent Impulse & Phase `SNR LOW` Badges (`routes_phase3.py`, `Step5ImpulseTa.tsx`, `Step8PhaseAlignment.tsx`):** Persisted `snr_passed`, `snr_margin_db`, and `snr_warning` onto Phase (`phase`), MMM (`mmm_eq`), and Impulse (`lp_ta_pass1` / `lp_ta_pass2`) SQLite trace rows and hydrated per-speaker **`SNR LOW`** / **`SNR +X.X dB`** badges across tab navigation.
- **Pass 1 + Pass 2 Gated `Tweeter Reflections (ADVANCED)` (`Step5ImpulseTa.tsx`):** Gated tweeter boundary reflection guidance on both Pass 1 and Pass 2 completions with strict `lp_ta_pass2` trace sourcing, plus multi-speaker ETC and wrapped phase overlays (`AcousticChart.tsx`).
- **Zoomed Crossover Phase Summation Displays (`phase.py`, `AcousticChart.tsx`):** Widened crossover summation plots to `±1.5 octaves` clamped strictly to valid measured frequency overlap in `[20 Hz, 20 kHz]`, added zoomed frequency ticks, `>= 15 dB` rounded `dB` Y-axis, distinct Before (`#ff5c77`) and Aligned (`#34d399`, dashed when overlapping) curves, hover crosshair, and plain-English gain readout.
- **REW Stability, Hot-Plug Audio Refresh & Serialized Sweeps (`devices.py`, `routes_phase2.py`, `client.py`, `automation.py`, `Step1HardwareSetup.tsx`, `Step8PhaseAlignment.tsx`, `App.tsx`):** Deduplicated Windows audio devices preferring WASAPI, added WinMM change-fingerprinted hot-plug refresh + manual Refresh button, faster REW offline detection (`4s` poll + focus re-check + fail-fast HTTP), expanded REW popup/error dismissal, serialized captures rejecting concurrent triggers (`409`), bounded UIA timeouts, and restored Swing hotkey fallback with `RewOfflineBanner` on Step 8.

## [1.5.0] - 2026-12-09

### EQ Only Mode, Zero-Foreground REW Automation & Solve EQ Chart Overhaul
- **Zero-Foreground Background Sweeps & Clean Exit (`automation.py`, `client.py`, `launcher.py`, `routes_phase2.py`, `routes_phase3.py`, `routes_phase4.py`):** Unified Steps 2, 3, 5, 10, and EQ Only onto non-activating REW triggering (`_show_no_activate` fallback without foreground/focus stealing and immediate `_safe_minimize_rew`), deleted temporary REW measurements immediately after local `.npz` + SQLite persistence, and added strictly idempotent UTT-owned REW process shutdown (`close_owned_rew()`) on exit without touching external REW windows.
- **Streamlined 5-Step EQ Only Mode (`EqOnlyWorkflow.tsx`, `Step1HardwareSetup.tsx`, `LaunchModeModal.tsx`, `App.tsx`, `store.py`):** Added **EQ Only** (`Fresh` and `Iterate` submodes) with dedicated `[EQ Only]` sessions isolated from normal Car DSP tunes (plus auto-heal for any legacy cross-mode topology bleed): `00 Setup` (hardware & Test Mic), `01 Room Noise Floor`, `02 Target & Topology` (`2.0 Full-Range`, `2.1`, `Flat / Studio Monitor`), `03 Current Crossovers`, and `04 Measure & PEQ Loop` with non-destructive multi-pass additive refinement stacking.
- **Equalizer APO Directives & Native Desktop Export (`exporter.py`, `desktop/main.py`, `routes_phase4.py`, `client.ts`):** Emits standard `Channel: L`, `Channel: R`, `Channel: LFE`, `Channel: C` directives with stacked pass blocks (`# --- Pass 1 ---`, `# --- Pass N (Additive Refinement) ---`), plus native PyWebView Windows Save File dialog, UAC-aware fallback/error reporting, backend `/export/equalizer-apo/save` fallback, and 1-click **Copy to Clipboard**.
- **Solve EQ Graph Overhaul (`AcousticChart.tsx`, `eqChartUtils.ts`, `Step7UnsmoothedEq.tsx`, `EqOnlyWorkflow.tsx`):** Added passband-clamped Y-axis auto-scaling with crisp `dB` gridlines, high-contrast color-coded traces (Raw amber `#f59e0b`, Target dashed cyan `#38bdf8`, After-EQ emerald `#34d399`), hover tooltips replacing static Null Mask / Spike labels, per-speaker pills + `Compare All`, and curve visibility toggles.

## [1.4.3] - 2026-12-09

### REW Integration, Acoustic Capture & Workflow Fixes
- **Hybrid Linear-to-ISO-Log RTA Frequency Axis (`codec.py`, `client.py`):** Implemented REW `5.40 beta 152` `16k` FFT 1/48-octave frequency-grid decoding (`136` linear + `283` ISO log bins, verified `500–5000 Hz` against live REW) and sampled REW `/input-levels` while active pink noise plays so MMM SNR evaluates accurately across `20–20000 Hz`.
- **Passband-Aware SNR & Persistent Step 2 State (`snr.py`, `safety.py`, `store.py`, `Step2RawSweeps.tsx`):** Scoped SNR evaluation to each driver's passband, persisted `snr_passed` / `snr_margin_db` / `snr_warning` / `current_hpf_hz` / `crossover_thd_pct` in SQLite, fixed Step 2 green completion tracking, and upgraded Step 2's graph with auto-scaled Y-axis, numeric dB gridlines, simultaneous multi-speaker overlay, and click-to-isolate controls.
- **Pre-Launch REW Registry Hygiene, Offline Guard & Silent Sweeps (`launcher.py`, `automation.py`, `client.py`, `RewOfflineBanner.tsx`):** Disabled REW update popups (`checkforupdates = false`) and fixed `lastinputlevel < 0.8` before launching REW, added `RewOfflineError` (`503`) + in-place **`Launch REW`** banners in Steps 2/3/5/10, and unified silent background sweep triggering with non-stealing focus and immediate popup auto-dismissal + minimization.
- **Live Step 1 Mic Meter & Pink-Noise Self-Test (`monitor.py`, `Step1HardwareSetup.tsx`):** Added real-time dBFS level meter bar beside the mic selector (auto-paused during REW sync/captures for WASAPI Exclusive safety) plus a 4-second `1 kHz` tone + pink-noise self-test to detect Windows AEC / audio enhancements.
- **Near-Field HPF Curve Fit & Crossover Window (`distortion.py`, `HpfThdChart.tsx`, `Step3NearfieldCrossover.tsx`):** Replaced single-sweep distortion line chart with a per-speaker HPF vs. Crossover-Region THD chart and $\mathrm{THD}(f) = a \cdot f^{-b} + c$ non-linear decay curve fit, hard driver safety floors, forgotten-DSP-change detection, and crossover-band THD evaluation.
- **Impulse ETC, Arrival Diagram & Immediate Tweeter Reflections (`routes_phase2.py`, `AcousticChart.tsx`, `Step5ImpulseTa.tsx`):** Upgraded Step 5 to a de-cluttered 0–15 ms Energy-Time Curve (ETC) with hover tooltips, a horizontal Time Alignment Arrival & Delay Sync Diagram, and collapsed **`Tweeter Reflections (ADVANCED)`** surfacing immediate boundary reflections (`0.10–0.60 ms` / `~1.4–8 in` > `-15 dB`).
- **Iterate Mode Crossover Slopes & Live Slope Recalculation (`Step1HardwareSetup.tsx`, `Step2RawSweeps.tsx`, `Step3NearfieldCrossover.tsx`, `routes_phase2.py`):** Added per-channel HPF/LPF frequency + slope (`Bypass`, `6–48 dB/oct` LR/BW) persistence, Raw MMM crossover bypass guidance, Step 3 saved-crossover reminders, and live `/recalculate-hpf-slope` updates on HPF adjustments.

## [1.4.2] - 2026-12-08

### Guided L/R Dip-Mirroring Compensation (Step 7)
- **Sustained Unfixable Dip Detection (`eq_engine.py`, `routes_phase3.py`):** Added automatic detection of sustained single-side cabin dips in the imaging band (`200 Hz – 4000 Hz`, `>= 4.5 dB` peak asymmetry spanning `>= 0.25 oct` at a `3.0 dB` sustained floor; ignores razor-thin `Q >= 8` comb notches and `< 200 Hz` sub-bass) while keeping dip-mirroring **off by default** with no extra settings clutter.
- **Step 7 Recommendation Modal (`Step7UnsmoothedEq.tsx`, `client.ts`):** Added an accessible confirmation modal (`Center Image Recommendation: Match Left & Right?`) with a plain-English summary, `1 of N` multi-pair queueing, **"Yes, Compensate (Recommended)"** (bounded gentle cut `<= -5.0 dB`, `Q 1.2–2.5`), and **"No, Don't Compensate"** (trace-signature dismissal suppression until re-capture).
- **Safe Band Budget & Persistent Undo (`models.py`, `routes_phase3.py`, `Step7UnsmoothedEq.tsx`):** Added `max_bands`-safe mirror insertion and one-click **Undo** persisted in `TuningSession.lr_dip_resolution_by_pair` so the active banner and Undo survive leaving/returning to Step 7, with clean backwards-compatible deserialization for `v1.4.1` sessions.

### Testing
- Added deterministic backend unit coverage (realistic masked door nulls, `max_bands=10` eviction + verbatim undo, and DTO schema parity) and Playwright Chromium E2E coverage for the Step 7 recommendation modal (`110/110` pytest, `9/9` `dev_sim`, `4/4` Playwright E2E).

## [1.4.1] - 2026-12-02

### Psychoacoustic Guardrails (EQ, Phase & Timing)
- **APF Crossover Collateral-Damage Guard (`phase.py`, `routes_phase4.py`, `Step9ApfOptional.tsx`):** Step 9 now simulates complex summation with adjacent drivers across each crossover window and rejects all-pass filters that degrade it, shown with dedicated *Bypassed — Crossover Protection* / *Bypassed (No APF Needed)* badges.
- **High-Frequency & Crossover-Skirt EQ Restraint (`eq_engine.py`):** Added above-Schroeder (`> 2 kHz`) boost and Q limits, active crossover-skirt EQ tapering, and single-band modal cut sizing below `250 Hz`.
- **L/R Asymmetric EQ Divergence Cap (`eq_engine.py`, `routes_phase3.py`, `Step7UnsmoothedEq.tsx`):** Left/right EQ difference is capped at `<= 6.0 dB` across both batch and single-channel Step 7 solves, with an **L/R Center Focus Advisory** banner for unfixable single-side nulls.
- **First-Arrival Impulse Detection (`timing.py`, `client.py`, `sim_bridge.py`, `mock_rew.py`):** Replaced raw impulse peak picking with leading-edge onset detection so louder early reflections cannot hijack time alignment.
- **Mic Calibration Orientation (`devices.py`, `Step1HardwareSetup.tsx`):** Detects `0°` vs. `90°` `.cal` files and shows a physical mic placement badge in Step 1.

### Testing & `dev_sim/`
- Added `tests/test_psychoacoustic_guardrails.py` and matching `dev_sim/` fault mutations (`105/105` pytest, `9/9` scenarios, `30/30` `seed=2027` fuzz, `3/3` Playwright E2E).

## [1.4.0] - 2026-12-02

### Added
- **Equalizer APO & MiniDSP XO/APF Exports:** Added per-channel Equalizer APO `.txt` filter export plus MiniDSP `48 kHz` and `96 kHz` HPF/LPF crossover and Step 9 APF cascaded biquad banks (`minidsp_48k/`, `minidsp_96k/`).
- **Frontend Crash Resilience & Timeout Guards:** Added React `ErrorBoundary` with plain-English recovery and client-error diagnostic beacons, startup `Retry Connection` recovery, a pause-aware 12s REW connection heartbeat, and `AbortController` timeouts (`15s` standard / `90s` captures).
- **Playwright Chromium E2E Suite:** Added end-to-end headless browser tests covering startup error recovery, `ErrorBoundary` rendering, and the full Steps 00–10 Fresh Mode workflow.

### Changed & Fixed
- **Honest Helix DSP PC-Tool Pack (`exporter.py`, Step 10 UI):** Replaced synthetic `.afpx` XML with native per-channel **REW Generic EQ `.txt`** files and a plain-text **Helix Manual Entry Sheet** (`Helix_Manual_Entry_Sheet.txt`).
- **Pure MiniDSP Paste Compatibility (`exporter.py`):** Stripped all `#` comment lines and `a0` terms (with negated `a1`/`a2` sign convention) from MiniDSP biquad outputs, verified numerically across LR4/LR2 crossovers and 1st/2nd-order APFs.
- **REW v5.40+ REST & Windows Audio Hardening (`client.py`, `automation.py`, `devices.py`, `generator.py`):** Wired `/measure/sweep/configuration`, `/measure/timing`, `/audio/driver`, `/audio/sample-rate`, `/audio/asio/device`, `/audio/java/*`, and `/input-levels/last-levels` with graceful `404`/`405` fallback; skipped WASAPI Exclusive local mic-monitor collisions; added native sample-rate fallback in `TestSignalPlayer`; scoped Win32/UIA automation strictly to REW's PID (with UIPI checks and frozen `comtypes.client.gen_dir = None` safety); and surfaced an explicit REW Free manual RTA checklist when auto-configuration is unavailable.

## [1.3.2] - 2026-12-02

### Fixed
- **EQ Comb-Filter Tooth Chasing (`eq_engine.py`):** Stopped Step 7 EQ from placing surgical cuts on clustered high-frequency comb-filter teeth so it smooths the overall tonal envelope instead.
- **Asymmetric Null Target Anchoring (`eq_engine.py`):** Excluded narrow cancellation nulls from weakest-speaker target anchoring (`compute_weakest_speaker_target_shift`) so an asymmetric single-side door null cannot drag down the system target.
- **Magnitude-Weighted Crossover Phase Scoring (`phase.py`):** Added magnitude weighting to Step 8 inter-pair phase scoring so collapsed null bins and high-Q resonance spikes cannot pull delay or polarity solutions.
- **Adjacent-Null Crossover Shoulder Hardening (`phase.py`):** Widened `detect_geometric_crossover_null` shoulder windows to `[fc/1.85 .. fc/1.22]` and `[fc*1.22 .. fc*1.85]` using the 80th percentile so adjacent secondary nulls do not mask crossover nulls.

### Testing & `dev_sim/`
- Added the 10-case `tests/test_null_resonance_premortem.py` deterministic torture suite covering comb filtering, resonance–null dipoles, asymmetric L/R nulls, wide shallow dips vs. narrow deep nulls, subwoofer cabin mode + trunk cancellation, and Phase/APF edge cases.
- Expanded `dev_sim/` (`faults.py`, `virtual_car.py`, `grader.py`, `runner.py`) with comb filtering, subwoofer cabin modes, fixable L/R APF shifts, and native `BatchGradeReport.edge_case_summary` reporting (`91/91` pytest, `9/9` built-in scenarios, `50/50` `seed=2026` fuzz passing with `0%` geometric-null false positives and `0` APF chaos overlap).

## [1.3.1] - 2026-12-01

### Added
- **REW `-api` Handshake Retry & Protocol Recovery:** Added `wait_for_rew_api`, idempotent `GET` retries across transient `503`/timeout/disconnect failures (`_get_with_retry`), and actionable `409` max-measurement-limit error handling (`trigger_pro_sweep`).
- **Measurement Payload & Trace Sanitization:** Added `sanitize_frequency_response` to reject truncated axes and >25% corrupted payloads while cleanly interpolating isolated `NaN`/`Inf` samples and clamping narrow bumped-mic transient spikes (`<= 4` bins, `> +22 dB`).
- **Geometric Crossover Null Detection & Advisory:** Added LR24 skirt-compensated single-driver dip detection inside `detect_geometric_crossover_null` / `solve_inter_pair_phase` to surface an advisory warning (*"Geometric null detected in crossover range — phase/polarity adjustments cannot fix this; try shifting the crossover frequency up or down"*) and avoid bogus polarity flips.
- **Expanded `dev_sim/` Chaos Fuzzing:** Added REW startup `503`/connection-refused chaos, mid-session disconnects, `.cal` format/range/double-cal fuzz modes, bumped-mic/truncated traces, high-Q panel resonances next to deep tight nulls, single-driver crossover SBIR dips, and multi-wrap APF phase chaos.

### Fixed
- **EQ Null-Mask Boundary Gap (`eq_engine.py`):** Checked continuous candidate frequencies directly against every masked null's `[low_hz, high_hz]` range in addition to the nearest grid bin so adjacent high-Q panel resonances never place boost PEQ bands inside narrow nulls.
- **APF No-Harm Rejection (`phase.py`):** Required candidates to beat the true stripped-delay baseline RMS by `>= 5.0°`, keep RMS `< 75°`, improve circular coherence by `+0.02`, and stay `<= 12.0 ms` peak group delay, cleanly returning *"No beneficial APF found — bypassed is better"* on unfixable multi-wrap phase responses.
- **Stricter `.cal` Validation & Double-Cal Guard (`devices.py`):** Required finite values, realistic `±40 dB` bounds, and full audible-band coverage (`min <= 200 Hz`, `max >= 5000 Hz`) while safely ignoring malformed `Sens Factor` lines.
- **Cabin Noise Masking & Subsonic Safety (`safety.py`):** Aligned missing-starter-HPF `noise_masked` threshold with the `15 dB` SNR floor (with `+11 dB` low-end tilt allowance) and calibrated subsonic attenuation (`2.5 dB` for `20–22 Hz` vs `25 Hz` LR24).

### Verified
- `pytest -v`: **81/81** unit and integration tests passing.
- `dev_sim.runner --all`: **9/9** built-in virtual car scenarios passing.
- `dev_sim.runner --fuzz 50 --seed 99`: **50/50** chaos fuzz seeds passing.

## [1.3.0] - 2026-12-01

### Added
- **Unified Two-Accordion Step Architecture & Navigation:** Standardized all workflow steps on `StepShell` with a non-scrolling sidebar, Launch Fresh vs. Iterate modal (with optional Existing DSP Baseline delays, levels, and crossovers), Before/After DSP Preset Snapshot Vault checkpoints, and session deletion guarded by an `"ARE YOU REALLY, REALLY SURE?"` confirmation modal.
- **Step 0 Conservative Starter HPF Gate & Amplifier Golden Rule:** Added a mandatory topology-aware Conservative Starter HPF confirmation gate before running gain-staging tones, and baked the Golden Rule directly into the amplifier gain step across all 4 methods (O-Scope, Clip Lights, Multimeter, By Ear).
- **Step 1 Cabin & Power Prep Callout:** Added cabin noise floor preparation guidance (HVAC fans completely off, windows up, ACC mode ~20-minute battery warning).
- **Automatic Sweep Safety Detectors:** Added automatic acoustic checks in `backend/acoustic/safety.py` to detect missing starter HPFs, wrong-speaker mutes, and bypassed crossovers during sweeps, surfacing actionable warnings in the UI.
- **Step 4 Automated Cut-Only Mic Leveling:** Added an automated mic-based cut-only leveling workflow driven by uncorrelated stereo pink noise alongside tape-measure TA.
- **Step 7 Multi-Average Captures & Per-Channel Reset:** Added multi-average (`1/2`, `2/2`, `3/3+`) capture accumulation with per-channel reset and an unsmoothed-aware batch EQ engine.
- **Step 8 Sub-to-Midbass Guided Phase Wizard:** Added a dedicated Guided Summation & Inverted-Null Wizard that automatically pulls the session's active sub-to-midbass crossover frequency (e.g., 50 Hz, 80 Hz, 120 Hz) and enforces a dynamic Cycle Guard window ($\pm 500 / f_{\text{xo}}\text{ ms}$).
- **Standalone Step 09 (APF Filters) & Step 10 Verification/Iteration Hub:** Separated L/R All-Pass Filter tuning into Optional Step 09 and upgraded Step 10 into a Verification, Iteration & Export Hub featuring an interactive `"Something doesn't sound right?"` troubleshooting workflow.
- **Adversarial `dev_sim/` Fuzz Harness:** Expanded the isolated virtual car acoustic simulator and fuzzer to cover dynamic sub/midbass crossovers, automated leveling, multi-average captures, safety detectors, and tough adversarial edge cases with concise JSON failure reports.

### Changed
- **Fixed Gain-Staging `-dBFS` Tone Defaults:** Set Step 0 mids/highs (head unit, DSP, 1 kHz) tones to default to `0 dBFS` (zero overlap) and reserved `-5 dBFS` for subwoofers, preventing accidental 10 dB gain overlap.
- **Scoped Golden Rule Strictly to Final Amp Stage:** Clarified across Step 0 guides and walkthroughs that maximizing clean electrical signal (just below clipping) is the goal for upstream gear (head unit, LOC/KEYLOC, line driver, DSP), while the two-factor Golden Rule (electrical clipping vs. mechanical/acoustic speaker breakup) applies strictly to the final amplifier gain stage.
- **Volume Lock & "Comfortably Loud" Guidance:** Clarified across Step Guides and Volume Lock banners that Steps 0 and 3 are the only max-clean-volume steps, while all other measurement steps run at a comfortably loud level.

### Fixed
- **Step 1 Dropdown & Baseline Table Sizing:** Fixed Mic Input dropdown width/overflow for long Windows device names and widened `ms`/`dB` inputs in the Existing DSP Baseline table (hiding native spin arrows so 2-decimal values never clip).
- **SVG Diagram Clipping (`VisualGuide.tsx`):** Fixed bottom caption sizing/padding on `mmm_swirl`, adjusted `(1–2 in on-axis)` text placement in `nearfield` to avoid overlapping the mic icon, and fixed `+2–3 cm to cone` text positioning inside `ruler_distance`.
- **Double-Numbered Step Guides:** Removed hardcoded leading numbers inside `<ol>` list items in Steps 4, 6, and 10.
- **Target Curve Roll-Off Display Clamp:** Applied the `-40 dB` display floor *after* summing the house curve and LR24 crossover roll-off in Steps 6 and 7 so tweeter and midrange roll-offs descend smoothly off the bottom of the chart.
- **Step 8 Wizard UI Polish:** Widened the `Target XO Override (Hz)` input so `Auto (80 Hz)` renders cleanly, and replaced the Subwoofer row's `Measure Phase` button with a status badge pointing to the Sub-to-Midbass Wizard.
- **Noise-Masked Safety Detector & Test Isolation:** Prevented noise-masked dead channels from false-triggering `missing_starter_hpf`, and isolated `tests/test_safety_and_sub_align.py` from modifying the user's `%LOCALAPPDATA%\RewCarTuner\sessions.db`.

### Testing / Verification
- `pytest -v`: **75/75** unit and integration tests passing.
- `dev_sim.runner --all`: **9/9** built-in virtual car scenarios passing.
- `dev_sim.runner --fuzz 50 --seed 42`: **50/50** adversarial fuzz seeds passing (0 failures).
- `scripts/build_release.ps1`: Frontend Vite build + PyInstaller `RewCarTuner.exe` smoke test passing, with `dev_sim` verified excluded from the release bundle.
