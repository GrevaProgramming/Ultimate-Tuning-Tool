export interface HpfThdPoint {
  hpf_hz: number;
  thd_pct: number;
}

export interface HpfThdCurveFit {
  fitted: boolean;
  a: number | null;
  b: number | null;
  c: number | null;
  curvePoints: HpfThdPoint[];
  optimalEntryHz: number | null;
  optimalBandPct: [number, number];
}

export function fitHpfThdCurve(
  points: HpfThdPoint[],
  optimalMinPct = 0.3,
  optimalMaxPct = 1.5
): HpfThdCurveFit {
  const grouped = new Map<number, number[]>();
  for (const pt of points) {
    const f = Number(pt.hpf_hz);
    const thd = Number(pt.thd_pct);
    if (Number.isFinite(f) && Number.isFinite(thd) && f > 0 && thd >= 0) {
      const key = Math.round(f * 100) / 100;
      const arr = grouped.get(key) || [];
      arr.push(thd);
      grouped.set(key, arr);
    }
  }

  if (grouped.size < 2) {
    return {
      fitted: false,
      a: null,
      b: null,
      c: null,
      curvePoints: [],
      optimalEntryHz: null,
      optimalBandPct: [optimalMinPct, optimalMaxPct],
    };
  }

  const xs = Array.from(grouped.keys()).sort((a, b) => a - b);
  const ys = xs.map((k) => {
    const arr = grouped.get(k)!;
    return arr.reduce((sum, v) => sum + v, 0) / arr.length;
  });

  const logX = xs.map((x) => Math.log(x));
  const meanLogX = logX.reduce((s, v) => s + v, 0) / logX.length;
  const varLogX = logX.reduce((s, lx) => s + (lx - meanLogX) ** 2, 0);
  const minY = Math.min(...ys);
  const cMax = Math.max(0, Math.min(0.85 * minY, 0.6));

  let bestSse = Infinity;
  let bestA = 1;
  let bestB = 1;
  let bestC = 0;

  for (let i = 0; i <= 12; i++) {
    const cVal = (cMax * i) / 12;
    const logY = ys.map((y) => Math.log(Math.max(y - cVal, 1e-3)));
    const meanLogY = logY.reduce((s, v) => s + v, 0) / logY.length;
    let cov = 0;
    for (let j = 0; j < logX.length; j++) {
      cov += (logX[j] - meanLogX) * (logY[j] - meanLogY);
    }
    const slope = varLogX > 1e-12 ? cov / varLogX : -0.5;
    const bVal = Math.max(0.05, -slope);
    const intercept =
      slope <= -0.05
        ? meanLogY - slope * meanLogX
        : logY.reduce((s, ly, idx) => s + ly + bVal * logX[idx], 0) / logY.length;
    const aVal = Math.exp(intercept);

    let sse = 0;
    for (let j = 0; j < xs.length; j++) {
      const pred = aVal * xs[j] ** -bVal + cVal;
      sse += (ys[j] - pred) ** 2;
    }
    if (sse < bestSse) {
      bestSse = sse;
      bestA = aVal;
      bestB = bVal;
      bestC = cVal;
    }
  }

  const loF = Math.max(10, xs[0] * 0.72);
  const hiF = Math.min(20000, Math.max(loF * 1.2, xs[xs.length - 1] * 1.38));
  const curvePoints: HpfThdPoint[] = [];
  const steps = 36;
  const ratio = hiF / loF;
  for (let i = 0; i < steps; i++) {
    const f = loF * ratio ** (i / (steps - 1));
    const pred = bestA * f ** -bestB + bestC;
    curvePoints.push({
      hpf_hz: Math.round(f * 10) / 10,
      thd_pct: Math.round(pred * 1000) / 1000,
    });
  }

  let optimalEntryHz: number | null = null;
  if (bestC < optimalMaxPct && bestA > 0 && bestB > 0) {
    const fEntry = ((optimalMaxPct - bestC) / bestA) ** (-1 / bestB);
    if (Number.isFinite(fEntry) && fEntry >= 10 && fEntry <= 20000) {
      optimalEntryHz = Math.round(fEntry * 10) / 10;
    }
  }

  return {
    fitted: true,
    a: Math.round(bestA * 10000) / 10000,
    b: Math.round(bestB * 10000) / 10000,
    c: Math.round(bestC * 10000) / 10000,
    curvePoints,
    optimalEntryHz,
    optimalBandPct: [optimalMinPct, optimalMaxPct],
  };
}

export interface EarlyReflectionPoint {
  time_ms: number;
  level_db: number;
  distance_delta_cm?: number;
  distance_delta_in?: number;
}

export function formatTweeterReflectionDistances(reflections?: EarlyReflectionPoint[] | null): string[] {
  if (!reflections?.length) return [];
  return reflections
    .filter((rf) => rf.time_ms >= 0.10 && rf.time_ms <= 0.60 && rf.level_db > -15.0)
    .map((rf) => {
      const cm = rf.distance_delta_cm ?? Math.round(rf.time_ms * 34.3 * 10) / 10;
      const inches = rf.distance_delta_in ?? Math.round((cm / 2.54) * 10) / 10;
      return `${cm.toFixed(1)} cm (${inches.toFixed(1)} in)`;
    });
}
