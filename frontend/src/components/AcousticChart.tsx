import { CrossoverPlotData, NullMaskZone, ReflectionSpikeMarker, TargetCurveSpec, TracePlotData } from "../api/client";

interface Props {
  plot: TracePlotData | null;
  mode: "fr" | "distortion" | "impulse" | "phase" | "delta" | "snr" | "crossover" | "target_compare" | "phase_sum";
  markerHz?: number;
  targetDb?: number[];
  predictedDb?: number[];
  rawOverrideDb?: number[];
  freqsOverrideHz?: number[];
  nullMasks?: NullMaskZone[];
  reflectionSpikes?: ReflectionSpikeMarker[];
  phaseDeltaBefore?: number[];
  phaseDeltaAfter?: number[];
  ambientPlot?: TracePlotData | null;
  crossoverPlot?: CrossoverPlotData | null;
  targetCurves?: TargetCurveSpec[];
  selectedCurveId?: string;
  sumSeries?: {
    freqsHz: number[];
    beforeDb: number[];
    afterDb: number[];
    crossoverHz: number;
    gainDb: number;
    label: string;
  } | null;
}

export function TargetCurveSparkline({ curve, active }: { curve: TargetCurveSpec; active: boolean }) {
  const W = 124;
  const H = 34;
  const PAD = 4;
  const freqs = curve.preview_freqs_hz || [];
  const offs = curve.preview_offsets_db || [];
  if (!freqs.length || freqs.length !== offs.length) return null;
  const xOf = (f: number) =>
    PAD + ((Math.log10(Math.max(20, Math.min(20000, f))) - Math.log10(20)) / 3) * (W - 2 * PAD);
  const yOf = (db: number) => H - PAD - ((db - -8) / 20) * (H - 2 * PAD);
  const pts = freqs.map((f, i) => `${xOf(f).toFixed(1)},${yOf(offs[i]).toFixed(1)}`).join(" ");
  return (
    <svg
      viewBox={`0 0 ${W} ${H}`}
      width={W}
      height={H}
      style={{ flexShrink: 0, background: "#090a0c", border: "1px solid rgba(255,255,255,0.08)", borderRadius: "4px" }}
    >
      <line x1={PAD} y1={yOf(0)} x2={W - PAD} y2={yOf(0)} stroke="#262a33" strokeDasharray="2 2" />
      <polyline fill="none" stroke={active ? "#f5f7fa" : "#6c7480"} strokeWidth={active ? "2" : "1.3"} points={pts} />
    </svg>
  );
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
  ambientPlot,
  crossoverPlot,
  targetCurves = [],
  selectedCurveId,
  sumSeries,
}: Props) {
  const hasEqOverlay = Boolean(freqsOverrideHz?.length && rawOverrideDb?.length);
  const hasPhaseDelta = Boolean(freqsOverrideHz?.length && phaseDeltaBefore?.length);
  const hasSpecial =
    (mode === "crossover" && Boolean(crossoverPlot)) ||
    (mode === "target_compare" && targetCurves.length > 0) ||
    (mode === "phase_sum" && Boolean(sumSeries?.freqsHz?.length)) ||
    (mode === "snr" && Boolean(plot?.fr || ambientPlot?.fr));

  if (!plot && !hasEqOverlay && !hasPhaseDelta && !hasSpecial) {
    return (
      <div className="chart-box muted" style={{ minHeight: "160px", display: "grid", placeItems: "center" }}>
        Capture or select a trace to inspect its graph.
      </div>
    );
  }

  const W = 700;
  const H = 225;
  const PAD = 38;
  const xOf = (f: number) =>
    PAD + ((Math.log10(Math.max(20, Math.min(20000, f))) - Math.log10(20)) / 3) * (W - 2 * PAD);

  const freqGrid = [20, 50, 100, 200, 500, 1000, 2000, 5000, 10000, 20000].map((hz) => (
    <g key={hz}>
      <line x1={xOf(hz)} y1={PAD} x2={xOf(hz)} y2={H - PAD} stroke="#1b1f26" strokeDasharray="2 3" />
      <text
        x={xOf(hz)}
        y={H - 12}
        fill="#6c7480"
        fontSize="10"
        fontFamily="Cascadia Mono, Consolas, monospace"
        textAnchor="middle"
      >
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
                  fill="rgba(255, 77, 109, 0.14)"
                  stroke="rgba(255, 77, 109, 0.45)"
                  strokeDasharray="3 2"
                />
                <text x={(x1 + x2) / 2} y={PAD + 12} fill="#ff8ca0" fontSize="9" textAnchor="middle">
                  Null Mask
                </text>
              </g>
            );
          })}
          {freqGrid}
          {reflectionSpikes.map((sp, idx) => (
            <g key={`spike-${idx}`}>
              <line x1={xOf(sp.freq_hz)} y1={PAD} x2={xOf(sp.freq_hz)} y2={H - PAD} stroke="#e5a93b" strokeWidth="1.3" strokeDasharray="4 2" />
              <text x={xOf(sp.freq_hz) + 3} y={PAD + 24} fill="#e5a93b" fontSize="9">
                Spike {Math.round(sp.freq_hz)}Hz (Q={sp.q})
              </text>
            </g>
          ))}
          <polyline
            fill="none"
            stroke={predPts ? "#6b7585" : "#f5f7fa"}
            strokeWidth={predPts ? "1.5" : "2.1"}
            points={rawPts}
          />
          {tgtPts && <polyline fill="none" stroke="#94a3b8" strokeWidth="1.5" strokeDasharray="5 4" points={tgtPts} />}
          {predPts && <polyline fill="none" stroke="#f5f7fa" strokeWidth="2.3" points={predPts} />}
          <text x={PAD} y={18} fill="#e4e8ee" fontSize="11" fontFamily="Cascadia Mono, Consolas, monospace">
            {mode === "delta"
              ? `Before (Gray) vs Target (Dashed) vs After (White) | ${minDb}..${maxDb} dB`
              : predPts
              ? `Raw (Gray) vs Target (Dashed) vs After-EQ (White) | ${minDb}..${maxDb} dB`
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
          <line x1={PAD} y1={H / 2} x2={W - PAD} y2={H / 2} stroke="#262a33" />
          {freqGrid}
          <polyline fill="none" stroke="#ff4d6d" strokeWidth="1.6" strokeDasharray="4 3" points={bPts} />
          {aPts && <polyline fill="none" stroke="#f5f7fa" strokeWidth="2.2" points={aPts} />}
          <text x={PAD} y={18} fill="#e4e8ee" fontSize="11" fontFamily="Cascadia Mono, Consolas, monospace">
            Residual Phase (L - R): Before APF (Crimson Dashed) vs After APF (White)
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
          <line x1={PAD} y1={H / 2} x2={W - PAD} y2={H / 2} stroke="#262a33" />
          {freqGrid}
          <polyline fill="none" stroke="#f5f7fa" strokeWidth="2.0" points={pts} />
          <text x={PAD} y={18} fill="#e4e8ee" fontSize="11" fontFamily="Cascadia Mono, Consolas, monospace">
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
            <line x1={xOf(markerHz)} y1={PAD} x2={xOf(markerHz)} y2={H - PAD} stroke="#f5f7fa" strokeWidth="1.8" strokeDasharray="3 3" />
          )}
          <polyline fill="none" stroke="#e5a93b" strokeWidth="2.1" points={pts} />
          <text x={PAD} y={18} fill="#e4e8ee" fontSize="11" fontFamily="Cascadia Mono, Consolas, monospace">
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
          <line x1={PAD} y1={H / 2} x2={W - PAD} y2={H / 2} stroke="#262a33" />
          <polyline fill="none" stroke="#f5f7fa" strokeWidth="2" points={pts} />
          <text x={PAD} y={18} fill="#e4e8ee" fontSize="11" fontFamily="Cascadia Mono, Consolas, monospace">
            Impulse Response | Peak Arrival: {peak_time_ms.toFixed(2)} ms
          </text>
        </svg>
      </div>
    );
  }

  if (mode === "snr" && (plot?.fr || ambientPlot?.fr)) {
    const active = plot?.fr;
    const amb = ambientPlot?.fr;
    const allY = [...(active?.magnitude_db || []), ...(amb?.magnitude_db || [])];
    const minDb = Math.floor(Math.min(...allY, 15) / 5) * 5;
    const maxDb = Math.ceil(Math.max(...allY, 85) / 5) * 5 + 2;
    const spanDb = Math.max(10, maxDb - minDb);
    const yOf = (db: number) => H - PAD - ((db - minDb) / spanDb) * (H - 2 * PAD);
    const ambPts = amb
      ? amb.frequencies_hz.map((f, i) => `${xOf(f).toFixed(1)},${yOf(amb.magnitude_db[i]).toFixed(1)}`).join(" ")
      : null;
    const actPts = active
      ? active.frequencies_hz.map((f, i) => `${xOf(f).toFixed(1)},${yOf(active.magnitude_db[i]).toFixed(1)}`).join(" ")
      : null;

    return (
      <div className="chart-box">
        <svg viewBox={`0 0 ${W} ${H}`} style={{ width: "100%", height: "auto" }}>
          {freqGrid}
          {ambPts && <polyline fill="none" stroke="#6c7480" strokeWidth="1.6" strokeDasharray="4 3" points={ambPts} />}
          {actPts && <polyline fill="none" stroke="#f5f7fa" strokeWidth="2.2" points={actPts} />}
          <text x={PAD} y={18} fill="#e4e8ee" fontSize="11" fontFamily="Cascadia Mono, Consolas, monospace">
            {actPts && ambPts
              ? `Active MMM (White) vs Cabin Noise Floor (Dashed) | ${minDb}..${maxDb} dB`
              : `Silent Cabin Ambient Floor (${minDb}..${maxDb} dB)`}
          </text>
        </svg>
      </div>
    );
  }

  if (mode === "crossover" && crossoverPlot) {
    const { frequencies_hz, raw_db, combined_acoustic_db, target_lr24_db, corner_hz, slope_db, kind } = crossoverPlot;
    const allY = [...raw_db, ...combined_acoustic_db, ...target_lr24_db];
    const minDb = Math.floor(Math.min(...allY) / 5) * 5;
    const maxDb = Math.ceil(Math.max(...allY) / 5) * 5 + 2;
    const spanDb = Math.max(10, maxDb - minDb);
    const yOf = (db: number) => H - PAD - ((db - minDb) / spanDb) * (H - 2 * PAD);
    const rawPts = frequencies_hz.map((f, i) => `${xOf(f).toFixed(1)},${yOf(raw_db[i]).toFixed(1)}`).join(" ");
    const combPts = frequencies_hz.map((f, i) => `${xOf(f).toFixed(1)},${yOf(combined_acoustic_db[i]).toFixed(1)}`).join(" ");
    const tgtPts = frequencies_hz.map((f, i) => `${xOf(f).toFixed(1)},${yOf(target_lr24_db[i]).toFixed(1)}`).join(" ");

    return (
      <div className="chart-box">
        <svg viewBox={`0 0 ${W} ${H}`} style={{ width: "100%", height: "auto" }}>
          {freqGrid}
          <line x1={xOf(corner_hz)} y1={PAD} x2={xOf(corner_hz)} y2={H - PAD} stroke="#e5a93b" strokeDasharray="3 3" />
          <polyline fill="none" stroke="#6b7585" strokeWidth="1.5" points={rawPts} />
          <polyline fill="none" stroke="#94a3b8" strokeWidth="1.6" strokeDasharray="5 4" points={tgtPts} />
          <polyline fill="none" stroke="#f5f7fa" strokeWidth="2.3" points={combPts} />
          <text x={PAD} y={18} fill="#e4e8ee" fontSize="11" fontFamily="Cascadia Mono, Consolas, monospace">
            {kind.toUpperCase()} @ {corner_hz} Hz ({slope_db} dB/oct): Raw (Gray) | Combined (White) | LR24 Target (Dashed)
          </text>
        </svg>
      </div>
    );
  }

  if (mode === "target_compare" && targetCurves.length > 0) {
    const yOf = (db: number) => H - PAD - ((db - -8) / 22) * (H - 2 * PAD);
    return (
      <div className="chart-box">
        <svg viewBox={`0 0 ${W} ${H}`} style={{ width: "100%", height: "auto" }}>
          {freqGrid}
          <line x1={PAD} y1={yOf(0)} x2={W - PAD} y2={yOf(0)} stroke="#262a33" strokeDasharray="3 3" />
          {targetCurves.map((c) => {
            const active = c.id === selectedCurveId;
            if (active) return null;
            const pts = c.preview_freqs_hz
              .map((f, i) => `${xOf(f).toFixed(1)},${yOf(c.preview_offsets_db[i]).toFixed(1)}`)
              .join(" ");
            return <polyline key={c.id} fill="none" stroke="#3a414c" strokeWidth="1.3" points={pts} />;
          })}
          {targetCurves
            .filter((c) => c.id === selectedCurveId)
            .map((c) => {
              const pts = c.preview_freqs_hz
                .map((f, i) => `${xOf(f).toFixed(1)},${yOf(c.preview_offsets_db[i]).toFixed(1)}`)
                .join(" ");
              return <polyline key={c.id} fill="none" stroke="#ffffff" strokeWidth="2.6" points={pts} />;
            })}
          <text x={PAD} y={18} fill="#e4e8ee" fontSize="11" fontFamily="Cascadia Mono, Consolas, monospace">
            House Target Curve Comparison (-8 to +14 dB; active highlighted)
          </text>
        </svg>
      </div>
    );
  }

  if (mode === "phase_sum" && sumSeries?.freqsHz?.length) {
    const { freqsHz, beforeDb, afterDb, crossoverHz, gainDb, label } = sumSeries;
    const allY = [...beforeDb, ...afterDb];
    const minDb = Math.floor(Math.min(...allY) / 5) * 5;
    const maxDb = Math.ceil(Math.max(...allY) / 5) * 5 + 2;
    const spanDb = Math.max(8, maxDb - minDb);
    const yOf = (db: number) => H - PAD - ((db - minDb) / spanDb) * (H - 2 * PAD);
    const bPts = freqsHz.map((f, i) => `${xOf(f).toFixed(1)},${yOf(beforeDb[i]).toFixed(1)}`).join(" ");
    const aPts = freqsHz.map((f, i) => `${xOf(f).toFixed(1)},${yOf(afterDb[i]).toFixed(1)}`).join(" ");
    return (
      <div className="chart-box">
        <svg viewBox={`0 0 ${W} ${H}`} style={{ width: "100%", height: "auto" }}>
          {freqGrid}
          <line x1={xOf(crossoverHz)} y1={PAD} x2={xOf(crossoverHz)} y2={H - PAD} stroke="#e5a93b" strokeDasharray="3 3" />
          <polyline fill="none" stroke="#ff4d6d" strokeWidth="1.7" strokeDasharray="4 3" points={bPts} />
          <polyline fill="none" stroke="#f5f7fa" strokeWidth="2.4" points={aPts} />
          <text x={PAD} y={18} fill="#e4e8ee" fontSize="11" fontFamily="Cascadia Mono, Consolas, monospace">
            {label} Sum @ {crossoverHz} Hz: Before (Crimson) vs Aligned (White, {gainDb >= 0 ? "+" : ""}
            {gainDb.toFixed(1)} dB)
          </text>
        </svg>
      </div>
    );
  }

  return null;
}
