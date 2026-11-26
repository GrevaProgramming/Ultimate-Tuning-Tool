import { useEffect, useState } from "react";
import {
  api,
  DspInstructionCard,
  TargetCurveSpec,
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

export function Step6TargetAndMmm({ session, useMock, onSessionUpdate, onNext }: Props) {
  const [curves, setCurves] = useState<TargetCurveSpec[]>([]);
  const [selectedCurve, setSelectedCurve] = useState(session.selected_target_curve_id);
  const [traces, setTraces] = useState<TraceRecord[]>([]);
  const [measuringId, setMeasuringId] = useState<string | null>(null);
  const [selectedPlot, setSelectedPlot] = useState<TracePlotData | null>(null);
  const [lpfCard, setLpfCard] = useState<DspInstructionCard | null>(null);
  const [err, setErr] = useState<string | null>(null);

  const loadTraces = async () => {
    const all = await api.listTraces(session.session_id);
    setTraces(all.filter((t) => t.stage === "mmm_eq"));
  };

  useEffect(() => {
    api.getTargets().then(setCurves).catch(() => {});
    loadTraces();
  }, [session.session_id]);

  const handleSelectCurve = async (curveId: string) => {
    setSelectedCurve(curveId);
    const updated = await api.updateTargetCurve(session.session_id, curveId, session.max_boost_db);
    onSessionUpdate(updated);
  };

  const handleMmmCapture = async (channelId: string) => {
    setErr(null);
    setMeasuringId(channelId);
    try {
      const res = await api.measureMmm(session.session_id, {
        channel_id: channelId,
        duration_s: 6.0,
        averages: 50,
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

  const handleSolveUpperXovers = async () => {
    setErr(null);
    try {
      const res = await api.solveUpperCrossovers(session.session_id);
      setLpfCard(res.dsp_card);
      onSessionUpdate(res.session);
    } catch (ex) {
      setErr(ex instanceof Error ? ex.message : String(ex));
    }
  };

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: "1rem" }}>
      <MicDisciplineBanner
        technique="Moving Mic Method (MMM)"
        muteOthers
        volumeHint="Pink Noise + REW RTA Spectrum Averaging"
        instruction="Move the microphone continuously in a slow 8-inch figure-8 / oval pattern around the headrest listening zone while pink noise plays. Keep Lower Crossovers active and Upper Crossovers OFF until you solve them below."
      />

      <div className="card">
        <h2>Step 6A: Select Car Audio Target House Curve</h2>
        <p className="muted">Ranked by car audio SQ popularity. Pick the tonal balance you want to aim for:</p>

        <div style={{ display: "flex", flexDirection: "column", gap: "0.55rem", marginTop: "0.75rem" }}>
          {curves.map((c) => {
            const active = selectedCurve === c.id;
            return (
              <label
                key={c.id}
                style={{
                  display: "flex",
                  alignItems: "flex-start",
                  gap: "0.65rem",
                  padding: "0.65rem 0.85rem",
                  borderRadius: "8px",
                  border: `1px solid ${active ? "var(--accent)" : "var(--border)"}`,
                  background: active ? "rgba(56, 189, 248, 0.1)" : "var(--bg-elevated)",
                  cursor: "pointer",
                }}
              >
                <input
                  type="radio"
                  name="target-curve"
                  checked={active}
                  onChange={() => handleSelectCurve(c.id)}
                  style={{ marginTop: "0.25rem" }}
                />
                <div>
                  <div>
                    <strong>
                      #{c.rank} {c.name}
                    </strong>{" "}
                    <span className="badge ok">{c.sound_tag}</span>
                  </div>
                  <div className="muted" style={{ fontSize: "0.84rem", marginTop: "0.2rem" }}>
                    {c.description}
                  </div>
                </div>
              </label>
            );
          })}
        </div>
      </div>

      <div className="card">
        <div className="row" style={{ justifyContent: "space-between" }}>
          <div>
            <h2>Step 6B: Moving Mic Method (MMM) Capture &amp; Upper Crossovers</h2>
            <p className="muted">
              Capture MMM spatial averages per channel, then solve 24 dB/oct Linkwitz-Riley Low-Pass Filters.
            </p>
          </div>
          <div className="row">
            <button className="btn primary" onClick={handleSolveUpperXovers}>
              Solve Upper Crossovers (LPF)
            </button>
            <button className="btn" onClick={onNext}>
              Continue to Step 7 (EQ)
            </button>
          </div>
        </div>

        {err && (
          <div className="banner danger" style={{ marginTop: "0.75rem" }}>
            {err}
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
                    HPF: {ch.dsp_state.hpf_hz ? `${ch.dsp_state.hpf_hz} Hz` : "None"} | LPF:{" "}
                    {ch.dsp_state.lpf_hz ? `${ch.dsp_state.lpf_hz} Hz` : "OFF"}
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
                  onClick={() => handleMmmCapture(ch.id)}
                >
                  {measuringId === ch.id ? "Capturing MMM..." : "Capture MMM"}
                </button>
              </div>
            );
          })}
        </div>

        <div style={{ marginTop: "0.85rem" }}>
          <AcousticChart plot={selectedPlot} mode="fr" />
        </div>

        {lpfCard && <ManualDspCard card={lpfCard} />}
      </div>
    </div>
  );
}
