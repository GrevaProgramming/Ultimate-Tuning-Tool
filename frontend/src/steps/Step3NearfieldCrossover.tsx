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
import { DetailFlap, StepHeader } from "../components/Disclosure";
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
  const [solveWarnings, setSolveWarnings] = useState<string[]>([]);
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
            "Mic clipped — back your head unit down 1–2 clicks and re-measure."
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
      setSolveWarnings(res.warnings || []);
      onSessionUpdate(res.session);
    } catch (ex) {
      setErr(ex instanceof Error ? ex.message : String(ex));
    }
  };

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: "0.85rem" }}>
      <MicDisciplineBanner
        technique="Near-Field Mic"
        muteOthers
        volumeHint="Max Clean Volume (ONLY step run at max)"
        instruction={`Hold the mic a few inches in front of one driver per stereo pair at Max Clean Volume${
          session.gain_staging.head_unit_max_clean_volume
            ? ` (${session.gain_staging.head_unit_max_clean_volume})`
            : ""
        }. If mic peak exceeds -0.5 dBFS, capture rejects cleanly so you can back volume down 1–2 clicks.`}
      />

      <div className="card" style={{ display: "flex", flexDirection: "column", gap: "0.85rem" }}>
        <StepHeader
          step={3}
          title="Near-Field THD & Lower Crossovers"
          action="Measure one driver per pair up close, then solve 24 dB/oct Linkwitz-Riley HPFs."
          tip="Finds where low-end distortion spikes, then adds electrical filtering to natural driver roll-off so total acoustic slope hits 24 dB/oct Linkwitz-Riley."
          right={
            <button className="btn primary" onClick={handleSolve}>
              Solve Lower Crossovers
            </button>
          }
        />

        {err && <div className="banner danger">{err}</div>}
        {clipWarning && (
          <div className="banner danger">
            <strong>Mic Clipping:</strong> {clipWarning}
          </div>
        )}
        {snrResult?.warning && <div className="banner warn">{snrResult.warning}</div>}
        {solveWarnings.map((w, i) => (
          <div key={`w-${i}`} className="banner warn">
            {w}
          </div>
        ))}

        <div style={{ display: "flex", flexDirection: "column", gap: "0.45rem" }}>
          {pairReps.map((ch) => {
            const nfTrace = traces.find((t) => t.channel_id === ch.id);
            const analysis = analyses.find((a) => a.pair_key === ch.pair_key);
            const autoClippedEarlier = Boolean(session.mic_clipped_backoff_pairs?.[ch.pair_key]);
            return (
              <div key={ch.id} className="ch-row">
                <div style={{ flex: "1 1 280px" }}>
                  <div className="row" style={{ gap: "0.45rem" }}>
                    <strong>{ch.label}</strong>
                    <span className="badge muted">{ch.pair_key}</span>
                    {nfTrace && <span className="badge ok">Measured</span>}
                    {autoClippedEarlier && <span className="badge info">Conservative Margin</span>}
                  </div>
                  {analysis && (
                    <div className="muted mono" style={{ marginTop: "0.25rem", fontSize: "0.78rem" }}>
                      THD spike {analysis.distortion_spike_hz} Hz · Roll-off {analysis.natural_rolloff_db_per_oct} dB/oct →{" "}
                      <strong style={{ color: "var(--text-heading)" }}>
                        {analysis.electrical_hpf_hz} Hz @ {analysis.electrical_slope_db} dB/oct {analysis.electrical_type}
                      </strong>
                      {analysis.mic_clipped_backoff ? " (+35% margin)" : ""}
                    </div>
                  )}
                </div>
                <button
                  className={`btn ${nfTrace ? "" : "primary"}`}
                  disabled={measuringId !== null}
                  onClick={() => handleMeasureNf(ch)}
                >
                  {measuringId === ch.id ? "Measuring..." : nfTrace ? "Re-measure" : "Measure Near-Field"}
                </button>
              </div>
            );
          })}
        </div>

        {selectedPlot && (
          <AcousticChart
            plot={selectedPlot}
            mode="distortion"
            markerHz={analyses[0]?.electrical_hpf_hz}
          />
        )}

        {analyses.some((a) => a.plot) && (
          <DetailFlap summary="Crossover Filter Curves" badge={`${analyses.filter((a) => a.plot).length} pairs`} defaultOpen>
            <div style={{ display: "flex", flexDirection: "column", gap: "0.65rem" }}>
              {analyses
                .filter((a) => a.plot)
                .map((a) => (
                  <div key={a.pair_key}>
                    <div className="muted mono" style={{ fontSize: "0.78rem", marginBottom: "0.25rem" }}>
                      {a.pair_key}
                    </div>
                    <AcousticChart plot={null} mode="crossover" crossoverPlot={a.plot} />
                  </div>
                ))}
            </div>
          </DetailFlap>
        )}

        {dspCard && <ManualDspCard card={dspCard} />}

        <div className="step-footer">
          <button className="btn primary" onClick={onNext}>
            Continue to Step 4 →
          </button>
        </div>
      </div>
    </div>
  );
}
