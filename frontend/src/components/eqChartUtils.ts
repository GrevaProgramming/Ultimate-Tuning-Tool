export interface EqYAxisBounds {
  minDb: number;
  maxDb: number;
  spanDb: number;
  ticks: number[];
}

function medianOf(nums: number[]): number {
  if (nums.length === 0) return 0;
  const sorted = [...nums].sort((a, b) => a - b);
  const mid = sorted.length >> 1;
  return sorted.length % 2 === 0 ? (sorted[mid - 1] + sorted[mid]) / 2 : sorted[mid];
}

export function computePassbandEqYAxis(opts: {
  freqs: number[];
  rawDb?: number[] | null;
  targetDb?: number[] | null;
  predictedDb?: number[] | null;
  extraDb?: Array<number[] | null | undefined>;
  hpfHz?: number | null;
  lpfHz?: number | null;
}): EqYAxisBounds {
  const { freqs, rawDb, targetDb, predictedDb, extraDb = [], hpfHz, lpfHz } = opts;
  const loHz = Math.max(20, hpfHz && hpfHz > 0 ? hpfHz : 20);
  const hiHz = Math.min(20000, lpfHz && lpfHz > 0 ? lpfHz : 20000);

  const inBandTarget: number[] = [];
  const inBandAll: number[] = [];
  const corePassbandVals: number[] = [];
  const hasExplicitBounds = Boolean((hpfHz && hpfHz > 0) || (lpfHz && lpfHz > 0));
  const coreLo = hasExplicitBounds ? loHz : Math.max(loHz, 80);
  const coreHi = hasExplicitBounds ? hiHz : Math.min(hiHz, 8000);

  for (let i = 0; i < freqs.length; i++) {
    const f = freqs[i];
    if (!Number.isFinite(f) || f < loHz || f > hiHz) continue;
    const isCore = f >= coreLo && f <= coreHi;
    if (targetDb && i < targetDb.length && Number.isFinite(targetDb[i])) {
      inBandTarget.push(targetDb[i]);
    }
    if (rawDb && i < rawDb.length && Number.isFinite(rawDb[i])) {
      inBandAll.push(rawDb[i]);
      if (isCore) corePassbandVals.push(rawDb[i]);
    }
    if (predictedDb && i < predictedDb.length && Number.isFinite(predictedDb[i])) {
      inBandAll.push(predictedDb[i]);
      if (isCore) corePassbandVals.push(predictedDb[i]);
    }
    for (const arr of extraDb) {
      if (arr && i < arr.length && Number.isFinite(arr[i])) {
        inBandAll.push(arr[i]);
        if (isCore) corePassbandVals.push(arr[i]);
      }
    }
  }

  let targetMin: number | null = null;
  let targetMax: number | null = null;
  if (inBandTarget.length > 0) {
    const tgtMed = medianOf(inBandTarget);
    const activeTargetPts = inBandTarget.filter((v) => v >= tgtMed - 15 && v <= tgtMed + 15);
    const pool = activeTargetPts.length > 0 ? activeTargetPts : inBandTarget;
    targetMin = Math.min(...pool);
    targetMax = Math.max(...pool);
  }

  const combined = [...inBandAll, ...inBandTarget].filter((v) => Number.isFinite(v));
  if (combined.length === 0) {
    return { minDb: 45, maxDb: 85, spanDb: 40, ticks: [45, 50, 55, 60, 65, 70, 75, 80, 85] };
  }

  const rawMin = Math.min(...combined);
  const rawMax = Math.max(...combined);

  let effFloor: number;
  if (targetMin != null) {
    effFloor = Math.max(rawMin - 5, targetMin - 18);
  } else {
    const corePool = corePassbandVals.length > 0 ? corePassbandVals : inBandAll;
    const midMed = corePool.length > 0 ? medianOf(corePool) : medianOf(combined);
    effFloor = Math.max(rawMin - 5, midMed - 22);
  }
  const effCeil = targetMax != null ? Math.max(rawMax + 5, targetMax + 8) : rawMax + 5;

  let minDb = Math.floor(effFloor / 5) * 5;
  let maxDb = Math.ceil(effCeil / 5) * 5;

  if (maxDb - minDb < 25) {
    const mid = Math.round((minDb + maxDb) / 10) * 5;
    minDb = mid - 15;
    maxDb = mid + 15;
  }

  const spanDb = Math.max(25, maxDb - minDb);
  const step = spanDb <= 40 ? 5 : spanDb <= 80 ? 10 : 20;
  const ticks: number[] = [];
  const firstTick = Math.ceil(minDb / step) * step;
  for (let t = firstTick; t <= maxDb; t += step) {
    ticks.push(t);
  }
  return { minDb, maxDb, spanDb, ticks };
}
