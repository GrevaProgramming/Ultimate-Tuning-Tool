import { useEffect, useRef, useState } from "react";
import {
  api,
  ChannelConfig,
  CrossoverPlotData,
  DspInstructionCard,
  isRewNotRunningError,
  RewDetectionStatus,
  SnrCheckResult,
  TracePlotData,
  TraceRecord,
  TuningSession,
} from "../api/client";
import { AcousticChart } from "../components/AcousticChart";
import { ChannelMutePrompt, isFastModeEnabled, MutePromptTarget } from "../components/ChannelMutePrompt";
import { DetailFlap } from "../components/Disclosure";
import { HpfThdChart, HpfThdPassPoint } from "../components/HpfThdChart";
import { ManualDspCard } from "../components/ManualDspCard";
import { RewOfflineBanner } from "../components/RewOfflineBanner";
import { StepShell } from "../components/StepShell";
import { VisualGuide } from "../components/VisualGuide";

interface Props {
  session: TuningSession;
  useMock: boolean;
  rewStatus?: RewDetectionStatus | null;
  onRewStatusChange?: (s: RewDetectionStatus) => void;
  onGoToSetup?: () => void;
  onSessionUpdate: (s: TuningSession) => void;
  onNext: () => void;
}

const DEFAULT_STARTING_HPF_HZ: Record<string, number> = {
  tweeter: 2500,
  midrange: 300,
  midbass: 80,
  subwoofer: 25,
  full_range: 120,
};

const HARD_HPF_FLOOR_HZ: Record<string, number> = {
  tweeter: 1500,
  midrange: 200,
  midbass: 50,
  subwoofer: 18,
  full_range: 60,
};

interface NearfieldGuidance {
  current_hpf_hz: number | null;
  recommended_hpf_hz: number;
  action: "raise" | "lower" | "hold";
  action_summary: string;
  distortion_spike_hz: number;
  crossover_thd_pct?: number | null;
  eval_window_hz: [number, number] | null;
  recommended_slope_db?: number;
  recommended_filter_type?: string;
  natural_rolloff_db_per_oct?: number;
  rationale: string;
}

export function Step3NearfieldCrossover({
  session,
  useMock,
  rewStatus,
  onRewStatusChange,
  onGoToSetup,
  onSessionUpdate,
  onNext,
}: Props) {
  const [traces, setTraces] = useState<TraceRecord[]>([]);
  const [distPlotByCh, setDistPlotByCh] = useState<Record<string, TracePlotData>>({});
  const [showHarmonics, setShowHarmonics] = useState<boolean>(true);
  const [activeChartChId, setActiveChartChId] = useState<string>("");
  const [measuringId, setMeasuringId] = useState<string | null>(null);
  const [currentHpfByChannel, setCurrentHpfByChannel] = useState<Record<string, number>>({});
  const [nfGuidanceByChannel, setNfGuidanceByChannel] = useState<Record<string, NearfieldGuidance>>({});
  const [recalcSlopeByChannel, setRecalcSlopeByChannel] = useState<
    Record<string, { hpf_hz: number; electrical_slope_db: number; electrical_type: string; natural_rolloff_db_per_oct: number }>
  >({});
  const [forgottenHpfWarn, setForgottenHpfWarn] = useState<string | null>(null);
  const [dspCard, setDspCard] = useState<DspInstructionCard | null>(null);
  const [clipWarning, setClipWarning] = useState<string | null>(null);
  const [snrResult, setSnrResult] = useState<SnrCheckResult | null>(null);
  const [safetyAlert, setSafetyAlert] = useState<{ missingHpf: boolean; warnings: string[] } | null>(null);
  const [safetyBlockMsg, setSafetyBlockMsg] = useState<string | null>(null);
  const [solveWarnings, setSolveWarnings] = useState<string[]>([]);
  const [mutePrompt, setMutePrompt] = useState<MutePromptTarget | null>(null);
  const [rewOfflineErr, setRewOfflineErr] = useState(false);
  const slopeDebounceRef = useRef<Record<string, number>>({});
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
      slopes_look_good?: boolean;
      status_message?: string | null;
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
    const nf = all.filter((t) => t.stage === "nearfield_distortion");
    setTraces(nf);
    if (!activeChartChId && nf.length > 0) {
      setActiveChartChId(nf[nf.length - 1].channel_id);
    } else if (!activeChartChId && pairReps.length > 0) {
      setActiveChartChId(pairReps[0].id);
    }
    setCurrentHpfByChannel((prev) => {
      const next = { ...prev };
      for (const ch of pairReps) {
        const latest = [...nf].reverse().find((t) => t.channel_id === ch.id);
        const floor = Math.max(ch.min_safe_hz, HARD_HPF_FLOOR_HZ[ch.driver_type] ?? ch.min_safe_hz);
        if (latest?.current_hpf_hz != null) {
          next[ch.id] = Math.max(floor, latest.current_hpf_hz);
        } else if (next[ch.id] == null) {
          next[ch.id] = Math.max(
            floor,
            ch.dsp_state.hpf_hz ?? DEFAULT_STARTING_HPF_HZ[ch.driver_type] ?? ch.min_safe_hz
          );
        }
      }
      return next;
    });
    const latestByCh = new Map<string, TraceRecord>();
    for (const t of nf) {
      latestByCh.set(t.channel_id, t);
    }
    const entries = await Promise.all(
      Array.from(latestByCh.entries()).map(async ([cid, tr]) => {
        try {
          const plt = await api.getTracePlot(session.session_id, tr.trace_id);
          return [cid, plt] as const;
        } catch {
          return null;
        }
      })
    );
    const nextPlots: Record<string, TracePlotData> = {};
    for (const entry of entries) {
      if (entry) nextPlots[entry[0]] = entry[1];
    }
    setDistPlotByCh(nextPlots);
  };

  useEffect(() => {
    loadTraces();
  }, [session.session_id, session.channels]);

  const scheduleSlopeRecalc = (ch: ChannelConfig, nextHpf: number, immediate = false) => {
    const floor = Math.max(ch.min_safe_hz, HARD_HPF_FLOOR_HZ[ch.driver_type] ?? ch.min_safe_hz);
    if (!Number.isFinite(nextHpf) || nextHpf < floor) return;
    if (slopeDebounceRef.current[ch.id]) {
      window.clearTimeout(slopeDebounceRef.current[ch.id]);
    }
    const run = async () => {
      try {
        const rec = await api.recalculateHpfSlope(session.session_id, ch.id, nextHpf);
        setRecalcSlopeByChannel((prev) => ({ ...prev, [ch.id]: rec }));
      } catch {
        // non-blocking advisory recalculation
      }
    };
    if (immediate) {
      void run();
    } else {
      slopeDebounceRef.current[ch.id] = window.setTimeout(() => void run(), 250);
    }
  };

  const executeMeasureNf = async (ch: ChannelConfig) => {
    setErr(null);
    setRewOfflineErr(false);
    setClipWarning(null);
    setSafetyAlert(null);
    setSafetyBlockMsg(null);
    setForgottenHpfWarn(null);
    setMeasuringId(ch.id);
    try {
      const floor = Math.max(ch.min_safe_hz, HARD_HPF_FLOOR_HZ[ch.driver_type] ?? ch.min_safe_hz);
      const rawCurHpf = currentHpfByChannel[ch.id] ?? ch.dsp_state.hpf_hz ?? DEFAULT_STARTING_HPF_HZ[ch.driver_type] ?? floor;
      const curHpf = Math.max(floor, Math.round(Number(rawCurHpf) || floor));
      const safeSweepStart = Math.max(ch.min_safe_hz, Math.round(curHpf * 0.5));
      const res = await api.measureNearfield(session.session_id, {
        channel_id: ch.id,
        start_freq_hz: safeSweepStart,
        end_freq_hz: ch.driver_type === "subwoofer" ? 250 : 20000,
        level_dbfs: -12,
        current_hpf_hz: curHpf,
        use_mock: useMock,
      });

      if (res.forgotten_hpf_warning) {
        setForgottenHpfWarn(res.forgotten_hpf_warning);
      }
      if (res.nearfield_hpf_guidance) {
        setNfGuidanceByChannel((prev) => ({ ...prev, [ch.id]: res.nearfield_hpf_guidance! }));
        if (
          res.nearfield_hpf_guidance.recommended_slope_db != null &&
          res.nearfield_hpf_guidance.recommended_filter_type
        ) {
          setRecalcSlopeByChannel((prev) => ({
            ...prev,
            [ch.id]: {
              hpf_hz: res.nearfield_hpf_guidance!.recommended_hpf_hz,
              electrical_slope_db: res.nearfield_hpf_guidance!.recommended_slope_db!,
              electrical_type: res.nearfield_hpf_guidance!.recommended_filter_type!,
              natural_rolloff_db_per_oct: res.nearfield_hpf_guidance!.natural_rolloff_db_per_oct ?? 0,
            },
          }));
        }
      }

      const wList = [...(res.safety_warnings || [])];
      if (res.missing_starter_hpf && !wList.some((w) => w.includes("Starter HPF"))) {
        wList.unshift("STOP — Starter HPF looks OFF! Go set your conservative starter HPF in your DSP before continuing.");
      }
      if (res.wrong_speaker_suspected && !wList.some((w) => w.includes("selected speaker"))) {
        wList.push("This doesn't look like the selected speaker — check your DSP mutes.");
      }
      if (res.missing_starter_hpf || res.wrong_speaker_suspected || wList.length > 0) {
        setSafetyAlert({ missingHpf: Boolean(res.missing_starter_hpf), warnings: wList });
      }

      if (res.clip_check?.clipped || !res.saved || !res.trace) {
        setClipWarning(
          res.clip_check?.warning || "Mic clipped — back your head unit down 1–2 clicks and re-measure."
        );
        const sessions = await api.listSessions();
        const refreshed = sessions.find((s) => s.session_id === session.session_id);
        if (refreshed) onSessionUpdate(refreshed);
        return;
      }

      setSnrResult(res.snr_check || null);
      setActiveChartChId(ch.id);
      await loadTraces();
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
      executeMeasureNf(ch);
      return;
    }
    setMutePrompt({
      targetLabel: ch.label,
      channelId: ch.id,
      actionLabel: `Measure Near-Field (${ch.label})`,
      onReady: () => executeMeasureNf(ch),
    });
  };

  const handleSolve = async (overrideSafety = false) => {
    setErr(null);
    setSafetyBlockMsg(null);
    try {
      const res = await api.solveLowerCrossovers(session.session_id, {}, overrideSafety);
      setAnalyses(res.analyses);
      setDspCard(res.dsp_card);
      setSolveWarnings(res.warnings || []);
      onSessionUpdate(res.session);
    } catch (ex) {
      const msg = ex instanceof Error ? ex.message : String(ex);
      if (!overrideSafety && (msg.includes("Starter HPF") || msg.includes("422"))) {
        setSafetyBlockMsg(msg);
      } else {
        setErr(msg);
      }
    }
  };

  const maxVolHint = session.gain_staging.head_unit_max_clean_volume
    ? ` (${session.gain_staging.head_unit_max_clean_volume})`
    : "";

  return (
    <>
      <ChannelMutePrompt
        sessionId={session.session_id}
        target={mutePrompt}
        onClose={() => setMutePrompt(null)}
      />

      <StepShell
        step={3}
        title="Near-Field THD & Lower Crossovers"
        subtitle="Start with a safe HPF, step downward until distortion rises, back up cleanly, then solve LR24 HPFs below."
        stepTitle="Near-Field & Lower Crossovers"
        tags={[
          {
            label: "Near-Field (2–5 cm)",
            tone: "ok",
            tooltip: "Hold the mic capsule 2–5 cm (1–2 inches) straight on-axis in front of the speaker dust cap.",
          },
          {
            label: "Mute All Other Speakers",
            tone: "warn",
            tooltip: "Mute every other channel in your DSP before each near-field measurement.",
          },
          {
            label: `Safe Downward Stepping · Max Clean Vol${maxVolHint}`,
            tone: "info",
            tooltip:
              "Steps 0 & 3 are the ONLY max-clean-volume steps (Steps 2 and 4–10 use comfortably loud volume). Start with a conservative HPF, lower in small steps until THD rises, then step back up cleanly.",
          },
        ]}
        guideContent={
          <div style={{ display: "flex", flexDirection: "column", gap: "0.65rem", fontSize: "0.84rem" }}>
            <ol style={{ margin: 0, paddingLeft: "1.2rem", display: "grid", gap: "0.25rem" }}>
              <li>
                <strong>Never Sweep Without a Safe Starting HPF:</strong> Keep your Step 0 conservative starter HPF active
                at first and position the mic 2–5 cm (1–2 inches) on-axis from one speaker per pair.
              </li>
              <li>
                <strong>Safe Downward-Stepping Method (Max Clean Volume):</strong> Steps 0 &amp; 3 are the{" "}
                <em>only</em> max-clean-volume steps. Take a near-field sweep at Max Clean Volume; if distortion reads
                clean, <strong>lower the HPF in small steps and repeat</strong> until distortion begins to rise sharply
                — then <strong>step back up to the last clean frequency</strong>. (Back volume down 1–2 clicks if UTT
                warns of mic clipping.)
              </li>
              <li>
                <strong>Solve Lower Crossovers (HPF ONLY):</strong> Press <strong>Solve Lower Crossovers</strong> below
                the rows and enter the final 24 dB/oct Linkwitz-Riley HPFs. Keep LPFs pending until Step 6 so Step 5
                impulse timing remains sharp.
              </li>
            </ol>
            <VisualGuide variant="nearfield" />
          </div>
        }
      >
        <RewOfflineBanner
          visible={(!useMock && Boolean(rewStatus && !rewStatus.api_reachable)) || rewOfflineErr}
          onLaunched={(st) => {
            setRewOfflineErr(false);
            onRewStatusChange?.(st);
          }}
          onGoToSetup={onGoToSetup}
        />

        {session.tuning_mode === "iterate" && (() => {
          const savedXo = session.channels.filter(
            (c) => c.dsp_state.hpf_hz != null || c.dsp_state.lpf_hz != null
          );
          const formatSlope = (hz: number | null, slope: number | null, type: string | null, kind: "HPF" | "LPF") => {
            if (hz == null) return null;
            const s = slope != null ? `${slope} dB/oct` : "24 dB/oct";
            const t = type?.toLowerCase().includes("butter") ? "BW" : "LR";
            return `${kind} ${Math.round(hz)} Hz @ ${s} ${t}`;
          };
          return (
            <div className="banner info" style={{ flexDirection: "column", alignItems: "flex-start", gap: "0.25rem" }}>
              <strong>Iterate Mode — Re-enable your saved crossovers before measuring THD:</strong>
              {savedXo.length > 0 ? (
                <div className="mono" style={{ fontSize: "0.78rem", lineHeight: 1.5 }}>
                  {savedXo
                    .map((c) => {
                      const parts = [
                        formatSlope(c.dsp_state.hpf_hz, c.dsp_state.hpf_slope_db, c.dsp_state.hpf_type, "HPF"),
                        formatSlope(c.dsp_state.lpf_hz, c.dsp_state.lpf_slope_db, c.dsp_state.lpf_type, "LPF"),
                      ].filter(Boolean);
                      return `${c.label}: ${parts.join(" / ")}`;
                    })
                    .join(" · ")}
                </div>
              ) : (
                <div style={{ fontSize: "0.8rem" }}>
                  Enter your saved HPF settings in Setup (Step 01) or set a conservative starter HPF below before sweeping.
                </div>
              )}
            </div>
          );
        })()}

        {err && <div className="banner danger">{err}</div>}
        {safetyAlert && (
          <div
            className={`banner ${safetyAlert.missingHpf ? "danger" : "warn"}`}
            style={{ flexDirection: "column", alignItems: "stretch", gap: "0.3rem" }}
          >
            {safetyAlert.warnings.map((w, i) => (
              <div key={`nf-sa-${i}`}>
                <strong>{safetyAlert.missingHpf ? "DRIVER SAFETY STOP:" : "Sweep Safety Check:"}</strong> {w}
              </div>
            ))}
          </div>
        )}
        {safetyBlockMsg && (
          <div className="banner danger" style={{ justifyContent: "space-between", flexWrap: "wrap", gap: "0.5rem" }}>
            <span>
              <strong>Safety Block:</strong> {safetyBlockMsg}
            </span>
            <button type="button" className="btn sm" onClick={() => handleSolve(true)}>
              Override Safety Block &amp; Solve Anyway
            </button>
          </div>
        )}
        {clipWarning && (
          <div className="banner danger">
            <strong>Mic Clipping:</strong> {clipWarning}
          </div>
        )}
        {forgottenHpfWarn && (
          <div className="banner warn">
            <strong>DSP Check:</strong> {forgottenHpfWarn}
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
            const guidance = nfGuidanceByChannel[ch.id];
            const autoClippedEarlier = Boolean(session.mic_clipped_backoff_pairs?.[ch.pair_key]);
            const hardFloor = Math.max(ch.min_safe_hz, HARD_HPF_FLOOR_HZ[ch.driver_type] ?? ch.min_safe_hz);
            const currentHpf =
              currentHpfByChannel[ch.id] ?? ch.dsp_state.hpf_hz ?? DEFAULT_STARTING_HPF_HZ[ch.driver_type] ?? hardFloor;
            return (
              <div key={ch.id} className="ch-row">
                <div style={{ flex: "1 1 260px" }}>
                  <div className="row" style={{ gap: "0.45rem", flexWrap: "wrap" }}>
                    <strong>{ch.label}</strong>
                    <span className="badge muted">{ch.pair_key}</span>
                    {nfTrace && <span className="badge ok">Measured</span>}
                    {autoClippedEarlier && <span className="badge info">Conservative Margin</span>}
                    {analysis?.slopes_look_good && (
                      <span className="badge ok">{analysis.status_message || "Slopes look good — no change needed"}</span>
                    )}
                  </div>
                  {guidance && (
                    <div className="row" style={{ gap: "0.45rem", marginTop: "0.28rem", flexWrap: "wrap" }}>
                      <span
                        className={`badge ${
                          guidance.action === "raise" ? "warn" : guidance.action === "lower" ? "info" : "ok"
                        }`}
                      >
                        {guidance.action_summary}
                      </span>
                      {guidance.recommended_hpf_hz !== currentHpf && (
                        <button
                          type="button"
                          className="btn sm"
                          style={{ padding: "0.14rem 0.45rem", fontSize: "0.73rem" }}
                          onClick={() => {
                            const nextHz = guidance.recommended_hpf_hz;
                            setCurrentHpfByChannel((prev) => ({ ...prev, [ch.id]: nextHz }));
                            scheduleSlopeRecalc(ch, nextHz, true);
                          }}
                        >
                          Set {guidance.recommended_hpf_hz} Hz
                        </button>
                      )}
                    </div>
                  )}
                  {recalcSlopeByChannel[ch.id] && (
                    <div className="muted mono" style={{ marginTop: "0.22rem", fontSize: "0.76rem" }}>
                      Updated Electrical Filter @ {Math.round(recalcSlopeByChannel[ch.id].hpf_hz)} Hz:{" "}
                      <strong style={{ color: "var(--text-heading)" }}>
                        {recalcSlopeByChannel[ch.id].electrical_slope_db} dB/oct{" "}
                        {recalcSlopeByChannel[ch.id].electrical_type}
                      </strong>{" "}
                      (natural roll-off ~{recalcSlopeByChannel[ch.id].natural_rolloff_db_per_oct} dB/oct → ~24 dB/oct acoustic)
                    </div>
                  )}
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
                <div className="row" style={{ gap: "0.45rem" }}>
                  <label className="row" style={{ gap: "0.3rem", fontSize: "0.78rem", color: "var(--text-muted)" }}>
                    <span>Current HPF (Hz)</span>
                    <input
                      type="number"
                      min={hardFloor}
                      max={10000}
                      aria-label={`${ch.label} Current HPF Hz`}
                      value={currentHpf}
                      onChange={(e) => {
                        const val = Number(e.target.value);
                        setCurrentHpfByChannel({
                          ...currentHpfByChannel,
                          [ch.id]: val,
                        });
                        scheduleSlopeRecalc(ch, val, false);
                      }}
                      style={{ width: "78px" }}
                    />
                  </label>
                  <button
                    className={`btn ${nfTrace ? "" : "primary"}`}
                    disabled={measuringId !== null}
                    onClick={() => handleMeasureWithPrompt(ch)}
                  >
                    {measuringId === ch.id ? "Measuring..." : nfTrace ? "Re-measure" : "Measure Near-Field"}
                  </button>
                </div>
              </div>
            );
          })}
        </div>

        {/* Solve placed BELOW measurements to match top-to-bottom workflow */}
        <div className="row" style={{ justifyContent: "flex-end" }}>
          <button
            className="btn primary"
            onClick={() => handleSolve(false)}
            title="Press after taking measurements"
          >
            Solve Lower Crossovers
          </button>
        </div>

        {(() => {
          const repsWithPts = pairReps.filter((c) =>
            traces.some((t) => t.channel_id === c.id && t.current_hpf_hz != null && t.crossover_thd_pct != null)
          );
          const chartCh = repsWithPts.find((c) => c.id === activeChartChId) || repsWithPts[0] || null;
          if (!chartCh) return null;
          const pts: HpfThdPassPoint[] = traces
            .filter((t) => t.channel_id === chartCh.id && t.current_hpf_hz != null && t.crossover_thd_pct != null)
            .map((t) => ({
              hpf_hz: Number(t.current_hpf_hz),
              thd_pct: Number(t.crossover_thd_pct),
              pass_number: t.pass_number,
              label: t.label,
            }));
          if (pts.length === 0) return null;
          const hardFloor = Math.max(chartCh.min_safe_hz, HARD_HPF_FLOOR_HZ[chartCh.driver_type] ?? chartCh.min_safe_hz);
          return (
            <div style={{ display: "flex", flexDirection: "column", gap: "0.45rem" }}>
              {repsWithPts.length > 1 && (
                <div className="row" style={{ gap: "0.35rem", flexWrap: "wrap" }}>
                  {repsWithPts.map((c) => (
                    <button
                      key={`nf-tab-${c.id}`}
                      type="button"
                      className={`btn sm ${c.id === chartCh.id ? "primary" : ""}`}
                      onClick={() => setActiveChartChId(c.id)}
                    >
                      {c.label}
                    </button>
                  ))}
                </div>
              )}
              <HpfThdChart
                speakerLabel={chartCh.label}
                points={pts}
                minFloorHz={hardFloor}
                currentHpfHz={currentHpfByChannel[chartCh.id]}
              />
            </div>
          );
        })()}

        {(() => {
          const distReps = pairReps.filter((c) => Boolean(distPlotByCh[c.id]?.distortion));
          const distCh = distReps.find((c) => c.id === activeChartChId) || distReps[0] || null;
          const distPlot = distCh ? distPlotByCh[distCh.id] : null;
          if (!distCh || !distPlot?.distortion) return null;
          const hasHarmonicCols = Boolean(
            distPlot.distortion.h2_pct?.length ||
              distPlot.distortion.h3_pct?.length ||
              distPlot.distortion.h5_pct?.length
          );
          return (
            <div className="card sub" style={{ display: "flex", flexDirection: "column", gap: "0.45rem" }}>
              <div className="row" style={{ justifyContent: "space-between", flexWrap: "wrap", gap: "0.4rem" }}>
                <div className="row" style={{ gap: "0.4rem", flexWrap: "wrap" }}>
                  <strong style={{ fontSize: "0.86rem" }}>Harmonic Distortion Breakdown</strong>
                  {distReps.length > 1 && (
                    <div className="row" style={{ gap: "0.25rem", flexWrap: "wrap" }}>
                      {distReps.map((c) => (
                        <button
                          key={`hd-tab-${c.id}`}
                          type="button"
                          className={`btn sm ${c.id === distCh.id ? "primary" : ""}`}
                          onClick={() => setActiveChartChId(c.id)}
                        >
                          {c.label}
                        </button>
                      ))}
                    </div>
                  )}
                </div>
                {hasHarmonicCols && (
                  <label className="row" style={{ gap: "0.3rem", fontSize: "0.76rem", cursor: "pointer" }}>
                    <input
                      type="checkbox"
                      checked={showHarmonics}
                      onChange={(e) => setShowHarmonics(e.target.checked)}
                    />
                    <span>H2 / H3 / H5 Harmonics</span>
                  </label>
                )}
              </div>
              <AcousticChart
                plot={distPlot}
                mode="distortion"
                markerHz={currentHpfByChannel[distCh.id]}
                showHarmonics={showHarmonics}
                titleOverride={`${distCh.label} — ${
                  hasHarmonicCols && showHarmonics ? "THD + Harmonics (H2/H3/H5)" : "Near-Field THD %"
                }`}
              />
            </div>
          );
        })()}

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
          <span />
          <button className="btn primary" onClick={onNext}>
            Continue to Step 4 →
          </button>
        </div>
      </StepShell>
    </>
  );
}
