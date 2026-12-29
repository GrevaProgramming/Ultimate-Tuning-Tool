import { ChangeEvent, useEffect, useMemo, useRef, useState } from "react";
import {
  api,
  CrossoverPlotData,
  DspInstructionCard,
  PairTargetsResponse,
  SnrCheckResult,
  TargetCurveSpec,
  TracePlotData,
  TraceRecord,
  TuningSession,
} from "../api/client";
import { AcousticChart, TargetCurveSparkline } from "../components/AcousticChart";
import { ChannelMutePrompt, isFastModeEnabled, MutePromptTarget } from "../components/ChannelMutePrompt";
import { DetailFlap, InfoTip } from "../components/Disclosure";
import { ManualDspCard } from "../components/ManualDspCard";
import { StepShell } from "../components/StepShell";
import { SweepLevelBanner } from "../components/SweepLevelBanner";
import { VisualGuide } from "../components/VisualGuide";

interface Props {
  session: TuningSession;
  useMock: boolean;
  onSessionUpdate: (s: TuningSession) => void;
  onNext: () => void;
}

function interpLog(freqs: number[], values: number[], fTarget: number): number {
  if (!freqs.length || !values.length) return 0;
  if (fTarget <= freqs[0]) return values[0];
  const last = freqs.length - 1;
  if (fTarget >= freqs[last]) return values[last];
  const logT = Math.log10(Math.max(1, fTarget));
  let lo = 0;
  let hi = last;
  while (lo + 1 < hi) {
    const mid = (lo + hi) >> 1;
    if (freqs[mid] <= fTarget) lo = mid;
    else hi = mid;
  }
  const f0 = Math.log10(Math.max(1, freqs[lo]));
  const f1 = Math.log10(Math.max(1, freqs[hi]));
  const span = f1 - f0;
  if (span <= 1e-9) return values[lo];
  return values[lo] + ((logT - f0) / span) * (values[hi] - values[lo]);
}

function median(vals: number[]): number {
  if (!vals.length) return 0;
  const s = [...vals].sort((a, b) => a - b);
  const mid = s.length >> 1;
  return s.length % 2 === 0 ? (s[mid - 1] + s[mid]) / 2 : s[mid];
}

export function Step6TargetAndMmm({ session, useMock, onSessionUpdate, onNext }: Props) {
  const [curves, setCurves] = useState<TargetCurveSpec[]>([]);
  const [selectedCurve, setSelectedCurve] = useState(session.selected_target_curve_id);
  const [selectedChannelId, setSelectedChannelId] = useState<string>(session.channels[0]?.id || "");
  const [traces, setTraces] = useState<TraceRecord[]>([]);
  const [plotsByCh, setPlotsByCh] = useState<Record<string, TracePlotData>>({});
  const [measuringId, setMeasuringId] = useState<string | null>(null);
  const [snrResult, setSnrResult] = useState<SnrCheckResult | null>(null);
  const [sweepLevelAlert, setSweepLevelAlert] = useState<{
    warning: string;
    action: "turn_up" | "turn_down" | null;
    channelId: string;
  } | null>(null);
  const [safetyWarnings, setSafetyWarnings] = useState<string[]>([]);
  const [rewFreeChecklist, setRewFreeChecklist] = useState<string | null>(null);
  const [lpfCard, setLpfCard] = useState<DspInstructionCard | null>(null);
  const [lpfPlots, setLpfPlots] = useState<Array<{ channel_id: string; plot: CrossoverPlotData }>>([]);
  const [lpfSlopeStatus, setLpfSlopeStatus] = useState<Record<string, string>>({});
  const [lpfWarnings, setLpfWarnings] = useState<string[]>([]);
  const [mutePrompt, setMutePrompt] = useState<MutePromptTarget | null>(null);
  const [pairTargets, setPairTargets] = useState<PairTargetsResponse | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const fileInputRef = useRef<HTMLInputElement | null>(null);

  const loadTracesAndPlots = async () => {
    const all = await api.listTraces(session.session_id);
    const mmm = all.filter((t) => t.stage === "mmm_eq");
    setTraces(mmm);
    const latestByCh: Record<string, string> = {};
    for (const tr of mmm) {
      if (tr.channel_id) latestByCh[tr.channel_id] = tr.trace_id;
    }
    const entries = await Promise.all(
      Object.entries(latestByCh).map(async ([cid, tid]) => {
        const p = await api.getTracePlot(session.session_id, tid).catch(() => null);
        return [cid, p] as const;
      })
    );
    const map: Record<string, TracePlotData> = {};
    for (const [cid, p] of entries) {
      if (p) map[cid] = p;
    }
    setPlotsByCh(map);
  };

  const loadPairTargets = () => {
    api.getPairTargets(session.session_id).then(setPairTargets).catch(() => {});
  };

  useEffect(() => {
    api
      .getTargets()
      .then((list) => {
        setCurves(session.custom_target_curve ? [...list, session.custom_target_curve] : list);
      })
      .catch(() => {});
    loadTracesAndPlots();
  }, [session.session_id, session.custom_target_curve]);

  useEffect(() => {
    loadPairTargets();
  }, [session.session_id, session.selected_target_curve_id, session.channels]);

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

  const executeMmmCapture = async (channelId: string) => {
    setErr(null);
    setSweepLevelAlert(null);
    setMeasuringId(channelId);
    setSelectedChannelId(channelId);
    try {
      const res = await api.measureMmm(session.session_id, {
        channel_id: channelId,
        duration_s: 6.0,
        averages: 30,
        use_mock: useMock,
      });
      setSnrResult(res.snr_check || null);
      if (res.sweep_level_warning) {
        setSweepLevelAlert({
          warning: res.sweep_level_warning,
          action: res.recommended_volume_action ?? null,
          channelId,
        });
      }
      if (res.rew_free_manual_rta_required && res.rew_free_rta_checklist) {
        setRewFreeChecklist(res.rew_free_rta_checklist);
      }
      if (res.safety_warnings?.length) {
        setSafetyWarnings(res.safety_warnings);
      } else if (res.wrong_speaker_suspected) {
        setSafetyWarnings(["This doesn't look like the selected speaker — check your DSP mutes."]);
      } else {
        setSafetyWarnings([]);
      }
      const plot = await api.getTracePlot(session.session_id, res.trace.trace_id);
      setPlotsByCh((prev) => ({ ...prev, [channelId]: plot }));
      await loadTracesAndPlots();
      loadPairTargets();
    } catch (ex) {
      setErr(ex instanceof Error ? ex.message : String(ex));
    } finally {
      setMeasuringId(null);
    }
  };

  const handleMmmCapture = (channelId: string) => {
    setSelectedChannelId(channelId);
    const ch = session.channels.find((c) => c.id === channelId);
    if (isFastModeEnabled(session.session_id) || !ch) {
      executeMmmCapture(channelId);
      return;
    }
    setMutePrompt({
      targetLabel: ch.label,
      channelId: ch.id,
      actionLabel: `Capture MMM (${ch.label})`,
      onReady: () => executeMmmCapture(channelId),
    });
  };

  const handleSolveUpperXovers = async () => {
    setErr(null);
    try {
      const res = await api.solveUpperCrossovers(session.session_id);
      setLpfCard(res.dsp_card);
      setLpfWarnings(res.warnings || []);
      const okMap: Record<string, string> = {};
      for (const a of res.analyses || []) {
        if (a.slopes_look_good) {
          okMap[a.channel_id] = a.status_message || "Slopes look good — no change needed";
        }
      }
      setLpfSlopeStatus(okMap);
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

  const activeCh = session.channels.find((c) => c.id === selectedChannelId) || session.channels[0] || null;
  const activePlot = activeCh ? plotsByCh[activeCh.id] || null : null;

  const speakerChartData = useMemo(() => {
    if (!activeCh || !pairTargets) return null;
    const pairSpec = pairTargets.pairs.find((p) => p.pair_key === activeCh.pair_key);
    if (!pairSpec) return null;

    if (activePlot?.fr?.frequencies_hz?.length) {
      const freqs = activePlot.fr.frequencies_hz;
      const raw = activePlot.fr.magnitude_db;
      const basePairOffsets = freqs.map((f) => interpLog(pairTargets.frequencies_hz, pairSpec.offsets_db, f));
      const hpf = pairSpec.hpf_hz ? pairSpec.hpf_hz * 1.25 : 200;
      const lpf = pairSpec.lpf_hz ? pairSpec.lpf_hz * 0.8 : 4000;
      const diffs = freqs
        .map((f, i) => (f >= hpf && f <= lpf ? raw[i] - basePairOffsets[i] : null))
        .filter((v): v is number => v !== null);
      const offsetDb = diffs.length ? median(diffs) : median(raw);
      const tgt = basePairOffsets.map((v) => v + offsetDb);
      const rmsDiff = diffs.length
        ? Math.sqrt(
            freqs
              .filter((f) => f >= hpf && f <= lpf)
              .reduce((acc, _f, idx) => acc + (raw[idx] - tgt[idx]) ** 2, 0) / Math.max(1, diffs.length)
          )
        : 0;
      return { freqs, raw, targetDb: tgt, rmsDiff };
    }

    return {
      freqs: pairTargets.frequencies_hz,
      raw: undefined as number[] | undefined,
      targetDb: pairSpec.offsets_db,
      rmsDiff: null as number | null,
    };
  }, [activeCh, activePlot, pairTargets]);

  return (
    <>
      <ChannelMutePrompt
        sessionId={session.session_id}
        target={mutePrompt}
        onClose={() => setMutePrompt(null)}
      />

      <StepShell
        step={6}
        title="Target Curve & Low-Pass Solver"
        subtitle="1) Pick your desired sound curve, then 2) capture post-TA MMM per speaker to inspect its curve and solve LPFs."
        stepTitle="Target Curve & Low-Pass Solver"
        tags={[
          {
            label: "Ear-Swirl MMM (~30 avg)",
            tone: "ok",
            tooltip: "Swirl mic in small circles near each ear, alternating left & right (~30 averages).",
          },
          {
            label: "Mute All Other Speakers",
            tone: "warn",
            tooltip: "Mute every other channel in your DSP before each channel capture.",
          },
          {
            label: "Lower Xovers ON · Comfortably Loud VOL LOCK",
            tone: "info",
            tooltip:
              "Keep your Step 3 HPFs active while measuring at comfortably loud locked volume (Steps 0 & 3 are the only max-clean-volume steps; UTT's 15 dB SNR check alerts you if too quiet).",
          },
        ]}
        guideContent={
          <div style={{ display: "flex", flexDirection: "column", gap: "0.65rem", fontSize: "0.84rem" }}>
            <ol style={{ margin: 0, paddingLeft: "1.2rem", display: "grid", gap: "0.25rem" }}>
              <li>
                <strong>Select Your Target Curve:</strong> Pick one of the sound profiles (Harman Car Target is the
                most popular all-around choice) or import a custom REW <code>.txt</code> house curve.
              </li>
              <li>
                <strong>Capture MMM &amp; Inspect Speaker Curve (Comfortably Loud):</strong> Click any speaker below
                to preview its acoustic target curve and capture its post-TA MMM response at a comfortably loud locked
                volume (UTT&apos;s automatic 15 dB SNR check alerts if too quiet), then click{" "}
                <strong>Solve Upper Crossovers (LPF)</strong> when ready.
              </li>
            </ol>
            <VisualGuide variant="mmm_swirl" />
          </div>
        }
      >
        {err && <div className="banner danger">{err}</div>}
        {rewFreeChecklist && <div className="banner warn">{rewFreeChecklist}</div>}
        {!sweepLevelAlert?.warning && snrResult?.warning && <div className="banner warn">{snrResult.warning}</div>}
        <SweepLevelBanner
          warning={sweepLevelAlert?.warning}
          action={sweepLevelAlert?.action}
          busy={measuringId !== null}
          onResweep={sweepLevelAlert ? () => executeMmmCapture(sweepLevelAlert.channelId) : undefined}
        />
        {safetyWarnings.map((w, i) => (
          <div key={`s6-sw-${i}`} className="banner warn">
            <strong>Sweep Safety Check:</strong> {w}
          </div>
        ))}

        {/* Accordion 1: Target Curve Selection */}
        <DetailFlap
          summary={`1. Select Your Target Curve (Sound)`}
          badge={curves.find((c) => c.id === selectedCurve)?.name || selectedCurve}
          defaultOpen
        >
          <div style={{ display: "flex", flexDirection: "column", gap: "0.7rem" }}>
            <div className="row" style={{ justifyContent: "space-between" }}>
              <span className="muted" style={{ fontSize: "0.82rem" }}>
                House curve sets the overall tonal balance carried into Low-Pass and Step 7 EQ.
              </span>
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
            </div>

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
                        {!active && (
                          <InfoTip
                            label={`Preview ${c.name}`}
                            text="Select this target curve to preview per-pair slopes and update Step 7 EQ."
                          />
                        )}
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
          </div>
        </DetailFlap>

        {/* Accordion 2: Low Pass Solver + Per-Speaker Interactive Graph */}
        <DetailFlap
          summary="2. Low Pass Solver (Live Per-Pair Target Curves & MMM Capture)"
          badge={`${traces.length} MMM traces`}
          defaultOpen
        >
          <div style={{ display: "flex", flexDirection: "column", gap: "0.75rem" }}>
            {pairTargets && pairTargets.pairs.length > 0 && (
              <div style={{ display: "flex", flexDirection: "column", gap: "0.4rem" }}>
                <div className="row" style={{ justifyContent: "space-between" }}>
                  <strong style={{ fontSize: "0.85rem" }}>Per-Pair Acoustic Target Curves</strong>
                  <span className="muted" style={{ fontSize: "0.76rem" }}>
                    Updates live when you change house curve or solve crossovers
                  </span>
                </div>
                <AcousticChart plot={null} mode="pair_targets" pairTargets={pairTargets} />
              </div>
            )}

            {lpfWarnings.map((w, i) => (
              <div key={`lpf-w-${i}`} className="banner warn">
                {w}
              </div>
            ))}

            <div style={{ display: "flex", flexDirection: "column", gap: "0.45rem" }}>
              {session.channels.map((ch) => {
                const tr = traces.filter((t) => t.channel_id === ch.id).pop();
                const isSelected = activeCh?.id === ch.id;
                return (
                  <div
                    key={ch.id}
                    className="ch-row"
                    onClick={() => setSelectedChannelId(ch.id)}
                    style={{
                      cursor: "pointer",
                      borderColor: isSelected ? "var(--border-strong)" : undefined,
                      background: isSelected ? "#181b21" : undefined,
                    }}
                  >
                    <div className="row" style={{ gap: "0.45rem", flexWrap: "wrap" }}>
                      <strong>{ch.label}</strong>
                      <span className="badge muted">
                        HPF {ch.dsp_state.hpf_hz ?? "—"} ·{" "}
                        {ch.dsp_state.lpf_hz ? `LPF ${ch.dsp_state.lpf_hz} Hz` : "LPF Pending"}
                      </span>
                      {lpfSlopeStatus[ch.id] && <span className="badge ok">{lpfSlopeStatus[ch.id]}</span>}
                      {tr ? <span className="badge ok">Measured ✓</span> : <span className="badge muted">Select to preview target</span>}
                    </div>
                    <button
                      className={`btn sm ${tr ? "" : "primary"}`}
                      disabled={measuringId !== null}
                      onClick={(e) => {
                        e.stopPropagation();
                        handleMmmCapture(ch.id);
                      }}
                    >
                      {measuringId === ch.id ? "Capturing..." : tr ? "Re-capture MMM" : "Capture MMM"}
                    </button>
                  </div>
                );
              })}
            </div>

            {speakerChartData && activeCh && (
              <div style={{ display: "flex", flexDirection: "column", gap: "0.4rem" }}>
                <div className="row" style={{ justifyContent: "space-between" }}>
                  <strong>{activeCh.label} — Target &amp; Measured Response</strong>
                  {speakerChartData.rmsDiff != null ? (
                    <span className="badge info">Passband Δ RMS {speakerChartData.rmsDiff.toFixed(1)} dB</span>
                  ) : (
                    <span className="badge muted">Previewing Target Curve (Measure to Overlay FR)</span>
                  )}
                </div>
                <AcousticChart
                  plot={null}
                  mode="fr"
                  freqsOverrideHz={speakerChartData.freqs}
                  rawOverrideDb={speakerChartData.raw}
                  targetDb={speakerChartData.targetDb}
                  passbandHz={[activeCh.dsp_state.hpf_hz ?? null, activeCh.dsp_state.lpf_hz ?? null]}
                  showCabinModalGuide={session.tuning_mode !== "eq_only"}
                  enableInspector
                />
              </div>
            )}

            {/* Solve button placed BELOW measurements */}
            <div className="row" style={{ justifyContent: "flex-end" }}>
              <button
                className="btn primary"
                onClick={handleSolveUpperXovers}
                title="Press after taking measurements"
              >
                Solve Upper Crossovers (LPF)
              </button>
            </div>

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
          </div>
        </DetailFlap>

        <div className="step-footer">
          <span />
          <button className="btn primary" onClick={onNext}>
            Continue to Step 7 →
          </button>
        </div>
      </StepShell>
    </>
  );
}
