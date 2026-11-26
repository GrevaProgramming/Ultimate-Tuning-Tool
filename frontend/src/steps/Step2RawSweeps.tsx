import { useEffect, useState } from "react";
import { api, ChannelConfig, DriverType, SnrCheckResult, TracePlotData, TraceRecord, TuningSession } from "../api/client";
import { AcousticChart } from "../components/AcousticChart";
import { InfoTip, StepHeader } from "../components/Disclosure";
import { MicDisciplineBanner } from "../components/MicDisciplineBanner";

interface Props {
  session: TuningSession;
  useMock: boolean;
  onSessionUpdate?: (s: TuningSession) => void;
  onNext: () => void;
}

const DEFAULT_PINK_HPF_HZ: Record<DriverType, number> = {
  tweeter: 600,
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

  const handleMeasureMmm = async (ch: ChannelConfig) => {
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
      await loadTraces();
      const plot = await api.getTracePlot(session.session_id, res.trace.trace_id);
      setSelectedPlot(plot);
    } catch (ex) {
      setErr(ex instanceof Error ? ex.message : String(ex));
    } finally {
      setMeasuringId(null);
    }
  };

  const latestSnr = Object.values(snrByChannel).find((s) => s.warning) || Object.values(snrByChannel)[0] || null;
  const hasChartData = Boolean(selectedPlot || ambientPlot);

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: "0.85rem" }}>
      <MicDisciplineBanner
        technique="Moving Mic Method (MMM)"
        muteOthers
        volumeLockReminder
        volumeHint="Moderate-to-Loud Comfortable Volume"
        instruction="First capture a Silent Cabin Baseline with all audio muted. Then slowly swirl the mic in a figure-8 around your head and ears while band-limited pink noise plays (~30 averages). Mute all other speakers before each driver."
      />

      <div className="card" style={{ display: "flex", flexDirection: "column", gap: "0.85rem" }}>
        <StepHeader
          step={2}
          title="Ambient Floor & Raw MMM"
          action="1. Capture the silent cabin noise floor, then 2. sweep each speaker individually."
          tip="Band-limited pink noise keeps raw drivers safe before crossovers exist (Tweeter ≥ 600 Hz, Midrange ≥ 100 Hz, Midbass ≥ 40 Hz, Sub ≥ 15 Hz)."
        />

        <div className="ch-row">
          <div className="row" style={{ gap: "0.5rem" }}>
            <strong>Silent Cabin Noise Floor</strong>
            <InfoTip
              label="Why capture ambient baseline"
              text="Close doors/windows, mute all speakers, and capture 4 seconds of cabin noise so UTT can verify clean SNR on every sweep."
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
        {latestSnr?.warning && <div className="banner warn">{latestSnr.warning}</div>}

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
                    <span>HPF</span>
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
                    <InfoTip label="Safe Pink HPF" text={`Driver protection floor for ${ch.label}: minimum ${minHpf} Hz.`} />
                  </label>
                  <button
                    className={`btn ${chTraces.length > 0 ? "" : "primary"}`}
                    disabled={measuringId !== null}
                    onClick={() => handleMeasureMmm(ch)}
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
          <button className="btn primary" onClick={onNext}>
            Continue to Step 3 →
          </button>
        </div>
      </div>
    </div>
  );
}
