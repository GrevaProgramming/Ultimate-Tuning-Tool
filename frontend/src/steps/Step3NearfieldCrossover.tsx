import { useEffect, useState } from "react";
import {
  api,
  ChannelConfig,
  CrossoverPlotData,
  DspInstructionCard,
  SnrCheckResult,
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
  const [clipWarning, setClipWarning] = useState<string | null>(null);
  const [snrResult, setSnrResult] = useState<SnrCheckResult | null>(null);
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
      mic_clipped_backoff: boolean;
      plot?: CrossoverPlotData | null;
    }>
  >([]);
  const [err, setErr] = useState<string | null>(null);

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
    setClipWarning(null);
    setMeasuringId(ch.id);
    try {
      const res = await api.measureNearfield(session.session_id, {
        channel_id: ch.id,
        start_freq_hz: ch.min_safe_hz,
        end_freq_hz: ch.driver_type === "subwoofer" ? 250 : 20000,
        level_dbfs: -12,
        use_mock: useMock,
      });

      if (res.clip_check?.clipped || !res.saved || !res.trace) {
        setClipWarning(
          res.clip_check?.warning ||
            "Your mic clipped at this volume—back your head unit down 1–2 clicks and re-measure."
        );
        const sessions = await api.listSessions();
        const refreshed = sessions.find((s) => s.session_id === session.session_id);
        if (refreshed) onSessionUpdate(refreshed);
        return;
      }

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
        volumeHint="MAX CLEAN VOLUME (Step 0/1 limit — ONLY step run at full clean volume)"
        instruction={`Place the mic a few inches directly in front of one driver per pair, mute all other speakers, and test at your established Max Clean Volume${
          session.gain_staging.head_unit_max_clean_volume
            ? ` (${session.gain_staging.head_unit_max_clean_volume})`
            : ""
        }. Mic input peak is monitored automatically: if it touches or exceeds -0.5 dBFS, the capture is rejected so you can back your head unit down 1–2 clicks cleanly and conservative crossover margin applies automatically.`}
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
        {clipWarning && (
          <div className="banner danger" style={{ marginTop: "0.75rem" }}>
            <strong>Mic Clipping Detected:</strong> {clipWarning}
          </div>
        )}
        {snrResult?.warning && (
          <div className="banner warn" style={{ marginTop: "0.75rem" }}>
            {snrResult.warning}
          </div>
        )}

        <div style={{ display: "flex", flexDirection: "column", gap: "0.6rem", marginTop: "0.85rem" }}>
          {pairReps.map((ch) => {
            const nfTrace = traces.find((t) => t.channel_id === ch.id);
            const analysis = analyses.find((a) => a.pair_key === ch.pair_key);
            const autoClippedEarlier = Boolean(session.mic_clipped_backoff_pairs?.[ch.pair_key]);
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
                <div style={{ flex: "1 1 320px" }}>
                  <strong>{ch.label}</strong>{" "}
                  <span className="badge muted">Pair: {ch.pair_key}</span>
                  {nfTrace && (
                    <span className="badge ok" style={{ marginLeft: "0.4rem" }}>
                      {nfTrace.label}
                    </span>
                  )}
                  {autoClippedEarlier && (
                    <span className="badge info" style={{ marginLeft: "0.4rem" }}>
                      Auto Conservative Margin Active (Mic Clipped Earlier — backed off volume)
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
                      {analysis.mic_clipped_backoff && (
                        <span className="badge warn" style={{ marginLeft: "0.4rem" }}>
                          Conservative Margin (+35%)
                        </span>
                      )}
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

        {analyses.filter((a) => a.plot).map((a) => (
          <div key={a.pair_key} style={{ marginTop: "0.75rem" }}>
            <div className="muted" style={{ fontSize: "0.84rem", marginBottom: "0.25rem" }}>
              Lower Crossover Curve — <strong>{a.pair_key}</strong>
            </div>
            <AcousticChart plot={null} mode="crossover" crossoverPlot={a.plot} />
          </div>
        ))}

        {dspCard && <ManualDspCard card={dspCard} />}
      </div>
    </div>
  );
}
