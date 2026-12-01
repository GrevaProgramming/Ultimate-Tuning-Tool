import { useEffect, useState } from "react";
import {
  api,
  CompareTracesResponse,
  FullSystemVerifyResponse,
  IterationSummaryResponse,
  SolveApfResponse,
  SystemHeadroomPlan,
  TuningSession,
} from "../api/client";
import { AcousticChart } from "../components/AcousticChart";
import { DetailFlap } from "../components/Disclosure";
import { HeadroomBar } from "../components/HeadroomBar";
import { ManualDspCard } from "../components/ManualDspCard";
import { PresetVaultPanel } from "../components/PresetVaultPanel";
import { StepShell } from "../components/StepShell";

interface Props {
  session: TuningSession;
  useMock: boolean;
  initialTab?: HubTab;
  onSessionUpdate: (s: TuningSession) => void;
  onJumpToStep: (step: number) => void;
}

type HubTab = "verify" | "overrides" | "compare" | "apf" | "vault";

export function Step9IterationHub({ session, useMock, initialTab, onSessionUpdate, onJumpToStep }: Props) {
  const [tab, setTab] = useState<HubTab>(initialTab || "verify");

  useEffect(() => {
    if (initialTab) setTab(initialTab);
  }, [initialTab]);

  const [summary, setSummary] = useState<IterationSummaryResponse | null>(null);
  const [beforeId, setBeforeId] = useState<string>("");
  const [afterId, setAfterId] = useState<string>("");
  const [compare, setCompare] = useState<CompareTracesResponse | null>(null);
  const [apfPair, setApfPair] = useState<string>("");
  const [apfRes, setApfRes] = useState<SolveApfResponse | null>(null);
  const [verifyRes, setVerifyRes] = useState<FullSystemVerifyResponse | null>(null);
  const [headroom, setHeadroom] = useState<SystemHeadroomPlan | null>(null);
  const [tuningSheet, setTuningSheet] = useState<{ filename: string; content: string } | null>(null);
  const [dspEdits, setDspEdits] = useState<
    Record<string, { hpf: string; lpf: string; delay: string; gain: string; inverted: boolean }>
  >({});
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
    const init: Record<string, { hpf: string; lpf: string; delay: string; gain: string; inverted: boolean }> = {};
    for (const ch of session.channels) {
      init[ch.id] = {
        hpf: ch.dsp_state.hpf_hz != null ? String(ch.dsp_state.hpf_hz) : "",
        lpf: ch.dsp_state.lpf_hz != null ? String(ch.dsp_state.lpf_hz) : "",
        delay: ch.dsp_state.delay_ms.toFixed(2),
        gain: ch.dsp_state.gain_db.toFixed(1),
        inverted: ch.dsp_state.inverted,
      };
    }
    setDspEdits(init);
    loadSummary().catch(() => {});
    api.getHeadroom(session.session_id).then(setHeadroom).catch(() => {});
  }, [session.session_id, session.channels, session.dirty_steps.length, session.completed_steps.length]);

  const handleVerifyFullSystem = async () => {
    setErr(null);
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
      setErr(ex instanceof Error ? ex.message : String(ex));
    } finally {
      setBusy(false);
    }
  };

  const handleSaveDspOverride = async (channelId: string) => {
    const ed = dspEdits[channelId];
    if (!ed) return;
    setErr(null);
    try {
      const updated = await api.overrideChannelDsp(session.session_id, channelId, {
        hpf_hz: ed.hpf.trim() ? Number(ed.hpf) : null,
        lpf_hz: ed.lpf.trim() ? Number(ed.lpf) : null,
        clear_lpf: !ed.lpf.trim(),
        delay_ms: Number(ed.delay || 0),
        gain_db: Number(ed.gain || 0),
        inverted: ed.inverted,
      });
      onSessionUpdate(updated);
      setSavedOverrideId(channelId);
      window.setTimeout(() => setSavedOverrideId((cur) => (cur === channelId ? null : cur)), 2000);
    } catch (ex) {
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

  const handleSolveApf = async () => {
    setErr(null);
    setBusy(true);
    try {
      const res = await api.solveApf(session.session_id, apfPair || undefined);
      setApfRes(res);
      onSessionUpdate(res.session);
      await loadSummary();
    } catch (ex) {
      setErr(ex instanceof Error ? ex.message : String(ex));
    } finally {
      setBusy(false);
    }
  };

  const stereoPairs = [...new Set(session.channels.filter((c) => c.side === "left").map((c) => c.pair_key))];

  return (
    <StepShell
      step={9}
      title="Verification & Export Hub"
      subtitle="Run a combined full-car MMM check, export your DSP presets, or jump back to refine any step."
      stepTitle="Verify, Export & Vault"
      defaultStepOpen={tab === "vault"}
      headerRight={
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
            Compare
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={tab === "apf"}
            className={`utt-tab ${tab === "apf" ? "active" : ""}`}
            onClick={() => setTab("apf")}
          >
            APF
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={tab === "vault"}
            className={`utt-tab ${tab === "vault" ? "active" : ""}`}
            onClick={() => setTab("vault")}
          >
            ★ Vault
          </button>
        </div>
      }
      tags={[
        {
          label: "Ear-Swirl MMM · ALL SPEAKERS ON",
          tone: "ok",
          tooltip: "For Full-System Verification, unmute every speaker with all crossovers, delays, polarities, and PEQs active.",
        },
        {
          label: `Target: ${session.selected_target_curve_id}`,
          tone: "info",
          tooltip: "Full-system verification compares combined cabin response against your chosen house target curve.",
        },
      ]}
      guideContent={
        <ol style={{ margin: 0, paddingLeft: "1.2rem", display: "grid", gap: "0.25rem", fontSize: "0.84rem" }}>
          <li>
            <strong>Verify Full Car:</strong> Confirm all crossovers, delays, polarities, and PEQs are loaded, unmute
            every speaker, and run the Ear-Swirl Verification MMM.
          </li>
          <li>
            <strong>Export &amp; Vault:</strong> Download your DSP presets (REW PEQ <code>.txt</code>, MiniDSP biquads,
            Helix <code>.afpx</code>, or full <code>.utm.zip</code> session backup) and manage saved hardware DSP
            presets in the Vault.
          </li>
        </ol>
      }
    >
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
              {verifyRes.snr_check?.warning && <div className="banner warn">{verifyRes.snr_check.warning}</div>}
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
                REW PEQ (.txt), MiniDSP (48k/96k), Helix (.afpx), &amp; full-car tuning sheet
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

      {tab === "apf" && (
        <div style={{ display: "flex", flexDirection: "column", gap: "0.75rem" }}>
          <p className="muted" style={{ margin: 0 }}>
            Optional advanced pass for DSPs supporting All-Pass Filters (1st/2nd order) to tighten localized L/R phase
            mismatches that delay alone cannot solve.
          </p>

          <div className="row">
            <select aria-label="APF stereo pair" value={apfPair} onChange={(e) => setApfPair(e.target.value)}>
              <option value="">All Stereo Pairs</option>
              {stereoPairs.map((pk) => (
                <option key={pk} value={pk}>
                  {pk}
                </option>
              ))}
            </select>
            <button className="btn primary" onClick={handleSolveApf} disabled={busy}>
              Optimize All-Pass Filters
            </button>
          </div>

          {apfRes && (
            <div style={{ display: "flex", flexDirection: "column", gap: "0.75rem" }}>
              {apfRes.recommendations.map((r) => (
                <div key={r.pair_key} className="card sub">
                  <div className="row" style={{ justifyContent: "space-between", marginBottom: "0.45rem" }}>
                    <strong>
                      {r.pair_key} → {r.target_channel_id}
                    </strong>
                    <span className="badge ok">
                      RMS {r.rms_phase_error_before_deg}° → {r.rms_phase_error_after_deg}°
                    </span>
                  </div>
                  <p className="muted" style={{ margin: "0 0 0.55rem", fontSize: "0.82rem" }}>
                    {r.guidance}
                  </p>
                  <AcousticChart
                    plot={null}
                    mode="delta"
                    freqsOverrideHz={r.frequencies_hz}
                    phaseDeltaBefore={r.phase_diff_before_deg}
                    phaseDeltaAfter={r.phase_diff_after_deg}
                  />
                </div>
              ))}
              <ManualDspCard card={apfRes.dsp_card} />
            </div>
          )}
        </div>
      )}

      {tab === "vault" && <PresetVaultPanel sessionId={session.session_id} />}
    </StepShell>
  );
}
