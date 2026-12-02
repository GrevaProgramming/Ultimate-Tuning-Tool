import { useEffect, useState } from "react";
import { api, ChannelConfig, DriverType, SnrCheckResult, TracePlotData, TraceRecord, TuningSession } from "../api/client";
import { AcousticChart } from "../components/AcousticChart";
import { ChannelMutePrompt, isFastModeEnabled, MutePromptTarget } from "../components/ChannelMutePrompt";
import { InfoTip } from "../components/Disclosure";
import { StepShell } from "../components/StepShell";
import { VisualGuide } from "../components/VisualGuide";

interface Props {
  session: TuningSession;
  useMock: boolean;
  onSessionUpdate?: (s: TuningSession) => void;
  onNext: () => void;
}

const DEFAULT_PINK_HPF_HZ: Record<DriverType, number> = {
  tweeter: 1500,
  midrange: 100,
  midbass: 40,
  subwoofer: 18,
  full_range: 40,
};

const MIN_PINK_HPF_HZ: Record<DriverType, number> = {
  tweeter: 600,
  midrange: 100,
  midbass: 40,
  subwoofer: 15,
  full_range: 40,
};

export function Step2RawSweeps({ session, useMock, onSessionUpdate, onNext }: Props) {
  const [traces, setTraces] = useState<TraceRecord[]>([]);
  const [ambientTrace, setAmbientTrace] = useState<TraceRecord | null>(null);
  const [ambientPlot, setAmbientPlot] = useState<TracePlotData | null>(null);
  const [hpfByChannel, setHpfByChannel] = useState<Record<string, number>>({});
  const [measuringId, setMeasuringId] = useState<string | null>(null);
  const [selectedPlot, setSelectedPlot] = useState<TracePlotData | null>(null);
  const [chartTab, setChartTab] = useState<"snr" | "fr">("snr");
  const [snrByChannel, setSnrByChannel] = useState<Record<string, SnrCheckResult>>({});
  const [safetyWarnings, setSafetyWarnings] = useState<string[]>([]);
  const [rewFreeChecklist, setRewFreeChecklist] = useState<string | null>(null);
  const [mutePrompt, setMutePrompt] = useState<MutePromptTarget | null>(null);
  const [err, setErr] = useState<string | null>(null);

  const loadTraces = async () => {
    const all = await api.listTraces(session.session_id);
    setTraces(all.filter((t) => t.stage === "raw"));
    const amb = all.filter((t) => t.stage === "ambient_baseline").pop() || null;
    setAmbientTrace(amb);
    if (amb) {
      try {
        const aPlot = await api.getTracePlot(session.session_id, amb.trace_id);
        setAmbientPlot(aPlot);
      } catch {
        // ignore plot fetch failure
      }
    }
  };

  useEffect(() => {
    const init: Record<string, number> = {};
    for (const ch of session.channels) {
      init[ch.id] = DEFAULT_PINK_HPF_HZ[ch.driver_type] ?? ch.min_safe_hz;
    }
    setHpfByChannel(init);
    loadTraces();
  }, [session.session_id, session.channels]);

  const handleCaptureAmbient = async () => {
    setErr(null);
    setMeasuringId("cabin_ambient");
    try {
      const res = await api.measureAmbient(session.session_id, {
        duration_s: 4.0,
        averages: 16,
        use_mock: useMock,
      });
      if (res.rew_free_manual_rta_required && res.rew_free_rta_checklist) {
        setRewFreeChecklist(res.rew_free_rta_checklist);
      }
      await loadTraces();
      const plot = await api.getTracePlot(session.session_id, res.trace.trace_id);
      setAmbientPlot(plot);
      if (onSessionUpdate) {
        const refreshed = await api.listSessions();
        const current = refreshed.find((s) => s.session_id === session.session_id);
        if (current) onSessionUpdate(current);
      }
    } catch (ex) {
      setErr(ex instanceof Error ? ex.message : String(ex));
    } finally {
      setMeasuringId(null);
    }
  };

  const executeMeasureMmm = async (ch: ChannelConfig) => {
    setErr(null);
    setMeasuringId(ch.id);
    try {
      const hpf = hpfByChannel[ch.id] ?? DEFAULT_PINK_HPF_HZ[ch.driver_type];
      const res = await api.measureRaw(session.session_id, {
        channel_id: ch.id,
        highpass_hz: hpf,
        averages: 30,
        duration_s: 6.0,
        level_dbfs: -20,
        play_pink_noise: true,
        use_mock: useMock,
      });
      if (res.snr_check) {
        setSnrByChannel((prev) => ({ ...prev, [ch.id]: res.snr_check! }));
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
      executeMeasureMmm(ch);
      return;
    }
    setMutePrompt({
      targetLabel: ch.label,
      channelId: ch.id,
      actionLabel: `Capture Raw MMM (${ch.label})`,
      onReady: () => executeMeasureMmm(ch),
    });
  };

  const latestSnr = Object.values(snrByChannel).find((s) => s.warning) || Object.values(snrByChannel)[0] || null;
  const hasChartData = Boolean(selectedPlot || ambientPlot);

  return (
    <>
      <ChannelMutePrompt
        sessionId={session.session_id}
        target={mutePrompt}
        onClose={() => setMutePrompt(null)}
      />

      <StepShell
        step={2}
        title="Ambient Floor & Raw MMM"
        subtitle="Capture the silent cabin noise floor first, then measure each speaker individually with Ear-Swirl MMM."
        stepTitle="Ambient & Raw MMM"
        tags={[
          {
            label: "Ear-Swirl MMM",
            tone: "ok",
            tooltip: "Moving Mic Method: swirl the mic in small circles near each ear, alternating left & right (~30 averages).",
          },
          {
            label: "Mute All Other Speakers",
            tone: "warn",
            tooltip: "Before measuring each speaker, mute every other channel in your DSP so only one speaker plays.",
          },
          {
            label: "Comfortably Loud · VOL LOCK",
            tone: "info",
            tooltip:
              "Steps 0 & 3 are the ONLY max-clean-volume steps. Here and through Step 9, lock a comfortably loud listening volume (UTT's automatic 15 dB SNR check alerts you if too quiet).",
          },
        ]}
        guideContent={
          <div style={{ display: "flex", flexDirection: "column", gap: "0.65rem", fontSize: "0.84rem" }}>
            <ol style={{ margin: 0, paddingLeft: "1.2rem", display: "grid", gap: "0.25rem" }}>
              <li>
                <strong>Silent Cabin Noise Floor:</strong> Turn off HVAC fans, close doors, mute all speakers, and
                capture the ambient baseline so UTT checks signal-to-noise ratio (SNR) on every subsequent measurement.
              </li>
              <li>
                <strong>Ear-Swirl Raw MMM:</strong> Set your volume to a <strong>comfortably loud</strong> listening
                level (Steps 0 &amp; 3 are the only max-clean-volume steps) and leave master volume locked through Step
                9 — UTT&apos;s automatic 15 dB SNR check will alert you if it is too quiet. For each speaker, mute all
                other channels while software pink-noise HPFs protect raw drivers.
              </li>
            </ol>
            <VisualGuide variant="mmm_swirl" />
          </div>
        }
      >
        <div className="ch-row">
          <div className="row" style={{ gap: "0.5rem" }}>
            <strong>1. Silent Cabin Noise Floor (Mute All Audio)</strong>
            <InfoTip
              label="Capture ambient baseline"
              text="Turn off A/C fans, close doors, mute all speakers, and capture the quiet cabin floor once."
            />
            {ambientTrace && (
              <span className="badge ok">
                {session.ambient_noise_floor_db != null ? `${session.ambient_noise_floor_db.toFixed(1)} dB` : "Captured"}
              </span>
            )}
          </div>
          <button
            className={`btn ${ambientTrace ? "" : "primary"}`}
            disabled={measuringId !== null}
            onClick={handleCaptureAmbient}
          >
            {measuringId === "cabin_ambient" ? "Listening..." : ambientTrace ? "Re-capture Floor" : "Capture Baseline"}
          </button>
        </div>

        {err && <div className="banner danger">{err}</div>}
        {rewFreeChecklist && <div className="banner warn">{rewFreeChecklist}</div>}
        {latestSnr?.warning && <div className="banner warn">{latestSnr.warning}</div>}
        {safetyWarnings.map((w, i) => (
          <div key={`raw-sw-${i}`} className="banner warn">
            <strong>Sweep Safety Check:</strong> {w}
          </div>
        ))}

        <div style={{ display: "flex", flexDirection: "column", gap: "0.45rem" }}>
          {session.channels.map((ch) => {
            const chTraces = traces.filter((t) => t.channel_id === ch.id);
            const minHpf = MIN_PINK_HPF_HZ[ch.driver_type] ?? 40;
            const currentHpf = hpfByChannel[ch.id] ?? DEFAULT_PINK_HPF_HZ[ch.driver_type] ?? 40;
            const snr = snrByChannel[ch.id];
            return (
              <div key={ch.id} className="ch-row">
                <div className="row" style={{ gap: "0.45rem" }}>
                  <strong>{ch.label}</strong>
                  {chTraces.length > 0 && <span className="badge ok">Measured</span>}
                  {snr && snr.baseline_available && (
                    <span className={`badge ${snr.passed ? "ok" : "warn"}`}>
                      SNR {snr.snr_margin_db != null ? `+${snr.snr_margin_db.toFixed(1)} dB` : ""}
                    </span>
                  )}
                </div>

                <div className="row" style={{ gap: "0.5rem" }}>
                  <label className="row" style={{ gap: "0.3rem", fontSize: "0.78rem", color: "var(--text-muted)" }}>
                    <span>Pink HPF</span>
                    <input
                      type="number"
                      min={minHpf}
                      max={5000}
                      aria-label={`${ch.label} Pink HPF Hz`}
                      value={currentHpf}
                      onChange={(e) => setHpfByChannel({ ...hpfByChannel, [ch.id]: Number(e.target.value) })}
                      style={{ width: "74px" }}
                    />
                    <span className="mono">Hz</span>
                    <InfoTip
                      label="Pink noise protection HPF"
                      text={`High-pass protection applied to the raw pink noise signal (minimum ${minHpf} Hz for this driver type).`}
                    />
                  </label>
                  <button
                    className={`btn ${chTraces.length > 0 ? "" : "primary"}`}
                    disabled={measuringId !== null}
                    onClick={() => handleMeasureWithPrompt(ch)}
                  >
                    {measuringId === ch.id ? "Capturing..." : chTraces.length > 0 ? "Re-capture" : "Capture Raw MMM"}
                  </button>
                </div>
              </div>
            );
          })}
        </div>

        {hasChartData && (
          <div style={{ display: "flex", flexDirection: "column", gap: "0.5rem" }}>
            <div className="utt-tabs">
              <button
                type="button"
                className={`utt-tab ${chartTab === "snr" ? "active" : ""}`}
                onClick={() => setChartTab("snr")}
              >
                Signal vs. Noise Floor
              </button>
              <button
                type="button"
                className={`utt-tab ${chartTab === "fr" ? "active" : ""}`}
                onClick={() => setChartTab("fr")}
              >
                Raw Frequency Response
              </button>
            </div>
            <AcousticChart
              plot={selectedPlot}
              ambientPlot={ambientPlot}
              mode={chartTab === "snr" ? "snr" : "fr"}
            />
          </div>
        )}

        <div className="step-footer">
          <span />
          <button className="btn primary" onClick={onNext}>
            Continue to Step 3 →
          </button>
        </div>
      </StepShell>
    </>
  );
}
