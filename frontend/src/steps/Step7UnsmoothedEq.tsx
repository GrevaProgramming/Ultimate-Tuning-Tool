import { useState } from "react";
import { api, SolveEqResponse, TuningSession } from "../api/client";
import { AcousticChart } from "../components/AcousticChart";
import { ManualDspCard } from "../components/ManualDspCard";
import { MicDisciplineBanner } from "../components/MicDisciplineBanner";

interface Props {
  session: TuningSession;
  onSessionUpdate: (s: TuningSession) => void;
  onNext: () => void;
}

export function Step7UnsmoothedEq({ session, onSessionUpdate, onNext }: Props) {
  const [channelId, setChannelId] = useState(session.channels[0]?.id || "");
  const [maxBoost, setMaxBoost] = useState(session.max_boost_db || 3.0);
  const [result, setResult] = useState<SolveEqResponse | null>(null);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);

  const handleSolve = async () => {
    if (!channelId) return;
    setBusy(true);
    setErr(null);
    try {
      const res = await api.solveEq(session.session_id, {
        channel_id: channelId,
        target_curve_id: session.selected_target_curve_id,
        max_boost_db: maxBoost,
      });
      setResult(res);
      onSessionUpdate(res.session);
    } catch (ex) {
      setErr(ex instanceof Error ? ex.message : String(ex));
    } finally {
      setBusy(false);
    }
  };

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: "1rem" }}>
      <MicDisciplineBanner
        technique="Moving Mic Method (MMM)"
        instruction="The Unsmoothed-Aware EQ Engine inspects raw unsmoothed FR + phase to mask narrow cancellation nulls (so we never dump amp power into a null) and apply high-Q surgical cuts to narrow reflection spikes before broad shaping."
      />

      <div className="card">
        <div className="row" style={{ justifyContent: "space-between" }}>
          <div>
            <h2>Step 7: Unsmoothed-Aware EQ Engine</h2>
            <p className="muted">
              Target Curve: <code>{session.selected_target_curve_id}</code> | Safe Max-Boost Cap:{" "}
              <code>+{maxBoost.toFixed(1)} dB</code>
            </p>
          </div>
          <button className="btn" onClick={onNext}>
            Continue to Step 8 (Phase)
          </button>
        </div>

        <div className="row" style={{ marginTop: "0.75rem" }}>
          <label className="field">
            Channel to Optimize
            <select value={channelId} onChange={(e) => setChannelId(e.target.value)}>
              {session.channels.map((ch) => (
                <option key={ch.id} value={ch.id}>
                  {ch.label}
                </option>
              ))}
            </select>
          </label>

          <label className="field" style={{ minWidth: "220px" }}>
            Max Boost Ceiling (+{maxBoost.toFixed(1)} dB)
            <input
              type="range"
              min="0"
              max="6"
              step="0.5"
              value={maxBoost}
              onChange={(e) => setMaxBoost(Number(e.target.value))}
            />
          </label>

          <button className="btn primary" onClick={handleSolve} disabled={busy || !channelId}>
            {busy ? "Optimizing..." : "Run Unsmoothed-Aware EQ"}
          </button>
        </div>

        {err && (
          <div className="banner danger" style={{ marginTop: "0.75rem" }}>
            {err}
          </div>
        )}

        {result && (
          <div style={{ marginTop: "1rem", display: "flex", flexDirection: "column", gap: "0.75rem" }}>
            <AcousticChart
              plot={null}
              mode="fr"
              freqsOverrideHz={result.frequencies_hz}
              rawOverrideDb={result.raw_db}
              targetDb={result.target_db}
              predictedDb={result.predicted_db}
              nullMasks={result.null_masks}
              reflectionSpikes={result.reflection_spikes}
            />

            <div className="grid-2">
              <div className="card" style={{ background: "var(--bg-elevated)" }}>
                <h3>Masked Cancellation Nulls ({result.null_masks.length})</h3>
                {result.null_masks.length === 0 ? (
                  <p className="muted">No narrow acoustic cancellations detected.</p>
                ) : (
                  result.null_masks.map((n, i) => (
                    <div key={i} className="muted" style={{ fontSize: "0.84rem", marginTop: "0.25rem" }}>
                      <span className="badge warn">
                        {n.low_hz}–{n.high_hz} Hz
                      </span>{" "}
                      {n.reason}
                    </div>
                  ))
                )}
              </div>

              <div className="card" style={{ background: "var(--bg-elevated)" }}>
                <h3>Surgical Reflection Spikes ({result.reflection_spikes.length})</h3>
                {result.reflection_spikes.length === 0 ? (
                  <p className="muted">No sharp reflection peaks detected.</p>
                ) : (
                  result.reflection_spikes.map((s, i) => (
                    <div key={i} className="muted" style={{ fontSize: "0.84rem", marginTop: "0.25rem" }}>
                      <span className="badge ok">{s.freq_hz} Hz</span> {s.reason}
                    </div>
                  ))
                )}
              </div>
            </div>

            <ManualDspCard card={result.dsp_card} />
          </div>
        )}
      </div>
    </div>
  );
}
