import { NullMaskZone, ReflectionSpikeMarker, TracePlotData } from "../api/client";

interface Props {
  plot: TracePlotData | null;
  mode: "fr" | "distortion" | "impulse" | "phase" | "delta";
  markerHz?: number;
  targetDb?: number[];
  predictedDb?: number[];
  rawOverrideDb?: number[];
  freqsOverrideHz?: number[];
  nullMasks?: NullMaskZone[];
  reflectionSpikes?: ReflectionSpikeMarker[];
  phaseDeltaBefore?: number[];
  phaseDeltaAfter?: number[];
}

export function AcousticChart({
  plot,
  mode,
  markerHz,
  targetDb,
  predictedDb,
  rawOverrideDb,
  freqsOverrideHz,
  nullMasks = [],
  reflectionSpikes = [],
  phaseDeltaBefore,
  phaseDeltaAfter,
}: Props) {
  const hasEqOverlay = Boolean(freqsOverrideHz?.length && rawOverrideDb?.length);
  const hasPhaseDelta = Boolean(freqsOverrideHz?.length && phaseDeltaBefore?.length);

  if (!plot && !hasEqOverlay && !hasPhaseDelta) {
    return (
      <div className="chart-box muted" style={{ minHeight: "190px", display: "grid", placeItems: "center" }}>
        Capture or select a trace to inspect its graph.
      </div>
    );
  }

  const W = 700;
  const H = 230;
  const PAD = 40;
  const xOf = (f: number) =>
    PAD + ((Math.log10(Math.max(20, Math.min(20000, f))) - Math.log10(20)) / 3) * (W - 2 * PAD);

  const freqGrid = [20, 50, 100, 200, 500, 1000, 2000, 5000, 10000, 20000].map((hz) => (
    <g key={hz}>
      <line x1={xOf(hz)} y1={PAD} x2={xOf(hz)} y2={H - PAD} stroke="#233044" strokeDasharray="2 3" />
      <text x={xOf(hz)} y={H - 12} fill="#8ea0b8" fontSize="10" textAnchor="middle">
        {hz >= 1000 ? `${hz / 1000}k` : hz}
      </text>
    </g>
  ));

  if ((mode === "fr" || mode === "delta") && (hasEqOverlay || plot?.fr)) {
    const frequencies_hz = freqsOverrideHz ?? plot!.fr!.frequencies_hz;
    const magnitude_db = rawOverrideDb ?? plot!.fr!.magnitude_db;
    const allY = [...magnitude_db, ...(targetDb || []), ...(predictedDb || [])];
    const minDb = Math.floor(Math.min(...allY) / 5) * 5;
    const maxDb = Math.ceil(Math.max(...allY) / 5) * 5 + 2;
    const spanDb = Math.max(10, maxDb - minDb);
    const yOf = (db: number) => H - PAD - ((db - minDb) / spanDb) * (H - 2 * PAD);

    const rawPts = frequencies_hz.map((f, i) => `${xOf(f).toFixed(1)},${yOf(magnitude_db[i]).toFixed(1)}`).join(" ");
    const tgtPts = targetDb
      ? frequencies_hz.map((f, i) => `${xOf(f).toFixed(1)},${yOf(targetDb[i]).toFixed(1)}`).join(" ")
      : null;
    const predPts = predictedDb
      ? frequencies_hz.map((f, i) => `${xOf(f).toFixed(1)},${yOf(predictedDb[i]).toFixed(1)}`).join(" ")
      : null;

    return (
      <div className="chart-box">
        <svg viewBox={`0 0 ${W} ${H}`} style={{ width: "100%", height: "auto" }}>
          {nullMasks.map((n, idx) => {
            const x1 = xOf(n.low_hz);
            const x2 = xOf(n.high_hz);
            return (
              <g key={`null-${idx}`}>
                <rect
                  x={x1}
                  y={PAD}
                  width={Math.max(4, x2 - x1)}
                  height={H - 2 * PAD}
                  fill="rgba(248, 113, 113, 0.18)"
                  stroke="rgba(248, 113, 113, 0.5)"
                  strokeDasharray="3 2"
                />
                <text x={(x1 + x2) / 2} y={PAD + 12} fill="#fca5a5" fontSize="9" textAnchor="middle">
                  Null Mask
                </text>
              </g>
            );
          })}
          {freqGrid}
          {reflectionSpikes.map((sp, idx) => (
            <g key={`spike-${idx}`}>
              <line x1={xOf(sp.freq_hz)} y1={PAD} x2={xOf(sp.freq_hz)} y2={H - PAD} stroke="#fbbf24" strokeWidth="1.5" strokeDasharray="4 2" />
              <text x={xOf(sp.freq_hz) + 3} y={PAD + 24} fill="#fde68a" fontSize="9">
                Spike {Math.round(sp.freq_hz)}Hz (Q={sp.q})
              </text>
            </g>
          ))}
          <polyline fill="none" stroke="#38bdf8" strokeWidth="1.9" opacity={predPts ? 0.65 : 1} points={rawPts} />
          {tgtPts && <polyline fill="none" stroke="#9fb0c7" strokeWidth="1.6" strokeDasharray="5 4" points={tgtPts} />}
          {predPts && <polyline fill="none" stroke="#34d399" strokeWidth="2.3" points={predPts} />}
          <text x={PAD} y={18} fill="#edf2f7" fontSize="11">
            {mode === "delta"
              ? `Before (Blue) vs Target (Dashed) vs After (Green) | ${minDb}..${maxDb} dB`
              : predPts
              ? `Raw Unsmoothed (Blue) vs Target (Dashed) vs After-EQ (Green) | ${minDb}..${maxDb} dB`
              : `Raw Unsmoothed FR (${minDb}..${maxDb} dB SPL)`}
          </text>
        </svg>
      </div>
    );
  }

  if (mode === "delta" && hasPhaseDelta) {
    const frequencies_hz = freqsOverrideHz!;
    const yOf = (deg: number) => H / 2 - (Math.max(-180, Math.min(180, deg)) / 180) * (H / 2 - PAD);
    const bPts = frequencies_hz.map((f, i) => `${xOf(f).toFixed(1)},${yOf(phaseDeltaBefore![i]).toFixed(1)}`).join(" ");
    const aPts = phaseDeltaAfter
      ? frequencies_hz.map((f, i) => `${xOf(f).toFixed(1)},${yOf(phaseDeltaAfter[i]).toFixed(1)}`).join(" ")
      : null;

    return (
      <div className="chart-box">
        <svg viewBox={`0 0 ${W} ${H}`} style={{ width: "100%", height: "auto" }}>
          <line x1={PAD} y1={H / 2} x2={W - PAD} y2={H / 2} stroke="#2c384e" />
          {freqGrid}
          <polyline fill="none" stroke="#f87171" strokeWidth="1.8" strokeDasharray="4 3" points={bPts} />
          {aPts && <polyline fill="none" stroke="#34d399" strokeWidth="2.2" points={aPts} />}
          <text x={PAD} y={18} fill="#edf2f7" fontSize="11">
            Residual Phase (L - R): Before APF (Red Dashed) vs After APF (Green)
          </text>
        </svg>
      </div>
    );
  }

  if (mode === "phase" && plot?.fr?.phase_deg?.length) {
    const { frequencies_hz, phase_deg } = plot.fr;
    const yOf = (deg: number) => H / 2 - (Math.max(-180, Math.min(180, deg)) / 180) * (H / 2 - PAD);
    const pts = frequencies_hz.map((f, i) => `${xOf(f).toFixed(1)},${yOf(phase_deg[i]).toFixed(1)}`).join(" ");
    return (
      <div className="chart-box">
        <svg viewBox={`0 0 ${W} ${H}`} style={{ width: "100%", height: "auto" }}>
          <line x1={PAD} y1={H / 2} x2={W - PAD} y2={H / 2} stroke="#2c384e" />
          {freqGrid}
          <polyline fill="none" stroke="#c084fc" strokeWidth="2.0" points={pts} />
          <text x={PAD} y={18} fill="#edf2f7" fontSize="11">
            Phase Trace (-180° to +180°)
          </text>
        </svg>
      </div>
    );
  }

  if (mode === "distortion" && plot?.distortion) {
    const { frequencies_hz, thd_percent } = plot.distortion;
    const maxThd = Math.min(25, Math.max(6, Math.ceil(Math.max(...thd_percent, 5))));
    const yOf = (v: number) => H - PAD - (Math.min(maxThd, v) / maxThd) * (H - 2 * PAD);
    const pts = frequencies_hz.map((f, i) => `${xOf(f).toFixed(1)},${yOf(thd_percent[i]).toFixed(1)}`).join(" ");

    return (
      <div className="chart-box">
        <svg viewBox={`0 0 ${W} ${H}`} style={{ width: "100%", height: "auto" }}>
          {freqGrid}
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

  if (mode === "impulse" && plot?.impulse) {
    const { times_ms, samples, peak_time_ms } = plot.impulse;
    const minT = times_ms[0] ?? 0;
    const maxT = times_ms[times_ms.length - 1] ?? 1;
    const maxAmp = Math.max(1, ...samples.map((s) => Math.abs(s)));
    const xTime = (t: number) => PAD + ((t - minT) / Math.max(0.01, maxT - minT)) * (W - 2 * PAD);
    const yOf = (v: number) => H / 2 - (v / maxAmp) * (H / 2 - PAD);
    const pts = times_ms.map((t, i) => `${xTime(t).toFixed(1)},${yOf(samples[i]).toFixed(1)}`).join(" ");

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
