import { ChangeEvent, useEffect, useRef, useState } from "react";
import {
  api,
  CrossoverPlotData,
  DspInstructionCard,
  SnrCheckResult,
  TargetCurveSpec,
  TracePlotData,
  TraceRecord,
  TuningSession,
} from "../api/client";
import { AcousticChart, TargetCurveSparkline } from "../components/AcousticChart";
import { DetailFlap, InfoTip, StepHeader } from "../components/Disclosure";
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
  const [snrResult, setSnrResult] = useState<SnrCheckResult | null>(null);
  const [lpfCard, setLpfCard] = useState<DspInstructionCard | null>(null);
  const [lpfPlots, setLpfPlots] = useState<Array<{ channel_id: string; plot: CrossoverPlotData }>>([]);
  const [lpfWarnings, setLpfWarnings] = useState<string[]>([]);
  const [err, setErr] = useState<string | null>(null);
  const fileInputRef = useRef<HTMLInputElement | null>(null);

  const loadTraces = async () => {
    const all = await api.listTraces(session.session_id);
    setTraces(all.filter((t) => t.stage === "mmm_eq"));
  };

  useEffect(() => {
    api
      .getTargets()
      .then((list) => {
        if (session.custom_target_curve) {
          setCurves([...list, session.custom_target_curve]);
        } else {
          setCurves(list);
        }
      })
      .catch(() => {});
    loadTraces();
  }, [session.session_id, session.custom_target_curve]);

  const handleImportCustomCurve = async (e: ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    if (!file) return;
    setErr(null);
    try {
      const content = await file.text();
      const res = await api.importTargetCurve(session.session_id, file.name, content);
      setCurves((prev) => [...prev.filter((c) => c.id !== "custom"), res.curve]);
      setSelectedCurve("custom");
      onSessionUpdate(res.session);
    } catch (ex) {
      setErr(ex instanceof Error ? ex.message : String(ex));
    } finally {
      if (fileInputRef.current) fileInputRef.current.value = "";
    }
  };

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
        averages: 30,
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

  const handleSolveUpperXovers = async () => {
    setErr(null);
    try {
      const res = await api.solveUpperCrossovers(session.session_id);
      setLpfCard(res.dsp_card);
      setLpfWarnings(res.warnings || []);
      setLpfPlots(
        (res.analyses || [])
          .filter((a): a is typeof a & { plot: CrossoverPlotData } => Boolean(a.plot))
          .map((a) => ({ channel_id: a.channel_id, plot: a.plot }))
      );
      onSessionUpdate(res.session);
    } catch (ex) {
      setErr(ex instanceof Error ? ex.message : String(ex));
    }
  };

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: "0.85rem" }}>
      <MicDisciplineBanner
        technique="Moving Mic Method (MMM)"
        muteOthers
        volumeLockReminder
        volumeHint="Lower Xovers ON · Upper Xovers OFF (~30 avg)"
        instruction="Move the microphone continuously in a slow 8-inch figure-8 / oval pattern around your head and ears (~30 RTA averages). Keep Lower Crossovers active and Upper Crossovers OFF until solved below."
      />

      <div className="card" style={{ display: "flex", flexDirection: "column", gap: "0.85rem" }}>
        <StepHeader
          step={6}
          title="Target Curve & Upper Crossovers"
          action="Choose your house curve, capture post-TA MMM per channel, then solve upper crossovers."
          right={
            <div>
              <input
                ref={fileInputRef}
                type="file"
                accept=".txt,.cal,text/plain"
                style={{ display: "none" }}
                onChange={handleImportCustomCurve}
              />
              <button className="btn sm" onClick={() => fileInputRef.current?.click()}>
                Import .txt Curve
              </button>
            </div>
          }
        />

        <AcousticChart plot={null} mode="target_compare" targetCurves={curves} selectedCurveId={selectedCurve} />

        <div style={{ display: "flex", flexDirection: "column", gap: "0.35rem" }}>
          {curves.map((c) => {
            const active = selectedCurve === c.id;
            return (
              <label
                key={c.id}
                className="ch-row"
                style={{
                  cursor: "pointer",
                  borderColor: active ? "var(--border-strong)" : undefined,
                  background: active ? "#181b21" : undefined,
                }}
              >
                <div style={{ flex: "1 1 280px" }}>
                  <div className="row" style={{ gap: "0.5rem" }}>
                    <input
                      type="radio"
                      name="target-curve"
                      checked={active}
                      onChange={() => handleSelectCurve(c.id)}
                    />
                    <strong style={{ color: active ? "var(--text-heading)" : "var(--text)" }}>
                      #{c.rank} {c.name}
                    </strong>
                    <span className={`badge ${active ? "ok" : "muted"}`}>{c.sound_tag}</span>
                    {!active && <InfoTip label={`About ${c.name}`} text={c.description} />}
                  </div>
                  {active && (
                    <div className="muted" style={{ fontSize: "0.81rem", marginTop: "0.25rem", marginLeft: "1.45rem" }}>
                      {c.description}
                    </div>
                  )}
                </div>
                <TargetCurveSparkline curve={c} active={active} />
              </label>
            );
          })}
        </div>

        <hr className="divider" />

        <div className="row" style={{ justifyContent: "space-between" }}>
          <h3 style={{ margin: 0 }}>Post-TA MMM Captures &amp; Low-Pass Solver</h3>
          <button className="btn primary" onClick={handleSolveUpperXovers}>
            Solve Upper Crossovers (LPF)
          </button>
        </div>

        {err && <div className="banner danger">{err}</div>}
        {snrResult?.warning && <div className="banner warn">{snrResult.warning}</div>}
        {lpfWarnings.map((w, i) => (
          <div key={`lpf-w-${i}`} className="banner warn">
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
                    HPF {ch.dsp_state.hpf_hz ?? "—"} · LPF {ch.dsp_state.lpf_hz ?? "OFF"}
                  </span>
                  {tr && <span className="badge ok">Captured</span>}
                </div>
                <button
                  className={`btn ${tr ? "" : "primary"}`}
                  disabled={measuringId !== null}
                  onClick={() => handleMmmCapture(ch.id)}
                >
                  {measuringId === ch.id ? "Capturing..." : tr ? "Re-capture MMM" : "Capture MMM"}
                </button>
              </div>
            );
          })}
        </div>

        {selectedPlot && <AcousticChart plot={selectedPlot} mode="fr" />}

        {lpfPlots.length > 0 && (
          <DetailFlap summary="Upper Crossover (LPF) Curves" badge={`${lpfPlots.length} filters`} defaultOpen>
            <div style={{ display: "flex", flexDirection: "column", gap: "0.65rem" }}>
              {lpfPlots.map((lp) => (
                <div key={lp.channel_id}>
                  <div className="muted mono" style={{ fontSize: "0.78rem", marginBottom: "0.25rem" }}>
                    {lp.channel_id}
                  </div>
                  <AcousticChart plot={null} mode="crossover" crossoverPlot={lp.plot} />
                </div>
              ))}
            </div>
          </DetailFlap>
        )}

        {lpfCard && <ManualDspCard card={lpfCard} />}

        <div className="step-footer">
          <button className="btn primary" onClick={onNext}>
            Continue to Step 7 →
          </button>
        </div>
      </div>
    </div>
  );
}
