import { useEffect, useState } from "react";
import {
  api,
  ChannelConfig,
  SnrCheckResult,
  SolvePhaseResponse,
  TracePlotData,
  TraceRecord,
  TuningSession,
} from "../api/client";
import { AcousticChart } from "../components/AcousticChart";
import { ManualDspCard } from "../components/ManualDspCard";
import { MicDisciplineBanner } from "../components/MicDisciplineBanner";

interface Props {
  session: TuningSession;
  useMock: boolean;
  onSessionUpdate: (s: TuningSession) => void;
}

export function Step8PhaseAlignment({ session, useMock, onSessionUpdate }: Props) {
  const [traces, setTraces] = useState<TraceRecord[]>([]);
  const [measuringId, setMeasuringId] = useState<string | null>(null);
  const [selectedPlot, setSelectedPlot] = useState<TracePlotData | null>(null);
  const defaultTimingRef =
    session.timing_ref_channel_id ||
    session.channels.find((c) => c.side === "right" && c.driver_type === "tweeter")?.id ||
    session.channels.find((c) => c.driver_type === "tweeter")?.id ||
    "loopback";
  const [timingRefId, setTimingRefId] = useState<string>(defaultTimingRef);
  const [snrResult, setSnrResult] = useState<SnrCheckResult | null>(null);
  const [phaseReport, setPhaseReport] = useState<SolvePhaseResponse | null>(null);
  const [err, setErr] = useState<string | null>(null);

  const timingRefLabel =
    timingRefId === "loopback"
      ? "Loopback"
      : session.channels.find((c) => c.id === timingRefId)?.label || timingRefId;

  const handleTimingRefChange = async (nextId: string) => {
    setTimingRefId(nextId);
    try {
      const updated = await api.updateSession(session.session_id, { timing_ref_channel_id: nextId });
      onSessionUpdate(updated);
    } catch {
      // keep local selection
    }
  };

  const loadTraces = async () => {
    const all = await api.listTraces(session.session_id);
    setTraces(all.filter((t) => t.stage === "phase"));
  };

  useEffect(() => {
    loadTraces();
  }, [session.session_id]);

  const handleMeasurePhase = async (ch: ChannelConfig) => {
    setErr(null);
    setMeasuringId(ch.id);
    try {
      const startHz = ch.dsp_state.hpf_hz ?? ch.min_safe_hz;
      const res = await api.measurePhase(session.session_id, {
        channel_id: ch.id,
        start_freq_hz: startHz,
        end_freq_hz: ch.driver_type === "subwoofer" ? 250 : 20000,
        level_dbfs: -18,
        use_mock: useMock,
      });
      setSnrResult(res.snr_check || null);
      await loadTraces();
      const plot = await api.getTracePlot(session.session_id, res.trace.trace_id);
      setSelectedPlot(plot);
    } catch (ex) {
      setErr(ex instanceof Error ? ex.message : String(ex));
    } finally {
      setMeasuringId(null);
    }
  };

  const handleSolvePhase = async () => {
    setErr(null);
    try {
      const res = await api.solvePhase(session.session_id);
      setPhaseReport(res);
      onSessionUpdate(res.session);
    } catch (ex) {
      setErr(ex instanceof Error ? ex.message : String(ex));
    }
  };

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: "1rem" }}>
      <MicDisciplineBanner
        technique="Stationary Mic"
        muteOthers
        timingRefChannelLabel={timingRefLabel}
        volumeLockReminder
        volumeHint="Post-EQ Stationary Sweeps | Sub ↔ Midbass Fine-Tuned Here"
        instruction={`Mount the mic stationary at the listening position with EQ & crossovers active. ${
          timingRefId === "loopback"
            ? "Using hardware loopback timing reference — mute all other speakers per sweep."
            : `Acoustic Timing Reference is '${timingRefLabel}' — KEEP ${timingRefLabel} UNMUTED alongside the active channel (mute everything else) so phase delay locks accurately.`
        } Solves Intra-Pair (L vs R) phase and Inter-Pair crossover amplitude summation.`}
      />

      <div className="card">
        <div className="row" style={{ justifyContent: "space-between", marginBottom: "0.75rem" }}>
          <label className="field" style={{ flexDirection: "row", alignItems: "center", gap: "0.6rem" }}>
            <span>Acoustic Timing Reference:</span>
            <select value={timingRefId} onChange={(e) => handleTimingRefChange(e.target.value)}>
              <option value="loopback">Hardware Loopback (no ref speaker needed)</option>
              {session.channels
                .filter((c) => c.driver_type !== "subwoofer")
                .map((c) => (
                  <option key={c.id} value={c.id}>
                    {c.label} (keep unmuted as REW Timing Ref)
                  </option>
                ))}
            </select>
          </label>
        </div>
        <div className="row" style={{ justifyContent: "space-between" }}>
          <div>
            <h2>Step 8: Post-EQ Phase Alignment</h2>
            <p className="muted">
              Computes optimal polarity inversions and fine delay tweaks within stereo pairs and across crossover
              regions.
            </p>
          </div>
          <button className="btn primary" onClick={handleSolvePhase}>
            Solve Intra &amp; Inter-Pair Phase
          </button>
        </div>

        {err && (
          <div className="banner danger" style={{ marginTop: "0.75rem" }}>
            {err}
          </div>
        )}
        {snrResult?.warning && (
          <div className="banner warn" style={{ marginTop: "0.75rem" }}>
            {snrResult.warning}
          </div>
        )}

        <div style={{ display: "flex", flexDirection: "column", gap: "0.55rem", marginTop: "0.85rem" }}>
          {session.channels.map((ch) => {
            const tr = traces.filter((t) => t.channel_id === ch.id).pop();
            return (
              <div
                key={ch.id}
                className="row"
                style={{
                  justifyContent: "space-between",
                  padding: "0.6rem 0.85rem",
                  background: "var(--bg-elevated)",
                  borderRadius: "8px",
                  border: "1px solid var(--border)",
                }}
              >
                <div>
                  <strong>{ch.label}</strong>{" "}
                  <span className="badge muted">
                    Delay: {ch.dsp_state.delay_ms.toFixed(2)} ms | Polarity:{" "}
                    {ch.dsp_state.inverted ? "Inverted" : "Normal"}
                  </span>
                  {tr && (
                    <span className="badge ok" style={{ marginLeft: "0.4rem" }}>
                      {tr.label}
                    </span>
                  )}
                </div>
                <button
                  className="btn primary"
                  disabled={measuringId !== null}
                  onClick={() => handleMeasurePhase(ch)}
                >
                  {measuringId === ch.id ? "Measuring..." : "Measure Phase"}
                </button>
              </div>
            );
          })}
        </div>

        <div style={{ marginTop: "0.85rem" }}>
          <AcousticChart plot={selectedPlot} mode="phase" />
        </div>

        {phaseReport && (
          <div style={{ marginTop: "1rem", display: "flex", flexDirection: "column", gap: "0.75rem" }}>
            <div className="grid-2">
              <div className="card" style={{ background: "var(--bg-elevated)" }}>
                <h3>Intra-Pair (L vs R)</h3>
                {phaseReport.intra_pair.map((r) => (
                  <div key={r.pair_key} className="muted" style={{ fontSize: "0.85rem", marginTop: "0.3rem" }}>
                    <strong>{r.pair_key}:</strong> {r.guidance}
                  </div>
                ))}
              </div>
              <div className="card" style={{ background: "var(--bg-elevated)" }}>
                <h3>Inter-Pair (Crossover Regions)</h3>
                {phaseReport.inter_pair.map((r, idx) => (
                  <div key={idx} className="muted" style={{ fontSize: "0.85rem", marginTop: "0.3rem" }}>
                    <strong>
                      {r.lower_label} ↔ {r.upper_label}:
                    </strong>{" "}
                    {r.guidance}
                  </div>
                ))}
              </div>
            </div>
            {phaseReport.inter_pair
              .filter((r) => r.sum_freqs_hz?.length > 0)
              .map((r, idx) => (
                <AcousticChart
                  key={`sum-${idx}`}
                  plot={null}
                  mode="phase_sum"
                  sumSeries={{
                    freqsHz: r.sum_freqs_hz,
                    beforeDb: r.sum_before_db,
                    afterDb: r.sum_after_db,
                    crossoverHz: r.crossover_hz,
                    gainDb: r.sum_gain_at_xo_db,
                    label: `${r.lower_label} ↔ ${r.upper_label}`,
                  }}
                />
              ))}
            <ManualDspCard card={phaseReport.dsp_card} />
          </div>
        )}
      </div>
    </div>
  );
}
