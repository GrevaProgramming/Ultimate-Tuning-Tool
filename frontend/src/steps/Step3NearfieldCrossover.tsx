import { useEffect, useState } from "react";
import {
  api,
  ChannelConfig,
  DspInstructionCard,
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
  onNext: () => void;
}

export function Step3NearfieldCrossover({ session, useMock, onSessionUpdate, onNext }: Props) {
  const [traces, setTraces] = useState<TraceRecord[]>([]);
  const [selectedPlot, setSelectedPlot] = useState<TracePlotData | null>(null);
  const [measuringId, setMeasuringId] = useState<string | null>(null);
  const [dspCard, setDspCard] = useState<DspInstructionCard | null>(null);
  const [analyses, setAnalyses] = useState<
    Array<{
      pair_key: string;
      measured_channel_id: string;
      distortion_spike_hz: number;
      passband_thd_pct: number;
      natural_rolloff_db_per_oct: number;
      electrical_hpf_hz: number;
      electrical_slope_db: number;
      electrical_type: string;
      rationale: string;
    }>
  >([]);
  const [err, setErr] = useState<string | null>(null);

  // One representative driver per pair (defaulting to driver's side / Left)
  const pairReps: ChannelConfig[] = [];
  const seenPairs = new Set<string>();
  for (const ch of session.channels) {
    if (seenPairs.has(ch.pair_key)) continue;
    const left = session.channels.find((c) => c.pair_key === ch.pair_key && c.side === "left");
    pairReps.push(left || ch);
    seenPairs.add(ch.pair_key);
  }

  const loadTraces = async () => {
    const all = await api.listTraces(session.session_id);
    setTraces(all.filter((t) => t.stage === "nearfield_distortion"));
  };

  useEffect(() => {
    loadTraces();
  }, [session.session_id]);

  const handleMeasureNf = async (ch: ChannelConfig) => {
    setErr(null);
    setMeasuringId(ch.id);
    try {
      const res = await api.measureNearfield(session.session_id, {
        channel_id: ch.id,
        start_freq_hz: ch.min_safe_hz,
        end_freq_hz: ch.driver_type === "subwoofer" ? 250 : 20000,
        level_dbfs: -15,
        use_mock: useMock,
      });
      await loadTraces();
      const plot = await api.getTracePlot(session.session_id, res.trace.trace_id);
      setSelectedPlot(plot);
    } catch (ex) {
      setErr(ex instanceof Error ? ex.message : String(ex));
    } finally {
      setMeasuringId(null);
    }
  };

  const handleSolve = async () => {
    setErr(null);
    try {
      const res = await api.solveLowerCrossovers(session.session_id);
      setAnalyses(res.analyses);
      setDspCard(res.dsp_card);
      onSessionUpdate(res.session);
    } catch (ex) {
      setErr(ex instanceof Error ? ex.message : String(ex));
    }
  };

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: "1rem" }}>
      <MicDisciplineBanner
        technique="Near-Field Mic"
        muteOthers
        volumeHint="High Volume (-15 dBFS) for THD Clarity"
        instruction="Place the mic a few inches directly in front of one driver per pair (defaulting to driver's side). Mute all other channels, sweep at fairly high volume, and discover the distortion floor."
      />

      <div className="card">
        <div className="row" style={{ justifyContent: "space-between" }}>
          <div>
            <h2>Step 3: Near-Field Distortion & Lower Crossover Solver</h2>
            <p className="muted">
              Finds where THD spikes as frequency drops, then solves{" "}
              <code>Natural Roll-off + Electrical Filter = 24 dB/oct Linkwitz-Riley</code>.
            </p>
          </div>
          <div className="row">
            <button className="btn primary" onClick={handleSolve}>
              Solve 24 dB/oct Lower Crossovers
            </button>
            <button className="btn" onClick={onNext}>
              Continue to Step 4
            </button>
          </div>
        </div>

        {err && (
          <div className="banner danger" style={{ marginTop: "0.75rem" }}>
            {err}
          </div>
        )}

        <div style={{ display: "flex", flexDirection: "column", gap: "0.6rem", marginTop: "0.85rem" }}>
          {pairReps.map((ch) => {
            const nfTrace = traces.find((t) => t.channel_id === ch.id);
            const analysis = analyses.find((a) => a.pair_key === ch.pair_key);
            return (
              <div
                key={ch.id}
                className="row"
                style={{
                  justifyContent: "space-between",
                  padding: "0.65rem 0.85rem",
                  background: "var(--bg-elevated)",
                  borderRadius: "8px",
                  border: "1px solid var(--border)",
                }}
              >
                <div>
                  <strong>{ch.label}</strong>{" "}
                  <span className="badge muted">Pair: {ch.pair_key}</span>
                  {nfTrace && (
                    <span className="badge ok" style={{ marginLeft: "0.4rem" }}>
                      {nfTrace.label}
                    </span>
                  )}
                  {analysis && (
                    <div className="muted" style={{ marginTop: "0.25rem", fontSize: "0.82rem" }}>
                      THD spike: {analysis.distortion_spike_hz} Hz | Natural roll-off:{" "}
                      {analysis.natural_rolloff_db_per_oct} dB/oct →{" "}
                      <strong>
                        {analysis.electrical_hpf_hz} Hz @ {analysis.electrical_slope_db} dB/oct{" "}
                        {analysis.electrical_type}
                      </strong>
                    </div>
                  )}
                </div>
                <button
                  className="btn primary"
                  disabled={measuringId !== null}
                  onClick={() => handleMeasureNf(ch)}
                >
                  {measuringId === ch.id ? "Measuring..." : "Measure Near-Field"}
                </button>
              </div>
            );
          })}
        </div>

        <div style={{ marginTop: "1rem" }}>
          <AcousticChart
            plot={selectedPlot}
            mode="distortion"
            markerHz={analyses[0]?.electrical_hpf_hz}
          />
        </div>

        {dspCard && <ManualDspCard card={dspCard} />}
      </div>
    </div>
  );
}
