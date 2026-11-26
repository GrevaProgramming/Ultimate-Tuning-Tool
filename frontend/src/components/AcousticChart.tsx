import { TracePlotData } from "../api/client";

interface Props {
  plot: TracePlotData | null;
  mode: "fr" | "distortion" | "impulse";
  markerHz?: number;
}

export function AcousticChart({ plot, mode, markerHz }: Props) {
  if (!plot) {
    return (
      <div className="chart-box muted" style={{ minHeight: "190px", display: "grid", placeItems: "center" }}>
        Capture or select a trace to inspect its graph.
      </div>
    );
  }

  const W = 680;
  const H = 210;
  const PAD = 38;

  if (mode === "fr" && plot.fr) {
    const { frequencies_hz, magnitude_db } = plot.fr;
    const minDb = Math.floor(Math.min(...magnitude_db) / 5) * 5;
    const maxDb = Math.ceil(Math.max(...magnitude_db) / 5) * 5 + 2;
    const spanDb = Math.max(10, maxDb - minDb);
    const xOf = (f: number) =>
      PAD + ((Math.log10(Math.max(20, Math.min(20000, f))) - Math.log10(20)) / 3) * (W - 2 * PAD);
    const yOf = (db: number) => H - PAD - ((db - minDb) / spanDb) * (H - 2 * PAD);
    const pts = frequencies_hz.map((f, i) => `${xOf(f).toFixed(1)},${yOf(magnitude_db[i]).toFixed(1)}`).join(" ");

    return (
      <div className="chart-box">
        <svg viewBox={`0 0 ${W} ${H}`} style={{ width: "100%", height: "auto" }}>
          {[20, 50, 100, 200, 500, 1000, 2000, 5000, 10000, 20000].map((hz) => (
            <g key={hz}>
              <line x1={xOf(hz)} y1={PAD} x2={xOf(hz)} y2={H - PAD} stroke="#233044" strokeDasharray="2 3" />
              <text x={xOf(hz)} y={H - 12} fill="#8ea0b8" fontSize="10" textAnchor="middle">
                {hz >= 1000 ? `${hz / 1000}k` : hz}
              </text>
            </g>
          ))}
          <polyline fill="none" stroke="#38bdf8" strokeWidth="2.2" points={pts} />
          <text x={PAD} y={18} fill="#edf2f7" fontSize="11">
            Raw Unsmoothed FR ({minDb}..{maxDb} dB SPL)
          </text>
        </svg>
      </div>
    );
  }

  if (mode === "distortion" && plot.distortion) {
    const { frequencies_hz, thd_percent } = plot.distortion;
    const maxThd = Math.min(25, Math.max(6, Math.ceil(Math.max(...thd_percent, 5))));
    const xOf = (f: number) =>
      PAD + ((Math.log10(Math.max(20, Math.min(20000, f))) - Math.log10(20)) / 3) * (W - 2 * PAD);
    const yOf = (v: number) => H - PAD - (Math.min(maxThd, v) / maxThd) * (H - 2 * PAD);
    const pts = frequencies_hz.map((f, i) => `${xOf(f).toFixed(1)},${yOf(thd_percent[i]).toFixed(1)}`).join(" ");

    return (
      <div className="chart-box">
        <svg viewBox={`0 0 ${W} ${H}`} style={{ width: "100%", height: "auto" }}>
          {[20, 50, 100, 200, 500, 1000, 2000, 5000, 10000, 20000].map((hz) => (
            <g key={hz}>
              <line x1={xOf(hz)} y1={PAD} x2={xOf(hz)} y2={H - PAD} stroke="#233044" strokeDasharray="2 3" />
              <text x={xOf(hz)} y={H - 12} fill="#8ea0b8" fontSize="10" textAnchor="middle">
                {hz >= 1000 ? `${hz / 1000}k` : hz}
              </text>
            </g>
          ))}
          {markerHz && (
            <line x1={xOf(markerHz)} y1={PAD} x2={xOf(markerHz)} y2={H - PAD} stroke="#34d399" strokeWidth="2" />
          )}
          <polyline fill="none" stroke="#fbbf24" strokeWidth="2.2" points={pts} />
          <text x={PAD} y={18} fill="#edf2f7" fontSize="11">
            Near-Field THD % (0–{maxThd}%) {markerHz ? `| Recommended HPF: ${markerHz} Hz` : ""}
          </text>
        </svg>
      </div>
    );
  }

  if (mode === "impulse" && plot.impulse) {
    const { times_ms, samples, peak_time_ms } = plot.impulse;
    const minT = times_ms[0] ?? 0;
    const maxT = times_ms[times_ms.length - 1] ?? 1;
    const maxAmp = Math.max(1, ...samples.map((s) => Math.abs(s)));
    const xOf = (t: number) => PAD + ((t - minT) / Math.max(0.01, maxT - minT)) * (W - 2 * PAD);
    const yOf = (v: number) => H / 2 - (v / maxAmp) * (H / 2 - PAD);
    const pts = times_ms.map((t, i) => `${xOf(t).toFixed(1)},${yOf(samples[i]).toFixed(1)}`).join(" ");

    return (
      <div className="chart-box">
        <svg viewBox={`0 0 ${W} ${H}`} style={{ width: "100%", height: "auto" }}>
          <line x1={PAD} y1={H / 2} x2={W - PAD} y2={H / 2} stroke="#2c384e" />
          <polyline fill="none" stroke="#34d399" strokeWidth="2" points={pts} />
          <text x={PAD} y={18} fill="#edf2f7" fontSize="11">
            Impulse Response | Peak Arrival: {peak_time_ms.toFixed(2)} ms
          </text>
        </svg>
      </div>
    );
  }

  return null;
}
