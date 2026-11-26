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
import { DetailFlap, InfoTip, StepHeader } from "../components/Disclosure";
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
  const [midbassSkipped, setMidbassSkipped] = useState<boolean>(false);
  const [midbassBlurred, setMidbassBlurred] = useState<boolean>(false);
  const defaultTimingRef =
    session.timing_ref_channel_id ||
    session.channels.find((c) => c.side === "right" && c.driver_type === "tweeter")?.id ||
    session.channels.find((c) => c.driver_type === "tweeter")?.id ||
    "loopback";
  const [timingRefId, setTimingRefId] = useState<string>(defaultTimingRef);
  const [snrResult, setSnrResult] = useState<SnrCheckResult | null>(null);
  const [earPair, setEarPair] = useState<string>("tweeter");
  const [earResult, setEarResult] = useState<EarCheckResult | null>(null);
  const [taWarnings, setTaWarnings] = useState<string[]>([]);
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
      // keep local selection if offline
    }
  };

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
      if (ch.driver_type === "midbass" && res.impulse_blurred) {
        setMidbassBlurred(true);
      }
      await loadTraces();
      if (res.trace) {
        const plot = await api.getTracePlot(session.session_id, res.trace.trace_id);
        setSelectedPlot(plot);
      }
    } catch (ex) {
      setErr(ex instanceof Error ? ex.message : String(ex));
    } finally {
      setMeasuringId(null);
    }
  };

  const handleSolveTa = async () => {
    setErr(null);
    try {
      const res = await api.solveImpulseTa(session.session_id, passNum, !midbassSkipped);
      setDspCard(res.dsp_card);
      setTaWarnings(res.warnings || []);
      onSessionUpdate(res.session);
    } catch (ex) {
      setErr(ex instanceof Error ? ex.message : String(ex));
    }
  };

  const handleSkipMidbass = async () => {
    setErr(null);
    setMidbassSkipped(true);
    const nonSubNonMb = traces.filter((t) => {
      const ch = session.channels.find((c) => c.id === t.channel_id);
      return ch && ch.driver_type !== "subwoofer" && ch.driver_type !== "midbass";
    });
    if (nonSubNonMb.length > 0) {
      try {
        const res = await api.solveImpulseTa(session.session_id, passNum, false);
        setDspCard(res.dsp_card);
        onSessionUpdate(res.session);
      } catch (ex) {
        setErr(ex instanceof Error ? ex.message : String(ex));
      }
    }
  };

  const handleEarCheck = async (perception: "centered" | "left" | "right") => {
    const res = await api.submitEarCheck(session.session_id, earPair, perception);
    setEarResult(res);
  };

  const stereoPairs = [...new Set(session.channels.filter((c) => c.side === "left").map((c) => c.pair_key))];

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: "0.85rem" }}>
      <MicDisciplineBanner
        technique="Stationary Mic"
        muteOthers
        timingRefChannelLabel={timingRefLabel}
        volumeLockReminder
        volumeHint="Lower Xovers ON · Upper Xovers OFF"
        instruction={`Keep the mic stationary at the exact listening position. ${
          timingRefId === "loopback"
            ? "Using hardware loopback timing reference — mute all other speakers while sweeping each channel."
            : `Acoustic Timing Reference is set to '${timingRefLabel}' — KEEP ${timingRefLabel} UNMUTED alongside the channel being measured so REW locks arrival time.`
        } Subwoofers keep Step 4 Ruler Baseline until Step 8.`}
      />

      <div className="card" style={{ display: "flex", flexDirection: "column", gap: "0.85rem" }}>
        <StepHeader
          step={5}
          title="2-Pass Impulse Time Alignment"
          action="Sweep each speaker with timing reference active, then calculate delays."
          tip="Run Pass 1, enter those delays into your DSP, then switch to Pass 2 to verify or refine."
          right={
            <div className="utt-tabs">
              <button
                type="button"
                className={`utt-tab ${passNum === 1 ? "active" : ""}`}
                onClick={() => setPassNum(1)}
              >
                Pass 1 (Initial)
              </button>
              <button
                type="button"
                className={`utt-tab ${passNum === 2 ? "active" : ""}`}
                onClick={() => setPassNum(2)}
              >
                Pass 2 (Refine)
              </button>
            </div>
          }
        />

        <div className="row" style={{ justifyContent: "space-between" }}>
          <label className="row" style={{ gap: "0.5rem", fontSize: "0.83rem", color: "var(--text-muted)" }}>
            <span>Timing Reference</span>
            <InfoTip
              label="Why a Timing Reference is needed"
              text="Windows/REW clock drift shifts latency across separate sweeps unless REW locks onto a single acoustic timing speaker (keep it unmuted!) or a hardware loopback cable."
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

          <button className="btn primary" onClick={handleSolveTa}>
            Calculate Pass {passNum} Delays
          </button>
        </div>

        {err && <div className="banner danger">{err}</div>}
        {snrResult?.warning && <div className="banner warn">{snrResult.warning}</div>}
        {taWarnings.map((w, i) => (
          <div key={`ta-w-${i}`} className="banner warn">
            {w}
          </div>
        ))}
        {midbassBlurred && !midbassSkipped && (
          <div className="banner warn">
            <span>Midbass impulse blurred by cabin reflections — keeping Step 4 Ruler Baseline recommended.</span>
            <button className="btn sm primary" onClick={handleSkipMidbass}>
              Skip Midbass TA
            </button>
          </div>
        )}

        <div style={{ display: "flex", flexDirection: "column", gap: "0.45rem" }}>
          {session.channels.map((ch) => {
            const stageFilter = passNum === 1 ? "lp_ta_pass1" : "lp_ta_pass2";
            const tr = traces.filter((t) => t.channel_id === ch.id && t.stage === stageFilter).pop();
            const isSub = ch.driver_type === "subwoofer";
            const isMidbass = ch.driver_type === "midbass";
            const isFirstMidbass =
              isMidbass && session.channels.find((c) => c.driver_type === "midbass")?.id === ch.id;
            return (
              <div
                key={ch.id}
                className={`ch-row ${isMidbass && midbassBlurred && !midbassSkipped ? "warn" : ""}`}
                style={{ opacity: isSub || (isMidbass && midbassSkipped) ? 0.65 : 1 }}
              >
                <div className="row" style={{ gap: "0.45rem" }}>
                  <strong>{ch.label}</strong>
                  <span className="badge muted">{ch.dsp_state.delay_ms.toFixed(2)} ms</span>
                  {timingRefId === ch.id && <span className="badge info">Timing Ref (Unmuted)</span>}
                  {isSub && <span className="badge ok">Ruler Kept → Step 8</span>}
                  {isMidbass && !midbassSkipped && <span className="badge muted">Optional</span>}
                  {isMidbass && midbassSkipped && <span className="badge warn">Ruler Kept</span>}
                  {tr && !isSub && !(isMidbass && midbassSkipped) && (
                    <span className="badge ok">Peak {tr.peak_time_ms?.toFixed(2) ?? "?"} ms</span>
                  )}
                </div>
                <div className="row" style={{ gap: "0.45rem" }}>
                  {isSub ? (
                    <span className="muted" style={{ fontSize: "0.8rem" }}>
                      Step 8 Phase
                    </span>
                  ) : isMidbass && midbassSkipped ? (
                    isFirstMidbass && (
                      <button className="btn sm" onClick={() => setMidbassSkipped(false)}>
                        Re-enable Midbass
                      </button>
                    )
                  ) : (
                    <>
                      {isFirstMidbass && (
                        <button className="btn sm" onClick={handleSkipMidbass}>
                          Skip Midbass
                        </button>
                      )}
                      <button
                        className={`btn ${tr ? "" : "primary"}`}
                        disabled={measuringId !== null}
                        onClick={() => handleMeasure(ch)}
                      >
                        {measuringId === ch.id ? "Sweeping..." : tr ? `Re-sweep P${passNum}` : `Sweep Pass ${passNum}`}
                      </button>
                    </>
                  )}
                </div>
              </div>
            );
          })}
        </div>

        {selectedPlot && <AcousticChart plot={selectedPlot} mode="impulse" />}
        {dspCard && <ManualDspCard card={dspCard} />}

        <DetailFlap summary="Ear-Check Sanity Loop (Optional)">
          <p className="muted" style={{ marginTop: 0 }}>
            Play the center click-train on each pair after applying delays to confirm center focus by ear.
          </p>
          <div className="row">
            <select aria-label="Ear check pair" value={earPair} onChange={(e) => setEarPair(e.target.value)}>
              {stereoPairs.map((pk) => (
                <option key={pk} value={pk}>
                  {pk} {pk === "midbass" ? "(Impulse less reliable)" : ""}
                </option>
              ))}
            </select>
            <button className="btn sm" onClick={() => api.startSignal("impulse_click", -20).catch(() => {})}>
              Play Clicks
            </button>
            <button className="btn sm danger" onClick={() => api.stopSignal()}>
              Stop
            </button>
            <button className="btn sm" onClick={() => handleEarCheck("left")}>
              ← Left
            </button>
            <button className="btn sm primary" onClick={() => handleEarCheck("centered")}>
              Centered
            </button>
            <button className="btn sm" onClick={() => handleEarCheck("right")}>
              Right →
            </button>
          </div>

          {earResult && (
            <div className={`banner ${earResult.strong_disagreement ? "warn" : "ok"}`} style={{ marginTop: "0.65rem" }}>
              <div style={{ flex: "1 1 320px" }}>{earResult.guidance}</div>
              {earResult.recommend_level_recheck && (
                <button className="btn sm primary" onClick={() => onJumpToStep(4)}>
                  Back to Step 4 Level Match
                </button>
              )}
            </div>
          )}
        </DetailFlap>

        <div className="step-footer">
          <button className="btn primary" onClick={() => onJumpToStep(6)}>
            Continue to Step 6 →
          </button>
        </div>
      </div>
    </div>
  );
}
