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
import { DetailFlap, InfoTip, StepHeader } from "../components/Disclosure";
import { ManualDspCard } from "../components/ManualDspCard";
import { MicDisciplineBanner } from "../components/MicDisciplineBanner";

interface Props {
  session: TuningSession;
  useMock: boolean;
  onSessionUpdate: (s: TuningSession) => void;
  onNext?: () => void;
}

export function Step8PhaseAlignment({ session, useMock, onSessionUpdate, onNext }: Props) {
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
    <div style={{ display: "flex", flexDirection: "column", gap: "0.85rem" }}>
      <MicDisciplineBanner
        technique="Stationary Mic"
        muteOthers
        timingRefChannelLabel={timingRefLabel}
        volumeLockReminder
        volumeHint="Post-EQ Stationary Sweeps · Sub ↔ Midbass Fine-Tuned Here"
        instruction={`Mount the mic stationary at the listening position with EQ & crossovers active. ${
          timingRefId === "loopback"
            ? "Using hardware loopback timing reference — mute all other speakers per sweep."
            : `KEEP ${timingRefLabel} UNMUTED alongside the active channel (mute everything else) so phase locks cleanly.`
        }`}
      />

      <div className="card" style={{ display: "flex", flexDirection: "column", gap: "0.85rem" }}>
        <StepHeader
          step={8}
          title="Post-EQ Phase Alignment"
          action="Measure post-EQ phase per channel, then solve polarity and fine delays."
          tip="Optimizes L/R stereo phase tracking and crossover summation (Sub ↔ Midbass ↔ Midrange ↔ Tweeter)."
          right={
            <button className="btn primary" onClick={handleSolvePhase}>
              Solve Phase Alignment
            </button>
          }
        />

        <div className="row">
          <label className="row" style={{ gap: "0.5rem", fontSize: "0.83rem", color: "var(--text-muted)" }}>
            <span>Timing Reference</span>
            <InfoTip
              label="Timing ref for phase sweeps"
              text="Keep your chosen Timing Reference speaker unmuted so REW maintains phase lock across channels."
            />
            <select value={timingRefId} onChange={(e) => handleTimingRefChange(e.target.value)}>
              <option value="loopback">Hardware Loopback</option>
              {session.channels
                .filter((c) => c.driver_type !== "subwoofer")
                .map((c) => (
                  <option key={c.id} value={c.id}>
                    {c.label} (Keep Unmuted)
                  </option>
                ))}
            </select>
          </label>
        </div>

        {err && <div className="banner danger">{err}</div>}
        {snrResult?.warning && <div className="banner warn">{snrResult.warning}</div>}
        {phaseReport?.warnings?.map((w, i) => (
          <div key={`ph-w-${i}`} className="banner warn">
            {w}
          </div>
        ))}

        <div style={{ display: "flex", flexDirection: "column", gap: "0.45rem" }}>
          {session.channels.map((ch) => {
            const tr = traces.filter((t) => t.channel_id === ch.id).pop();
            return (
              <div key={ch.id} className="ch-row">
                <div className="row" style={{ gap: "0.45rem" }}>
                  <strong>{ch.label}</strong>
                  <span className="badge muted">
                    {ch.dsp_state.delay_ms.toFixed(2)} ms · {ch.dsp_state.inverted ? "Inverted" : "Normal"}
                  </span>
                  {tr && <span className="badge ok">Measured</span>}
                </div>
                <button
                  className={`btn ${tr ? "" : "primary"}`}
                  disabled={measuringId !== null}
                  onClick={() => handleMeasurePhase(ch)}
                >
                  {measuringId === ch.id ? "Measuring..." : tr ? "Re-measure" : "Measure Phase"}
                </button>
              </div>
            );
          })}
        </div>

        {selectedPlot && <AcousticChart plot={selectedPlot} mode="phase" />}

        {phaseReport && (
          <div style={{ display: "flex", flexDirection: "column", gap: "0.75rem" }}>
            <DetailFlap summary="Detailed Phase Guidance" defaultOpen>
              <div className="grid-2">
                <div>
                  <h3>Intra-Pair (L vs R)</h3>
                  {phaseReport.intra_pair.map((r) => (
                    <div key={r.pair_key} className="muted" style={{ fontSize: "0.83rem", marginTop: "0.25rem" }}>
                      <strong>{r.pair_key}:</strong> {r.guidance}
                    </div>
                  ))}
                </div>
                <div>
                  <h3>Inter-Pair (Crossovers)</h3>
                  {phaseReport.inter_pair.map((r, idx) => (
                    <div key={idx} className="muted" style={{ fontSize: "0.83rem", marginTop: "0.25rem" }}>
                      <strong>
                        {r.lower_label} ↔ {r.upper_label}:
                      </strong>{" "}
                      {r.guidance}
                    </div>
                  ))}
                </div>
              </div>
            </DetailFlap>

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

        {onNext && (
          <div className="step-footer">
            <button className="btn primary" onClick={onNext}>
              Continue to Step 9 →
            </button>
          </div>
        )}
      </div>
    </div>
  );
}
