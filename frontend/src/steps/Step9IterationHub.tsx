import { useEffect, useState } from "react";
import {
  api,
  CompareTracesResponse,
  IterationSummaryResponse,
  SolveApfResponse,
  TuningSession,
} from "../api/client";
import { AcousticChart } from "../components/AcousticChart";
import { ManualDspCard } from "../components/ManualDspCard";

interface Props {
  session: TuningSession;
  onSessionUpdate: (s: TuningSession) => void;
  onJumpToStep: (step: number) => void;
}

export function Step9IterationHub({ session, onSessionUpdate, onJumpToStep }: Props) {
  const [summary, setSummary] = useState<IterationSummaryResponse | null>(null);
  const [beforeId, setBeforeId] = useState<string>("");
  const [afterId, setAfterId] = useState<string>("");
  const [compare, setCompare] = useState<CompareTracesResponse | null>(null);
  const [apfPair, setApfPair] = useState<string>("");
  const [apfRes, setApfRes] = useState<SolveApfResponse | null>(null);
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
    loadSummary().catch(() => {});
  }, [session.session_id, session.dirty_steps.length, session.completed_steps.length]);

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
