import { useId, useState } from "react";
import {
  CrossoverPlotData,
  NullMaskZone,
  PairTargetsResponse,
  ReflectionSpikeMarker,
  TargetCurveSpec,
  TracePlotData,
} from "../api/client";
import { computePassbandEqYAxis } from "./eqChartUtils";

export interface AcousticChartSeries {
  id: string;
  label: string;
  color: string;
  frequencies_hz: number[];
  magnitude_db: number[];
}

export interface AcousticChartEtcSeries {
  id: string;
  label: string;
  color: string;
  plot: TracePlotData;
}

export interface AcousticChartPhaseSeries {
  id: string;
  label: string;
  color: string;
  frequencies_hz: number[];
  phase_deg: number[];
}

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
  series?: AcousticChartSeries[];
  etcSeries?: AcousticChartEtcSeries[];
  phaseSeries?: AcousticChartPhaseSeries[];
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
  passbandHz?: [number | null, number | null];
  showRaw?: boolean;
  showPredicted?: boolean;
  showTarget?: boolean;
  titleOverride?: string;
}

const PAIR_COLORS = ["#f59e0b", "#34d399", "#38bdf8", "#a78bfa", "#ff8ca0"];

function buildWrappedPhaseSegments(
  freqs: number[],
  phases: number[],
  xFn: (f: number) => number,
  yFn: (deg: number) => number
): string[] {
  const segments: string[] = [];
  let cur: string[] = [];
  let prevPhase: number | null = null;
  const n = Math.min(freqs.length, phases.length);
  for (let i = 0; i < n; i++) {
    const f = freqs[i];
    const p = phases[i];
    if (!Number.isFinite(f) || !Number.isFinite(p) || f < 20 || f > 20000) {
      if (cur.length >= 2) segments.push(cur.join(" "));
      cur = [];
      prevPhase = null;
      continue;
    }
    if (prevPhase !== null && Math.abs(p - prevPhase) > 180) {
      if (cur.length >= 2) segments.push(cur.join(" "));
      cur = [];
    }
    cur.push(`${xFn(f).toFixed(1)},${yFn(p).toFixed(1)}`);
    prevPhase = p;
  }
  if (cur.length >= 2) segments.push(cur.join(" "));
  return segments;
}

function filterAudiblePoints(
  freqs: number[],
  mags: number[]
): Array<{ f: number; db: number }> {
  const out: Array<{ f: number; db: number }> = [];
  const n = Math.min(freqs.length, mags.length);
  for (let i = 0; i < n; i++) {
    const f = freqs[i];
    const db = mags[i];
    if (Number.isFinite(f) && Number.isFinite(db) && f >= 20 && f <= 20000) {
      out.push({ f, db });
    }
  }
  if (out.length > 0) return out;
  for (let i = 0; i < n; i++) {
    const f = freqs[i];
    const db = mags[i];
    if (Number.isFinite(f) && Number.isFinite(db)) {
      out.push({ f, db });
    }
  }
  return out;
}

function computeAutoYAxis(values: number[]): {
  minDb: number;
  maxDb: number;
  spanDb: number;
  ticks: number[];
} {
  const finite = values.filter((v) => Number.isFinite(v));
  if (finite.length === 0) {
    return { minDb: 15, maxDb: 85, spanDb: 70, ticks: [20, 30, 40, 50, 60, 70, 80] };
  }
  let rawMin = finite[0];
  let rawMax = finite[0];
  for (let i = 1; i < finite.length; i++) {
    if (finite[i] < rawMin) rawMin = finite[i];
    if (finite[i] > rawMax) rawMax = finite[i];
  }
  let minDb = Math.floor((rawMin - 5) / 5) * 5;
  let maxDb = Math.ceil((rawMax + 5) / 5) * 5;
  if (maxDb - minDb < 15) {
    const mid = Math.round((minDb + maxDb) / 10) * 5;
    minDb = mid - 10;
    maxDb = mid + 10;
  }
  const spanDb = Math.max(15, maxDb - minDb);
  const step = spanDb <= 35 ? 5 : spanDb <= 75 ? 10 : 20;
  const ticks: number[] = [];
  const firstTick = Math.ceil(minDb / step) * step;
  for (let t = firstTick; t <= maxDb; t += step) {
    ticks.push(t);
  }
  return { minDb, maxDb, spanDb, ticks };
}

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
  series = [],
  etcSeries = [],
  phaseSeries = [],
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
  passbandHz,
  showRaw = true,
  showPredicted = true,
  showTarget = true,
  titleOverride,
}: Props) {
  const clipId = `eq-plot-clip-${useId().replace(/[^a-zA-Z0-9_-]/g, "")}`;
  const [hoveredRefIdx, setHoveredRefIdx] = useState<number | null>(null);
  const [hoveredEqOverlay, setHoveredEqOverlay] = useState<{
    kind: "null" | "spike";
    x: number;
    label: string;
    detail: string;
  } | null>(null);
  const [etcHoverPt, setEtcHoverPt] = useState<{
    time_ms: number;
    level_db: number;
    distance_delta_cm: number;
    distance_delta_in: number;
    x: number;
    y: number;
  } | null>(null);
  const [multiEtcHoverMs, setMultiEtcHoverMs] = useState<number | null>(null);
  const [phaseSumHover, setPhaseSumHover] = useState<{
    freq_hz: number;
    before_db: number;
    after_db: number;
    x: number;
    yBefore: number;
    yAfter: number;
  } | null>(null);

  const hasEqOverlay = Boolean(freqsOverrideHz?.length && rawOverrideDb?.length);
  const hasTargetOnly = mode === "fr" && Boolean(freqsOverrideHz?.length && targetDb?.length);
  const hasPhaseDelta = Boolean(freqsOverrideHz?.length && phaseDeltaBefore?.length);
  const hasSpecial =
    (mode === "crossover" && Boolean(crossoverPlot)) ||
    (mode === "target_compare" && targetCurves.length > 0) ||
    (mode === "pair_targets" && Boolean(pairTargets?.pairs?.length)) ||
    (mode === "phase_sum" && Boolean(sumSeries?.freqsHz?.length)) ||
    (mode === "snr" && Boolean(series.length > 0 || plot?.fr || ambientPlot?.fr)) ||
    (mode === "fr" && series.length > 0) ||
    (mode === "impulse" && Boolean(etcSeries.length > 0)) ||
    (mode === "phase" && Boolean(phaseSeries.length > 0));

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

  const PAD_LEFT = 48;
  const PAD_RIGHT = 16;
  const PAD_TOP = 26;
  const PAD_BOTTOM = 26;
  const xOfWide = (f: number) =>
    PAD_LEFT + ((Math.log10(Math.max(20, Math.min(20000, f))) - Math.log10(20)) / 3) * (W - PAD_LEFT - PAD_RIGHT);
  const freqGridWide = [20, 50, 100, 200, 500, 1000, 2000, 5000, 10000, 20000].map((hz) => (
    <g key={`wg-${hz}`}>
      <line x1={xOfWide(hz)} y1={PAD_TOP} x2={xOfWide(hz)} y2={H - PAD_BOTTOM} stroke="#1b1f26" strokeDasharray="2 3" />
      <text
        x={xOfWide(hz)}
        y={H - 9}
        fill="#6c7480"
        fontSize="10"
        fontFamily="Cascadia Mono, Consolas, monospace"
        textAnchor="middle"
      >
        {hz >= 1000 ? `${hz / 1000}k` : hz}
      </text>
    </g>
  ));
  const renderDbAxis = (ticks: number[], yOfWide: (db: number) => number) => (
    <>
      {ticks.map((db) => (
        <g key={`y-${db}`}>
          <line
            x1={PAD_LEFT}
            y1={yOfWide(db)}
            x2={W - PAD_RIGHT}
            y2={yOfWide(db)}
            stroke="rgba(255,255,255,0.06)"
            strokeDasharray="2 3"
          />
          <text
            x={PAD_LEFT - 6}
            y={yOfWide(db) + 3}
            fill="#8b94a3"
            fontSize="9.5"
            fontFamily="Cascadia Mono, Consolas, monospace"
            textAnchor="end"
          >
            {db} dB
          </text>
        </g>
      ))}
      <line x1={PAD_LEFT} y1={PAD_TOP} x2={PAD_LEFT} y2={H - PAD_BOTTOM} stroke="rgba(255,255,255,0.12)" />
    </>
  );

  if ((mode === "fr" || mode === "delta") && (hasEqOverlay || hasTargetOnly || plot?.fr || series.length > 0)) {
    const useWideLayout = mode === "fr" && series.length > 0;
    if (useWideLayout) {
      const seriesPoints = series.map((s) => ({
        ...s,
        ptsArr: filterAudiblePoints(s.frequencies_hz, s.magnitude_db),
      }));
      const refFreqs = seriesPoints[0]?.ptsArr.map((p) => p.f) || freqsOverrideHz || [];
      const refMags = seriesPoints[0]?.ptsArr.map((p) => p.db) || [];
      const { minDb, maxDb, spanDb, ticks } = computePassbandEqYAxis({
        freqs: refFreqs,
        rawDb: refMags,
        targetDb: showTarget ? targetDb : null,
        extraDb: seriesPoints.slice(1).map((s) => s.ptsArr.map((p) => p.db)),
        hpfHz: passbandHz?.[0] ?? null,
        lpfHz: passbandHz?.[1] ?? null,
      });
      const yOfWide = (db: number) =>
        H - PAD_BOTTOM - ((db - minDb) / spanDb) * (H - PAD_TOP - PAD_BOTTOM);
      const tgtOverlayPts =
        showTarget && targetDb && freqsOverrideHz && targetDb.length === freqsOverrideHz.length
          ? freqsOverrideHz.map((f, i) => `${xOfWide(f).toFixed(1)},${yOfWide(targetDb[i]).toFixed(1)}`).join(" ")
          : null;

      return (
        <div className="chart-box">
          <svg viewBox={`0 0 ${W} ${H}`} style={{ width: "100%", height: "auto" }}>
            <defs>
              <clipPath id={clipId}>
                <rect x={PAD_LEFT} y={PAD_TOP} width={W - PAD_LEFT - PAD_RIGHT} height={H - PAD_TOP - PAD_BOTTOM} />
              </clipPath>
            </defs>
            {renderDbAxis(ticks, yOfWide)}
            {freqGridWide}
            <g clipPath={`url(#${clipId})`}>
              {seriesPoints.map((s) => {
                const pts = s.ptsArr
                  .map((p) => `${xOfWide(p.f).toFixed(1)},${yOfWide(p.db).toFixed(1)}`)
                  .join(" ");
                return (
                  <polyline
                    key={s.id}
                    fill="none"
                    stroke={s.color}
                    strokeWidth={seriesPoints.length === 1 ? "2.3" : "2.0"}
                    strokeLinecap="round"
                    strokeLinejoin="round"
                    points={pts}
                  />
                );
              })}
              {tgtOverlayPts && (
                <polyline
                  fill="none"
                  stroke="#38bdf8"
                  strokeWidth="1.5"
                  strokeDasharray="5 4"
                  points={tgtOverlayPts}
                />
              )}
            </g>
            <text x={PAD_LEFT} y={16} fill="#e4e8ee" fontSize="11" fontFamily="Cascadia Mono, Consolas, monospace">
              {titleOverride ||
                (seriesPoints.length === 1
                  ? `${seriesPoints[0].label} (${minDb}..${maxDb} dB SPL)`
                  : `Multi-Speaker Comparison — ${seriesPoints.length} Channels (${minDb}..${maxDb} dB SPL)`)}
            </text>
          </svg>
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
            {seriesPoints.map((s) => (
              <span key={`leg-${s.id}`} className="row" style={{ gap: "0.3rem", color: s.color }}>
                <span style={{ display: "inline-block", width: 14, borderTop: `2px solid ${s.color}` }} />
                {s.label}
              </span>
            ))}
            {tgtOverlayPts && (
              <span className="row" style={{ gap: "0.3rem", color: "#38bdf8" }}>
                <span style={{ display: "inline-block", width: 14, borderTop: "2px dashed #38bdf8" }} />
                Target
              </span>
            )}
          </div>
        </div>
      );
    }

    const frequencies_hz = freqsOverrideHz ?? plot!.fr!.frequencies_hz;
    const magnitude_db = rawOverrideDb ?? plot?.fr?.magnitude_db ?? null;
    const oppResampled =
      oppositeFr?.frequencies_hz?.length && oppositeFr?.magnitude_db?.length
        ? frequencies_hz.map((f) => interpLogFreq(oppositeFr.frequencies_hz, oppositeFr.magnitude_db, f))
        : null;
    const hasVisible =
      (showRaw && Boolean(magnitude_db)) ||
      (showTarget && Boolean(targetDb)) ||
      (showPredicted && Boolean(predictedDb));
    const { minDb, maxDb, spanDb, ticks } = computePassbandEqYAxis({
      freqs: frequencies_hz,
      rawDb: showRaw || !hasVisible ? magnitude_db : null,
      targetDb: showTarget || !hasVisible ? targetDb : null,
      predictedDb: showPredicted || !hasVisible ? predictedDb : null,
      extraDb: [showTarget ? unshiftedTargetDb : null, oppResampled],
      hpfHz: passbandHz?.[0] ?? null,
      lpfHz: passbandHz?.[1] ?? null,
    });
    const yOfWide = (db: number) =>
      H - PAD_BOTTOM - ((db - minDb) / spanDb) * (H - PAD_TOP - PAD_BOTTOM);

    const rawPts =
      showRaw && magnitude_db
        ? frequencies_hz.map((f, i) => `${xOfWide(f).toFixed(1)},${yOfWide(magnitude_db[i]).toFixed(1)}`).join(" ")
        : null;
    const tgtPts =
      showTarget && targetDb && targetDb.length === frequencies_hz.length
        ? frequencies_hz.map((f, i) => `${xOfWide(f).toFixed(1)},${yOfWide(targetDb[i]).toFixed(1)}`).join(" ")
        : null;
    const unshiftedPts =
      showTarget && unshiftedTargetDb && unshiftedTargetDb.length === frequencies_hz.length
        ? frequencies_hz
            .map((f, i) => `${xOfWide(f).toFixed(1)},${yOfWide(unshiftedTargetDb[i]).toFixed(1)}`)
            .join(" ")
        : null;
    const predPts =
      showPredicted && predictedDb && predictedDb.length === frequencies_hz.length
        ? frequencies_hz.map((f, i) => `${xOfWide(f).toFixed(1)},${yOfWide(predictedDb[i]).toFixed(1)}`).join(" ")
        : null;
    const oppPts = oppResampled
      ? frequencies_hz.map((f, i) => `${xOfWide(f).toFixed(1)},${yOfWide(oppResampled[i]).toFixed(1)}`).join(" ")
      : null;

    const deltaTargetRef =
      !oppResampled && !predPts && rawPts && magnitude_db && tgtPts && targetDb
        ? targetDb
        : null;

    const deltaShading =
      rawPts && magnitude_db && oppResampled
        ? buildSplitDeltaPolygons(frequencies_hz, magnitude_db, oppResampled, xOfWide, yOfWide)
        : deltaTargetRef && magnitude_db
        ? buildSplitDeltaPolygons(frequencies_hz, magnitude_db, deltaTargetRef, xOfWide, yOfWide)
        : null;

    return (
      <div className="chart-box">
        <svg viewBox={`0 0 ${W} ${H}`} style={{ width: "100%", height: "auto" }}>
          <defs>
            <clipPath id={clipId}>
              <rect x={PAD_LEFT} y={PAD_TOP} width={W - PAD_LEFT - PAD_RIGHT} height={H - PAD_TOP - PAD_BOTTOM} />
            </clipPath>
          </defs>
          {renderDbAxis(ticks, yOfWide)}
          {freqGridWide}
          <g clipPath={`url(#${clipId})`}>
            {nullMasks.map((n, idx) => {
              const x1 = xOfWide(n.low_hz);
              const x2 = xOfWide(n.high_hz);
              const cx = Math.max(PAD_LEFT + 60, Math.min(W - PAD_RIGHT - 60, (x1 + x2) / 2));
              return (
                <rect
                  key={`null-${idx}`}
                  x={x1}
                  y={PAD_TOP}
                  width={Math.max(5, x2 - x1)}
                  height={H - PAD_TOP - PAD_BOTTOM}
                  fill="rgba(255, 77, 109, 0.12)"
                  stroke="rgba(255, 77, 109, 0.40)"
                  strokeDasharray="3 2"
                  style={{ cursor: "help" }}
                  onMouseEnter={() =>
                    setHoveredEqOverlay({
                      kind: "null",
                      x: cx,
                      label: `Null Mask (${Math.round(n.center_hz)} Hz, -${n.depth_db.toFixed(1)} dB)`,
                      detail: n.reason,
                    })
                  }
                  onMouseLeave={() => setHoveredEqOverlay(null)}
                />
              );
            })}
            {deltaShading?.negPolys.map((pts, idx) => (
              <polygon key={`dneg-${idx}`} points={pts} fill="rgba(255, 77, 109, 0.22)" />
            ))}
            {deltaShading?.posPolys.map((pts, idx) => (
              <polygon key={`dpos-${idx}`} points={pts} fill="rgba(245, 158, 11, 0.18)" />
            ))}
            {reflectionSpikes.map((sp, idx) => {
              const sx = xOfWide(sp.freq_hz);
              return (
                <g
                  key={`spike-${idx}`}
                  style={{ cursor: "help" }}
                  onMouseEnter={() =>
                    setHoveredEqOverlay({
                      kind: "spike",
                      x: Math.max(PAD_LEFT + 70, Math.min(W - PAD_RIGHT - 70, sx)),
                      label: `Spike ${Math.round(sp.freq_hz)} Hz · Q=${sp.q} (${sp.cut_db.toFixed(1)} dB cut)`,
                      detail: sp.reason,
                    })
                  }
                  onMouseLeave={() => setHoveredEqOverlay(null)}
                >
                  <line
                    x1={sx}
                    y1={PAD_TOP}
                    x2={sx}
                    y2={H - PAD_BOTTOM}
                    stroke="#a78bfa"
                    strokeWidth="1.2"
                    strokeDasharray="4 3"
                    opacity={0.78}
                  />
                  <circle cx={sx} cy={PAD_TOP + 6} r={3} fill="#a78bfa" />
                  <line x1={sx} y1={PAD_TOP} x2={sx} y2={H - PAD_BOTTOM} stroke="transparent" strokeWidth="10" />
                </g>
              );
            })}
            {oppPts && (
              <polyline fill="none" stroke="#8b94a3" strokeWidth="1.25" strokeDasharray="2 2" opacity={0.8} points={oppPts} />
            )}
            {unshiftedPts && (
              <polyline fill="none" stroke="#6c7480" strokeWidth="1.15" strokeDasharray="3 3" opacity={0.65} points={unshiftedPts} />
            )}
            {rawPts && (
              <polyline
                fill="none"
                stroke="#f59e0b"
                strokeWidth={predPts ? "1.6" : "2.1"}
                strokeLinejoin="round"
                opacity={predPts ? 0.85 : 1}
                points={rawPts}
              />
            )}
            {tgtPts && (
              <polyline
                fill="none"
                stroke="#38bdf8"
                strokeWidth="1.6"
                strokeDasharray="5 4"
                strokeLinejoin="round"
                points={tgtPts}
              />
            )}
            {predPts && (
              <polyline
                fill="none"
                stroke="#34d399"
                strokeWidth="2.4"
                strokeLinejoin="round"
                points={predPts}
              />
            )}
          </g>
          {hoveredEqOverlay && (
            <g>
              <rect
                x={Math.max(PAD_LEFT + 6, Math.min(W - PAD_RIGHT - 252, hoveredEqOverlay.x - 126))}
                y={PAD_TOP + 6}
                width={252}
                height={34}
                rx={5}
                fill="rgba(9, 10, 14, 0.94)"
                stroke={hoveredEqOverlay.kind === "null" ? "#ff4d6d" : "#a78bfa"}
              />
              <text
                x={Math.max(PAD_LEFT + 14, Math.min(W - PAD_RIGHT - 244, hoveredEqOverlay.x - 118))}
                y={PAD_TOP + 20}
                fill="#f5f7fa"
                fontSize="9.5"
                fontFamily="Cascadia Mono, Consolas, monospace"
              >
                {hoveredEqOverlay.label}
              </text>
              <text
                x={Math.max(PAD_LEFT + 14, Math.min(W - PAD_RIGHT - 244, hoveredEqOverlay.x - 118))}
                y={PAD_TOP + 33}
                fill="#a8b3c2"
                fontSize="8.5"
                fontFamily="Inter, Segoe UI, sans-serif"
              >
                {hoveredEqOverlay.detail.slice(0, 44)}
              </text>
            </g>
          )}
          <text x={PAD_LEFT} y={16} fill="#e4e8ee" fontSize="11" fontFamily="Cascadia Mono, Consolas, monospace">
            {titleOverride ||
              (mode === "delta"
                ? `Before vs Target vs After | ${minDb}..${maxDb} dB`
                : predPts
                ? `EQ Response (${minDb}..${maxDb} dB SPL)`
                : rawPts && tgtPts
                ? `Measured MMM vs Target (${minDb}..${maxDb} dB SPL)`
                : tgtPts
                ? `Target Curve Preview (${minDb}..${maxDb} dB SPL)`
                : `Raw Unsmoothed FR (${minDb}..${maxDb} dB SPL)`)}
          </text>
        </svg>
        {(rawPts || tgtPts || predPts || oppResampled || unshiftedPts || nullMasks.length > 0 || reflectionSpikes.length > 0) && (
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
            {rawPts && (
              <span className="row" style={{ gap: "0.3rem", color: "#fbbf24" }}>
                <span style={{ display: "inline-block", width: 14, borderTop: "2px solid #f59e0b" }} />
                Raw
              </span>
            )}
            {tgtPts && (
              <span className="row" style={{ gap: "0.3rem", color: "#38bdf8" }}>
                <span style={{ display: "inline-block", width: 14, borderTop: "2px dashed #38bdf8" }} />
                Target
              </span>
            )}
            {predPts && (
              <span className="row" style={{ gap: "0.3rem", color: "#34d399" }}>
                <span style={{ display: "inline-block", width: 14, borderTop: "2.5px solid #34d399" }} />
                After-EQ
              </span>
            )}
            {nullMasks.length > 0 && (
              <span className="row" style={{ gap: "0.3rem" }}>
                <span
                  style={{
                    display: "inline-block",
                    width: 10,
                    height: 10,
                    borderRadius: 2,
                    background: "rgba(255, 77, 109, 0.25)",
                    border: "1px solid rgba(255, 77, 109, 0.6)",
                  }}
                />
                Null Mask ({nullMasks.length})
              </span>
            )}
            {reflectionSpikes.length > 0 && (
              <span className="row" style={{ gap: "0.3rem" }}>
                <span style={{ display: "inline-block", width: 12, borderTop: "1.5px dashed #a78bfa" }} />
                Spikes ({reflectionSpikes.length})
              </span>
            )}
            {unshiftedPts && (
              <span className="row" style={{ gap: "0.3rem" }}>
                <span style={{ display: "inline-block", width: 14, borderTop: "1px dashed #6c7480" }} />
                Unshifted target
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
                  Below target
                </span>
                <span className="row" style={{ gap: "0.3rem" }}>
                  <span
                    style={{
                      display: "inline-block",
                      width: 10,
                      height: 10,
                      borderRadius: 2,
                      background: "rgba(245, 158, 11, 0.45)",
                      border: "1px solid rgba(245, 158, 11, 0.7)",
                    }}
                  />
                  Above target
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
                  Red: active &lt; opposite
                </span>
                <span className="row" style={{ gap: "0.3rem" }}>
                  <span
                    style={{
                      display: "inline-block",
                      width: 10,
                      height: 10,
                      borderRadius: 2,
                      background: "rgba(245, 158, 11, 0.45)",
                      border: "1px solid rgba(245, 158, 11, 0.7)",
                    }}
                  />
                  Amber: active &gt; opposite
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

  if (mode === "phase" && (phaseSeries.length > 0 || plot?.fr?.phase_deg?.length)) {
    const activePhaseSeries: AcousticChartPhaseSeries[] =
      phaseSeries.length > 0
        ? phaseSeries
        : plot?.fr?.phase_deg?.length
        ? [
            {
              id: "active",
              label: "Phase",
              color: "#38bdf8",
              frequencies_hz: plot.fr.frequencies_hz,
              phase_deg: plot.fr.phase_deg,
            },
          ]
        : [];
    if (activePhaseSeries.length === 0) return null;
    const yOfDeg = (deg: number) =>
      PAD_TOP + ((180 - Math.max(-180, Math.min(180, deg))) / 360) * (H - PAD_TOP - PAD_BOTTOM);
    const degTicks = [180, 90, 0, -90, -180];

    return (
      <div className="chart-box">
        <svg viewBox={`0 0 ${W} ${H}`} style={{ width: "100%", height: "auto" }}>
          <defs>
            <clipPath id={clipId}>
              <rect x={PAD_LEFT} y={PAD_TOP} width={W - PAD_LEFT - PAD_RIGHT} height={H - PAD_TOP - PAD_BOTTOM} />
            </clipPath>
          </defs>
          {degTicks.map((deg) => (
            <g key={`deg-${deg}`}>
              <line
                x1={PAD_LEFT}
                y1={yOfDeg(deg)}
                x2={W - PAD_RIGHT}
                y2={yOfDeg(deg)}
                stroke={deg === 0 ? "rgba(255,255,255,0.16)" : "rgba(255,255,255,0.06)"}
                strokeDasharray={deg === 0 ? undefined : "2 3"}
              />
              <text
                x={PAD_LEFT - 6}
                y={yOfDeg(deg) + 3}
                fill="#8b94a3"
                fontSize="9.5"
                fontFamily="Cascadia Mono, Consolas, monospace"
                textAnchor="end"
              >
                {deg > 0 ? `+${deg}` : deg}°
              </text>
            </g>
          ))}
          <line x1={PAD_LEFT} y1={PAD_TOP} x2={PAD_LEFT} y2={H - PAD_BOTTOM} stroke="rgba(255,255,255,0.12)" />
          {freqGridWide}
          <g clipPath={`url(#${clipId})`}>
            {activePhaseSeries.map((s) => {
              const segs = buildWrappedPhaseSegments(s.frequencies_hz, s.phase_deg, xOfWide, yOfDeg);
              return segs.map((pts, idx) => (
                <polyline
                  key={`${s.id}-seg-${idx}`}
                  fill="none"
                  stroke={s.color}
                  strokeWidth={activePhaseSeries.length === 1 ? "2.1" : "1.8"}
                  strokeLinecap="round"
                  strokeLinejoin="round"
                  points={pts}
                />
              ));
            })}
          </g>
          <text x={PAD_LEFT} y={16} fill="#e4e8ee" fontSize="11" fontFamily="Cascadia Mono, Consolas, monospace">
            {activePhaseSeries.length === 1
              ? `${activePhaseSeries[0].label} — Phase (-180° to +180°)`
              : `Phase Alignment Overlay — ${activePhaseSeries.length} Speakers (-180° to +180° · click speaker to isolate)`}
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

  if (mode === "impulse" && (etcSeries.length > 0 || plot?.impulse)) {
    const activeEtcSeries: AcousticChartEtcSeries[] =
      etcSeries.length > 0
        ? etcSeries.filter((s) => Boolean(s.plot?.impulse))
        : plot?.impulse
        ? [{ id: "active", label: "Active Speaker", color: "#5ce1e6", plot }]
        : [];
    if (activeEtcSeries.length === 0) return null;

    if (activeEtcSeries.length > 1) {
      const maxMs = 15.0;
      const xMs = (t: number) =>
        PAD_LEFT + (Math.max(0, Math.min(maxMs, t)) / maxMs) * (W - PAD_LEFT - PAD_RIGHT);
      const yDb = (db: number) =>
        H - PAD_BOTTOM - ((Math.max(-40, Math.min(0, db)) - -40) / 40) * (H - PAD_TOP - PAD_BOTTOM);

      const handleMultiEtcMove = (e: React.MouseEvent<SVGSVGElement>) => {
        const rect = e.currentTarget.getBoundingClientRect();
        if (rect.width <= 0) return;
        const svgX = ((e.clientX - rect.left) / rect.width) * W;
        const clampedX = Math.max(PAD_LEFT, Math.min(W - PAD_RIGHT, svgX));
        setMultiEtcHoverMs(((clampedX - PAD_LEFT) / (W - PAD_LEFT - PAD_RIGHT)) * maxMs);
      };

      const hoverValues =
        multiEtcHoverMs !== null
          ? activeEtcSeries.map((s) => {
              const tArr = s.plot.impulse?.etc_times_ms || [];
              const dbArr = s.plot.impulse?.etc_db || [];
              if (!tArr.length || !dbArr.length) return { ...s, db: null as number | null };
              let bestIdx = 0;
              let bestDiff = Math.abs(tArr[0] - multiEtcHoverMs);
              for (let i = 1; i < tArr.length; i++) {
                const d = Math.abs(tArr[i] - multiEtcHoverMs);
                if (d < bestDiff) {
                  bestDiff = d;
                  bestIdx = i;
                }
              }
              return { ...s, db: dbArr[bestIdx] ?? null };
            })
          : [];

      return (
        <div className="chart-box">
          <svg
            viewBox={`0 0 ${W} ${H}`}
            style={{ width: "100%", height: "auto" }}
            onMouseMove={handleMultiEtcMove}
            onMouseLeave={() => setMultiEtcHoverMs(null)}
          >
            {[0, -10, -20, -30, -40].map((db) => {
              const isThresh = db === -10 || db === -20;
              return (
                <g key={`metc-y-${db}`}>
                  <line
                    x1={PAD_LEFT}
                    y1={yDb(db)}
                    x2={W - PAD_RIGHT}
                    y2={yDb(db)}
                    stroke={
                      db === -10
                        ? "rgba(229, 169, 59, 0.35)"
                        : isThresh
                        ? "rgba(148, 163, 184, 0.28)"
                        : "rgba(255,255,255,0.06)"
                    }
                    strokeDasharray={isThresh ? "4 3" : "2 3"}
                  />
                  <text
                    x={PAD_LEFT - 6}
                    y={yDb(db) + 3}
                    fill="#8b94a3"
                    fontSize="9.5"
                    fontFamily="Cascadia Mono, Consolas, monospace"
                    textAnchor="end"
                  >
                    {db} dB
                  </text>
                </g>
              );
            })}
            {[0, 2, 4, 6, 8, 10, 12, 15].map((ms) => (
              <g key={`metc-x-${ms}`}>
                <line x1={xMs(ms)} y1={PAD_TOP} x2={xMs(ms)} y2={H - PAD_BOTTOM} stroke="#1b1f26" strokeDasharray="2 3" />
                <text
                  x={xMs(ms)}
                  y={H - 9}
                  fill="#6c7480"
                  fontSize="10"
                  fontFamily="Cascadia Mono, Consolas, monospace"
                  textAnchor="middle"
                >
                  {ms}ms
                </text>
              </g>
            ))}
            <line x1={PAD_LEFT} y1={PAD_TOP} x2={PAD_LEFT} y2={H - PAD_BOTTOM} stroke="rgba(255,255,255,0.12)" />
            {activeEtcSeries.map((s) => {
              const imp = s.plot.impulse;
              if (!imp?.etc_times_ms?.length || !imp?.etc_db?.length) return null;
              const pts = imp.etc_times_ms
                .map((t, i) => `${xMs(t).toFixed(1)},${yDb(imp.etc_db![i]).toFixed(1)}`)
                .join(" ");
              return (
                <polyline
                  key={`metc-${s.id}`}
                  fill="none"
                  stroke={s.color}
                  strokeWidth="1.9"
                  strokeLinejoin="round"
                  points={pts}
                />
              );
            })}
            {multiEtcHoverMs !== null && (
              <g pointerEvents="none">
                <line
                  x1={xMs(multiEtcHoverMs)}
                  y1={PAD_TOP}
                  x2={xMs(multiEtcHoverMs)}
                  y2={H - PAD_BOTTOM}
                  stroke="rgba(229, 169, 59, 0.45)"
                  strokeDasharray="2 2"
                />
                {(() => {
                  const boxW = 216;
                  const rowH = 13;
                  const boxH = 20 + hoverValues.length * rowH;
                  const hx = xMs(multiEtcHoverMs);
                  const boxX = hx > W - boxW - 24 ? hx - boxW - 8 : hx + 8;
                  const dCm = Math.round(multiEtcHoverMs * 34.3 * 10) / 10;
                  const dIn = Math.round((dCm / 2.54) * 10) / 10;
                  return (
                    <>
                      <rect
                        x={boxX}
                        y={PAD_TOP + 4}
                        width={boxW}
                        height={boxH}
                        rx={4}
                        fill="rgba(12, 15, 22, 0.94)"
                        stroke="rgba(255, 255, 255, 0.18)"
                      />
                      <text
                        x={boxX + 8}
                        y={PAD_TOP + 17}
                        fill="#f5f7fa"
                        fontSize="9"
                        fontFamily="Cascadia Mono, Consolas, monospace"
                      >
                        +{multiEtcHoverMs.toFixed(2)} ms (+{dCm} cm / {dIn}&quot;)
                      </text>
                      {hoverValues.map((hv, idx) => (
                        <text
                          key={`hv-${hv.id}`}
                          x={boxX + 8}
                          y={PAD_TOP + 30 + idx * rowH}
                          fill={hv.color}
                          fontSize="8.5"
                          fontFamily="Cascadia Mono, Consolas, monospace"
                        >
                          {hv.label}: {hv.db != null ? `${hv.db.toFixed(1)} dB` : "—"}
                        </text>
                      ))}
                    </>
                  );
                })()}
              </g>
            )}
            <text x={PAD_LEFT} y={16} fill="#e4e8ee" fontSize="11" fontFamily="Cascadia Mono, Consolas, monospace">
              Energy-Time Curve (ETC 0–15 ms) — {activeEtcSeries.length} Speakers Overlaid (click a speaker to isolate)
            </text>
          </svg>
          <div
            className="row"
            style={{
              gap: "0.45rem",
              flexWrap: "wrap",
              alignItems: "center",
              fontSize: "0.73rem",
              padding: "0.25rem 0.5rem 0.1rem",
              borderTop: "1px solid rgba(255,255,255,0.06)",
              marginTop: "0.2rem",
            }}
          >
            {activeEtcSeries.map((s) => {
              const pk = s.plot.impulse?.peak_time_ms;
              return (
                <span
                  key={`da-${s.id}`}
                  className="badge"
                  style={{
                    borderColor: `${s.color}66`,
                    background: "rgba(255,255,255,0.04)",
                    color: "#e4e8ee",
                    display: "inline-flex",
                    alignItems: "center",
                    gap: "0.35rem",
                  }}
                >
                  <span style={{ width: 8, height: 8, borderRadius: "999px", background: s.color, display: "inline-block" }} />
                  {s.label}: {pk != null ? `${pk.toFixed(2)} ms` : "—"}
                </span>
              );
            })}
          </div>
        </div>
      );
    }

    const singleItem = activeEtcSeries[0];
    const singleStroke = singleItem.id !== "active" ? singleItem.color : "#5ce1e6";
    const singleImp = singleItem.plot.impulse!;
    const {
      times_ms,
      samples,
      peak_time_ms,
      polarity = "+",
      distance_cm,
      distance_in,
      etc_times_ms,
      etc_db,
      early_reflections = [],
    } = singleImp;
    const hasEtc = Boolean(etc_times_ms?.length && etc_db?.length);

    if (hasEtc) {
      const tArr = etc_times_ms!;
      const dbArr = etc_db!;
      const maxMs = 15.0;
      const xMs = (t: number) =>
        PAD_LEFT + (Math.max(0, Math.min(maxMs, t)) / maxMs) * (W - PAD_LEFT - PAD_RIGHT);
      const yDb = (db: number) =>
        H - PAD_BOTTOM - ((Math.max(-40, Math.min(0, db)) - -40) / 40) * (H - PAD_TOP - PAD_BOTTOM);

      const etcPts = tArr.map((t, i) => `${xMs(t).toFixed(1)},${yDb(dbArr[i]).toFixed(1)}`).join(" ");
      const effDistCm = distance_cm ?? Math.round(Math.max(0, peak_time_ms) * 34.3 * 10) / 10;
      const effDistIn = distance_in ?? Math.round((effDistCm / 2.54) * 10) / 10;

      const activeHoveredRef =
        hoveredRefIdx !== null && early_reflections[hoveredRefIdx] ? early_reflections[hoveredRefIdx] : null;
      const tooltipData = activeHoveredRef
        ? {
            time_ms: activeHoveredRef.time_ms,
            level_db: activeHoveredRef.level_db,
            distance_delta_cm:
              activeHoveredRef.distance_delta_cm ?? Math.round(activeHoveredRef.time_ms * 34.3 * 10) / 10,
            distance_delta_in:
              activeHoveredRef.distance_delta_in ??
              Math.round(((activeHoveredRef.distance_delta_cm ?? activeHoveredRef.time_ms * 34.3) / 2.54) * 10) / 10,
            x: xMs(activeHoveredRef.time_ms),
            y: yDb(activeHoveredRef.level_db),
          }
        : etcHoverPt;

      const handleEtcMouseMove = (e: React.MouseEvent<SVGSVGElement>) => {
        if (!tArr.length) return;
        const rect = e.currentTarget.getBoundingClientRect();
        if (rect.width <= 0) return;
        const svgX = ((e.clientX - rect.left) / rect.width) * W;
        const clampedX = Math.max(PAD_LEFT, Math.min(W - PAD_RIGHT, svgX));
        const targetMs = ((clampedX - PAD_LEFT) / (W - PAD_LEFT - PAD_RIGHT)) * maxMs;
        let bestIdx = 0;
        let bestDiff = Math.abs(tArr[0] - targetMs);
        for (let i = 1; i < tArr.length; i++) {
          const d = Math.abs(tArr[i] - targetMs);
          if (d < bestDiff) {
            bestDiff = d;
            bestIdx = i;
          }
        }
        const tm = tArr[bestIdx];
        const lvl = dbArr[bestIdx];
        const dCm = Math.round(tm * 34.3 * 10) / 10;
        const dIn = Math.round((dCm / 2.54) * 10) / 10;
        setEtcHoverPt({
          time_ms: tm,
          level_db: lvl,
          distance_delta_cm: dCm,
          distance_delta_in: dIn,
          x: xMs(tm),
          y: yDb(lvl),
        });
      };

      return (
        <div className="chart-box">
          <svg
            viewBox={`0 0 ${W} ${H}`}
            style={{ width: "100%", height: "auto" }}
            onMouseMove={handleEtcMouseMove}
            onMouseLeave={() => {
              setEtcHoverPt(null);
              setHoveredRefIdx(null);
            }}
          >
            {[0, -10, -20, -30, -40].map((db) => {
              const isThresh = db === -10 || db === -20;
              return (
                <g key={`etc-y-${db}`}>
                  <line
                    x1={PAD_LEFT}
                    y1={yDb(db)}
                    x2={W - PAD_RIGHT}
                    y2={yDb(db)}
                    stroke={db === -10 ? "rgba(229, 169, 59, 0.35)" : isThresh ? "rgba(148, 163, 184, 0.28)" : "rgba(255,255,255,0.06)"}
                    strokeDasharray={isThresh ? "4 3" : "2 3"}
                  />
                  <text
                    x={PAD_LEFT - 6}
                    y={yDb(db) + 3}
                    fill="#8b94a3"
                    fontSize="9.5"
                    fontFamily="Cascadia Mono, Consolas, monospace"
                    textAnchor="end"
                  >
                    {db} dB
                  </text>
                </g>
              );
            })}
            {[0, 2, 4, 6, 8, 10, 12, 15].map((ms) => (
              <g key={`etc-x-${ms}`}>
                <line x1={xMs(ms)} y1={PAD_TOP} x2={xMs(ms)} y2={H - PAD_BOTTOM} stroke="#1b1f26" strokeDasharray="2 3" />
                <text
                  x={xMs(ms)}
                  y={H - 9}
                  fill="#6c7480"
                  fontSize="10"
                  fontFamily="Cascadia Mono, Consolas, monospace"
                  textAnchor="middle"
                >
                  {ms}ms
                </text>
              </g>
            ))}
            <line x1={PAD_LEFT} y1={PAD_TOP} x2={PAD_LEFT} y2={H - PAD_BOTTOM} stroke="rgba(255,255,255,0.12)" />
            <polyline fill="none" stroke={singleStroke} strokeWidth="2.1" strokeLinejoin="round" points={etcPts} />
            <circle cx={xMs(0)} cy={yDb(0)} r={4} fill="#7ee2b8" stroke="#090a0c" strokeWidth="1.2" />
            {early_reflections.map((rf, idx) => {
              const isHovered = hoveredRefIdx === idx;
              return (
                <circle
                  key={`ref-${idx}`}
                  cx={xMs(rf.time_ms)}
                  cy={yDb(rf.level_db)}
                  r={isHovered ? 5.2 : 3.0}
                  fill="#e5a93b"
                  fillOpacity={isHovered ? 1 : 0.65}
                  stroke="#090a0c"
                  strokeWidth="1.1"
                  style={{ cursor: "pointer" }}
                  onMouseEnter={() => setHoveredRefIdx(idx)}
                  onMouseLeave={() => setHoveredRefIdx((prev) => (prev === idx ? null : prev))}
                />
              );
            })}
            {tooltipData && (
              <g pointerEvents="none">
                <line
                  x1={tooltipData.x}
                  y1={PAD_TOP}
                  x2={tooltipData.x}
                  y2={H - PAD_BOTTOM}
                  stroke="rgba(229, 169, 59, 0.35)"
                  strokeDasharray="2 2"
                />
                <circle cx={tooltipData.x} cy={tooltipData.y} r={4.5} fill="#e5a93b" stroke="#090a0c" strokeWidth="1.2" />
                {(() => {
                  const boxW = 204;
                  const boxH = 22;
                  const boxX = tooltipData.x > W - boxW - 24 ? tooltipData.x - boxW - 8 : tooltipData.x + 8;
                  const boxY = Math.max(PAD_TOP + 2, tooltipData.y - boxH - 6);
                  return (
                    <>
                      <rect
                        x={boxX}
                        y={boxY}
                        width={boxW}
                        height={boxH}
                        rx={4}
                        fill="rgba(12, 15, 22, 0.94)"
                        stroke="rgba(229, 169, 59, 0.55)"
                      />
                      <text
                        x={boxX + 8}
                        y={boxY + 14.5}
                        fill="#f5f7fa"
                        fontSize="9.5"
                        fontFamily="Cascadia Mono, Consolas, monospace"
                      >
                        +{tooltipData.time_ms.toFixed(2)}ms · {tooltipData.level_db.toFixed(1)}dB · +{tooltipData.distance_delta_cm}cm ({tooltipData.distance_delta_in}&quot;)
                      </text>
                    </>
                  );
                })()}
              </g>
            )}
            <text x={PAD_LEFT} y={16} fill="#e4e8ee" fontSize="11" fontFamily="Cascadia Mono, Consolas, monospace">
              {singleItem.id !== "active" ? `${singleItem.label} · ` : ""}
              Energy-Time Curve (ETC 0–15 ms) | Peak {peak_time_ms.toFixed(2)} ms ({effDistCm} cm / {effDistIn} in) · Pol {polarity}
            </text>
          </svg>
          <div
            className="row"
            style={{
              gap: "0.5rem",
              flexWrap: "wrap",
              alignItems: "center",
              fontSize: "0.75rem",
              padding: "0.25rem 0.5rem 0.1rem",
              borderTop: "1px solid rgba(255,255,255,0.06)",
              marginTop: "0.2rem",
            }}
          >
            <span className="badge ok">
              Direct Arrival: {peak_time_ms.toFixed(2)} ms ({effDistCm} cm / {effDistIn} in)
            </span>
            <span className="badge info">Polarity: {polarity}</span>
            {early_reflections.length > 0 ? (
              early_reflections.map((rf, idx) => {
                const dIn = rf.distance_delta_in ?? Math.round((rf.distance_delta_cm / 2.54) * 10) / 10;
                return (
                  <span
                    key={`refb-${idx}`}
                    className="badge warn"
                    style={{
                      cursor: "pointer",
                      outline: hoveredRefIdx === idx ? "1px solid #e5a93b" : undefined,
                    }}
                    onMouseEnter={() => setHoveredRefIdx(idx)}
                    onMouseLeave={() => setHoveredRefIdx((prev) => (prev === idx ? null : prev))}
                  >
                    Reflection +{rf.time_ms.toFixed(1)} ms ({rf.level_db.toFixed(1)} dB · +{rf.distance_delta_cm} cm / {dIn} in)
                  </span>
                );
              })
            ) : (
              <span className="badge ok">No strong reflections &gt; -15 dB (0.10–10 ms)</span>
            )}
          </div>
        </div>
      );
    }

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

  if (mode === "snr" && (series.length > 0 || plot?.fr || ambientPlot?.fr)) {
    const activeSeries =
      series.length > 0
        ? series
        : plot?.fr
        ? [
            {
              id: "active",
              label: "Active MMM",
              color: "#f5f7fa",
              frequencies_hz: plot.fr.frequencies_hz,
              magnitude_db: plot.fr.magnitude_db,
            },
          ]
        : [];
    const ambPtsArr = ambientPlot?.fr
      ? filterAudiblePoints(ambientPlot.fr.frequencies_hz, ambientPlot.fr.magnitude_db)
      : [];
    const seriesPtsArr = activeSeries.map((s) => ({
      ...s,
      ptsArr: filterAudiblePoints(s.frequencies_hz, s.magnitude_db),
    }));
    const allY = [
      ...ambPtsArr.map((p) => p.db),
      ...seriesPtsArr.flatMap((s) => s.ptsArr.map((p) => p.db)),
    ];
    const { minDb, maxDb, spanDb, ticks } = computeAutoYAxis(allY);
    const yOfWide = (db: number) =>
      H - PAD_BOTTOM - ((db - minDb) / spanDb) * (H - PAD_TOP - PAD_BOTTOM);
    const ambPts = ambPtsArr.length
      ? ambPtsArr.map((p) => `${xOfWide(p.f).toFixed(1)},${yOfWide(p.db).toFixed(1)}`).join(" ")
      : null;

    return (
      <div className="chart-box">
        <svg viewBox={`0 0 ${W} ${H}`} style={{ width: "100%", height: "auto" }}>
          {renderDbAxis(ticks, yOfWide)}
          {freqGridWide}
          {ambPts && <polyline fill="none" stroke="#6c7480" strokeWidth="1.6" strokeDasharray="4 3" points={ambPts} />}
          {seriesPtsArr.map((s) => {
            const pts = s.ptsArr
              .map((p) => `${xOfWide(p.f).toFixed(1)},${yOfWide(p.db).toFixed(1)}`)
              .join(" ");
            return (
              <polyline
                key={s.id}
                fill="none"
                stroke={s.color}
                strokeWidth={seriesPtsArr.length === 1 ? "2.3" : "2.0"}
                strokeLinecap="round"
                strokeLinejoin="round"
                points={pts}
              />
            );
          })}
          <text x={PAD_LEFT} y={16} fill="#e4e8ee" fontSize="11" fontFamily="Cascadia Mono, Consolas, monospace">
            {seriesPtsArr.length > 1 && ambPts
              ? `Measured MMM (${seriesPtsArr.length} Speakers) vs Cabin Noise Floor (Dashed) | ${minDb}..${maxDb} dB`
              : seriesPtsArr.length === 1 && ambPts
              ? `${seriesPtsArr[0].label} vs Cabin Noise Floor (Dashed) | ${minDb}..${maxDb} dB`
              : seriesPtsArr.length > 0
              ? `${seriesPtsArr.length === 1 ? seriesPtsArr[0].label : `${seriesPtsArr.length} Speakers`} MMM (${minDb}..${maxDb} dB SPL)`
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
    const validFreqs = freqsHz.filter((f) => Number.isFinite(f) && f > 0);
    const fMinRaw = validFreqs.length ? Math.min(...validFreqs) : Math.max(20, crossoverHz / 2.8);
    const fMaxRaw = validFreqs.length ? Math.max(...validFreqs) : Math.min(20000, crossoverHz * 2.8);
    const xMinHz = Math.max(20, fMinRaw);
    const xMaxHz = Math.min(20000, Math.max(xMinHz * 1.2, fMaxRaw));
    const logMin = Math.log10(xMinHz);
    const logSpan = Math.max(0.08, Math.log10(xMaxHz) - logMin);
    const xZoom = (f: number) =>
      PAD_LEFT + ((Math.log10(Math.max(xMinHz, Math.min(xMaxHz, f))) - logMin) / logSpan) * (W - PAD_LEFT - PAD_RIGHT);

    const tickCandidates = [
      20, 30, 40, 50, 60, 80, 100, 125, 150, 200, 250, 300, 400, 500, 600, 800, 1000, 1250, 1600, 2000, 2500, 3000,
      4000, 5000, 6000, 8000, 10000, 12000, 16000, 20000,
    ].filter((hz) => hz >= xMinHz * 0.99 && hz <= xMaxHz * 1.01);
    const xTicks: number[] = [];
    for (const hz of tickCandidates) {
      const px = xZoom(hz);
      if (xTicks.length === 0 || px - xZoom(xTicks[xTicks.length - 1]) >= 42) {
        xTicks.push(hz);
      }
    }

    const allY = [...beforeDb, ...afterDb].filter((v) => Number.isFinite(v));
    const rawMin = allY.length ? Math.min(...allY) : 50;
    const rawMax = allY.length ? Math.max(...allY) : 75;
    let minDb = Math.floor((rawMin - 2) / 5) * 5;
    let maxDb = Math.ceil((rawMax + 2) / 5) * 5;
    while (maxDb - minDb < 15) {
      maxDb += 5;
      if (maxDb - minDb < 15) minDb -= 5;
    }
    const spanDb = Math.max(15, maxDb - minDb);
    const step = spanDb > 35 ? 10 : 5;
    const yTicks: number[] = [];
    for (let db = minDb; db <= maxDb; db += step) {
      yTicks.push(db);
    }
    const yOfWide = (db: number) =>
      H - PAD_BOTTOM - ((db - minDb) / spanDb) * (H - PAD_TOP - PAD_BOTTOM);

    const evalLo = Math.max(xMinHz, crossoverHz * Math.pow(2, -0.25));
    const evalHi = Math.min(xMaxHz, crossoverHz * Math.pow(2, 0.25));
    const overlapLines = Math.abs(gainDb) < 0.15;
    const bPts = freqsHz.map((f, i) => `${xZoom(f).toFixed(1)},${yOfWide(beforeDb[i]).toFixed(1)}`).join(" ");
    const aPts = freqsHz.map((f, i) => `${xZoom(f).toFixed(1)},${yOfWide(afterDb[i]).toFixed(1)}`).join(" ");

    const handlePhaseSumMove = (e: React.MouseEvent<SVGSVGElement>) => {
      if (!freqsHz.length) return;
      const rect = e.currentTarget.getBoundingClientRect();
      if (rect.width <= 0) return;
      const svgX = ((e.clientX - rect.left) / rect.width) * W;
      const clampedX = Math.max(PAD_LEFT, Math.min(W - PAD_RIGHT, svgX));
      const frac = (clampedX - PAD_LEFT) / (W - PAD_LEFT - PAD_RIGHT);
      const targetFreq = Math.pow(10, logMin + frac * logSpan);
      let bestIdx = 0;
      let bestDiff = Math.abs(freqsHz[0] - targetFreq);
      for (let i = 1; i < freqsHz.length; i++) {
        const d = Math.abs(freqsHz[i] - targetFreq);
        if (d < bestDiff) {
          bestDiff = d;
          bestIdx = i;
        }
      }
      const fh = freqsHz[bestIdx];
      const bd = beforeDb[bestIdx] ?? 0;
      const ad = afterDb[bestIdx] ?? 0;
      setPhaseSumHover({
        freq_hz: fh,
        before_db: bd,
        after_db: ad,
        x: xZoom(fh),
        yBefore: yOfWide(bd),
        yAfter: yOfWide(ad),
      });
    };

    const gainSummaryText = overlapLines
      ? "Already in phase — Before & After match (+0.0 dB)"
      : gainDb > 0
      ? `+${gainDb.toFixed(1)} dB stronger summation at crossover`
      : `${gainDb.toFixed(1)} dB change at crossover`;

    return (
      <div className="chart-box">
        <svg
          viewBox={`0 0 ${W} ${H}`}
          style={{ width: "100%", height: "auto" }}
          onMouseMove={handlePhaseSumMove}
          onMouseLeave={() => setPhaseSumHover(null)}
        >
          <defs>
            <clipPath id={clipId}>
              <rect x={PAD_LEFT} y={PAD_TOP} width={W - PAD_LEFT - PAD_RIGHT} height={H - PAD_TOP - PAD_BOTTOM} />
            </clipPath>
          </defs>
          {renderDbAxis(yTicks, yOfWide)}
          {xTicks.map((hz) => (
            <g key={`psx-${hz}`}>
              <line x1={xZoom(hz)} y1={PAD_TOP} x2={xZoom(hz)} y2={H - PAD_BOTTOM} stroke="#1b1f26" strokeDasharray="2 3" />
              <text
                x={xZoom(hz)}
                y={H - 9}
                fill="#6c7480"
                fontSize="10"
                fontFamily="Cascadia Mono, Consolas, monospace"
                textAnchor="middle"
              >
                {hz >= 1000 ? `${hz / 1000}k` : hz}
              </text>
            </g>
          ))}
          <g clipPath={`url(#${clipId})`}>
            {evalHi > evalLo && (
              <rect
                x={xZoom(evalLo)}
                y={PAD_TOP}
                width={Math.max(4, xZoom(evalHi) - xZoom(evalLo))}
                height={H - PAD_TOP - PAD_BOTTOM}
                fill="rgba(229, 169, 59, 0.08)"
              />
            )}
            <line
              x1={xZoom(crossoverHz)}
              y1={PAD_TOP}
              x2={xZoom(crossoverHz)}
              y2={H - PAD_BOTTOM}
              stroke="#e5a93b"
              strokeWidth="1.3"
              strokeDasharray="4 3"
            />
            <polyline fill="none" stroke="#ff5c77" strokeWidth="3.0" strokeLinejoin="round" opacity={0.92} points={bPts} />
            <polyline
              fill="none"
              stroke="#34d399"
              strokeWidth="2.2"
              strokeDasharray={overlapLines ? "6 4" : undefined}
              strokeLinejoin="round"
              points={aPts}
            />
          </g>
          {phaseSumHover && (
            <g pointerEvents="none">
              <line
                x1={phaseSumHover.x}
                y1={PAD_TOP}
                x2={phaseSumHover.x}
                y2={H - PAD_BOTTOM}
                stroke="rgba(255,255,255,0.28)"
                strokeDasharray="2 2"
              />
              <circle cx={phaseSumHover.x} cy={phaseSumHover.yBefore} r={4} fill="#ff5c77" stroke="#090a0c" strokeWidth="1.1" />
              <circle cx={phaseSumHover.x} cy={phaseSumHover.yAfter} r={4} fill="#34d399" stroke="#090a0c" strokeWidth="1.1" />
              {(() => {
                const delta = phaseSumHover.after_db - phaseSumHover.before_db;
                const boxW = 246;
                const boxH = 22;
                const boxX = phaseSumHover.x > W - boxW - 24 ? phaseSumHover.x - boxW - 8 : phaseSumHover.x + 8;
                const boxY = PAD_TOP + 6;
                return (
                  <>
                    <rect
                      x={boxX}
                      y={boxY}
                      width={boxW}
                      height={boxH}
                      rx={4}
                      fill="rgba(12, 15, 22, 0.94)"
                      stroke="rgba(255, 255, 255, 0.22)"
                    />
                    <text
                      x={boxX + 8}
                      y={boxY + 14.5}
                      fill="#f5f7fa"
                      fontSize="9"
                      fontFamily="Cascadia Mono, Consolas, monospace"
                    >
                      {Math.round(phaseSumHover.freq_hz)} Hz · Bef {phaseSumHover.before_db.toFixed(1)} · Aft {phaseSumHover.after_db.toFixed(1)} dB (Δ {delta >= 0 ? "+" : ""}
                      {delta.toFixed(1)})
                    </text>
                  </>
                );
              })()}
            </g>
          )}
          <text x={PAD_LEFT} y={16} fill="#e4e8ee" fontSize="11" fontFamily="Cascadia Mono, Consolas, monospace">
            {label} Crossover Summation @ {crossoverHz} Hz ({minDb}..{maxDb} dB SPL)
          </text>
        </svg>
        <div
          className="row"
          style={{
            gap: "0.7rem",
            flexWrap: "wrap",
            alignItems: "center",
            fontSize: "0.73rem",
            color: "var(--text-muted)",
            padding: "0.28rem 0.5rem 0.1rem",
            borderTop: "1px solid rgba(255,255,255,0.06)",
            marginTop: "0.2rem",
          }}
        >
          <span className="row" style={{ gap: "0.3rem", color: "#ff8ca0" }}>
            <span style={{ display: "inline-block", width: 14, borderTop: "2.5px solid #ff5c77" }} />
            Before
          </span>
          <span className="row" style={{ gap: "0.3rem", color: "#34d399" }}>
            <span
              style={{
                display: "inline-block",
                width: 14,
                borderTop: overlapLines ? "2.2px dashed #34d399" : "2.2px solid #34d399",
              }}
            />
            Aligned{overlapLines ? " (Dashed over Before)" : ""}
          </span>
          <span className="row" style={{ gap: "0.3rem", color: "#e5a93b" }}>
            <span style={{ display: "inline-block", width: 14, borderTop: "1.5px dashed #e5a93b" }} />
            XO @ {crossoverHz} Hz (±1/4 oct shaded)
          </span>
          <span className={`badge ${gainDb >= 0 ? "ok" : "info"}`} style={{ marginLeft: "auto" }}>
            {gainSummaryText}
          </span>
        </div>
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
