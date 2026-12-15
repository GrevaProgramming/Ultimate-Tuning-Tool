import { useEffect, useState } from "react";
import {
  api,
  ChannelConfig,
  DspInstructionCard,
  EarCheckResult,
  isRewNotRunningError,
  RewDetectionStatus,
  SnrCheckResult,
  TracePlotData,
  TraceRecord,
  TuningSession,
} from "../api/client";
import { AcousticChart } from "../components/AcousticChart";
import { AllHiddenChartPlaceholder, ChannelLegendBar } from "../components/ChannelLegendBar";
import { ChannelMutePrompt, isFastModeEnabled, MutePromptTarget } from "../components/ChannelMutePrompt";
import { DetailFlap, InfoTip } from "../components/Disclosure";
import { ManualDspCard } from "../components/ManualDspCard";
import { RewOfflineBanner } from "../components/RewOfflineBanner";
import { StepShell } from "../components/StepShell";
import { SweepLevelBanner } from "../components/SweepLevelBanner";
import { soloChannelInHiddenSet, toggleChannelInHiddenSet } from "../utils/channelVisibility";
import { formatTweeterReflectionDistances } from "../utils/hpfCurveFit";

const SPEAKER_COLORS = [
  "#38bdf8",
  "#f59e0b",
  "#34d399",
  "#a78bfa",
  "#ff8ca0",
  "#fb923c",
  "#2dd4bf",
  "#facc15",
];

interface Props {
  session: TuningSession;
  useMock: boolean;
  rewStatus?: RewDetectionStatus | null;
  onRewStatusChange?: (s: RewDetectionStatus) => void;
  onGoToSetup?: () => void;
  onSessionUpdate: (s: TuningSession) => void;
  onJumpToStep: (step: number) => void;
}

export function Step5ImpulseTa({
  session,
  useMock,
  rewStatus,
  onRewStatusChange,
  onGoToSetup,
  onSessionUpdate,
  onJumpToStep,
}: Props) {
  const [passNum, setPassNum] = useState<1 | 2>(1);
  const [traces, setTraces] = useState<TraceRecord[]>([]);
  const [measuringId, setMeasuringId] = useState<string | null>(null);
  const [hiddenChannels, setHiddenChannels] = useState<Set<string>>(() => new Set());
  const [plotsByChannel, setPlotsByChannel] = useState<Record<string, TracePlotData>>({});
  const [pass2TweeterPlots, setPass2TweeterPlots] = useState<Record<string, TracePlotData>>({});
  const [rewOfflineErr, setRewOfflineErr] = useState(false);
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

  const [snrByChannel, setSnrByChannel] = useState<Record<string, SnrCheckResult>>({});
  const [sweepLevelAlert, setSweepLevelAlert] = useState<{
    warning: string;
    action: "turn_up" | "turn_down" | null;
    channel: ChannelConfig;
  } | null>(null);
  const [safetyWarnings, setSafetyWarnings] = useState<string[]>([]);
  const [earPair, setEarPair] = useState<string>("tweeter");
  const [earResult, setEarResult] = useState<EarCheckResult | null>(null);
  const [taWarnings, setTaWarnings] = useState<string[]>([]);
  const [mutePrompt, setMutePrompt] = useState<MutePromptTarget | null>(null);
  const [err, setErr] = useState<string | null>(null);

  const pass1Solved = Boolean(session.last_ta_solve_sig && session.last_ta_solve_sig["1"]);
  const pass2Solved = Boolean(session.last_ta_solve_sig && session.last_ta_solve_sig["2"]);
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
    const lpTraces = all.filter((t) => t.stage === "lp_ta_pass1" || t.stage === "lp_ta_pass2");
    setTraces(lpTraces);
    const stageFilter = passNum === 1 ? "lp_ta_pass1" : "lp_ta_pass2";
    const passLatest = new Map<string, TraceRecord>();
    const pass2LatestTw = new Map<string, TraceRecord>();
    const twIds = new Set(session.channels.filter((c) => c.driver_type === "tweeter").map((c) => c.id));
    for (const tr of lpTraces) {
      if (tr.stage === stageFilter) {
        passLatest.set(tr.channel_id, tr);
      }
      if (tr.stage === "lp_ta_pass2" && twIds.has(tr.channel_id)) {
        pass2LatestTw.set(tr.channel_id, tr);
      }
    }
    const nextSnr: Record<string, SnrCheckResult> = {};
    for (const [chId, tr] of passLatest.entries()) {
      if (tr.snr_passed !== undefined && tr.snr_passed !== null) {
        nextSnr[chId] = {
          baseline_available: (tr.snr_margin_db !== null && tr.snr_margin_db !== undefined) || tr.snr_passed === false,
          passed: Boolean(tr.snr_passed),
          signal_median_db: 0,
          ambient_median_db: null,
          snr_margin_db: tr.snr_margin_db ?? null,
          min_required_margin_db: 15,
          eval_band_hz: [80, 12000],
          warning: tr.snr_passed ? null : tr.snr_warning ?? "SNR LOW — increase volume and re-sweep.",
        };
      }
    }
    setSnrByChannel(nextSnr);

    const [entries, p2TwEntries] = await Promise.all([
      Promise.all(
        Array.from(passLatest.entries()).map(async ([chId, tr]) => {
          try {
            const p = await api.getTracePlot(session.session_id, tr.trace_id);
            return [chId, p] as const;
          } catch {
            return null;
          }
        })
      ),
      Promise.all(
        Array.from(pass2LatestTw.entries()).map(async ([chId, tr]) => {
          try {
            const p = await api.getTracePlot(session.session_id, tr.trace_id);
            return [chId, p] as const;
          } catch {
            return null;
          }
        })
      ),
    ]);
    const nextPlots: Record<string, TracePlotData> = {};
    for (const item of entries) {
      if (item) nextPlots[item[0]] = item[1];
    }
    const nextP2Tw: Record<string, TracePlotData> = {};
    for (const item of p2TwEntries) {
      if (item) nextP2Tw[item[0]] = item[1];
    }
    setPlotsByChannel(nextPlots);
    setPass2TweeterPlots(nextP2Tw);
  };

  const channelSig = session.channels.map((c) => c.id).join(",");

  useEffect(() => {
    setHiddenChannels(new Set());
  }, [session.session_id, channelSig]);

  useEffect(() => {
    loadTraces();
  }, [session.session_id, passNum]);

  const executeMeasure = async (ch: ChannelConfig) => {
    setErr(null);
    setRewOfflineErr(false);
    setSweepLevelAlert(null);
    setSafetyWarnings([]);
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
      if (res.snr_check) {
        setSnrByChannel((prev) => ({ ...prev, [ch.id]: res.snr_check! }));
      } else if (res.sweep_level_warning) {
        setSnrByChannel((prev) => ({
          ...prev,
          [ch.id]: {
            baseline_available: false,
            passed: false,
            signal_median_db: 0,
            ambient_median_db: null,
            snr_margin_db: null,
            min_required_margin_db: 15,
            eval_band_hz: [80, 12000],
            warning: res.sweep_level_warning ?? "SNR LOW — increase volume and re-sweep.",
          },
        }));
      }
      if (res.sweep_level_warning) {
        setSweepLevelAlert({
          warning: res.sweep_level_warning,
          action: res.recommended_volume_action ?? null,
          channel: ch,
        });
      }
      if (res.safety_warnings?.length) {
        setSafetyWarnings(res.safety_warnings);
      }
      if (ch.driver_type === "midbass" && res.impulse_blurred) {
        setMidbassBlurred(true);
      }
      await loadTraces();
      if (res.trace) {
        const plot = await api.getTracePlot(session.session_id, res.trace.trace_id);
        setPlotsByChannel((prev) => ({ ...prev, [ch.id]: plot }));
        if (passNum === 2 && ch.driver_type === "tweeter") {
          setPass2TweeterPlots((prev) => ({ ...prev, [ch.id]: plot }));
        }
      }
    } catch (ex) {
      if (isRewNotRunningError(ex)) {
        setRewOfflineErr(true);
      } else {
        setErr(ex instanceof Error ? ex.message : String(ex));
      }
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
  const latestSnr = Object.values(snrByChannel).find((s) => s.warning) || Object.values(snrByChannel)[0] || null;
  const allEtcSeries = session.channels.flatMap((ch, idx) => {
    if (ch.driver_type === "subwoofer" || (ch.driver_type === "midbass" && midbassSkipped)) return [];
    const plot = plotsByChannel[ch.id];
    if (!plot?.impulse) return [];
    return [{ id: ch.id, label: ch.label, color: SPEAKER_COLORS[idx % SPEAKER_COLORS.length], plot }];
  });
  const allEtcIds = allEtcSeries.map((s) => s.id);
  const visibleEtcSeries = allEtcSeries.filter((s) => !hiddenChannels.has(s.id));
  const toggleChannel = (chId: string) =>
    setHiddenChannels((prev) => toggleChannelInHiddenSet(prev, chId, allEtcIds));
  const soloChannel = (chId: string) => setHiddenChannels(soloChannelInHiddenSet(chId, allEtcIds));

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

        <RewOfflineBanner
          visible={(!useMock && Boolean(rewStatus && !rewStatus.api_reachable)) || rewOfflineErr}
          onLaunched={(st) => {
            setRewOfflineErr(false);
            onRewStatusChange?.(st);
          }}
          onGoToSetup={onGoToSetup}
        />

        {err && <div className="banner danger">{err}</div>}
        {!sweepLevelAlert?.warning && latestSnr?.warning && <div className="banner warn">{latestSnr.warning}</div>}
        <SweepLevelBanner
          warning={sweepLevelAlert?.warning}
          action={sweepLevelAlert?.action}
          busy={measuringId !== null}
          onResweep={sweepLevelAlert ? () => executeMeasure(sweepLevelAlert.channel) : undefined}
        />
        {safetyWarnings.map((w, i) => (
          <div key={`ta-sw-${i}`} className="banner warn">
            <strong>Sweep Safety Check:</strong> {w}
          </div>
        ))}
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
          {session.channels.map((ch, idx) => {
            const stageFilter = passNum === 1 ? "lp_ta_pass1" : "lp_ta_pass2";
            const tr = traces.filter((t) => t.channel_id === ch.id && t.stage === stageFilter).pop();
            const isSub = ch.driver_type === "subwoofer";
            const isMidbass = ch.driver_type === "midbass";
            const isFirstMidbass =
              isMidbass && session.channels.find((c) => c.driver_type === "midbass")?.id === ch.id;
            const dInfo = delayDeltas[ch.id];
            const snr = snrByChannel[ch.id];
            const color = SPEAKER_COLORS[idx % SPEAKER_COLORS.length];
            const hasPlot = Boolean(plotsByChannel[ch.id]?.impulse);
            const isHidden = hasPlot && !isSub && !(isMidbass && midbassSkipped) && hiddenChannels.has(ch.id);
            return (
              <div
                key={ch.id}
                className={`ch-row ${isMidbass && midbassBlurred && !midbassSkipped ? "warn" : ""}`}
                style={{
                  opacity: isSub || (isMidbass && midbassSkipped) ? 0.65 : isHidden ? 0.72 : 1,
                }}
              >
                <div className="row" style={{ gap: "0.45rem", flexWrap: "wrap" }}>
                  {hasPlot && !isSub && !(isMidbass && midbassSkipped) ? (
                    <button
                      type="button"
                      onClick={() => toggleChannel(ch.id)}
                      onDoubleClick={() => soloChannel(ch.id)}
                      title={
                        isHidden
                          ? "Click to show this speaker on the ETC graph · Double-click to solo"
                          : "Click to hide this speaker from the ETC graph · Double-click to solo"
                      }
                      style={{
                        display: "inline-flex",
                        alignItems: "center",
                        gap: "0.45rem",
                        background: "transparent",
                        border: "none",
                        padding: 0,
                        color: "inherit",
                        cursor: "pointer",
                        font: "inherit",
                      }}
                    >
                      <span
                        style={{
                          width: 9,
                          height: 9,
                          borderRadius: "999px",
                          background: color,
                          opacity: isHidden ? 0.35 : 1,
                          display: "inline-block",
                          flexShrink: 0,
                        }}
                      />
                      <strong>{ch.label}</strong>
                    </button>
                  ) : (
                    <strong>{ch.label}</strong>
                  )}
                  {isHidden && <span className="badge muted">Hidden</span>}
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
                    <button
                      type="button"
                      className={`badge ${isHidden ? "muted" : "ok"}`}
                      style={{ cursor: "pointer", border: "none" }}
                      title={isHidden ? "Click to show this speaker on the ETC graph" : "Click to show/hide this speaker on the ETC graph"}
                      onClick={() => toggleChannel(ch.id)}
                    >
                      Peak {tr.peak_time_ms?.toFixed(2) ?? "?"} ms
                    </button>
                  )}
                  {snr && !isSub && !(isMidbass && midbassSkipped) && (
                    !snr.passed ? (
                      <span className="badge warn" title={snr.warning || "SNR LOW — turn volume up and re-sweep"}>
                        SNR LOW{snr.snr_margin_db != null ? ` (${snr.snr_margin_db >= 0 ? "+" : ""}${snr.snr_margin_db.toFixed(1)} dB)` : ""}
                      </span>
                    ) : snr.baseline_available && snr.snr_margin_db != null ? (
                      <span className="badge ok">SNR +{snr.snr_margin_db.toFixed(1)} dB</span>
                    ) : null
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

        {(() => {
          const stageFilter = passNum === 1 ? "lp_ta_pass1" : "lp_ta_pass2";
          const rows = session.channels.flatMap((ch) => {
            if (ch.driver_type === "subwoofer" || (ch.driver_type === "midbass" && midbassSkipped)) return [];
            const tr = traces.filter((t) => t.channel_id === ch.id && t.stage === stageFilter).pop();
            if (!tr || tr.peak_time_ms == null) return [];
            const rawMs = tr.peak_time_ms;
            const dInfo = delayDeltas[ch.id];
            const appliedDelayMs = Math.max(0, dInfo ? dInfo.after_ms : ch.dsp_state.delay_ms);
            return [{ ch, rawMs, appliedDelayMs }];
          });
          if (rows.length === 0) return null;

          const minRaw = Math.min(...rows.map((r) => r.rawMs));
          const maxRaw = Math.max(...rows.map((r) => r.rawMs));
          const syncLineVal = Math.max(maxRaw, ...rows.map((r) => r.rawMs + r.appliedDelayMs));
          const axisMin = Math.min(0, minRaw);
          const axisSpan = Math.max(0.5, syncLineVal - axisMin) * 1.08;
          const pct = (v: number) => Math.max(0, Math.min(100, ((v - axisMin) / axisSpan) * 100));
          const syncPct = pct(syncLineVal);

          return (
            <div className="card sub" style={{ display: "flex", flexDirection: "column", gap: "0.55rem" }}>
              <div className="row" style={{ justifyContent: "space-between", flexWrap: "wrap", gap: "0.4rem" }}>
                <strong style={{ fontSize: "0.86rem", color: "var(--text-heading)" }}>
                  Time Alignment Arrival Diagram
                </strong>
                <span className="muted mono" style={{ fontSize: "0.75rem" }}>
                  Acoustic Sync Line @ {syncLineVal.toFixed(2)} ms · Teal = Raw Arrival · Amber = Applied DSP Delay
                </span>
              </div>
              <div style={{ position: "relative", display: "flex", flexDirection: "column", gap: "0.45rem" }}>
                {rows.map(({ ch, rawMs, appliedDelayMs }) => {
                  const neededSyncMs = Math.max(0, syncLineVal - rawMs);
                  const shownDelayMs = appliedDelayMs > 0.005 ? appliedDelayMs : neededSyncMs;
                  const arrivalPct = pct(rawMs);
                  const totalPct = Math.min(syncPct, pct(rawMs + shownDelayMs));
                  const delayWidthPct = Math.max(0, totalPct - arrivalPct);
                  const rawCm = Math.round(rawMs * 34.3 * 10) / 10;
                  const rawIn = Math.round((rawCm / 2.54) * 10) / 10;
                  const delayCm = Math.round(shownDelayMs * 34.3 * 10) / 10;
                  const delayIn = Math.round((delayCm / 2.54) * 10) / 10;
                  return (
                    <div key={`ta-diag-${ch.id}`} style={{ display: "flex", flexDirection: "column", gap: "0.18rem" }}>
                      <div className="row" style={{ justifyContent: "space-between", fontSize: "0.75rem" }}>
                        <strong>{ch.label}</strong>
                        <span className="mono muted">
                          Raw {rawMs.toFixed(2)} ms ({rawCm} cm / {rawIn} in)
                          {shownDelayMs > 0.01
                            ? ` · Applied DSP Delay (+${shownDelayMs.toFixed(2)} ms / +${delayCm} cm · +${delayIn} in)`
                            : " · Farthest Ref (0.00 ms)"}
                        </span>
                      </div>
                      <div
                        style={{
                          position: "relative",
                          height: "14px",
                          borderRadius: "4px",
                          background: "rgba(255,255,255,0.06)",
                          overflow: "hidden",
                        }}
                      >
                        <div
                          style={{
                            position: "absolute",
                            left: 0,
                            top: 0,
                            bottom: 0,
                            width: `${arrivalPct.toFixed(1)}%`,
                            background: "rgba(92, 225, 230, 0.55)",
                          }}
                        />
                        {delayWidthPct > 0.5 && (
                          <div
                            style={{
                              position: "absolute",
                              left: `${arrivalPct.toFixed(1)}%`,
                              top: 0,
                              bottom: 0,
                              width: `${delayWidthPct.toFixed(1)}%`,
                              background: "rgba(229, 169, 59, 0.68)",
                              borderLeft: "1px solid rgba(255,255,255,0.45)",
                            }}
                          />
                        )}
                        <div
                          title={`Acoustic Sync Line (${syncLineVal.toFixed(2)} ms)`}
                          style={{
                            position: "absolute",
                            left: `${syncPct.toFixed(1)}%`,
                            top: 0,
                            bottom: 0,
                            width: "2px",
                            background: "#7ee2b8",
                          }}
                        />
                      </div>
                    </div>
                  );
                })}
              </div>
            </div>
          );
        })()}

        {allEtcSeries.length > 0 && (
          <div style={{ display: "flex", flexDirection: "column", gap: "0.45rem" }}>
            {visibleEtcSeries.length === 0 ? (
              <AllHiddenChartPlaceholder
                count={allEtcSeries.length}
                onShowAll={() => setHiddenChannels(new Set())}
              />
            ) : (
              <AcousticChart
                plot={visibleEtcSeries.length === 1 ? visibleEtcSeries[0].plot : null}
                etcSeries={visibleEtcSeries}
                mode="impulse"
              />
            )}
            <ChannelLegendBar
              items={allEtcSeries}
              hiddenIds={hiddenChannels}
              onToggle={toggleChannel}
              onSolo={soloChannel}
              onShowAll={() => setHiddenChannels(new Set())}
            />
          </div>
        )}

        {(() => {
          const tweeters = session.channels.filter((c) => c.driver_type === "tweeter");
          const hasP1 = (cid: string) => traces.some((t) => t.channel_id === cid && t.stage === "lp_ta_pass1");
          const hasP2 = (cid: string) => traces.some((t) => t.channel_id === cid && t.stage === "lp_ta_pass2");
          const bothPassesComplete =
            pass1Solved &&
            pass2Solved &&
            tweeters.length > 0 &&
            tweeters.every((tw) => hasP1(tw.id) && hasP2(tw.id));
          if (!bothPassesComplete) return null;

          const leftTw = tweeters.find((c) => c.side === "left");
          const rightTw = tweeters.find((c) => c.side === "right");
          const leftDists = leftTw
            ? formatTweeterReflectionDistances(pass2TweeterPlots[leftTw.id]?.impulse?.early_reflections)
            : [];
          const rightDists = rightTw
            ? formatTweeterReflectionDistances(pass2TweeterPlots[rightTw.id]?.impulse?.early_reflections)
            : [];
          const leftMeasured = Boolean(leftTw && pass2TweeterPlots[leftTw.id]?.impulse);
          const rightMeasured = Boolean(rightTw && pass2TweeterPlots[rightTw.id]?.impulse);
          if (!leftTw && !rightTw) return null;

          return (
            <DetailFlap
              summary="Tweeter Reflections (ADVANCED)"
              badge={`${leftDists.length + rightDists.length} detected`}
              defaultOpen={false}
            >
              {leftMeasured || rightMeasured ? (
                leftDists.length === 0 && rightDists.length === 0 ? (
                  <p style={{ margin: 0, fontSize: "0.82rem", lineHeight: 1.5, color: "#7ee2b8" }}>
                    No immediate boundary reflections detected within ~8 in (20 cm) of the tweeters—current placement
                    is clean for stereo imaging.
                  </p>
                ) : (
                  <p style={{ margin: 0, fontSize: "0.82rem", lineHeight: 1.5, color: "var(--text)" }}>
                    If you want to optimize the placement of your tweeters, we are currently detecting immediate
                    boundary reflections that can smear imaging at these extra path distances:{" "}
                    <strong>
                      {leftDists.length > 0 ? leftDists.join(", ") : leftMeasured ? "none within ~8 in" : "not yet measured"}
                    </strong>{" "}
                    for Left and{" "}
                    <strong>
                      {rightDists.length > 0
                        ? rightDists.join(", ")
                        : rightMeasured
                        ? "none within ~8 in"
                        : "not yet measured"}
                    </strong>{" "}
                    for Right. Moving or re-aiming your tweeters so reflective surfaces (dash, A-pillar, windshield,
                    gauge hood) at these distances are farther away could improve imaging.
                  </p>
                )
              ) : (
                <p className="muted" style={{ margin: 0, fontSize: "0.82rem" }}>
                  Sweep your Left and Right Tweeters above to detect immediate boundary reflections (0.10–0.60 ms /
                  ~1.4–8 in, &gt; -15 dB) and calculate extra path distances in cm and inches.
                </p>
              )}
            </DetailFlap>
          );
        })()}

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
