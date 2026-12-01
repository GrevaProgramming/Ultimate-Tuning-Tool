import {
  CrossoverPlotData,
  NullMaskZone,
  PairTargetsResponse,
  ReflectionSpikeMarker,
  TargetCurveSpec,
  TracePlotData,
} from "../api/client";

interface Props {
  plot: TracePlotData | null;
  mode:
    | "fr"
    | "distortion"
    | "impulse"
    | "phase"
    | "delta"
    | "snr"
    | "crossover"
    | "target_compare"
    | "phase_sum"
    | "pair_targets";
  markerHz?: number;
  targetDb?: number[];
  unshiftedTargetDb?: number[];
  predictedDb?: number[];
  rawOverrideDb?: number[];
  freqsOverrideHz?: number[];
  oppositeFr?: { frequencies_hz: number[]; magnitude_db: number[]; label: string } | null;
  nullMasks?: NullMaskZone[];
  reflectionSpikes?: ReflectionSpikeMarker[];
  phaseDeltaBefore?: number[];
  phaseDeltaAfter?: number[];
  ambientPlot?: TracePlotData | null;
  crossoverPlot?: CrossoverPlotData | null;
  targetCurves?: TargetCurveSpec[];
  selectedCurveId?: string;
  pairTargets?: PairTargetsResponse | null;
  sumSeries?: {
    freqsHz: number[];
    beforeDb: number[];
    afterDb: number[];
    crossoverHz: number;
    gainDb: number;
    label: string;
  } | null;
}

const PAIR_COLORS = ["#f5f7fa", "#e5a93b", "#7ee2b8", "#7aa2f7", "#ff8ca0"];

function interpLogFreq(freqs: number[], values: number[], targetHz: number): number {
  if (!freqs.length || !values.length) return 0;
  if (targetHz <= freqs[0]) return values[0];
  const last = freqs.length - 1;
  if (targetHz >= freqs[last]) return values[last];
  const logT = Math.log10(Math.max(1, targetHz));
  let lo = 0;
  let hi = last;
  while (lo + 1 < hi) {
    const mid = (lo + hi) >> 1;
    if (freqs[mid] <= targetHz) lo = mid;
    else hi = mid;
  }
  const f0 = Math.log10(Math.max(1, freqs[lo]));
  const f1 = Math.log10(Math.max(1, freqs[hi]));
  const span = f1 - f0;
  if (span <= 1e-9) return values[lo];
  const t = (logT - f0) / span;
  return values[lo] + t * (values[hi] - values[lo]);
}

function buildSplitDeltaPolygons(
  freqs: number[],
  activeDb: number[],
  oppDb: number[],
  xOf: (f: number) => number,
  yOf: (db: number) => number
): { negPolys: string[]; posPolys: string[] } {
  const negPolys: string[] = [];
  const posPolys: string[] = [];
  for (let i = 0; i < freqs.length - 1; i++) {
    const x0 = xOf(freqs[i]);
    const x1 = xOf(freqs[i + 1]);
    const y0a = yOf(activeDb[i]);
    const y1a = yOf(activeDb[i + 1]);
    const y0o = yOf(oppDb[i]);
    const y1o = yOf(oppDb[i + 1]);
    const d0 = activeDb[i] - oppDb[i];
    const d1 = activeDb[i + 1] - oppDb[i + 1];

    if (d0 * d1 < 0) {
      const t = Math.abs(d0) / (Math.abs(d0) + Math.abs(d1));
      const xm = x0 + t * (x1 - x0);
      const ym = y0a + t * (y1a - y0a);
      const polyA = `${x0.toFixed(1)},${y0a.toFixed(1)} ${xm.toFixed(1)},${ym.toFixed(1)} ${x0.toFixed(1)},${y0o.toFixed(1)}`;
      const polyB = `${xm.toFixed(1)},${ym.toFixed(1)} ${x1.toFixed(1)},${y1a.toFixed(1)} ${x1.toFixed(1)},${y1o.toFixed(1)}`;
      if (d0 < 0) {
        negPolys.push(polyA);
        posPolys.push(polyB);
      } else {
        posPolys.push(polyA);
        negPolys.push(polyB);
      }
    } else if (Math.abs(d0) > 0.05 || Math.abs(d1) > 0.05) {
      const poly = `${x0.toFixed(1)},${y0a.toFixed(1)} ${x1.toFixed(1)},${y1a.toFixed(1)} ${x1.toFixed(1)},${y1o.toFixed(1)} ${x0.toFixed(1)},${y0o.toFixed(1)}`;
      if (d0 < 0 || d1 < 0) negPolys.push(poly);
      else posPolys.push(poly);
    }
  }
  return { negPolys, posPolys };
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
  unshiftedTargetDb,
  predictedDb,
  rawOverrideDb,
  freqsOverrideHz,
  oppositeFr,
  nullMasks = [],
  reflectionSpikes = [],
  phaseDeltaBefore,
  phaseDeltaAfter,
  ambientPlot,
  crossoverPlot,
  targetCurves = [],
  selectedCurveId,
  pairTargets,
  sumSeries,
}: Props) {
  const hasEqOverlay = Boolean(freqsOverrideHz?.length && rawOverrideDb?.length);
  const hasTargetOnly = mode === "fr" && Boolean(freqsOverrideHz?.length && targetDb?.length);
  const hasPhaseDelta = Boolean(freqsOverrideHz?.length && phaseDeltaBefore?.length);
  const hasSpecial =
    (mode === "crossover" && Boolean(crossoverPlot)) ||
    (mode === "target_compare" && targetCurves.length > 0) ||
    (mode === "pair_targets" && Boolean(pairTargets?.pairs?.length)) ||
    (mode === "phase_sum" && Boolean(sumSeries?.freqsHz?.length)) ||
    (mode === "snr" && Boolean(plot?.fr || ambientPlot?.fr));

  if (!plot && !hasEqOverlay && !hasTargetOnly && !hasPhaseDelta && !hasSpecial) {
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

  if ((mode === "fr" || mode === "delta") && (hasEqOverlay || hasTargetOnly || plot?.fr)) {
    const frequencies_hz = freqsOverrideHz ?? plot!.fr!.frequencies_hz;
    const magnitude_db = rawOverrideDb ?? plot?.fr?.magnitude_db ?? null;
    const oppResampled =
      oppositeFr?.frequencies_hz?.length && oppositeFr?.magnitude_db?.length
        ? frequencies_hz.map((f) => interpLogFreq(oppositeFr.frequencies_hz, oppositeFr.magnitude_db, f))
        : null;
    const allY = [
      ...(magnitude_db || []),
      ...(targetDb || []),
      ...(unshiftedTargetDb || []),
      ...(predictedDb || []),
      ...(oppResampled || []),
    ];
    const minDb = Math.floor(Math.min(...allY) / 5) * 5;
    const maxDb = Math.ceil(Math.max(...allY) / 5) * 5 + 2;
    const spanDb = Math.max(10, maxDb - minDb);
    const yOf = (db: number) => H - PAD - ((db - minDb) / spanDb) * (H - 2 * PAD);

    const rawPts = magnitude_db
      ? frequencies_hz.map((f, i) => `${xOf(f).toFixed(1)},${yOf(magnitude_db[i]).toFixed(1)}`).join(" ")
      : null;
    const tgtPts =
      targetDb && targetDb.length === frequencies_hz.length
        ? frequencies_hz.map((f, i) => `${xOf(f).toFixed(1)},${yOf(targetDb[i]).toFixed(1)}`).join(" ")
        : null;
    const unshiftedPts =
      unshiftedTargetDb && unshiftedTargetDb.length === frequencies_hz.length
        ? frequencies_hz.map((f, i) => `${xOf(f).toFixed(1)},${yOf(unshiftedTargetDb[i]).toFixed(1)}`).join(" ")
        : null;
    const predPts =
      predictedDb && predictedDb.length === frequencies_hz.length
        ? frequencies_hz.map((f, i) => `${xOf(f).toFixed(1)},${yOf(predictedDb[i]).toFixed(1)}`).join(" ")
        : null;
    const oppPts = oppResampled
      ? frequencies_hz.map((f, i) => `${xOf(f).toFixed(1)},${yOf(oppResampled[i]).toFixed(1)}`).join(" ")
      : null;

    const deltaTargetRef =
      !oppResampled && !predPts && magnitude_db && targetDb && targetDb.length === frequencies_hz.length
        ? targetDb
        : null;

    const deltaShading =
      magnitude_db && oppResampled
        ? buildSplitDeltaPolygons(frequencies_hz, magnitude_db, oppResampled, xOf, yOf)
        : deltaTargetRef && magnitude_db
        ? buildSplitDeltaPolygons(frequencies_hz, magnitude_db, deltaTargetRef, xOf, yOf)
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
          {deltaShading?.negPolys.map((pts, idx) => (
            <polygon key={`dneg-${idx}`} points={pts} fill="rgba(255, 77, 109, 0.28)" />
          ))}
          {deltaShading?.posPolys.map((pts, idx) => (
            <polygon key={`dpos-${idx}`} points={pts} fill="rgba(229, 169, 59, 0.28)" />
          ))}
          {reflectionSpikes.map((sp, idx) => (
            <g key={`spike-${idx}`}>
              <line x1={xOf(sp.freq_hz)} y1={PAD} x2={xOf(sp.freq_hz)} y2={H - PAD} stroke="#e5a93b" strokeWidth="1.3" strokeDasharray="4 2" />
              <text x={xOf(sp.freq_hz) + 3} y={PAD + 24} fill="#e5a93b" fontSize="9">
                Spike {Math.round(sp.freq_hz)}Hz (Q={sp.q})
              </text>
            </g>
          ))}
          {oppPts && (
            <polyline fill="none" stroke="#8b94a3" strokeWidth="1.25" strokeDasharray="2 2" opacity={0.8} points={oppPts} />
          )}
          {unshiftedPts && (
            <polyline fill="none" stroke="#6c7480" strokeWidth="1.15" strokeDasharray="3 3" opacity={0.65} points={unshiftedPts} />
          )}
          {rawPts && (
            <polyline
              fill="none"
              stroke={predPts ? "#6b7585" : "#f5f7fa"}
              strokeWidth={predPts ? "1.5" : "2.1"}
              points={rawPts}
            />
          )}
          {tgtPts && <polyline fill="none" stroke="#94a3b8" strokeWidth="1.5" strokeDasharray="5 4" points={tgtPts} />}
          {predPts && <polyline fill="none" stroke="#f5f7fa" strokeWidth="2.3" points={predPts} />}
          <text x={PAD} y={18} fill="#e4e8ee" fontSize="11" fontFamily="Cascadia Mono, Consolas, monospace">
            {mode === "delta"
              ? `Before (Gray) vs Target (Dashed) vs After (White) | ${minDb}..${maxDb} dB`
              : predPts
              ? `Raw (Gray) vs Pair Target (Dashed) vs After-EQ (White) | ${minDb}..${maxDb} dB`
              : rawPts && tgtPts
              ? `Measured MMM (White) vs Pair Target (Dashed) | ${minDb}..${maxDb} dB`
              : tgtPts
              ? `Per-Pair Target Curve Preview | ${minDb}..${maxDb} dB`
              : `Raw Unsmoothed FR (${minDb}..${maxDb} dB SPL)`}
          </text>
        </svg>
        {(oppResampled || deltaTargetRef || unshiftedPts) && (
          <div
            className="row"
            style={{
              gap: "0.75rem",
              flexWrap: "wrap",
              fontSize: "0.73rem",
              color: "var(--text-muted)",
              padding: "0.25rem 0.5rem 0.1rem",
              borderTop: "1px solid rgba(255,255,255,0.06)",
              marginTop: "0.2rem",
            }}
          >
            {unshiftedPts && (
              <span className="row" style={{ gap: "0.3rem" }}>
                <span style={{ display: "inline-block", width: 14, borderTop: "1px dashed #6c7480" }} />
                Faint dashed: unshifted baseline target
              </span>
            )}
            {deltaTargetRef && !oppResampled && (
              <>
                <span className="row" style={{ gap: "0.3rem" }}>
                  <span
                    style={{
                      display: "inline-block",
                      width: 10,
                      height: 10,
                      borderRadius: 2,
                      background: "rgba(255, 77, 109, 0.45)",
                      border: "1px solid rgba(255, 77, 109, 0.7)",
                    }}
                  />
                  Red: below target
                </span>
                <span className="row" style={{ gap: "0.3rem" }}>
                  <span
                    style={{
                      display: "inline-block",
                      width: 10,
                      height: 10,
                      borderRadius: 2,
                      background: "rgba(229, 169, 59, 0.45)",
                      border: "1px solid rgba(229, 169, 59, 0.7)",
                    }}
                  />
                  Amber: above target
                </span>
              </>
            )}
            {oppResampled && oppositeFr && (
              <>
                <span className="row" style={{ gap: "0.3rem" }}>
                  <span style={{ display: "inline-block", width: 14, borderTop: "1px dotted #8b94a3" }} />
                  Opposite ({oppositeFr.label})
                </span>
                <span className="row" style={{ gap: "0.3rem" }}>
                  <span
                    style={{
                      display: "inline-block",
                      width: 10,
                      height: 10,
                      borderRadius: 2,
                      background: "rgba(255, 77, 109, 0.45)",
                      border: "1px solid rgba(255, 77, 109, 0.7)",
                    }}
                  />
                  Red: active side &lt; opposite
                </span>
                <span className="row" style={{ gap: "0.3rem" }}>
                  <span
                    style={{
                      display: "inline-block",
                      width: 10,
                      height: 10,
                      borderRadius: 2,
                      background: "rgba(229, 169, 59, 0.45)",
                      border: "1px solid rgba(229, 169, 59, 0.7)",
                    }}
                  />
                  Amber: active side &gt; opposite
                </span>
              </>
            )}
          </div>
        )}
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

  if (mode === "pair_targets" && pairTargets?.pairs?.length) {
    const freqs = pairTargets.frequencies_hz;
    const allY = [...pairTargets.house_curve_db, ...pairTargets.pairs.flatMap((p) => p.offsets_db)];
    const minDb = Math.max(-40, Math.floor(Math.min(...allY) / 5) * 5);
    const maxDb = Math.ceil(Math.max(...allY) / 5) * 5 + 2;
    const spanDb = Math.max(12, maxDb - minDb);
    const yOf = (db: number) => H - PAD - ((Math.max(minDb, db) - minDb) / spanDb) * (H - 2 * PAD);
    const housePts = freqs.map((f, i) => `${xOf(f).toFixed(1)},${yOf(pairTargets.house_curve_db[i]).toFixed(1)}`).join(" ");

    return (
      <div className="chart-box">
        <svg viewBox={`0 0 ${W} ${H}`} style={{ width: "100%", height: "auto" }}>
          {freqGrid}
          <polyline fill="none" stroke="#6c7480" strokeWidth="1.35" strokeDasharray="4 3" points={housePts} />
          {pairTargets.pairs.map((p, idx) => {
            const color = PAIR_COLORS[idx % PAIR_COLORS.length];
            const pts = freqs.map((f, i) => `${xOf(f).toFixed(1)},${yOf(p.offsets_db[i]).toFixed(1)}`).join(" ");
            return <polyline key={p.pair_key} fill="none" stroke={color} strokeWidth="2.0" points={pts} />;
          })}
          <text x={PAD} y={18} fill="#e4e8ee" fontSize="11" fontFamily="Cascadia Mono, Consolas, monospace">
            Per-Pair Acoustic Target Curves (House Curve + LR24 Slopes)
          </text>
        </svg>
        <div
          className="row"
          style={{
            gap: "0.7rem",
            flexWrap: "wrap",
            fontSize: "0.73rem",
            color: "var(--text-muted)",
            padding: "0.25rem 0.5rem 0.1rem",
            borderTop: "1px solid rgba(255,255,255,0.06)",
            marginTop: "0.2rem",
          }}
        >
          <span className="row" style={{ gap: "0.3rem" }}>
            <span style={{ display: "inline-block", width: 14, borderTop: "1px dashed #6c7480" }} />
            House ({pairTargets.target_curve_id})
          </span>
          {pairTargets.pairs.map((p, idx) => {
            const color = PAIR_COLORS[idx % PAIR_COLORS.length];
            const xoText = `${p.hpf_hz ? `${Math.round(p.hpf_hz)}` : "—"} / ${p.lpf_hz ? `${Math.round(p.lpf_hz)}` : "—"} Hz`;
            return (
              <span key={p.pair_key} className="row" style={{ gap: "0.3rem", color: "#d7dce4" }}>
                <span style={{ display: "inline-block", width: 12, borderTop: `2.5px solid ${color}` }} />
                {p.label} ({xoText})
              </span>
            );
          })}
        </div>
      </div>
    );
  }

  return null;
}
