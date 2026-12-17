import { useEffect, useState } from "react";
import {
  api,
  ChannelConfig,
  DspInstructionCard,
  isRewNotRunningError,
  RewDetectionStatus,
  SnrCheckResult,
  SolvePhaseResponse,
  SubAlignAdviceDto,
  SubAlignTrialDto,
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
import { OKABE_ITO_COLORS } from "../utils/peqCurves";

const SPEAKER_COLORS = OKABE_ITO_COLORS;

interface Props {
  session: TuningSession;
  useMock: boolean;
  rewStatus?: RewDetectionStatus | null;
  onRewStatusChange?: (status: RewDetectionStatus) => void;
  onGoToSetup?: () => void;
  onSessionUpdate: (s: TuningSession) => void;
  onNext?: () => void;
}

function SubAlignScatterSvg({
  trials,
  cycleMinMs,
  cycleMaxMs,
  bestDelayMs,
}: {
  trials: SubAlignTrialDto[];
  cycleMinMs: number;
  cycleMaxMs: number;
  bestDelayMs: number | null;
}) {
  if (trials.length === 0) return null;
  const w = 520;
  const h = 170;
  const padL = 50;
  const padR = 16;
  const padT = 20;
  const padB = 28;

  const allDelays = [cycleMinMs, cycleMaxMs, ...trials.map((t) => t.delay_ms)];
  const minX = Math.min(...allDelays) - 0.5;
  const maxX = Math.max(...allDelays) + 0.5;
  const spanX = Math.max(1.0, maxX - minX);

  const spls = trials.map((t) => t.crossover_band_spl_db);
  const minY = Math.floor(Math.min(...spls) - 1.5);
  const maxY = Math.ceil(Math.max(...spls) + 1.5);
  const spanY = Math.max(3.0, maxY - minY);

  const mapX = (d: number) => padL + ((d - minX) / spanX) * (w - padL - padR);
  const mapY = (y: number) => padT + (1 - (y - minY) / spanY) * (h - padT - padB);

  const yStep = spanY <= 6 ? 1 : spanY <= 14 ? 2 : 5;
  const yTicks: number[] = [];
  for (let y = Math.ceil(minY / yStep) * yStep; y <= maxY + 1e-6; y += yStep) {
    yTicks.push(y);
  }
  const xTicks = [0, 0.25, 0.5, 0.75, 1].map((frac) => minX + frac * spanX);

  return (
    <svg
      viewBox={`0 0 ${w} ${h}`}
      width="100%"
      height={h}
      role="img"
      aria-label="Subwoofer vs Midbass crossover band SPL across delay trials"
      style={{
        background: "#090a0c",
        border: "1px solid var(--border-hairline)",
        borderRadius: "6px",
      }}
    >
      {yTicks.map((db) => (
        <g key={`sa-y-${db}`}>
          <line
            x1={padL}
            y1={mapY(db)}
            x2={w - padR}
            y2={mapY(db)}
            stroke="rgba(255,255,255,0.06)"
            strokeDasharray="2 3"
          />
          <text
            x={padL - 6}
            y={mapY(db) + 3}
            textAnchor="end"
            fill="#8b94a3"
            fontSize="8.5"
            fontFamily="Cascadia Mono, Consolas, monospace"
          >
            {db} dB
          </text>
        </g>
      ))}
      <line x1={padL} y1={padT} x2={padL} y2={h - padB} stroke="rgba(255,255,255,0.12)" />

      {xTicks.map((ms, idx) => (
        <g key={`sa-x-${idx}`}>
          <line
            x1={mapX(ms)}
            y1={padT}
            x2={mapX(ms)}
            y2={h - padB}
            stroke="#1b1f26"
            strokeDasharray="2 3"
          />
          <text
            x={mapX(ms)}
            y={h - 9}
            textAnchor={idx === 0 ? "start" : idx === xTicks.length - 1 ? "end" : "middle"}
            fill="#8b94a3"
            fontSize="8.5"
            fontFamily="Cascadia Mono, Consolas, monospace"
          >
            {ms.toFixed(1)} ms
          </text>
        </g>
      ))}

      {/* Cycle Guard Dashed Bounds */}
      <line
        x1={mapX(cycleMinMs)}
        y1={padT}
        x2={mapX(cycleMinMs)}
        y2={h - padB}
        stroke="#475569"
        strokeDasharray="3 3"
      />
      <line
        x1={mapX(cycleMaxMs)}
        y1={padT}
        x2={mapX(cycleMaxMs)}
        y2={h - padB}
        stroke="#475569"
        strokeDasharray="3 3"
      />
      <text x={mapX(cycleMinMs) + 3} y={padT + 9} fill="#8b94a3" fontSize="8.5" fontFamily="Cascadia Mono, monospace">
        -{((cycleMaxMs - cycleMinMs) / 2).toFixed(1)} ms
      </text>
      <text x={mapX(cycleMaxMs) - 38} y={padT + 9} fill="#8b94a3" fontSize="8.5" fontFamily="Cascadia Mono, monospace">
        +{((cycleMaxMs - cycleMinMs) / 2).toFixed(1)} ms
      </text>

      {bestDelayMs != null && (
        <line
          x1={mapX(bestDelayMs)}
          y1={padT}
          x2={mapX(bestDelayMs)}
          y2={h - padB}
          stroke="#34d399"
          strokeWidth="1.2"
          strokeDasharray="2 2"
        />
      )}

      {trials.map((t) => {
        const cx = mapX(t.delay_ms);
        const cy = mapY(t.crossover_band_spl_db);
        const isBest = bestDelayMs != null && Math.abs(t.delay_ms - bestDelayMs) < 0.05;
        return (
          <g key={`${t.step_index}-${t.delay_ms}`}>
            <circle
              cx={cx}
              cy={cy}
              r={isBest ? 5.5 : 4}
              fill={t.inverted ? "#f59e0b" : "#34d399"}
              stroke={isBest ? "#f1f5f9" : "#090a0c"}
              strokeWidth={isBest ? 1.5 : 1}
            />
            <text
              x={cx}
              y={cy - 7}
              textAnchor="middle"
              fill="#cfd6e2"
              fontSize="8"
              fontFamily="Cascadia Mono, monospace"
            >
              #{t.step_index}
            </text>
          </g>
        );
      })}
    </svg>
  );
}

export function Step8PhaseAlignment({
  session,
  useMock,
  rewStatus,
  onRewStatusChange,
  onGoToSetup,
  onSessionUpdate,
  onNext,
}: Props) {
  const [traces, setTraces] = useState<TraceRecord[]>([]);
  const [passCount, setPassCount] = useState<number>(1);
  const [measuringId, setMeasuringId] = useState<string | null>(null);
  const [hiddenChannels, setHiddenChannels] = useState<Set<string>>(() => new Set());
  const [plotsByChannel, setPlotsByChannel] = useState<Record<string, TracePlotData>>({});
  const [rewOffline, setRewOffline] = useState(false);

  // Strict timing reference restriction: only Tweeters (recommended) or Midrange (fallback) — never sub/midbass.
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
  const [phaseReport, setPhaseReport] = useState<SolvePhaseResponse | null>(null);
  const [mutePrompt, setMutePrompt] = useState<MutePromptTarget | null>(null);
  const [err, setErr] = useState<string | null>(null);

  // Sub-to-Midbass Guided Summation / Inverted-Null Wizard state
  const subCh = session.channels.find((c) => c.driver_type === "subwoofer") || null;
  const mbChs = session.channels.filter((c) => c.driver_type === "midbass");
  const subLpfHz = subCh?.dsp_state.lpf_hz ?? null;
  const mbHpfList = mbChs.map((c) => c.dsp_state.hpf_hz).filter((v): v is number => v != null);
  const hasSessionXo = subLpfHz != null || mbHpfList.length > 0;
  const sessionXoHz =
    subLpfHz != null && mbHpfList.length > 0
      ? Number(((subLpfHz + mbHpfList.reduce((a, b) => a + b, 0) / mbHpfList.length) / 2).toFixed(1))
      : subLpfHz != null
      ? Number(subLpfHz.toFixed(1))
      : mbHpfList.length > 0
      ? Number((mbHpfList.reduce((a, b) => a + b, 0) / mbHpfList.length).toFixed(1))
      : 80;

  const [xoOverrideInput, setXoOverrideInput] = useState<string>("");
  const trimmedXo = xoOverrideInput.trim();
  const parsedXoNum = trimmedXo ? Number(trimmedXo) : NaN;
  const parsedXoOverride =
    Number.isFinite(parsedXoNum) && parsedXoNum >= 20 && parsedXoNum <= 250
      ? Number(parsedXoNum.toFixed(1))
      : null;

  const xoHz = parsedXoOverride ?? sessionXoHz;
  const evalBandLoHz = xoHz * Math.pow(2, -1 / 3);
  const evalBandHiHz = xoHz * Math.pow(2, 1 / 3);
  const baselineDelayMs = Number((subCh?.dsp_state.delay_ms ?? 0).toFixed(2));
  const halfCycleMs = Number((500 / xoHz).toFixed(2));
  const cycleMinMs = Number(Math.max(0, baselineDelayMs - halfCycleMs).toFixed(2));
  const cycleMaxMs = Number((baselineDelayMs + halfCycleMs).toFixed(2));

  const [subMode, setSubMode] = useState<"max_summation" | "inverted_null">("max_summation");
  const [trialDelayMs, setTrialDelayMs] = useState<number>(baselineDelayMs);
  const [trialInverted, setTrialInverted] = useState<boolean>(false);
  const [subTrials, setSubTrials] = useState<SubAlignTrialDto[]>([]);
  const [subAdvice, setSubAdvice] = useState<SubAlignAdviceDto | null>(null);
  const [subMeasuring, setSubMeasuring] = useState<boolean>(false);
  const [subApplying, setSubApplying] = useState<boolean>(false);
  const [subApplyCard, setSubApplyCard] = useState<DspInstructionCard | null>(null);
  const [subSnr, setSubSnr] = useState<SnrCheckResult | null>(null);
  const [subErr, setSubErr] = useState<string | null>(null);

  const timingRefCh = validTimingRefs.find((c) => c.id === timingRefId) || recommendedRef || null;
  const timingRefLabel = timingRefCh ? timingRefCh.label : "Timing Ref Tweeter";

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
    const phaseTraces = all.filter((t) => t.stage === "phase");
    setTraces(phaseTraces);

    const latestByCh = new Map<string, TraceRecord>();
    for (const tr of phaseTraces) {
      latestByCh.set(tr.channel_id, tr);
    }

    const nextSnr: Record<string, SnrCheckResult> = {};
    for (const [chId, tr] of latestByCh.entries()) {
      if (tr.snr_passed !== undefined && tr.snr_passed !== null) {
        nextSnr[chId] = {
          baseline_available: (tr.snr_margin_db !== null && tr.snr_margin_db !== undefined) || tr.snr_passed === false,
          passed: Boolean(tr.snr_passed),
          signal_median_db: 0,
          ambient_median_db: null,
          snr_margin_db: tr.snr_margin_db ?? null,
          min_required_margin_db: 15,
          eval_band_hz: [80, 12000],
          warning: tr.snr_passed ? null : tr.snr_warning ?? "SNR LOW — increase volume and re-measure.",
        };
      }
    }
    setSnrByChannel(nextSnr);

    const entries = await Promise.all(
      Array.from(latestByCh.entries()).map(async ([chId, tr]) => {
        try {
          const p = await api.getTracePlot(session.session_id, tr.trace_id);
          return [chId, p] as const;
        } catch {
          return null;
        }
      })
    );
    const nextPlots: Record<string, TracePlotData> = {};
    for (const item of entries) {
      if (item) nextPlots[item[0]] = item[1];
    }
    setPlotsByChannel(nextPlots);
  };

  const channelSig = session.channels.map((c) => c.id).join(",");

  useEffect(() => {
    setHiddenChannels(new Set());
  }, [session.session_id, channelSig]);

  useEffect(() => {
    loadTraces();
  }, [session.session_id]);

  const executeMeasurePhase = async (ch: ChannelConfig) => {
    setErr(null);
    setRewOffline(false);
    setSweepLevelAlert(null);
    setSafetyWarnings([]);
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
            warning: res.sweep_level_warning ?? "SNR LOW — increase volume and re-measure.",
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
      } else if (res.wrong_speaker_suspected) {
        setSafetyWarnings(["This doesn't look like the selected speaker — check your DSP mutes."]);
      }
      await loadTraces();
      if (res.trace) {
        const plot = await api.getTracePlot(session.session_id, res.trace.trace_id);
        setPlotsByChannel((prev) => ({ ...prev, [ch.id]: plot }));
      }
    } catch (ex) {
      if (isRewNotRunningError(ex)) {
        setRewOffline(true);
      }
      setErr(ex instanceof Error ? ex.message : String(ex));
    } finally {
      setMeasuringId(null);
    }
  };

  const handleMeasureWithPrompt = (ch: ChannelConfig) => {
    if (isFastModeEnabled(session.session_id)) {
      executeMeasurePhase(ch);
      return;
    }
    setMutePrompt({
      targetLabel: ch.label,
      channelId: ch.id,
      timingRefChannelId: timingRefId,
      timingRefLabel,
      actionLabel: `Ready to Sweep ${ch.label}`,
      onReady: () => executeMeasurePhase(ch),
    });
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

  const handleSwitchSubMode = (nextMode: "max_summation" | "inverted_null") => {
    setSubMode(nextMode);
    setSubTrials([]);
    setSubAdvice(null);
    setSubApplyCard(null);
    setSubSnr(null);
    setSubErr(null);
    setTrialDelayMs(baselineDelayMs);
    setTrialInverted(nextMode === "inverted_null");
  };

  const executeSubAlignMeasure = async () => {
    setSubErr(null);
    setRewOffline(false);
    setSubMeasuring(true);
    try {
      const res = await api.measureSubAlign(session.session_id, {
        mode: subMode,
        trial_delay_ms: trialDelayMs,
        trial_inverted: trialInverted,
        history: subTrials,
        crossover_hz_override: parsedXoOverride,
        use_mock: useMock,
      });
      const updatedTrials = [...subTrials, res.trial];
      setSubTrials(updatedTrials);
      setSubAdvice(res.advice);
      setSubSnr(res.snr_check || null);
      if (!res.advice.converged) {
        setTrialDelayMs(res.advice.recommended_delay_ms);
        setTrialInverted(res.advice.recommended_inverted);
      }
    } catch (ex) {
      if (isRewNotRunningError(ex)) {
        setRewOffline(true);
      }
      setSubErr(ex instanceof Error ? ex.message : String(ex));
    } finally {
      setSubMeasuring(false);
    }
  };

  const handleSubAlignMeasureWithPrompt = () => {
    if (!subCh) return;
    if (isFastModeEnabled(session.session_id)) {
      executeSubAlignMeasure();
      return;
    }
    const mbNames = mbChs.map((m) => m.label).join(" + ") || "Front Midbass L & R";
    setMutePrompt({
      targetLabel: `${subCh.label} + ${mbNames} ONLY (mute tweeters/midranges!)`,
      channelId: subCh.id,
      actionLabel: `Measure Sub + Midbass Combined (${trialDelayMs.toFixed(2)} ms · ${
        trialInverted ? "Inverted" : "Normal"
      })`,
      onReady: () => executeSubAlignMeasure(),
    });
  };

  const handleApplySubAlign = async () => {
    if (!subAdvice) return;
    setSubErr(null);
    setSubApplying(true);
    try {
      const finalInverted = subAdvice.must_flip_polarity_back ? !subAdvice.best_inverted : subAdvice.best_inverted;
      const res = await api.applySubAlign(session.session_id, {
        delay_ms: subAdvice.best_delay_ms,
        inverted: finalInverted,
      });
      setSubApplyCard(res.dsp_card);
      onSessionUpdate(res.session);
    } catch (ex) {
      setSubErr(ex instanceof Error ? ex.message : String(ex));
    } finally {
      setSubApplying(false);
    }
  };

  const latestSnr = Object.values(snrByChannel).find((s) => s.warning) || Object.values(snrByChannel)[0] || null;
  const allPhaseSeries = session.channels.flatMap((ch, idx) => {
    if (ch.driver_type === "subwoofer") return [];
    const fr = plotsByChannel[ch.id]?.fr;
    if (!fr?.phase_deg?.length) return [];
    return [
      {
        id: ch.id,
        label: ch.label,
        color: SPEAKER_COLORS[idx % SPEAKER_COLORS.length],
        frequencies_hz: fr.frequencies_hz,
        phase_deg: fr.phase_deg,
      },
    ];
  });
  const allPhaseIds = allPhaseSeries.map((s) => s.id);
  const visiblePhaseSeries = allPhaseSeries.filter((s) => !hiddenChannels.has(s.id));
  const toggleChannel = (chId: string) =>
    setHiddenChannels((prev) => toggleChannelInHiddenSet(prev, chId, allPhaseIds));
  const soloChannel = (chId: string) => setHiddenChannels(soloChannelInHiddenSet(chId, allPhaseIds));

  return (
    <>
      <ChannelMutePrompt
        sessionId={session.session_id}
        target={mutePrompt}
        onClose={() => setMutePrompt(null)}
      />

      <StepShell
        step={8}
        title={`Post-EQ Phase Alignment (Pass ${passCount})`}
        subtitle="Keep all crossovers, delays, and Step 7 PEQs ON, sweep each driver, and solve polarity & crossover phase."
        stepTitle={`Phase Alignment (Pass ${passCount})`}
        tags={[
          {
            label: "Stationary Mic (Exact Head Center)",
            tone: "ok",
            tooltip: "Place the mic stationary at head center with all crossovers, delays, and Step 7 PEQs active.",
          },
          {
            label: `Timing Ref: ${timingRefLabel}`,
            tone: "warn",
            tooltip: `Keep ONLY ${timingRefLabel} and the channel under test unmuted — mute every other speaker. Subwoofers/midbass cannot act as timing reference.`,
          },
          {
            label: "Comfortably Loud · Crossovers & PEQ Active · VOL LOCK",
            tone: "info",
            tooltip:
              "Do NOT bypass Step 7 EQ or crossovers during Phase Alignment. Measure at comfortably loud locked volume (Steps 0 & 3 are the only max-clean-volume steps; UTT's 15 dB SNR check alerts if too quiet).",
          },
        ]}
        guideContent={
          <ol style={{ margin: 0, paddingLeft: "1.2rem", display: "grid", gap: "0.28rem", fontSize: "0.84rem" }}>
            <li>
              <strong>Keep Active DSP Filters ON (Comfortably Loud Volume):</strong> Ensure every HPF, LPF, Delay, and
              Step 7 PEQ filter is loaded and active before sweeping at comfortably loud locked volume (Steps 0 &amp; 3
              are the only max-clean-volume steps; UTT&apos;s automatic 15 dB SNR check alerts if too quiet).
            </li>
            <li>
              <strong>Tweeter (or Midrange) Timing Reference:</strong> Select a tweeter (closest tweeter recommended, or
              midrange fallback). Keep ONLY your timing reference and the single channel being measured unmuted during
              each sweep.
            </li>
            <li>
              <strong>Solve After Sweeps &amp; Lock Sub ↔ Midbass:</strong> Sweep every channel, click{" "}
              <strong>Solve Phase Alignment</strong>, then use the{" "}
              <strong>Sub-to-Midbass Guided Summation / Inverted-Null Wizard</strong> below for pinpoint bass phase
              summation inside a strict ±1/2-cycle guard.
            </li>
          </ol>
        }
      >
        <div className="row">
          <label className="row" style={{ gap: "0.5rem", fontSize: "0.83rem", color: "var(--text-muted)" }}>
            <span>Acoustic Timing Reference (Tweeter Recommended)</span>
            <InfoTip
              label="Timing reference options"
              text="Only tweeters (recommended: closest tweeter) or midrange fallbacks are valid acoustic timing references. Subwoofers and midbass cannot resolve high-frequency timing chirps accurately."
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
          visible={rewOffline || (!useMock && Boolean(rewStatus && !rewStatus.api_reachable))}
          onLaunched={(nextStatus) => {
            setRewOffline(false);
            setErr(null);
            setSubErr(null);
            onRewStatusChange?.(nextStatus);
          }}
          onGoToSetup={onGoToSetup}
        />

        {err && <div className="banner danger">{err}</div>}
        {!sweepLevelAlert?.warning && latestSnr?.warning && <div className="banner warn">{latestSnr.warning}</div>}
        <SweepLevelBanner
          warning={sweepLevelAlert?.warning}
          action={sweepLevelAlert?.action}
          busy={measuringId !== null}
          onResweep={sweepLevelAlert ? () => executeMeasurePhase(sweepLevelAlert.channel) : undefined}
        />
        {safetyWarnings.map((w, i) => (
          <div key={`ph-sw-${i}`} className="banner warn">
            <strong>Sweep Safety Check:</strong> {w}
          </div>
        ))}
        {phaseReport?.warnings?.map((w, i) => (
          <div key={`ph-w-${i}`} className="banner warn">
            {w}
          </div>
        ))}

        <div style={{ display: "flex", flexDirection: "column", gap: "0.45rem" }}>
          {session.channels.map((ch, idx) => {
            const tr = traces.filter((t) => t.channel_id === ch.id).pop();
            const isSub = ch.driver_type === "subwoofer";
            const snr = snrByChannel[ch.id];
            const color = SPEAKER_COLORS[idx % SPEAKER_COLORS.length];
            const hasPlot = Boolean(plotsByChannel[ch.id]?.fr?.phase_deg?.length);
            const isHidden = hasPlot && !isSub && hiddenChannels.has(ch.id);
            return (
              <div
                key={ch.id}
                className="ch-row"
                style={{
                  opacity: isSub ? 0.72 : isHidden ? 0.68 : 1,
                }}
              >
                <div className="row" style={{ gap: "0.45rem", flexWrap: "wrap" }}>
                  {hasPlot && !isSub ? (
                    <button
                      type="button"
                      onClick={() => toggleChannel(ch.id)}
                      onDoubleClick={() => soloChannel(ch.id)}
                      title={
                        isHidden
                          ? "Click to show this speaker on the phase graph · Double-click to solo"
                          : "Click to hide this speaker from the phase graph · Double-click to solo"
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
                    {ch.dsp_state.delay_ms.toFixed(2)} ms · {ch.dsp_state.inverted ? "Inverted" : "Normal"}
                  </span>
                  {timingRefId === ch.id && <span className="badge info">Timing Ref (Keep Unmuted)</span>}
                  {!isSub && tr && <span className="badge ok">Measured</span>}
                  {!isSub && snr && (
                    !snr.passed ? (
                      <span className="badge warn" title={snr.warning || "SNR LOW — turn volume up and re-measure"}>
                        SNR LOW{snr.snr_margin_db != null ? ` (${snr.snr_margin_db >= 0 ? "+" : ""}${snr.snr_margin_db.toFixed(1)} dB)` : ""}
                      </span>
                    ) : snr.baseline_available && snr.snr_margin_db != null ? (
                      <span className="badge ok">SNR +{snr.snr_margin_db.toFixed(1)} dB</span>
                    ) : null
                  )}
                </div>
                {isSub ? (
                  <span className="badge info">Aligned via Sub-to-Midbass Wizard below ↓</span>
                ) : (
                  <button
                    className={`btn ${tr ? "" : "primary"}`}
                    disabled={measuringId !== null}
                    onClick={() => handleMeasureWithPrompt(ch)}
                  >
                    {measuringId === ch.id ? "Measuring..." : tr ? "Re-measure" : "Measure Phase"}
                  </button>
                )}
              </div>
            );
          })}
        </div>

        {/* Solve placed BELOW measurement rows */}
        <div className="row" style={{ justifyContent: "flex-end" }}>
          <button
            className="btn primary"
            onClick={handleSolvePhase}
            title="Press after taking measurements"
          >
            Solve Phase Alignment
          </button>
        </div>

        {allPhaseSeries.length > 0 && (
          <div style={{ display: "flex", flexDirection: "column", gap: "0.45rem" }}>
            {visiblePhaseSeries.length === 0 ? (
              <AllHiddenChartPlaceholder
                count={allPhaseSeries.length}
                onShowAll={() => setHiddenChannels(new Set())}
              />
            ) : (
              <AcousticChart
                plot={visiblePhaseSeries.length === 1 ? plotsByChannel[visiblePhaseSeries[0].id] ?? null : null}
                phaseSeries={visiblePhaseSeries}
                mode="phase"
              />
            )}
            <ChannelLegendBar
              items={allPhaseSeries}
              hiddenIds={hiddenChannels}
              onToggle={toggleChannel}
              onSolo={soloChannel}
              onShowAll={() => setHiddenChannels(new Set())}
            />
          </div>
        )}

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
                    driverADb: r.driver_a_db,
                    driverBDb: r.driver_b_db,
                    driverALabel: r.lower_label,
                    driverBLabel: r.upper_label,
                    crossoverHz: r.crossover_hz,
                    gainDb: r.sum_gain_at_xo_db,
                    label: `${r.lower_label} ↔ ${r.upper_label}`,
                  }}
                />
              ))}

            <ManualDspCard card={phaseReport.dsp_card} />
          </div>
        )}

        {/* Dedicated Sub-to-Midbass Guided Summation / Inverted-Null Wizard */}
        {subCh && mbChs.length > 0 && (
          <DetailFlap
            summary="Sub-to-Midbass Guided Phase Wizard (Cycle-Guarded Summation / Inverted Null)"
            badge={`@ ${xoHz.toFixed(0)} Hz · ${subTrials.length} trial${subTrials.length === 1 ? "" : "s"}`}
            defaultOpen
          >
            <div style={{ display: "flex", flexDirection: "column", gap: "0.65rem" }}>
              <div className="row" style={{ justifyContent: "space-between", flexWrap: "wrap", gap: "0.45rem" }}>
                <div className="utt-tabs">
                  <button
                    type="button"
                    className={`utt-tab ${subMode === "max_summation" ? "active" : ""}`}
                    onClick={() => handleSwitchSubMode("max_summation")}
                  >
                    Max Summation (Default)
                  </button>
                  <button
                    type="button"
                    className={`utt-tab ${subMode === "inverted_null" ? "active" : ""}`}
                    onClick={() => handleSwitchSubMode("inverted_null")}
                  >
                    Inverted Null (Deepest Notch)
                  </button>
                </div>
                <div className="row" style={{ gap: "0.4rem", flexWrap: "wrap", alignItems: "center" }}>
                  <span className="badge info mono">
                    {parsedXoOverride != null
                      ? `XO Override: ${xoHz} Hz`
                      : hasSessionXo
                      ? `Session XO: ${xoHz} Hz`
                      : `Default XO: ${xoHz} Hz`}
                    {" · "}Band: {evalBandLoHz.toFixed(0)}–{evalBandHiHz.toFixed(0)} Hz
                  </span>
                  <span className="badge info mono">
                    Cycle Guard: [{cycleMinMs.toFixed(2)} … {cycleMaxMs.toFixed(2)} ms] (±{halfCycleMs.toFixed(2)} ms)
                  </span>
                </div>
              </div>

              <div className="row" style={{ gap: "0.5rem", flexWrap: "wrap", alignItems: "center", fontSize: "0.8rem" }}>
                <label className="row" style={{ gap: "0.35rem", color: "var(--text-muted)" }}>
                  <span>Target XO Override (Hz):</span>
                  <input
                    type="number"
                    min="20"
                    max="250"
                    step="1"
                    placeholder={`Auto (${sessionXoHz} Hz)`}
                    value={xoOverrideInput}
                    onChange={(e) => setXoOverrideInput(e.target.value)}
                    style={{ width: "145px" }}
                  />
                </label>
                {xoOverrideInput && (
                  <button type="button" className="btn sm" onClick={() => setXoOverrideInput("")}>
                    Reset to Auto
                  </button>
                )}
                {!hasSessionXo && parsedXoOverride == null && (
                  <span className="muted">(No Sub LPF / Midbass HPF set yet — falling back to 80 Hz)</span>
                )}
              </div>

              <div className="card sub" style={{ display: "flex", flexDirection: "column", gap: "0.35rem" }}>
                <strong style={{ fontSize: "0.84rem", color: "var(--text-heading)" }}>
                  {subMode === "max_summation"
                    ? "Max Summation Walkthrough (Find Highest Crossover Peak)"
                    : "Inverted Null Walkthrough (Find Deepest Cancellation Dip)"}
                </strong>
                {subMode === "max_summation" ? (
                  <ol style={{ margin: 0, paddingLeft: "1.2rem", fontSize: "0.81rem", display: "grid", gap: "0.2rem" }}>
                    <li>
                      Mute every speaker except <strong>Midbass L, Midbass R, and {subCh.label}</strong> (keep Step 6/7
                      crossovers &amp; PEQs ON).
                    </li>
                    <li>
                      Run the initial <strong>Normal vs. Inverted</strong> polarity check to rule out a 180° inversion.
                    </li>
                    <li>
                      Follow each delay prompt (<code>Increase/Decrease Sub delay by X ms</code>) and press{" "}
                      <strong>Measure Midbass + Sub Combined</strong> until UTT locks the highest {xoHz.toFixed(0)} Hz
                      crossover SPL.
                    </li>
                    <li>
                      Click <strong>Apply &amp; Lock Sub Alignment</strong> to save your final delay &amp; polarity.
                    </li>
                  </ol>
                ) : (
                  <ol style={{ margin: 0, paddingLeft: "1.2rem", fontSize: "0.81rem", display: "grid", gap: "0.2rem" }}>
                    <li>
                      <strong>Invert your subwoofer polarity</strong> in your DSP software (or swap <code>+</code>/
                      <code>-</code> speaker wires at the amp terminals if your DSP has no polarity switch).
                    </li>
                    <li>
                      Mute every speaker except <strong>Midbass L, Midbass R, and {subCh.label}</strong> (keep Step 6/7
                      crossovers &amp; PEQs ON).
                    </li>
                    <li>
                      Follow each delay prompt and press <strong>Measure Midbass + Sub Combined</strong> until UTT locks
                      the <strong>deepest cancellation dip</strong> across {evalBandLoHz.toFixed(0)}–
                      {evalBandHiHz.toFixed(0)} Hz.
                    </li>
                    <li>
                      <strong>Mandatory Final Step:</strong> Flip subwoofer polarity <strong>BACK to Normal</strong> in
                      your DSP (or swap <code>+</code>/<code>-</code> amp wires back), then click{" "}
                      <strong>Apply &amp; Lock Sub Alignment</strong>.
                    </li>
                  </ol>
                )}
              </div>

              {subErr && <div className="banner danger">{subErr}</div>}
              {subSnr?.warning && <div className="banner warn">{subSnr.warning}</div>}

              {subAdvice?.warnings?.map((w, idx) => (
                <div key={`sub-w-${idx}`} className="banner warn">
                  <strong>Cycle Guard Warning:</strong> {w}
                </div>
              ))}

              {subAdvice?.must_flip_polarity_back && (
                <div className="banner danger" style={{ fontSize: "0.88rem" }}>
                  <strong>
                    MANDATORY FINAL STEP: Flip Subwoofer Polarity BACK to Normal (0°) in your DSP now!
                  </strong>{" "}
                  Inverted Null found your exact time lock ({subAdvice.best_delay_ms.toFixed(2)} ms) — flipping back to
                  Normal turns that deepest cancellation notch into maximum bass summation.
                </div>
              )}

              <div className="grid-2">
                <label className="field">
                  Sub Delay Trial (ms)
                  <input
                    type="number"
                    step="0.25"
                    min="0"
                    value={trialDelayMs}
                    onChange={(e) => setTrialDelayMs(Number(e.target.value))}
                  />
                </label>

                <div className="field">
                  <span>Sub Polarity Trial</span>
                  <div className="row" style={{ gap: "0.4rem" }}>
                    <button
                      type="button"
                      className={`btn sm ${!trialInverted ? "primary" : ""}`}
                      onClick={() => setTrialInverted(false)}
                    >
                      Normal (0°)
                    </button>
                    <button
                      type="button"
                      className={`btn sm ${trialInverted ? "primary" : ""}`}
                      onClick={() => setTrialInverted(true)}
                    >
                      Inverted (180°)
                    </button>
                  </div>
                </div>
              </div>

              <div className="row" style={{ justifyContent: "space-between", flexWrap: "wrap", gap: "0.5rem" }}>
                <button
                  type="button"
                  className="btn sm"
                  disabled={subMeasuring || subTrials.length === 0}
                  onClick={() => handleSwitchSubMode(subMode)}
                >
                  Reset Trials
                </button>
                <div className="row" style={{ gap: "0.5rem" }}>
                  {subAdvice && (
                    <button
                      type="button"
                      className="btn"
                      disabled={subApplying || subMeasuring}
                      onClick={handleApplySubAlign}
                    >
                      {subApplying ? "Locking..." : "Apply & Lock Sub Alignment"}
                    </button>
                  )}
                  <button
                    type="button"
                    className="btn primary"
                    disabled={subMeasuring}
                    onClick={handleSubAlignMeasureWithPrompt}
                  >
                    {subMeasuring ? "Measuring Combined..." : "Measure Midbass + Sub Combined"}
                  </button>
                </div>
              </div>

              {subAdvice && (
                <div
                  className={`banner ${subAdvice.converged ? "ok" : "info"}`}
                  style={{ flexDirection: "column", alignItems: "stretch", gap: "0.3rem" }}
                >
                  <div className="row" style={{ justifyContent: "space-between", flexWrap: "wrap", gap: "0.4rem" }}>
                    <strong>{subAdvice.converged ? "Alignment Locked" : "Next Step Instruction"}</strong>
                    <span className="badge ok mono">
                      Best: {subAdvice.best_delay_ms.toFixed(2)} ms ·{" "}
                      {subAdvice.best_inverted ? "Inverted" : "Normal"} · {subAdvice.best_spl_db.toFixed(1)} dB
                    </span>
                  </div>
                  <div style={{ fontSize: "0.84rem" }}>{subAdvice.instruction}</div>
                </div>
              )}

              {subTrials.length > 0 && (
                <>
                  <SubAlignScatterSvg
                    trials={subTrials}
                    cycleMinMs={cycleMinMs}
                    cycleMaxMs={cycleMaxMs}
                    bestDelayMs={subAdvice?.best_delay_ms ?? null}
                  />

                  <div style={{ overflowX: "auto" }}>
                    <table style={{ width: "100%", borderCollapse: "collapse", fontSize: "0.79rem" }}>
                      <thead>
                        <tr style={{ textAlign: "left", color: "var(--text-muted)" }}>
                          <th style={{ padding: "0.3rem 0.45rem" }}>#</th>
                          <th style={{ padding: "0.3rem 0.45rem" }}>Delay (ms)</th>
                          <th style={{ padding: "0.3rem 0.45rem" }}>Polarity</th>
                          <th style={{ padding: "0.3rem 0.45rem" }}>XO Band SPL (dB)</th>
                        </tr>
                      </thead>
                      <tbody>
                        {subTrials.map((t) => {
                          const isBest =
                            subAdvice &&
                            Math.abs(t.delay_ms - subAdvice.best_delay_ms) < 0.05 &&
                            t.inverted === subAdvice.best_inverted;
                          return (
                            <tr
                              key={t.step_index}
                              style={{
                                borderTop: "1px solid var(--border-hairline)",
                                background: isBest ? "rgba(126, 226, 184, 0.08)" : undefined,
                              }}
                            >
                              <td className="mono" style={{ padding: "0.3rem 0.45rem" }}>
                                {t.step_index}
                              </td>
                              <td className="mono" style={{ padding: "0.3rem 0.45rem" }}>
                                {t.delay_ms.toFixed(2)} ms
                              </td>
                              <td style={{ padding: "0.3rem 0.45rem" }}>
                                {t.inverted ? "Inverted (180°)" : "Normal (0°)"}
                              </td>
                              <td className="mono" style={{ padding: "0.3rem 0.45rem" }}>
                                {t.crossover_band_spl_db.toFixed(2)} dB {isBest ? "★" : ""}
                              </td>
                            </tr>
                          );
                        })}
                      </tbody>
                    </table>
                  </div>
                </>
              )}

              {subApplyCard && <ManualDspCard card={subApplyCard} />}
            </div>
          </DetailFlap>
        )}

        {onNext && (
          <div className="step-footer">
            <div className="step-footer-actions">
              <button
                type="button"
                className="btn"
                onClick={() => {
                  setPhaseReport(null);
                  setPassCount((p) => p + 1);
                }}
              >
                Pass 2 / Iterate Phase
              </button>
              <button className="btn primary" onClick={onNext}>
                Continue to Step 9 (Optional APF) →
              </button>
            </div>
          </div>
        )}
      </StepShell>
    </>
  );
}
