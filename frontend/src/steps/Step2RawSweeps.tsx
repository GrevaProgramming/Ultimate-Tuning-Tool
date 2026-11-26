import { useEffect, useState } from "react";
import { api, ChannelConfig, DriverType, SnrCheckResult, TracePlotData, TraceRecord, TuningSession } from "../api/client";
import { AcousticChart } from "../components/AcousticChart";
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

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: "1rem" }}>
      <MicDisciplineBanner
        technique="Moving Mic Method (MMM)"
        muteOthers
        volumeLockReminder
        volumeHint="Moderate-to-Loud Comfortable Volume (just loud enough to clear SNR)"
        instruction="First capture a Silent Cabin Baseline so we know your car's noise floor. Then slowly swirl the mic around your head and ears while band-limited pink noise plays (~30 REW RTA averages). Mute all other speakers before measuring each driver."
      />

      <div className="card">
        <div className="row" style={{ justifyContent: "space-between" }}>
          <div>
            <h2>Step 2A: Silent Cabin Noise Floor Baseline</h2>
            <p className="muted">
              Close all doors/windows, turn HVAC fan off (or to normal driving level), mute all audio, and capture the
              silent cabin ambient noise floor. Every measurement afterward is automatically checked for clean SNR.
            </p>
          </div>
          <div className="row">
            {ambientTrace && (
              <span className="badge ok">
                Baseline: {ambientTrace.label}
                {session.ambient_noise_floor_db != null ? ` (${session.ambient_noise_floor_db.toFixed(1)} dB)` : ""}
              </span>
            )}
            <button className="btn primary" disabled={measuringId !== null} onClick={handleCaptureAmbient}>
              {measuringId === "cabin_ambient" ? "Listening..." : "Capture Silent Cabin Baseline"}
            </button>
          </div>
        </div>
      </div>

      <div className="card">
        <div className="row" style={{ justifyContent: "space-between" }}>
          <div>
            <h2>Step 2B: Raw Driver Captures (Band-Limited Pink Noise + MMM ~30 Avg)</h2>
            <p className="muted">
              Pink noise is 24 dB/oct high-pass filtered for driver protection (Tweeter ≥ 600 Hz, Midrange ≥ 100 Hz,
              Midbass ≥ 40 Hz, Subwoofer ≥ 15–20 Hz). Swirl the mic continuously around your head &amp; ears.
            </p>
          </div>
          <button className="btn primary" onClick={onNext}>
            Continue to Step 3
          </button>
        </div>

        {err && (
          <div className="banner danger" style={{ marginTop: "0.75rem" }}>
            {err}
          </div>
        )}

        {latestSnr?.warning && (
          <div className="banner warn" style={{ marginTop: "0.75rem" }}>
            {latestSnr.warning}
          </div>
        )}

        <div style={{ display: "flex", flexDirection: "column", gap: "0.65rem", marginTop: "0.85rem" }}>
          {session.channels.map((ch) => {
            const chTraces = traces.filter((t) => t.channel_id === ch.id);
            const minHpf = MIN_PINK_HPF_HZ[ch.driver_type] ?? 40;
            const currentHpf = hpfByChannel[ch.id] ?? DEFAULT_PINK_HPF_HZ[ch.driver_type] ?? 40;
            const snr = snrByChannel[ch.id];
            return (
              <div
                key={ch.id}
                className="row"
                style={{
                  justifyContent: "space-between",
                  padding: "0.65rem 0.85rem",
                  background: "var(--bg-elevated)",
                  borderRadius: "8px",
                  border: "1px solid var(--border)",
                }}
              >
                <div>
                  <strong>{ch.label}</strong>{" "}
                  <span className="badge warn">Pink HPF ≥ {minHpf} Hz</span>
                  {chTraces.length > 0 && (
                    <span className="badge ok" style={{ marginLeft: "0.4rem" }}>
                      {chTraces[chTraces.length - 1].label}
                    </span>
                  )}
                  {snr && snr.baseline_available && (
                    <span
                      className={`badge ${snr.passed ? "ok" : "warn"}`}
                      style={{ marginLeft: "0.4rem" }}
                    >
                      SNR {snr.snr_margin_db != null ? `+${snr.snr_margin_db.toFixed(1)} dB` : ""}
                    </span>
                  )}
                </div>

                <div className="row">
                  <label className="field" style={{ flexDirection: "row", alignItems: "center" }}>
                    Pink HPF (Hz)
                    <input
                      type="number"
                      min={minHpf}
                      max={5000}
                      value={currentHpf}
                      onChange={(e) =>
                        setHpfByChannel({ ...hpfByChannel, [ch.id]: Number(e.target.value) })
                      }
                      style={{ width: "86px" }}
                    />
                  </label>
                  <button
                    className="btn primary"
                    disabled={measuringId !== null}
                    onClick={() => handleMeasureMmm(ch)}
                  >
                    {measuringId === ch.id ? "Capturing MMM (30 avg)..." : "Capture Raw MMM"}
                  </button>
                </div>
              </div>
            );
          })}
        </div>

        <div style={{ marginTop: "1rem", display: "flex", flexDirection: "column", gap: "0.75rem" }}>
          <AcousticChart plot={selectedPlot} ambientPlot={ambientPlot} mode="snr" />
          <AcousticChart plot={selectedPlot} mode="fr" />
        </div>
      </div>
    </div>
  );
}
