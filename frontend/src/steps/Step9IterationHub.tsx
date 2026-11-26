import { useEffect, useState } from "react";
import {
  api,
  CompareTracesResponse,
  FullSystemVerifyResponse,
  IterationSummaryResponse,
  SolveApfResponse,
  TuningSession,
} from "../api/client";
import { AcousticChart } from "../components/AcousticChart";
import { ManualDspCard } from "../components/ManualDspCard";
import { MicDisciplineBanner } from "../components/MicDisciplineBanner";

interface Props {
  session: TuningSession;
  useMock: boolean;
  onSessionUpdate: (s: TuningSession) => void;
  onJumpToStep: (step: number) => void;
}

export function Step9IterationHub({ session, useMock, onSessionUpdate, onJumpToStep }: Props) {
  const [summary, setSummary] = useState<IterationSummaryResponse | null>(null);
  const [beforeId, setBeforeId] = useState<string>("");
  const [afterId, setAfterId] = useState<string>("");
  const [compare, setCompare] = useState<CompareTracesResponse | null>(null);
  const [apfPair, setApfPair] = useState<string>("");
  const [apfRes, setApfRes] = useState<SolveApfResponse | null>(null);
  const [verifyRes, setVerifyRes] = useState<FullSystemVerifyResponse | null>(null);
  const [tuningSheet, setTuningSheet] = useState<{ filename: string; content: string } | null>(null);
  const [dspEdits, setDspEdits] = useState<
    Record<string, { hpf: string; lpf: string; delay: string; gain: string; inverted: boolean }>
  >({});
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
    } catch (ex) {
      setErr(ex instanceof Error ? ex.message : String(ex));
    }
  };

  const handleLoadTuningSheet = async () => {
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
    <div style={{ display: "flex", flexDirection: "column", gap: "1rem" }}>
      <div className="card">
        <div className="row" style={{ justifyContent: "space-between" }}>
          <div>
            <h2>Final Full-System Verification MMM (All Speakers Unmuted)</h2>
            <p className="muted">
              Unmute ALL speakers and run a combined Moving Mic Method capture around your head &amp; ears to verify
              your completed tune against <code>{session.selected_target_curve_id}</code>.
            </p>
          </div>
          <button className="btn primary" onClick={handleVerifyFullSystem} disabled={busy}>
            {busy ? "Capturing Full Car..." : "Run Full-System Verification MMM"}
          </button>
        </div>

        <div style={{ marginTop: "0.75rem" }}>
          <MicDisciplineBanner
            technique="Moving Mic Method (MMM)"
            muteOthers={false}
            volumeLockReminder
            volumeHint="ALL SPEAKERS UNMUTED | Moderate-to-Loud Volume (~30 avg)"
            instruction="Verify crossovers, delays, polarities, and PEQ bands are loaded in your DSP, unmute every speaker, and slowly swirl the mic around the listening zone."
          />
        </div>

        {verifyRes && (
          <div style={{ marginTop: "0.85rem", display: "flex", flexDirection: "column", gap: "0.65rem" }}>
            <div className="row" style={{ gap: "0.5rem" }}>
              <span className={`badge ${verifyRes.passed ? "ok" : "warn"}`}>
                {verifyRes.passed ? "VERIFIED PASS" : "Needs Attention"} — Target RMS Error:{" "}
                {verifyRes.target_rms_db.toFixed(2)} dB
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
      </div>

      <div className="card">
        <div className="row" style={{ justifyContent: "space-between" }}>
          <div>
            <h2>Export DSP Presets (.txt / MiniDSP / Helix .afpx / .zip) &amp; Tuning Sheet</h2>
            <p className="muted">
              Download an all-in-one bundle containing REW Generic PEQ `.txt`, MiniDSP 48k/96k biquads, Helix `.afpx`
              channel presets, and your printable Full-Car Tuning Sheet.
            </p>
          </div>
          <div className="row" style={{ gap: "0.5rem" }}>
            <a className="btn primary" href={api.getAllPeqZipUrl(session.session_id)} download>
              Download All DSP Formats (.zip)
            </a>
            <a className="btn" href={api.getSessionBackupUrl(session.session_id)} download>
              Backup Project (.utt.zip)
            </a>
            <button className="btn" onClick={handleLoadTuningSheet}>
              View Tuning Sheet
            </button>
            {tuningSheet && (
              <>
                <button className="btn" onClick={() => navigator.clipboard?.writeText(tuningSheet.content)}>
                  Copy Sheet
                </button>
                <button className="btn" onClick={() => window.print()}>
                  Print Sheet
                </button>
              </>
            )}
          </div>
        </div>
        {tuningSheet && (
          <pre
            style={{
              marginTop: "0.75rem",
              padding: "0.85rem",
              background: "var(--bg-elevated)",
              borderRadius: "8px",
              overflowX: "auto",
              fontSize: "0.78rem",
              lineHeight: 1.45,
            }}
          >
            {tuningSheet.content}
          </pre>
        )}
      </div>

      <div className="card">
        <h2>Actual Entered DSP Values (Manual Override)</h2>
        <p className="muted">
          If your DSP steps to slightly different frequencies or delays (e.g. 80 Hz instead of 78 Hz), enter the actual
          hardware values below so downstream Steps 6–9 stay accurate.
        </p>
        <div style={{ display: "flex", flexDirection: "column", gap: "0.5rem", marginTop: "0.75rem" }}>
          {session.channels.map((ch) => {
            const ed = dspEdits[ch.id] || {
              hpf: "",
              lpf: "",
              delay: "0.00",
              gain: "0.0",
              inverted: false,
            };
            return (
              <div
                key={ch.id}
                className="row"
                style={{
                  justifyContent: "space-between",
                  padding: "0.55rem 0.75rem",
                  background: "var(--bg-elevated)",
                  borderRadius: "8px",
                  border: "1px solid var(--border)",
                  gap: "0.5rem",
                  flexWrap: "wrap",
                }}
              >
                <strong style={{ minWidth: "155px" }}>{ch.label}</strong>
                <label className="field" style={{ flexDirection: "row", alignItems: "center", gap: "0.3rem" }}>
                  HPF
                  <input
                    type="number"
                    step="1"
                    value={ed.hpf}
                    placeholder="OFF"
                    onChange={(e) => setDspEdits({ ...dspEdits, [ch.id]: { ...ed, hpf: e.target.value } })}
                    style={{ width: "74px" }}
                  />
                </label>
                <label className="field" style={{ flexDirection: "row", alignItems: "center", gap: "0.3rem" }}>
                  LPF
                  <input
                    type="number"
                    step="1"
                    value={ed.lpf}
                    placeholder="OFF"
                    onChange={(e) => setDspEdits({ ...dspEdits, [ch.id]: { ...ed, lpf: e.target.value } })}
                    style={{ width: "74px" }}
                  />
                </label>
                <label className="field" style={{ flexDirection: "row", alignItems: "center", gap: "0.3rem" }}>
                  Delay ms
                  <input
                    type="number"
                    step="0.02"
                    value={ed.delay}
                    onChange={(e) => setDspEdits({ ...dspEdits, [ch.id]: { ...ed, delay: e.target.value } })}
                    style={{ width: "74px" }}
                  />
                </label>
                <label className="field" style={{ flexDirection: "row", alignItems: "center", gap: "0.3rem" }}>
                  Gain dB
                  <input
                    type="number"
                    step="0.5"
                    value={ed.gain}
                    onChange={(e) => setDspEdits({ ...dspEdits, [ch.id]: { ...ed, gain: e.target.value } })}
                    style={{ width: "68px" }}
                  />
                </label>
                <label style={{ display: "inline-flex", alignItems: "center", gap: "0.3rem", fontSize: "0.82rem" }}>
                  <input
                    type="checkbox"
                    checked={ed.inverted}
                    onChange={(e) => setDspEdits({ ...dspEdits, [ch.id]: { ...ed, inverted: e.target.checked } })}
                  />
                  Invert
                </label>
                <button className="btn" onClick={() => handleSaveDspOverride(ch.id)}>
                  Save
                </button>
              </div>
            );
          })}
        </div>
      </div>

      <div className="card">
        <h2>Step 9: Iteration Hub &amp; Dependency Dashboard</h2>
        <p className="muted">
          Car audio tuning is iterative. Jump into any stage to run Pass N+1 without losing history. Any downstream
          stage affected by an upstream edit is flagged automatically.
        </p>

        {summary && (
          <div className="grid-2" style={{ marginTop: "0.85rem" }}>
            {summary.steps
              .filter((s) => s.step_id >= 2)
              .map((st) => (
                <div
                  key={st.step_id}
                  className="row"
                  style={{
                    justifyContent: "space-between",
                    padding: "0.65rem 0.85rem",
                    borderRadius: "8px",
                    background: "var(--bg-elevated)",
                    border: `1px solid ${st.dirty ? "var(--warn)" : "var(--border)"}`,
                  }}
                >
                  <div>
                    <strong>
                      Step {st.step_id}: {st.title}
                    </strong>
                    <div className="muted" style={{ fontSize: "0.8rem" }}>
                      {st.trace_count} captured trace(s)
                    </div>
                  </div>
                  <div className="row">
                    {st.dirty ? (
                      <span className="badge warn">Needs Re-check</span>
                    ) : st.completed ? (
                      <span className="badge ok">Verified</span>
                    ) : (
                      <span className="badge muted">Pending</span>
                    )}
                    <button className="btn" onClick={() => onJumpToStep(st.step_id)}>
                      Refine
                    </button>
                  </div>
                </div>
              ))}
          </div>
        )}

        {summary && summary.change_log.length > 0 && (
          <div className="card" style={{ background: "var(--bg-elevated)", marginTop: "0.85rem" }}>
            <h3>Recent Change &amp; Dependency Log</h3>
            {summary.change_log.slice(0, 6).map((entry, idx) => (
              <div key={idx} className="muted" style={{ fontSize: "0.83rem", marginTop: "0.2rem" }}>
                • {entry.summary}
              </div>
            ))}
          </div>
        )}
      </div>

      <div className="card">
        <h2>Before vs. After Delta Comparison</h2>
        <p className="muted">
          Compare any two saved passes (e.g., Raw Pass 1 vs. MMM Pass 2, or Impulse TA Pass 1 vs. Pass 2).
        </p>

        <div className="row" style={{ marginTop: "0.75rem" }}>
          <label className="field" style={{ flex: "1 1 220px" }}>
            Before Trace
            <select value={beforeId} onChange={(e) => setBeforeId(e.target.value)}>
              {summary?.traces.map((t) => (
                <option key={t.trace_id} value={t.trace_id}>
                  {t.label}
                </option>
              ))}
            </select>
          </label>
          <label className="field" style={{ flex: "1 1 220px" }}>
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
            Compare Delta
          </button>
        </div>

        {err && (
          <div className="banner danger" style={{ marginTop: "0.75rem" }}>
            {err}
          </div>
        )}

        {compare && (
          <div style={{ marginTop: "0.85rem", display: "flex", flexDirection: "column", gap: "0.65rem" }}>
            <div className="row">
              {compare.target_rms_improvement_db !== null && (
                <span className={`badge ${compare.target_rms_improvement_db >= 0 ? "ok" : "warn"}`}>
                  Target Error RMS: {compare.before_target_rms_db} dB → {compare.after_target_rms_db} dB (
                  {compare.target_rms_improvement_db >= 0 ? "-" : "+"}
                  {Math.abs(compare.target_rms_improvement_db).toFixed(2)} dB)
                </span>
              )}
              {compare.before_mean_phase_abs_deg !== null && compare.after_mean_phase_abs_deg !== null && (
                <span className="badge muted">
                  Mean |Phase|: {compare.before_mean_phase_abs_deg}° → {compare.after_mean_phase_abs_deg}°
                </span>
              )}
              {compare.peak_shift_ms !== null && (
                <span className="badge muted">
                  Impulse Peak: {compare.before_peak_ms} ms → {compare.after_peak_ms} ms (Δ{" "}
                  {compare.peak_shift_ms >= 0 ? "+" : ""}
                  {compare.peak_shift_ms} ms)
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
      </div>

      <div className="card">
        <div className="row" style={{ justifyContent: "space-between" }}>
          <div>
            <h2>
              Optional Advanced Pass: All-Pass Filter (APF) Optimizer{" "}
              <span className="badge warn">Advanced / Optional</span>
            </h2>
            <p className="muted">
              Strips linear time-delay phase slope first, then computes <code>Phase L - Phase R</code> post-EQ to solve
              1st- or 2nd-order APF frequency &amp; Q for localized phase mismatches that delay alone cannot fix. Basic
              DSPs may not support APFs.
            </p>
          </div>
        </div>

        <div className="row" style={{ marginTop: "0.75rem" }}>
          <label className="field">
            Stereo Pair
            <select value={apfPair} onChange={(e) => setApfPair(e.target.value)}>
              <option value="">All Stereo Pairs</option>
              {stereoPairs.map((pk) => (
                <option key={pk} value={pk}>
                  {pk}
                </option>
              ))}
            </select>
          </label>
          <button className="btn primary" onClick={handleSolveApf} disabled={busy}>
            Optimize L/R All-Pass Filters
          </button>
        </div>

        {apfRes && (
          <div style={{ marginTop: "0.85rem", display: "flex", flexDirection: "column", gap: "0.75rem" }}>
            {apfRes.recommendations.map((r) => (
              <div key={r.pair_key} className="card" style={{ background: "var(--bg-elevated)" }}>
                <div className="row" style={{ justifyContent: "space-between" }}>
                  <strong>
                    {r.pair_key} → {r.target_channel_id}
                  </strong>
                  <span className="badge ok">
                    RMS Phase Error: {r.rms_phase_error_before_deg}° → {r.rms_phase_error_after_deg}° | Delay Stripped:{" "}
                    {r.linear_delay_stripped_ms.toFixed(2)} ms
                  </span>
                </div>
                <p className="muted" style={{ marginTop: "0.35rem" }}>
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
    </div>
  );
}
