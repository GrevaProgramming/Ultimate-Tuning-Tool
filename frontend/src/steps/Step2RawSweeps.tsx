import { useEffect, useState } from "react";
import { api, ChannelConfig, TracePlotData, TraceRecord, TuningSession } from "../api/client";
import { AcousticChart } from "../components/AcousticChart";
import { MicDisciplineBanner } from "../components/MicDisciplineBanner";

interface Props {
  session: TuningSession;
  useMock: boolean;
  onNext: () => void;
}

export function Step2RawSweeps({ session, useMock, onNext }: Props) {
  const [traces, setTraces] = useState<TraceRecord[]>([]);
  const [ranges, setRanges] = useState<Record<string, { start: number; end: number }>>({});
  const [measuringId, setMeasuringId] = useState<string | null>(null);
  const [selectedPlot, setSelectedPlot] = useState<TracePlotData | null>(null);
  const [err, setErr] = useState<string | null>(null);

  const loadTraces = async () => {
    const all = await api.listTraces(session.session_id);
    setTraces(all.filter((t) => t.stage === "raw"));
  };

  useEffect(() => {
    const init: Record<string, { start: number; end: number }> = {};
    for (const ch of session.channels) {
      init[ch.id] = {
        start: ch.min_safe_hz,
        end: ch.driver_type === "subwoofer" ? 250 : 20000,
      };
    }
    setRanges(init);
    loadTraces();
  }, [session.session_id, session.channels]);

  const handleMeasure = async (ch: ChannelConfig) => {
    setErr(null);
    setMeasuringId(ch.id);
    try {
      const r = ranges[ch.id] || { start: ch.min_safe_hz, end: 20000 };
      const res = await api.measureRaw(session.session_id, {
        channel_id: ch.id,
        start_freq_hz: r.start,
        end_freq_hz: r.end,
        level_dbfs: -25,
        use_mock: useMock,
      });
      await loadTraces();
      const plot = await api.getTracePlot(session.session_id, res.trace.trace_id);
      setSelectedPlot(plot);
    } catch (ex) {
      setErr(ex instanceof Error ? ex.message : String(ex));
    } finally {
      setMeasuringId(null);
    }
  };

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: "1rem" }}>
      <MicDisciplineBanner
        technique="Stationary Mic"
        muteOthers
        volumeHint="Moderate Volume (-25 dBFS)"
        instruction="Hold or mount the mic stationary on-axis or at the headrest. MUTE every other speaker in your DSP before sweeping each raw driver so we capture clean natural acoustic roll-offs."
      />

      <div className="card">
        <div className="row" style={{ justifyContent: "space-between" }}>
          <div>
            <h2>Step 2: 100% Raw Driver Measurements</h2>
            <p className="muted">
              Minimum sweep frequencies are hard-locked by driver type to protect tweeters and midranges before
              crossovers are set.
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

        <div style={{ display: "flex", flexDirection: "column", gap: "0.65rem", marginTop: "0.85rem" }}>
          {session.channels.map((ch) => {
            const chTraces = traces.filter((t) => t.channel_id === ch.id);
            const r = ranges[ch.id] || { start: ch.min_safe_hz, end: 20000 };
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
                  <span className="badge warn">Safe Lock ≥ {ch.min_safe_hz} Hz</span>
                  {chTraces.length > 0 && (
                    <span className="badge ok" style={{ marginLeft: "0.4rem" }}>
                      {chTraces[chTraces.length - 1].label}
                    </span>
                  )}
                </div>

                <div className="row">
                  <label className="field" style={{ flexDirection: "row", alignItems: "center" }}>
                    Start Hz
                    <input
                      type="number"
                      min={ch.min_safe_hz}
                      max={r.end - 10}
                      value={r.start}
                      onChange={(e) =>
                        setRanges({ ...ranges, [ch.id]: { ...r, start: Number(e.target.value) } })
                      }
                      style={{ width: "86px" }}
                    />
                  </label>
                  <label className="field" style={{ flexDirection: "row", alignItems: "center" }}>
                    End Hz
                    <input
                      type="number"
                      min={r.start + 10}
                      max={22000}
                      value={r.end}
                      onChange={(e) =>
                        setRanges({ ...ranges, [ch.id]: { ...r, end: Number(e.target.value) } })
                      }
                      style={{ width: "92px" }}
                    />
                  </label>
                  <button
                    className="btn primary"
                    disabled={measuringId !== null}
                    onClick={() => handleMeasure(ch)}
                  >
                    {measuringId === ch.id ? "Sweeping..." : "Measure Raw"}
                  </button>
                </div>
              </div>
            );
          })}
        </div>

        <div style={{ marginTop: "1rem" }}>
          <AcousticChart plot={selectedPlot} mode="fr" />
        </div>
      </div>
    </div>
  );
}
