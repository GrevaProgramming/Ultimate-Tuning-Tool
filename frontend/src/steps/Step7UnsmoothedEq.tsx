import { useEffect, useState } from "react";
import { api, SolveEqResponse, SystemHeadroomPlan, TuningSession } from "../api/client";
import { AcousticChart } from "../components/AcousticChart";
import { DetailFlap, InfoTip, StepHeader } from "../components/Disclosure";
import { HeadroomBar } from "../components/HeadroomBar";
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
  const [headroom, setHeadroom] = useState<SystemHeadroomPlan | null>(null);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);

  useEffect(() => {
    api
      .getHeadroom(session.session_id)
      .then(setHeadroom)
      .catch(() => {});
  }, [session.session_id]);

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
      if (res.headroom) setHeadroom(res.headroom);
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
      if (res.headroom) setHeadroom(res.headroom);
      onSessionUpdate(res.session);
    } catch (ex) {
      setErr(ex instanceof Error ? ex.message : String(ex));
    } finally {
      setBusy(false);
    }
  };

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: "0.85rem" }}>
      <MicDisciplineBanner
        technique="Moving Mic Method (MMM)"
        volumeLockReminder
        volumeHint={`Target: ${session.selected_target_curve_id} · <60 Hz Boost ≤ 1.5 dB`}
        instruction="The Unsmoothed-Aware EQ Engine masks narrow acoustic cancellation nulls (never boosted), cuts sharp reflection spikes first, and anchors target levels down to your weakest speaker."
      />

      <div className="card" style={{ display: "flex", flexDirection: "column", gap: "0.85rem" }}>
        <StepHeader
          step={7}
          title="Unsmoothed-Aware EQ Engine"
          action="Solve EQ for all measured channels, then inspect results or export presets."
          tip="Click Solve All Measured Channels first so weakest-speaker leveling calibrates every driver together."
          right={
            <button className="btn primary" onClick={handleSolveAll} disabled={busy}>
              {busy ? "Solving All..." : "Solve All Measured Channels"}
            </button>
          }
        />

        <div className="ch-row">
          <div className="row" style={{ gap: "0.5rem" }}>
            <label className="row" style={{ gap: "0.45rem", fontSize: "0.83rem", color: "var(--text-muted)" }}>
              <span>Inspect Channel</span>
              <select value={channelId} onChange={(e) => setChannelId(e.target.value)}>
                {session.channels.map((ch) => (
                  <option key={ch.id} value={ch.id}>
                    {ch.label} {resultsByCh[ch.id] ? "✓" : ""}
                  </option>
                ))}
              </select>
            </label>
            <button className="btn sm" onClick={handleSolveOne} disabled={busy || !channelId}>
              Solve Selected
            </button>
          </div>

          <div className="row" style={{ gap: "0.4rem" }}>
            <a className="btn sm" href={api.getAllPeqZipUrl(session.session_id)} download>
              All Formats (.zip)
            </a>
            {result && (
              <>
                <a className="btn sm" href={api.getChannelPeqUrl(session.session_id, result.channel_id)} download>
                  REW .txt
                </a>
                <a className="btn sm" href={api.getMiniDspBiquadUrl(session.session_id, result.channel_id)} download>
                  MiniDSP 96k
                </a>
                <a className="btn sm" href={api.getHelixAfpxUrl(session.session_id, result.channel_id)} download>
                  Helix .afpx
                </a>
              </>
            )}
          </div>
        </div>

        <DetailFlap
          summary="EQ Options"
          badge={`+${maxBoost.toFixed(1)} dB · ${higherAccuracy ? "2-Trace Avg" : "Single Trace"}`}
        >
          <div className="row" style={{ gap: "1.25rem" }}>
            <label className="field" style={{ minWidth: "220px" }}>
              <span className="row" style={{ gap: "0.35rem" }}>
                <span>Max Boost Ceiling (+{maxBoost.toFixed(1)} dB)</span>
                <InfoTip
                  label="Boost ceiling rule"
                  text="Lower values preserve amplifier headroom and keep filters focused on cutting resonant peaks."
                />
              </span>
              <input
                type="range"
                min="0"
                max="6"
                step="0.5"
                value={maxBoost}
                onChange={(e) => setMaxBoost(Number(e.target.value))}
              />
            </label>

            <label className="row" style={{ fontSize: "0.84rem", cursor: "pointer" }}>
              <input
                type="checkbox"
                checked={higherAccuracy}
                onChange={(e) => setHigherAccuracy(e.target.checked)}
              />
              <span>Higher Accuracy (2-Measurement Power Average)</span>
            </label>
          </div>
        </DetailFlap>

        {err && <div className="banner danger">{err}</div>}

        {batchSummary && (
          <div className="banner ok">
            Solved EQ for <strong>{batchSummary.solved}</strong> channel(s)
            {batchSummary.skipped > 0 ? ` (${batchSummary.skipped} unmeasured skipped)` : ""}
            {batchSummary.limiting
              ? ` — Target anchored to weakest speaker (${batchSummary.limiting}, -${batchSummary.shiftDb.toFixed(1)} dB).`
              : "."}
          </div>
        )}

        <HeadroomBar
          sessionId={session.session_id}
          headroom={headroom}
          onHeadroomUpdate={setHeadroom}
          onSessionUpdate={onSessionUpdate}
        />

        {result && (
          <div style={{ display: "flex", flexDirection: "column", gap: "0.75rem" }}>
            <div className="row" style={{ gap: "0.45rem" }}>
              <span className="badge ok">
                {result.traces_averaged >= 2 ? `${result.traces_averaged}-Trace Power Avg` : "Single MMM Trace"}
              </span>
              {result.limiting_channel_label && (
                <span className="badge info">
                  Weakest Anchor: {result.limiting_channel_label} (-{result.target_shift_db.toFixed(1)} dB)
                </span>
              )}
              {result.low_end_capped && <span className="badge muted">&lt;60 Hz ≤ 1.5 dB</span>}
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

            <DetailFlap
              summary="Detected Nulls & Reflection Spikes"
              badge={`${result.null_masks.length} nulls · ${result.reflection_spikes.length} spikes`}
            >
              <div className="grid-2">
                <div>
                  <h3>Masked Cancellation Nulls ({result.null_masks.length})</h3>
                  {result.null_masks.length === 0 ? (
                    <p className="muted">None detected.</p>
                  ) : (
                    result.null_masks.map((n, i) => (
                      <div key={i} className="muted" style={{ fontSize: "0.82rem", marginTop: "0.25rem" }}>
                        <span className="badge warn">
                          {n.low_hz}–{n.high_hz} Hz
                        </span>{" "}
                        {n.reason}
                      </div>
                    ))
                  )}
                </div>
                <div>
                  <h3>Surgical Reflection Spikes ({result.reflection_spikes.length})</h3>
                  {result.reflection_spikes.length === 0 ? (
                    <p className="muted">None detected.</p>
                  ) : (
                    result.reflection_spikes.map((s, i) => (
                      <div key={i} className="muted" style={{ fontSize: "0.82rem", marginTop: "0.25rem" }}>
                        <span className="badge ok">{s.freq_hz} Hz</span> {s.reason}
                      </div>
                    ))
                  )}
                </div>
              </div>
            </DetailFlap>

            <ManualDspCard card={result.dsp_card} />
          </div>
        )}

        <div className="step-footer">
          <button className="btn primary" onClick={onNext}>
            Continue to Step 8 →
          </button>
        </div>
      </div>
    </div>
  );
}
