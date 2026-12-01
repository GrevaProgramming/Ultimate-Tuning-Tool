import { useEffect, useState } from "react";
import {
  api,
  ChannelConfig,
  CrossoverPlotData,
  DspInstructionCard,
  SnrCheckResult,
  TracePlotData,
  TraceRecord,
  TuningSession,
} from "../api/client";
import { AcousticChart } from "../components/AcousticChart";
import { ChannelMutePrompt, isFastModeEnabled, MutePromptTarget } from "../components/ChannelMutePrompt";
import { DetailFlap } from "../components/Disclosure";
import { ManualDspCard } from "../components/ManualDspCard";
import { StepShell } from "../components/StepShell";
import { VisualGuide } from "../components/VisualGuide";

interface Props {
  session: TuningSession;
  useMock: boolean;
  onSessionUpdate: (s: TuningSession) => void;
  onNext: () => void;
}

export function Step3NearfieldCrossover({ session, useMock, onSessionUpdate, onNext }: Props) {
  const [traces, setTraces] = useState<TraceRecord[]>([]);
  const [selectedPlot, setSelectedPlot] = useState<TracePlotData | null>(null);
  const [measuringId, setMeasuringId] = useState<string | null>(null);
  const [dspCard, setDspCard] = useState<DspInstructionCard | null>(null);
  const [clipWarning, setClipWarning] = useState<string | null>(null);
  const [snrResult, setSnrResult] = useState<SnrCheckResult | null>(null);
  const [safetyAlert, setSafetyAlert] = useState<{ missingHpf: boolean; warnings: string[] } | null>(null);
  const [safetyBlockMsg, setSafetyBlockMsg] = useState<string | null>(null);
  const [solveWarnings, setSolveWarnings] = useState<string[]>([]);
  const [mutePrompt, setMutePrompt] = useState<MutePromptTarget | null>(null);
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
    setTraces(all.filter((t) => t.stage === "nearfield_distortion"));
  };

  useEffect(() => {
    loadTraces();
  }, [session.session_id]);

  const executeMeasureNf = async (ch: ChannelConfig) => {
    setErr(null);
    setClipWarning(null);
    setSafetyAlert(null);
    setSafetyBlockMsg(null);
    setMeasuringId(ch.id);
    try {
      const res = await api.measureNearfield(session.session_id, {
        channel_id: ch.id,
        start_freq_hz: ch.min_safe_hz,
        end_freq_hz: ch.driver_type === "subwoofer" ? 250 : 20000,
        level_dbfs: -12,
        use_mock: useMock,
      });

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
      await loadTraces();
      const plot = await api.getTracePlot(session.session_id, res.trace.trace_id);
      setSelectedPlot(plot);
    } catch (ex) {
      setErr(ex instanceof Error ? ex.message : String(ex));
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
            const autoClippedEarlier = Boolean(session.mic_clipped_backoff_pairs?.[ch.pair_key]);
            return (
              <div key={ch.id} className="ch-row">
                <div style={{ flex: "1 1 280px" }}>
                  <div className="row" style={{ gap: "0.45rem" }}>
                    <strong>{ch.label}</strong>
                    <span className="badge muted">{ch.pair_key}</span>
                    {nfTrace && <span className="badge ok">Measured</span>}
                    {autoClippedEarlier && <span className="badge info">Conservative Margin</span>}
                    {analysis?.slopes_look_good && (
                      <span className="badge ok">{analysis.status_message || "Slopes look good — no change needed"}</span>
                    )}
                  </div>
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
                <button
                  className={`btn ${nfTrace ? "" : "primary"}`}
                  disabled={measuringId !== null}
                  onClick={() => handleMeasureWithPrompt(ch)}
                >
                  {measuringId === ch.id ? "Measuring..." : nfTrace ? "Re-measure" : "Measure Near-Field"}
                </button>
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

        {selectedPlot && (
          <AcousticChart
            plot={selectedPlot}
            mode="distortion"
            markerHz={analyses[0]?.electrical_hpf_hz}
          />
        )}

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
