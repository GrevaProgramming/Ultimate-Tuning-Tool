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
  const [maxBoost, setMaxBoost] = useState(session.max_boost_db || 4.5);
  const [higherAccuracy, setHigherAccuracy] = useState(false);
  const [resultsByCh, setResultsByCh] = useState<Record<string, SolveEqResponse>>({});
  const [batchSummary, setBatchSummary] = useState<{
    solved: number;
    skipped: number;
    limiting?: string | null;
    shiftDb: number;
  } | null>(null);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);

  const result = resultsByCh[channelId] || null;

  const handleSolveOne = async () => {
    if (!channelId) return;
    setBusy(true);
    setErr(null);
    setBatchSummary(null);
    try {
      const res = await api.solveEq(session.session_id, {
        channel_id: channelId,
        target_curve_id: session.selected_target_curve_id,
        max_boost_db: maxBoost,
        higher_accuracy: higherAccuracy,
        use_weakest_speaker_leveling: true,
      });
      setResultsByCh((prev) => ({ ...prev, [channelId]: res }));
      onSessionUpdate(res.session);
    } catch (ex) {
      setErr(ex instanceof Error ? ex.message : String(ex));
    } finally {
      setBusy(false);
    }
  };

  const handleSolveAll = async () => {
    setBusy(true);
    setErr(null);
    try {
      const res = await api.solveAllEq(session.session_id, {
        target_curve_id: session.selected_target_curve_id,
        max_boost_db: maxBoost,
        higher_accuracy: higherAccuracy,
        use_weakest_speaker_leveling: true,
      });
      const nextMap: Record<string, SolveEqResponse> = { ...resultsByCh };
      for (const item of res.results) {
        nextMap[item.channel_id] = item;
      }
      setResultsByCh(nextMap);
      if (res.solved_channel_ids.length > 0 && !nextMap[channelId]) {
        setChannelId(res.solved_channel_ids[0]);
      }
      setBatchSummary({
        solved: res.solved_channel_ids.length,
        skipped: res.skipped_channel_ids.length,
        limiting: res.limiting_channel_label,
        shiftDb: res.target_shift_db,
      });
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
        volumeLockReminder
        volumeHint="Moderate-to-Loud Comfortable Volume | Low-End Boosts Auto-Restrained (<60 Hz ≤ 1.5 dB)"
        instruction="The Unsmoothed-Aware EQ Engine masks narrow acoustic cancellation nulls (do not boost) and applies high-Q surgical cuts to sharp reflection peaks before broad shaping. System target level automatically aligns down to your weakest speaker to save amp headroom."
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
          <div className="row" style={{ gap: "0.5rem" }}>
            <a className="btn" href={api.getAllPeqZipUrl(session.session_id)} download>
              Export All REW PEQ (.zip)
            </a>
            <button className="btn" onClick={onNext}>
              Continue to Step 8 (Phase)
            </button>
          </div>
        </div>

        <div className="row" style={{ marginTop: "0.75rem", flexWrap: "wrap", gap: "0.65rem" }}>
          <label className="field">
            Channel to Inspect / Solve
            <select value={channelId} onChange={(e) => setChannelId(e.target.value)}>
              {session.channels.map((ch) => (
                <option key={ch.id} value={ch.id}>
                  {ch.label} {resultsByCh[ch.id] ? "✓" : ""}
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

          <label style={{ display: "inline-flex", alignItems: "center", gap: "0.4rem", fontSize: "0.84rem", cursor: "pointer" }}>
            <input
              type="checkbox"
              checked={higherAccuracy}
              onChange={(e) => setHigherAccuracy(e.target.checked)}
            />
            Higher Accuracy (2-Measurement Power Average)
          </label>

          <button className="btn" onClick={handleSolveOne} disabled={busy || !channelId}>
            {busy ? "Optimizing..." : "Solve Selected Channel"}
          </button>
          <button className="btn primary" onClick={handleSolveAll} disabled={busy}>
            {busy ? "Solving All..." : "Solve All Measured Channels"}
          </button>
        </div>

        {err && (
          <div className="banner danger" style={{ marginTop: "0.75rem" }}>
            {err}
          </div>
        )}

        {batchSummary && (
          <div className="banner ok" style={{ marginTop: "0.75rem" }}>
            Solved EQ for <strong>{batchSummary.solved}</strong> channel(s)
            {batchSummary.skipped > 0 ? ` (${batchSummary.skipped} unmeasured channel(s) skipped)` : ""}
            {batchSummary.limiting
              ? ` — Target anchored to weakest speaker '${batchSummary.limiting}' (-${batchSummary.shiftDb.toFixed(1)} dB shift).`
              : "."}
          </div>
        )}

        {result && (
          <div style={{ marginTop: "1rem", display: "flex", flexDirection: "column", gap: "0.75rem" }}>
            <div className="row" style={{ gap: "0.5rem", justifyContent: "space-between" }}>
              <div className="row" style={{ gap: "0.5rem" }}>
                <span className="badge ok">
                  {result.traces_averaged >= 2
                    ? `Higher Accuracy (${result.traces_averaged}-Trace Power Avg)`
                    : "Single MMM Trace"}
                </span>
                {result.limiting_channel_label && (
                  <span className="badge info">
                    System Target Anchored to Weakest Speaker: {result.limiting_channel_label} (
                    -{result.target_shift_db.toFixed(1)} dB shift)
                  </span>
                )}
                {result.low_end_capped && (
                  <span className="badge muted">Low-End Boost Cap Active (&lt;60 Hz ≤ 1.5 dB)</span>
                )}
              </div>
              <div className="row" style={{ gap: "0.45rem" }}>
                <a className="btn" href={api.getChannelPeqUrl(session.session_id, result.channel_id)} download>
                  REW PEQ (.txt)
                </a>
                <a className="btn" href={api.getMiniDspBiquadUrl(session.session_id, result.channel_id)} download>
                  MiniDSP Biquads (96k)
                </a>
                <a className="btn" href={api.getHelixAfpxUrl(session.session_id, result.channel_id)} download>
                  Helix (.afpx)
                </a>
              </div>
            </div>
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
