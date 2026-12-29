import { useEffect, useRef, useState } from "react";
import {
  api,
  CompareTracesResponse,
  FullSystemVerifyResponse,
  isRewNotRunningError,
  IterationSummaryResponse,
  RewDetectionStatus,
  SystemHeadroomPlan,
  TuningSession,
} from "../api/client";
import { AcousticChart } from "../components/AcousticChart";
import { DetailFlap } from "../components/Disclosure";
import { HeadroomBar } from "../components/HeadroomBar";
import { PresetVaultPanel } from "../components/PresetVaultPanel";
import { RewOfflineBanner } from "../components/RewOfflineBanner";
import { StepShell } from "../components/StepShell";
import { SweepLevelBanner } from "../components/SweepLevelBanner";

interface Props {
  session: TuningSession;
  useMock: boolean;
  rewStatus?: RewDetectionStatus | null;
  onRewStatusChange?: (s: RewDetectionStatus) => void;
  onGoToSetup?: () => void;
  initialTab?: HubTab;
  onSessionUpdate: (s: TuningSession) => void;
  onJumpToStep: (step: number) => void;
}

type HubTab = "verify" | "overrides" | "compare" | "vault";

interface SymptomSpec {
  id: string;
  label: string;
  causes: string[];
  jumps: Array<{ step: number; label: string }>;
}

const SYMPTOMS: SymptomSpec[] = [
  {
    id: "vocals_pulled",
    label: "Vocals pulled left or right",
    causes: [
      "Left vs. Right level mismatch in midrange or tweeter band (even 1 dB pulls center image).",
      "Time Alignment asymmetry or mic was off-center (>2 in) during Step 5 Impulse TA.",
      "Localized L/R phase divergence across a crossover or reflection.",
    ],
    jumps: [
      { step: 4, label: "Re-check Step 04 Levels" },
      { step: 5, label: "Re-check Step 05 Impulse TA" },
      { step: 8, label: "Re-check Step 08 Phase" },
    ],
  },
  {
    id: "image_shifts_pitch",
    label: "Center image shifts left/right with pitch",
    causes: [
      "L/R frequency response mismatch in EQ between midrange and tweeter handover.",
      "Intra-pair phase cancellation or narrow phase shift (candidate for Pass 2 Phase or Optional Step 09 APF).",
    ],
    jumps: [
      { step: 7, label: "Iterate Step 07 EQ" },
      { step: 8, label: "Re-check Step 08 Phase" },
      { step: 9, label: "Try Step 09 Optional APF" },
    ],
  },
  {
    id: "thin_midbass",
    label: "Thin or hollow midbass",
    causes: [
      "Inverted polarity or 180° phase cancellation between L & R midbass doors, or between Sub and Midbass.",
      "Midbass HPF set too high or LPF set too low relative to midrange.",
      "Boosted into a door cancellation null that masked real output.",
    ],
    jumps: [
      { step: 8, label: "Check Step 08 Phase & Polarity" },
      { step: 3, label: "Check Step 03 Lower HPF" },
      { step: 6, label: "Check Step 06 Upper LPF" },
    ],
  },
  {
    id: "harsh_highs",
    label: "Harsh / fatiguing highs",
    causes: [
      "Unmasked window/dash reflection spike between 2.5 kHz and 8 kHz not yet cut surgically.",
      "Tweeter HPF set too low, causing high harmonic distortion near Fs.",
      "House target curve upper treble slope is too bright for your cabin.",
    ],
    jumps: [
      { step: 7, label: "Re-solve Step 07 EQ" },
      { step: 3, label: "Raise Step 03 Tweeter HPF" },
      { step: 6, label: "Try Warmer Step 06 Target Curve" },
    ],
  },
  {
    id: "sub_behind",
    label: "Sub sounds behind me or boomy",
    causes: [
      "Subwoofer delay needs alignment to bring front wavefront arrival into lock with midbass.",
      "Sub ↔ Midbass crossover phase/polarity mismatch causing dip or boomy group delay.",
      "Subwoofer gain is running hotter than the weakest-speaker anchor.",
    ],
    jumps: [
      { step: 8, label: "Align Sub ↔ Midbass in Step 08 Phase" },
      { step: 6, label: "Check Sub LPF in Step 06" },
      { step: 4, label: "Check Sub Level in Step 04" },
    ],
  },
  {
    id: "lack_impact",
    label: "Lack of punch / impact",
    causes: [
      "Subwoofer and midbass are partially out of phase around 60–90 Hz crossover.",
      "Peak headroom saturation — heavy PEQ boosts eating amplifier dynamics.",
      "Midbass door timing or phase mismatch softening transient attack.",
    ],
    jumps: [
      { step: 8, label: "Check Step 08 Sub ↔ Midbass Summation" },
      { step: 7, label: "Check Step 07 EQ & Headroom" },
      { step: 4, label: "Verify Step 04 Ruler TA" },
    ],
  },
];

export function Step10VerificationHub({
  session,
  useMock,
  rewStatus,
  onRewStatusChange,
  onGoToSetup,
  initialTab,
  onSessionUpdate,
  onJumpToStep,
}: Props) {
  const [tab, setTab] = useState<HubTab>(initialTab || "verify");
  const [selectedSymptom, setSelectedSymptom] = useState<string>("vocals_pulled");
  const [rewOfflineErr, setRewOfflineErr] = useState(false);

  useEffect(() => {
    if (initialTab) setTab(initialTab);
  }, [initialTab]);

  const [summary, setSummary] = useState<IterationSummaryResponse | null>(null);
  const [beforeId, setBeforeId] = useState<string>("");
  const [afterId, setAfterId] = useState<string>("");
  const [compare, setCompare] = useState<CompareTracesResponse | null>(null);
  const [verifyRes, setVerifyRes] = useState<FullSystemVerifyResponse | null>(null);
  const [headroom, setHeadroom] = useState<SystemHeadroomPlan | null>(null);
  const [tuningSheet, setTuningSheet] = useState<{ filename: string; content: string } | null>(null);
  type DspEditRow = { hpf: string; lpf: string; delay: string; gain: string; inverted: boolean };
  const formatChannelDspEdit = (ch: TuningSession["channels"][number]): DspEditRow => ({
    hpf: ch.dsp_state.hpf_hz != null ? String(ch.dsp_state.hpf_hz) : "",
    lpf: ch.dsp_state.lpf_hz != null ? String(ch.dsp_state.lpf_hz) : "",
    delay: ch.dsp_state.delay_ms.toFixed(2),
    gain: ch.dsp_state.gain_db.toFixed(1),
    inverted: ch.dsp_state.inverted,
  });
  const editsEqual = (a?: DspEditRow, b?: DspEditRow): boolean =>
    Boolean(
      a &&
        b &&
        a.hpf === b.hpf &&
        a.lpf === b.lpf &&
        a.delay === b.delay &&
        a.gain === b.gain &&
        a.inverted === b.inverted
    );

  const [dspEdits, setDspEdits] = useState<Record<string, DspEditRow>>({});
  const prevSessionIdRef = useRef<string | null>(null);
  const prevBackendEditsRef = useRef<Record<string, DspEditRow>>({});
  const justSavedChannelIdRef = useRef<string | null>(null);
  const [savedOverrideId, setSavedOverrideId] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);

  const loadSummary = async () => {
    const res = await api.getIterationSummary(session.session_id);
    setSummary(res);
    if (res.traces.length >= 2) {
      if (!beforeId) setBeforeId(res.traces[0].trace_id);
      if (!afterId) setAfterId(res.traces[res.traces.length - 1].trace_id);
    } else if (res.traces.length === 1) {
      setBeforeId(res.traces[0].trace_id);
      setAfterId(res.traces[0].trace_id);
    }
  };

  useEffect(() => {
    const nextBackend: Record<string, DspEditRow> = {};
    for (const ch of session.channels) {
      nextBackend[ch.id] = formatChannelDspEdit(ch);
    }
    const sessionChanged = prevSessionIdRef.current !== session.session_id;
    prevSessionIdRef.current = session.session_id;
    const savedId = justSavedChannelIdRef.current;
    justSavedChannelIdRef.current = null;
    const prevBackend = prevBackendEditsRef.current;
    prevBackendEditsRef.current = nextBackend;

    if (sessionChanged) {
      setDspEdits(nextBackend);
    } else {
      setDspEdits((prev) => {
        const merged: Record<string, DspEditRow> = {};
        for (const ch of session.channels) {
          const cur = prev[ch.id];
          const prevBack = prevBackend[ch.id];
          const isLocallyDirty = Boolean(cur && prevBack && !editsEqual(cur, prevBack));
          if (savedId === ch.id || !cur || !isLocallyDirty) {
            merged[ch.id] = nextBackend[ch.id];
          } else {
            merged[ch.id] = cur;
          }
        }
        return merged;
      });
    }
    loadSummary().catch(() => {});
    api.getHeadroom(session.session_id).then(setHeadroom).catch(() => {});
  }, [session.session_id, session.channels, session.dirty_steps.length, session.completed_steps.length]);

  const handleVerifyFullSystem = async () => {
    setErr(null);
    setRewOfflineErr(false);
    setBusy(true);
    try {
      const res = await api.verifyFullSystem(session.session_id, {
        duration_s: 8.0,
        averages: 30,
        use_mock: useMock,
      });
      setVerifyRes(res);
      onSessionUpdate(res.session);
      await loadSummary();
    } catch (ex) {
      if (isRewNotRunningError(ex)) {
        setRewOfflineErr(true);
      } else {
        setErr(ex instanceof Error ? ex.message : String(ex));
      }
    } finally {
      setBusy(false);
    }
  };

  const handleSaveDspOverride = async (channelId: string) => {
    const ed = dspEdits[channelId];
    if (!ed) return;
    setErr(null);
    try {
      justSavedChannelIdRef.current = channelId;
      const updated = await api.overrideChannelDsp(session.session_id, channelId, {
        hpf_hz: ed.hpf.trim() ? Number(ed.hpf) : null,
        lpf_hz: ed.lpf.trim() ? Number(ed.lpf) : null,
        clear_hpf: !ed.hpf.trim(),
        clear_lpf: !ed.lpf.trim(),
        delay_ms: Number(ed.delay || 0),
        gain_db: Number(ed.gain || 0),
        inverted: ed.inverted,
      });
      onSessionUpdate(updated);
      setSavedOverrideId(channelId);
      window.setTimeout(() => setSavedOverrideId((cur) => (cur === channelId ? null : cur)), 2000);
    } catch (ex) {
      justSavedChannelIdRef.current = null;
      setErr(ex instanceof Error ? ex.message : String(ex));
    }
  };

  const handleLoadTuningSheet = async () => {
    if (tuningSheet) return;
    setErr(null);
    try {
      const sheet = await api.getTuningSheet(session.session_id);
      setTuningSheet(sheet);
    } catch (ex) {
      setErr(ex instanceof Error ? ex.message : String(ex));
    }
  };

  const handleCompare = async () => {
    if (!beforeId || !afterId) return;
    setErr(null);
    setBusy(true);
    try {
      const res = await api.compareTraces(session.session_id, beforeId, afterId);
      setCompare(res);
    } catch (ex) {
      setErr(ex instanceof Error ? ex.message : String(ex));
    } finally {
      setBusy(false);
    }
  };

  const activeSymptom = SYMPTOMS.find((s) => s.id === selectedSymptom) || SYMPTOMS[0];

  const iterateContent = (
    <div style={{ display: "flex", flexDirection: "column", gap: "0.85rem" }}>
      <div>
        <strong style={{ fontSize: "0.88rem", color: "var(--text-heading)" }}>
          Quick-Jump to Refine Any Tuning Stage
        </strong>
        <div className="row" style={{ gap: "0.45rem", marginTop: "0.45rem", flexWrap: "wrap" }}>
          <button type="button" className="btn sm" onClick={() => onJumpToStep(3)}>
            Step 03 · Crossovers (HPF)
          </button>
          <button type="button" className="btn sm" onClick={() => onJumpToStep(4)}>
            Step 04 · Levels
          </button>
          <button type="button" className="btn sm" onClick={() => onJumpToStep(5)}>
            Step 05 · Impulse TA
          </button>
          <button type="button" className="btn sm" onClick={() => onJumpToStep(6)}>
            Step 06 · Crossovers (LPF)
          </button>
          <button type="button" className="btn sm" onClick={() => onJumpToStep(7)}>
            Step 07 · Unsmoothed EQ
          </button>
          <button type="button" className="btn sm" onClick={() => onJumpToStep(8)}>
            Step 08 · Phase
          </button>
          <button type="button" className="btn sm" onClick={() => onJumpToStep(9)}>
            Step 09 · Optional APF
          </button>
        </div>
      </div>

      <hr className="divider" />

      <div style={{ display: "flex", flexDirection: "column", gap: "0.55rem" }}>
        <strong style={{ fontSize: "0.9rem", color: "var(--text-heading)" }}>
          Something doesn&apos;t sound right? (Click a symptom)
        </strong>
        <div className="row" style={{ gap: "0.4rem", flexWrap: "wrap" }}>
          {SYMPTOMS.map((s) => (
            <button
              key={s.id}
              type="button"
              className={`btn sm ${selectedSymptom === s.id ? "primary" : ""}`}
              onClick={() => setSelectedSymptom(s.id)}
            >
              {s.label}
            </button>
          ))}
        </div>

        <div className="card sub" style={{ display: "flex", flexDirection: "column", gap: "0.5rem" }}>
          <strong style={{ color: "var(--text-heading)" }}>{activeSymptom.label}</strong>
          <ul style={{ margin: 0, paddingLeft: "1.15rem", fontSize: "0.82rem", display: "grid", gap: "0.22rem" }}>
            {activeSymptom.causes.map((c, idx) => (
              <li key={idx} className="muted" style={{ color: "var(--text)" }}>
                {c}
              </li>
            ))}
          </ul>
          <div className="row" style={{ gap: "0.45rem", flexWrap: "wrap", paddingTop: "0.25rem" }}>
            {activeSymptom.jumps.map((j) => (
              <button
                key={`${activeSymptom.id}-${j.step}`}
                type="button"
                className="btn sm primary"
                onClick={() => onJumpToStep(j.step)}
              >
                {j.label} →
              </button>
            ))}
          </div>
        </div>
      </div>
    </div>
  );

  const verifyExportContent = (
    <div style={{ display: "flex", flexDirection: "column", gap: "0.85rem" }}>
      <div className="utt-tabs" role="tablist" aria-label="Verification and Export Views">
        <button
          type="button"
          role="tab"
          aria-selected={tab === "verify"}
          className={`utt-tab ${tab === "verify" ? "active" : ""}`}
          onClick={() => setTab("verify")}
        >
          Verify &amp; Export
        </button>
        <button
          type="button"
          role="tab"
          aria-selected={tab === "overrides"}
          className={`utt-tab ${tab === "overrides" ? "active" : ""}`}
          onClick={() => setTab("overrides")}
        >
          DSP Overrides
        </button>
        <button
          type="button"
          role="tab"
          aria-selected={tab === "compare"}
          className={`utt-tab ${tab === "compare" ? "active" : ""}`}
          onClick={() => setTab("compare")}
        >
          Compare &amp; History
        </button>
        <button
          type="button"
          role="tab"
          aria-selected={tab === "vault"}
          className={`utt-tab ${tab === "vault" ? "active" : ""}`}
          onClick={() => setTab("vault")}
        >
          ★ Preset Vault
        </button>
      </div>

      <RewOfflineBanner
        visible={(!useMock && Boolean(rewStatus && !rewStatus.api_reachable)) || rewOfflineErr}
        onLaunched={(st) => {
          setRewOfflineErr(false);
          onRewStatusChange?.(st);
        }}
        onGoToSetup={onGoToSetup}
      />
      {err && <div className="banner danger">{err}</div>}

      {tab === "verify" && (
        <div style={{ display: "flex", flexDirection: "column", gap: "0.85rem" }}>
          <div className="ch-row">
            <div>
              <strong>Full-System Verification MMM (All Speakers Unmuted)</strong>
              <div className="muted" style={{ fontSize: "0.82rem" }}>
                Verifies your combined tune against <code>{session.selected_target_curve_id}</code>
              </div>
            </div>
            <button className="btn primary" onClick={handleVerifyFullSystem} disabled={busy}>
              {busy ? "Capturing..." : "Run Verification MMM"}
            </button>
          </div>

          {verifyRes && (
            <div style={{ display: "flex", flexDirection: "column", gap: "0.6rem" }}>
              <div className="row" style={{ gap: "0.45rem" }}>
                <span className={`badge ${verifyRes.passed ? "ok" : "warn"}`}>
                  {verifyRes.passed ? "VERIFIED PASS" : "Needs Attention"} · RMS {verifyRes.target_rms_db.toFixed(2)} dB
                </span>
                {verifyRes.snr_check?.baseline_available && (
                  <span className={`badge ${verifyRes.snr_check.passed ? "ok" : "warn"}`}>
                    SNR +{verifyRes.snr_check.snr_margin_db?.toFixed(1) ?? "?"} dB
                  </span>
                )}
              </div>
              {!verifyRes.sweep_level_warning && verifyRes.snr_check?.warning && (
                <div className="banner warn">{verifyRes.snr_check.warning}</div>
              )}
              <SweepLevelBanner
                warning={verifyRes.sweep_level_warning}
                action={verifyRes.recommended_volume_action}
                busy={busy}
                onResweep={handleVerifyFullSystem}
              />
              {verifyRes.rew_free_manual_rta_required && verifyRes.rew_free_rta_checklist && (
                <div className="banner warn">{verifyRes.rew_free_rta_checklist}</div>
              )}
              {verifyRes.crossover_warnings.map((w, i) => (
                <div key={`xo-${i}`} className="banner warn">
                  {w}
                </div>
              ))}
              {verifyRes.lr_balance_warnings.map((w, i) => (
                <div key={`lr-${i}`} className="banner warn">
                  {w}
                </div>
              ))}
              <AcousticChart
                plot={null}
                mode="fr"
                freqsOverrideHz={verifyRes.frequencies_hz}
                rawOverrideDb={verifyRes.measured_db}
                targetDb={verifyRes.target_db}
                showCabinModalGuide={session.tuning_mode !== "eq_only"}
                enableInspector
              />
            </div>
          )}

          <hr className="divider" />

          <HeadroomBar
            sessionId={session.session_id}
            headroom={headroom}
            onHeadroomUpdate={setHeadroom}
            onSessionUpdate={onSessionUpdate}
          />

          <div className="ch-row">
            <div>
              <strong>Export DSP Presets &amp; Backup</strong>
              <div className="muted" style={{ fontSize: "0.82rem" }}>
                REW PEQ (.txt), MiniDSP biquads (48k/96k PEQ + XO/APF), Helix DSP PC-Tool Pack (.txt + setup sheet), Equalizer APO (.txt), &amp; full-car tuning sheet
              </div>
            </div>
            <div className="row" style={{ gap: "0.45rem" }}>
              <a className="btn primary" href={api.getAllPeqZipUrl(session.session_id)} download>
                Download All Formats (.zip)
              </a>
              <a className="btn" href={api.getSessionBackupUrl(session.session_id)} download>
                Backup (.utt.zip)
              </a>
            </div>
          </div>

          <details
            className="utt-flap"
            onToggle={(e) => {
              if ((e.currentTarget as HTMLDetailsElement).open) handleLoadTuningSheet();
            }}
          >
            <summary>
              <span>Full-Car Tuning Sheet</span>
              <span className="flap-badge">Printable / Copyable</span>
            </summary>
            <div className="utt-flap-body">
              {tuningSheet ? (
                <>
                  <div className="row" style={{ justifyContent: "flex-end", marginBottom: "0.5rem" }}>
                    <button className="btn sm" onClick={() => navigator.clipboard?.writeText(tuningSheet.content)}>
                      Copy Sheet
                    </button>
                    <button className="btn sm" onClick={() => window.print()}>
                      Print
                    </button>
                  </div>
                  <pre
                    className="mono"
                    style={{
                      margin: 0,
                      padding: "0.75rem",
                      background: "var(--bg-input)",
                      border: "1px solid var(--border-hairline)",
                      borderRadius: "5px",
                      overflowX: "auto",
                      fontSize: "0.76rem",
                      lineHeight: 1.45,
                    }}
                  >
                    {tuningSheet.content}
                  </pre>
                </>
              ) : (
                <div className="muted">Loading tuning sheet...</div>
              )}
            </div>
          </details>
        </div>
      )}

      {tab === "overrides" && (
        <div style={{ display: "flex", flexDirection: "column", gap: "0.6rem" }}>
          <p className="muted" style={{ margin: 0 }}>
            If your hardware DSP steps to slightly different values (e.g. 80 Hz instead of 78 Hz), record the exact
            entered settings so downstream math matches.
          </p>
          {session.channels.map((ch) => {
            const ed = dspEdits[ch.id] || {
              hpf: "",
              lpf: "",
              delay: "0.00",
              gain: "0.0",
              inverted: false,
            };
            return (
              <div key={ch.id} className="ch-row">
                <strong style={{ minWidth: "150px" }}>{ch.label}</strong>
                <div className="row" style={{ gap: "0.5rem" }}>
                  <label className="row" style={{ gap: "0.25rem", fontSize: "0.78rem", color: "var(--text-muted)" }}>
                    HPF
                    <input
                      type="number"
                      step="1"
                      value={ed.hpf}
                      placeholder="Bypass"
                      onChange={(e) => setDspEdits({ ...dspEdits, [ch.id]: { ...ed, hpf: e.target.value } })}
                      style={{ width: "68px" }}
                    />
                  </label>
                  <label className="row" style={{ gap: "0.25rem", fontSize: "0.78rem", color: "var(--text-muted)" }}>
                    LPF
                    <input
                      type="number"
                      step="1"
                      value={ed.lpf}
                      placeholder="Bypass"
                      onChange={(e) => setDspEdits({ ...dspEdits, [ch.id]: { ...ed, lpf: e.target.value } })}
                      style={{ width: "68px" }}
                    />
                  </label>
                  <label className="row" style={{ gap: "0.25rem", fontSize: "0.78rem", color: "var(--text-muted)" }}>
                    ms
                    <input
                      type="number"
                      step="0.02"
                      value={ed.delay}
                      onChange={(e) => setDspEdits({ ...dspEdits, [ch.id]: { ...ed, delay: e.target.value } })}
                      style={{ width: "70px" }}
                    />
                  </label>
                  <label className="row" style={{ gap: "0.25rem", fontSize: "0.78rem", color: "var(--text-muted)" }}>
                    dB
                    <input
                      type="number"
                      step="0.5"
                      value={ed.gain}
                      onChange={(e) => setDspEdits({ ...dspEdits, [ch.id]: { ...ed, gain: e.target.value } })}
                      style={{ width: "64px" }}
                    />
                  </label>
                  <label className="row" style={{ gap: "0.25rem", fontSize: "0.78rem" }}>
                    <input
                      type="checkbox"
                      checked={ed.inverted}
                      onChange={(e) => setDspEdits({ ...dspEdits, [ch.id]: { ...ed, inverted: e.target.checked } })}
                    />
                    Inv
                  </label>
                  <button className="btn sm" onClick={() => handleSaveDspOverride(ch.id)}>
                    {savedOverrideId === ch.id ? "Saved" : "Save"}
                  </button>
                </div>
              </div>
            );
          })}
        </div>
      )}

      {tab === "compare" && (
        <div style={{ display: "flex", flexDirection: "column", gap: "0.85rem" }}>
          <div className="row">
            <label className="field" style={{ flex: "1 1 200px" }}>
              Before Trace
              <select value={beforeId} onChange={(e) => setBeforeId(e.target.value)}>
                {summary?.traces.map((t) => (
                  <option key={t.trace_id} value={t.trace_id}>
                    {t.label}
                  </option>
                ))}
              </select>
            </label>
            <label className="field" style={{ flex: "1 1 200px" }}>
              After Trace
              <select value={afterId} onChange={(e) => setAfterId(e.target.value)}>
                {summary?.traces.map((t) => (
                  <option key={t.trace_id} value={t.trace_id}>
                    {t.label}
                  </option>
                ))}
              </select>
            </label>
            <button className="btn primary" onClick={handleCompare} disabled={busy || !beforeId || !afterId}>
              Compare
            </button>
          </div>

          {compare && (
            <div style={{ display: "flex", flexDirection: "column", gap: "0.55rem" }}>
              {compare.warnings?.map((w, i) => (
                <div key={`cmp-w-${i}`} className="banner warn">
                  {w}
                </div>
              ))}
              <div className="row" style={{ gap: "0.45rem" }}>
                {compare.target_rms_improvement_db !== null && (
                  <span className={`badge ${compare.target_rms_improvement_db >= 0 ? "ok" : "warn"}`}>
                    Target RMS {compare.before_target_rms_db} → {compare.after_target_rms_db} dB
                  </span>
                )}
                {compare.before_mean_phase_abs_deg !== null && compare.after_mean_phase_abs_deg !== null && (
                  <span className="badge muted">
                    |Phase| {compare.before_mean_phase_abs_deg}° → {compare.after_mean_phase_abs_deg}°
                  </span>
                )}
                {compare.peak_shift_ms !== null && (
                  <span className="badge muted">
                    Peak Δ {compare.peak_shift_ms >= 0 ? "+" : ""}
                    {compare.peak_shift_ms} ms
                  </span>
                )}
              </div>
              <AcousticChart
                plot={null}
                mode="delta"
                freqsOverrideHz={compare.frequencies_hz}
                rawOverrideDb={compare.before_fr_db}
                predictedDb={compare.after_fr_db}
                targetDb={compare.target_db}
              />
            </div>
          )}

          <hr className="divider" />

          {summary && (
            <div className="grid-2">
              {summary.steps
                .filter((s) => s.step_id >= 2)
                .map((st) => (
                  <div key={st.step_id} className={`ch-row ${st.dirty ? "warn" : ""}`}>
                    <div>
                      <strong>
                        {String(st.step_id).padStart(2, "0")} · {st.title}
                      </strong>
                      <div className="muted mono" style={{ fontSize: "0.75rem" }}>
                        {st.trace_count} trace(s)
                      </div>
                    </div>
                    <div className="row" style={{ gap: "0.4rem" }}>
                      {st.dirty ? (
                        <span className="badge warn">Recheck</span>
                      ) : st.completed ? (
                        <span className="badge ok">Done</span>
                      ) : null}
                      <button className="btn sm" onClick={() => onJumpToStep(st.step_id)}>
                        Open
                      </button>
                    </div>
                  </div>
                ))}
            </div>
          )}

          {summary && summary.change_log.length > 0 && (
            <DetailFlap summary="Recent Change Log" badge={`${summary.change_log.length} entries`}>
              {summary.change_log.slice(0, 8).map((entry, idx) => (
                <div key={idx} className="muted" style={{ fontSize: "0.81rem", marginTop: "0.2rem" }}>
                  • {entry.summary}
                </div>
              ))}
            </DetailFlap>
          )}
        </div>
      )}

      {tab === "vault" && <PresetVaultPanel sessionId={session.session_id} />}
    </div>
  );

  return (
    <StepShell
      step={10}
      title="Verification, Iteration & Export Hub"
      subtitle="Verify full-car response, diagnose listening issues with guided troubleshooting, and export DSP presets."
      hideDefaultStepAccordion
      tags={[
        {
          label: "Ear-Swirl MMM · ALL SPEAKERS ON",
          tone: "ok",
          tooltip: "For Full-System Verification, unmute every speaker with all crossovers, delays, polarities, and PEQs active.",
        },
        {
          label: `Comfortably Loud · Target: ${session.selected_target_curve_id}`,
          tone: "info",
          tooltip:
            "Measure Full-System Verification at a comfortably loud listening volume (Steps 0 & 3 are the only max-clean-volume steps; UTT's 15 dB SNR check alerts you if too quiet).",
        },
      ]}
      guideContent={
        <ol style={{ margin: 0, paddingLeft: "1.2rem", display: "grid", gap: "0.25rem", fontSize: "0.84rem" }}>
          <li>
            <strong>Improve &amp; Iterate (Troubleshooting):</strong> Not happy with a specific aspect of the sound?
            Pick a symptom below to see likely causes and jump directly to the step to re-measure or refine.
          </li>
          <li>
            <strong>Verify &amp; Export (Comfortably Loud Volume):</strong> Unmute all speakers, run a final
            Verification MMM check at a comfortably loud listening volume (UTT&apos;s automatic 15 dB SNR check alerts if
            too quiet), review electrical headroom, manage your Preset Vault, and export REW / MiniDSP / Helix DSP files.
          </li>
        </ol>
      }
      extraAccordions={[
        {
          title: "2. Improve & Iterate (Troubleshooting)",
          badge: "Symptom Finder & Quick Jumps",
          defaultOpen: false,
          content: iterateContent,
        },
        {
          title: "3. Verify & Export",
          badge: tab === "vault" ? "Preset Vault" : "MMM, Headroom, Compare & Exports",
          defaultOpen: initialTab === "vault",
          content: verifyExportContent,
        },
      ]}
    />
  );
}
