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
import { ChannelMutePrompt, isFastModeEnabled, MutePromptTarget } from "../components/ChannelMutePrompt";
import { DetailFlap, InfoTip } from "../components/Disclosure";
import { ManualDspCard } from "../components/ManualDspCard";
import { StepShell } from "../components/StepShell";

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
  const [delayDeltas, setDelayDeltas] = useState<
    Record<string, { before_ms: number; delta_ms: number; after_ms: number }>
  >({});
  const [midbassSkipped, setMidbassSkipped] = useState<boolean>(false);
  const [midbassBlurred, setMidbassBlurred] = useState<boolean>(false);

  const validTimingRefs = session.channels.filter(
    (c) => c.driver_type === "tweeter" || c.driver_type === "midrange"
  );
  const recommendedRef =
    validTimingRefs.find((c) => c.driver_type === "tweeter" && c.side === "left") ||
    validTimingRefs.find((c) => c.driver_type === "tweeter") ||
    validTimingRefs[0];
  const initialRefId =
    session.timing_ref_channel_id && validTimingRefs.some((c) => c.id === session.timing_ref_channel_id)
      ? session.timing_ref_channel_id
      : recommendedRef?.id || "";
  const [timingRefId, setTimingRefId] = useState<string>(initialRefId);

  const [snrResult, setSnrResult] = useState<SnrCheckResult | null>(null);
  const [earPair, setEarPair] = useState<string>("tweeter");
  const [earResult, setEarResult] = useState<EarCheckResult | null>(null);
  const [taWarnings, setTaWarnings] = useState<string[]>([]);
  const [mutePrompt, setMutePrompt] = useState<MutePromptTarget | null>(null);
  const [err, setErr] = useState<string | null>(null);

  const pass1Solved = Boolean(session.last_ta_solve_sig && session.last_ta_solve_sig["1"]);
  const timingRefCh = validTimingRefs.find((c) => c.id === timingRefId) || recommendedRef || null;
  const timingRefLabel = timingRefCh ? timingRefCh.label : "Timing Ref Tweeter";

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

  const executeMeasure = async (ch: ChannelConfig) => {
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

  const handleMeasureWithPrompt = (ch: ChannelConfig) => {
    if (isFastModeEnabled(session.session_id)) {
      executeMeasure(ch);
      return;
    }
    setMutePrompt({
      targetLabel: ch.label,
      channelId: ch.id,
      timingRefChannelId: timingRefId,
      timingRefLabel,
      actionLabel: `Ready to Sweep ${ch.label}`,
      onReady: () => executeMeasure(ch),
    });
  };

  const handleSolveTa = async () => {
    setErr(null);
    try {
      const res = await api.solveImpulseTa(session.session_id, passNum, !midbassSkipped);
      setDspCard(res.dsp_card);
      setDelayDeltas(res.delay_deltas || {});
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
        setDelayDeltas(res.delay_deltas || {});
        onSessionUpdate(res.session);
      } catch (ex) {
        setErr(ex instanceof Error ? ex.message : String(ex));
      }
    }
  };

  const handleEarPairSelect = (nextPair: string) => {
    setEarPair(nextPair);
    if (isFastModeEnabled(session.session_id)) return;
    setMutePrompt({
      targetLabel: `${nextPair} stereo pair (both L & R)`,
      pairKey: nextPair,
      actionLabel: "Ready for Ear-Check",
      onReady: () => {},
    });
  };

  const handleEarCheck = async (perception: "centered" | "left" | "right") => {
    const res = await api.submitEarCheck(session.session_id, earPair, perception);
    setEarResult(res);
  };

  const stereoPairs = [...new Set(session.channels.filter((c) => c.side === "left").map((c) => c.pair_key))];

  return (
    <>
      <ChannelMutePrompt
        sessionId={session.session_id}
        target={mutePrompt}
        onClose={() => setMutePrompt(null)}
      />

      <StepShell
        step={5}
        title={`2-Pass Impulse Time Alignment (Pass ${passNum})`}
        subtitle="Mount mic at exact head center, sweep each speaker, then calculate delay deltas over Step 4 Ruler TA."
        stepTitle={`Impulse TA (Pass ${passNum})`}
        headerRight={
          <div className="utt-tabs">
            <button
              type="button"
              className={`utt-tab ${passNum === 1 ? "active" : ""}`}
              onClick={() => setPassNum(1)}
            >
              Pass 1
            </button>
            <button
              type="button"
              className={`utt-tab ${passNum === 2 ? "active" : ""}`}
              disabled={!pass1Solved}
              title={pass1Solved ? "Refine and verify delays" : "Complete Pass 1 first to unlock Pass 2"}
              onClick={() => setPassNum(2)}
            >
              {pass1Solved ? "Pass 2 (Refine)" : "Pass 2 (After P1)"}
            </button>
          </div>
        }
        tags={[
          {
            label: "Stationary Mic (Exact Head Center)",
            tone: "ok",
            tooltip: "Step out of the car seat and place the mic capsule at the exact center of your head (within 2 inches matters for tweeters).",
          },
          {
            label: `Timing Ref: ${timingRefLabel}`,
            tone: "warn",
            tooltip: `Keep ONLY ${timingRefLabel} and the channel under test unmuted — mute every other speaker. When measuring ${timingRefLabel} itself, mute all other channels.`,
          },
          {
            label: "TA Deltas Over Step 4 Ruler · VOL LOCK",
            tone: "info",
            tooltip:
              "Calculated values are fine delta adjustments added on top of your Step 4 Ruler TA baseline. Measure at comfortably loud locked volume (UTT's 15 dB SNR check alerts you if too quiet).",
          },
        ]}
        guideContent={
          <ol style={{ margin: 0, paddingLeft: "1.2rem", display: "grid", gap: "0.28rem", fontSize: "0.84rem" }}>
            <li>
              <strong>Exact Head-Center Placement (Comfortably Loud Volume):</strong> Get out of the driver seat and
              mount the mic capsule at the exact center of your head. Even 2 inches off skews tweeter arrival timing. Keep
              your volume comfortably loud and locked (Steps 0 &amp; 3 are the only max-clean-volume steps — UTT&apos;s
              15 dB SNR check will alert you if it is too quiet).
            </li>
            <li>
              <strong>Consistent Timing-Ref Muting:</strong> Select a tweeter (recommended) or midrange timing
              reference below. During each sweep, keep <strong>ONLY your selected Timing Reference AND the single speaker
              being measured unmuted</strong> (mute all other channels). When sweeping the timing-reference speaker
              itself, mute every other channel.
            </li>
            <li>
              <strong>Sweep Pass {passNum}, Then Calculate Deltas:</strong> Sweep every non-subwoofer speaker, then click{" "}
              <strong>Calculate Pass {passNum} Deltas</strong> below. All delays shown are{" "}
              <strong>delta adjustments applied on top of your Step 4 Ruler TA baseline</strong>. Subwoofers stay on
              Ruler delay until Step 8 Phase.
            </li>
            <li>
              <strong>Midbass Impulse Limitation:</strong> Cabin reflections frequently blur midbass impulse peaks. It
              is completely okay to click <strong>Skip Midbass</strong> and keep your Step 4 Ruler delay if midbass
              refuses to lock cleanly — ultra-precise millisecond TA on midbass is less critical than on tweeters and
              midranges due to midbass&apos;s much longer acoustic wavelengths.
            </li>
          </ol>
        }
      >
        <div className="row" style={{ justifyContent: "space-between", flexWrap: "wrap", gap: "0.6rem" }}>
          <label className="row" style={{ gap: "0.5rem", fontSize: "0.83rem", color: "var(--text-muted)" }}>
            <span>Acoustic Timing Reference (Tweeter Recommended)</span>
            <InfoTip
              label="Why tweeter or midrange timing reference"
              text="Tweeters (or midrange as fallback) produce crisp high-frequency timing chirps without USB clock drift. Subwoofers and midbass cannot resolve millisecond chirps cleanly."
            />
            <select value={timingRefId} onChange={(e) => handleTimingRefChange(e.target.value)}>
              {validTimingRefs.map((c) => (
                <option key={c.id} value={c.id}>
                  {c.label} ({c.driver_type === "tweeter" ? "Tweeter · Recommended" : "Midrange · Fallback"})
                </option>
              ))}
            </select>
          </label>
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
              Skip Midbass Pair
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
            const dInfo = delayDeltas[ch.id];
            return (
              <div
                key={ch.id}
                className={`ch-row ${isMidbass && midbassBlurred && !midbassSkipped ? "warn" : ""}`}
                style={{ opacity: isSub || (isMidbass && midbassSkipped) ? 0.65 : 1 }}
              >
                <div className="row" style={{ gap: "0.45rem", flexWrap: "wrap" }}>
                  <strong>{ch.label}</strong>
                  <span className="badge muted">
                    {dInfo
                      ? `Base ${dInfo.before_ms.toFixed(2)} ms · Δ ${dInfo.delta_ms >= 0 ? "+" : ""}${dInfo.delta_ms.toFixed(2)} ms → ${dInfo.after_ms.toFixed(2)} ms`
                      : `Ruler Base ${ch.dsp_state.delay_ms.toFixed(2)} ms`}
                  </span>
                  {timingRefId === ch.id && <span className="badge info">Timing Ref (Keep Unmuted)</span>}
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
                        Re-enable Midbass Pair
                      </button>
                    )
                  ) : (
                    <>
                      {isFirstMidbass && (
                        <button className="btn sm" onClick={handleSkipMidbass}>
                          Skip Midbass Pair
                        </button>
                      )}
                      <button
                        className={`btn ${tr ? "" : "primary"}`}
                        disabled={measuringId !== null}
                        onClick={() => handleMeasureWithPrompt(ch)}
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

        {/* Calculate placed BELOW measurement list */}
        <div className="row" style={{ justifyContent: "flex-end" }}>
          <button
            className="btn primary"
            onClick={handleSolveTa}
            title="Press after taking measurements"
          >
            Calculate Pass {passNum} Deltas
          </button>
        </div>

        {selectedPlot && <AcousticChart plot={selectedPlot} mode="impulse" />}
        {dspCard && <ManualDspCard card={dspCard} />}

        <DetailFlap summary="Ear-Check Sanity Loop (Guided Pair Verification)">
          <p className="muted" style={{ marginTop: 0 }}>
            Select a pair below to verify unmuting, then play center clicks and mark where the image sits.
          </p>
          <div className="row">
            <select aria-label="Ear check pair" value={earPair} onChange={(e) => handleEarPairSelect(e.target.value)}>
              {stereoPairs.map((pk) => (
                <option key={pk} value={pk}>
                  {pk} {pk === "midbass" ? "(Impulse less reliable)" : ""}
                </option>
              ))}
            </select>
            <button
              type="button"
              className="btn sm"
              onClick={() =>
                setMutePrompt({
                  targetLabel: `${earPair} stereo pair (both L & R)`,
                  pairKey: earPair,
                  actionLabel: "Play Center Clicks",
                  onReady: () => api.startSignal("impulse_click", -20).catch(() => {}),
                })
              }
            >
              Play Clicks (Guided)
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
          <div className="step-footer-actions">
            <button
              type="button"
              className="btn"
              onClick={() => setPassNum((p) => (p === 1 ? 2 : 1))}
              disabled={!pass1Solved && passNum === 1}
              title={pass1Solved ? "Switch between Pass 1 and Pass 2 refinement" : "Calculate Pass 1 Deltas first"}
            >
              {passNum === 1 ? "Pass 2 / Iterate TA" : "Back to Pass 1"}
            </button>
            <button className="btn primary" onClick={() => onJumpToStep(6)}>
              Continue to Step 6 →
            </button>
          </div>
        </div>
      </StepShell>
    </>
  );
}
