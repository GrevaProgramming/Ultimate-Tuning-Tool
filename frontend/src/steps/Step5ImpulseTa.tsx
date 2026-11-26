import { useEffect, useState } from "react";
import {
  api,
  ChannelConfig,
  DspInstructionCard,
  EarCheckResult,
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
  onJumpToStep: (step: number) => void;
}

export function Step5ImpulseTa({ session, useMock, onSessionUpdate, onJumpToStep }: Props) {
  const [passNum, setPassNum] = useState<1 | 2>(1);
  const [traces, setTraces] = useState<TraceRecord[]>([]);
  const [measuringId, setMeasuringId] = useState<string | null>(null);
  const [selectedPlot, setSelectedPlot] = useState<TracePlotData | null>(null);
  const [dspCard, setDspCard] = useState<DspInstructionCard | null>(null);
  const [includeMidbass, setIncludeMidbass] = useState<boolean>(true);
  const [snrResult, setSnrResult] = useState<SnrCheckResult | null>(null);
  const [earPair, setEarPair] = useState<string>("tweeter");
  const [earResult, setEarResult] = useState<EarCheckResult | null>(null);
  const [err, setErr] = useState<string | null>(null);

  const loadTraces = async () => {
    const all = await api.listTraces(session.session_id);
    setTraces(all.filter((t) => t.stage === "lp_ta_pass1" || t.stage === "lp_ta_pass2"));
  };

  useEffect(() => {
    loadTraces();
  }, [session.session_id]);

  const handleMeasure = async (ch: ChannelConfig) => {
    setErr(null);
    setMeasuringId(ch.id);
    try {
      const startFreq = ch.dsp_state.hpf_hz ?? ch.min_safe_hz;
      const res = await api.measureListeningPosition(session.session_id, {
        channel_id: ch.id,
        start_freq_hz: startFreq,
        end_freq_hz: ch.driver_type === "subwoofer" ? 250 : 20000,
        level_dbfs: -18,
        pass_number: passNum,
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

  const handleSolveTa = async (overrideIncludeMidbass?: boolean) => {
    setErr(null);
    const inc = overrideIncludeMidbass ?? includeMidbass;
    if (overrideIncludeMidbass === false) setIncludeMidbass(false);
    try {
      const res = await api.solveImpulseTa(session.session_id, passNum, inc);
      setDspCard(res.dsp_card);
      onSessionUpdate(res.session);
    } catch (ex) {
      setErr(ex instanceof Error ? ex.message : String(ex));
    }
  };

  const handleEarCheck = async (perception: "centered" | "left" | "right") => {
    const res = await api.submitEarCheck(session.session_id, earPair, perception);
    setEarResult(res);
  };

  const stereoPairs = [...new Set(session.channels.filter((c) => c.side === "left").map((c) => c.pair_key))];

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: "1rem" }}>
      <MicDisciplineBanner
        technique="Stationary Mic"
        muteOthers
        volumeLockReminder
        volumeHint="Moderate-to-Loud Comfortable Volume | Lower Xovers ON, Upper Xovers OFF"
        instruction="Keep the mic stationary at the exact listening position. Align Tweeters & Midranges via Impulse Peak TA. Midbass impulse TA is optional (door reflections often blur low peaks—skip & keep Ruler Baseline if noisy). Subwoofers stay on Step 4 Ruler Baseline until Step 8 Crossover Summation."
      />

      <div className="card">
        <div className="row" style={{ justifyContent: "space-between" }}>
          <div>
            <h2>Step 5: Listening-Position 2-Pass Impulse Time Alignment</h2>
            <p className="muted">
              Capture Pass 1 sweeps, apply calculated delays in your DSP, then switch to Pass 2 to verify/micro-refine.
            </p>
          </div>
          <div className="row">
            <button
              className={`btn ${passNum === 1 ? "primary" : ""}`}
              onClick={() => setPassNum(1)}
            >
              Pass 1 (Initial)
            </button>
            <button
              className={`btn ${passNum === 2 ? "primary" : ""}`}
              onClick={() => setPassNum(2)}
            >
              Pass 2 (Refine)
            </button>
          </div>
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

        <div style={{ display: "flex", flexDirection: "column", gap: "0.6rem", marginTop: "0.85rem" }}>
          {session.channels.map((ch) => {
            const stageFilter = passNum === 1 ? "lp_ta_pass1" : "lp_ta_pass2";
            const tr = traces.filter((t) => t.channel_id === ch.id && t.stage === stageFilter).pop();
            const isSub = ch.driver_type === "subwoofer";
            const isMidbass = ch.driver_type === "midbass";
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
                  opacity: isSub || (isMidbass && !includeMidbass) ? 0.75 : 1,
                }}
              >
                <div>
                  <strong>{ch.label}</strong>{" "}
                  <span className="badge muted">Current Delay: {ch.dsp_state.delay_ms.toFixed(2)} ms</span>
                  {isSub && (
                    <span className="badge ok" style={{ marginLeft: "0.4rem" }}>
                      Ruler Baseline Kept (Fine-tuned in Step 8)
                    </span>
                  )}
                  {isMidbass && !includeMidbass && (
                    <span className="badge warn" style={{ marginLeft: "0.4rem" }}>
                      Bypassed (Ruler Baseline Kept)
                    </span>
                  )}
                  {tr && !isSub && (
                    <span className="badge ok" style={{ marginLeft: "0.4rem" }}>
                      {tr.label} ({tr.peak_time_ms?.toFixed(2) ?? "?"} ms)
                    </span>
                  )}
                </div>
                {isSub ? (
                  <span className="muted" style={{ fontSize: "0.82rem" }}>
                    No Impulse TA needed for Sub
                  </span>
                ) : (
                  <button
                    className="btn primary"
                    disabled={measuringId !== null}
                    onClick={() => handleMeasure(ch)}
                  >
                    {measuringId === ch.id ? "Sweeping..." : `Sweep Pass ${passNum}`}
                  </button>
                )}
              </div>
            );
          })}
        </div>

        <div className="row" style={{ marginTop: "0.85rem", justifyContent: "space-between" }}>
          <div className="row">
            <button className="btn primary" onClick={() => handleSolveTa()}>
              Calculate Pass {passNum} Impulse Delays
            </button>
            <button className="btn" onClick={() => handleSolveTa(false)}>
              Skip Blurred Midbass &amp; Keep Ruler Baseline
            </button>
          </div>
          <label style={{ display: "inline-flex", alignItems: "center", gap: "0.4rem", fontSize: "0.84rem", cursor: "pointer" }}>
            <input
              type="checkbox"
              checked={includeMidbass}
              onChange={(e) => setIncludeMidbass(e.target.checked)}
            />
            Include Midbass in Impulse TA
          </label>
        </div>

        <div style={{ marginTop: "0.85rem" }}>
          <AcousticChart plot={selectedPlot} mode="impulse" />
        </div>

        {dspCard && <ManualDspCard card={dspCard} />}
      </div>

      <div className="card">
        <h3>Ear-Check Sanity Loop</h3>
        <p className="muted">
          Play the center click-train on each pair (tweeters, midrange, and optionally midbass—note that impulse TA can
          be less reliable on midbass due to door reflections). If your ears strongly disagree, re-verify Step 4 Level
          Matching.
        </p>

        <div className="row" style={{ marginTop: "0.65rem" }}>
          <select value={earPair} onChange={(e) => setEarPair(e.target.value)}>
            {stereoPairs.map((pk) => (
              <option key={pk} value={pk}>
                {pk} {pk === "midbass" ? "(Impulse less reliable)" : ""}
              </option>
            ))}
          </select>
          <button className="btn" onClick={() => api.startSignal("impulse_click", -20).catch(() => {})}>
            Play Center Click Train
          </button>
          <button className="btn danger" onClick={() => api.stopSignal()}>
            Stop
          </button>
          <button className="btn" onClick={() => handleEarCheck("left")}>
            Pulled Left
          </button>
          <button className="btn primary" onClick={() => handleEarCheck("centered")}>
            Centered
          </button>
          <button className="btn" onClick={() => handleEarCheck("right")}>
            Pulled Right
          </button>
        </div>

        {earResult && (
          <div className={`banner ${earResult.strong_disagreement ? "warn" : "ok"}`} style={{ marginTop: "0.75rem" }}>
            <div style={{ flex: "1 1 360px" }}>{earResult.guidance}</div>
            {earResult.recommend_level_recheck && (
              <button className="btn primary" onClick={() => onJumpToStep(4)}>
                Loop Back to Step 4 Level Matching
              </button>
            )}
          </div>
        )}
      </div>
    </div>
  );
}
