export type DisplaySmoothingDenom = 0 | 24 | 12 | 6 | 3 | "variable" | "psychoacoustic";

export const DISPLAY_SMOOTHING_OPTIONS: Array<{ value: DisplaySmoothingDenom; label: string }> = [
  { value: 0, label: "Unsmoothed" },
  { value: "variable", label: "Variable (1/24–1/3)" },
  { value: "psychoacoustic", label: "Psychoacoustic" },
  { value: 24, label: "1/24 oct" },
  { value: 12, label: "1/12 oct" },
  { value: 6, label: "1/6 oct" },
  { value: 3, label: "1/3 oct" },
];

function variableHalfOctave(freqHz: number): number {
  const f = Math.max(10.0, freqHz);
  if (f <= 400.0) return 0.5 / 24.0;
  if (f <= 1500.0) {
    const t = Math.log2(f / 400.0) / Math.log2(1500.0 / 400.0);
    return 0.5 * ((1.0 / 24.0) + t * ((1.0 / 6.0) - (1.0 / 24.0)));
  }
  if (f <= 6000.0) {
    const t = Math.log2(f / 1500.0) / Math.log2(6000.0 / 1500.0);
    return 0.5 * ((1.0 / 6.0) + t * ((1.0 / 3.0) - (1.0 / 6.0)));
  }
  return 0.5 / 3.0;
}

function psychoacousticHalfOctave(freqHz: number): number {
  const f = Math.max(10.0, freqHz);
  if (f <= 100.0) return 0.5 / 3.0;
  if (f < 1000.0) {
    const t = Math.log2(f / 100.0) / Math.log2(1000.0 / 100.0);
    return 0.5 * ((1.0 / 3.0) + t * ((1.0 / 6.0) - (1.0 / 3.0)));
  }
  return 0.5 / 6.0;
}

/**
 * Purely visual fractional-octave, variable, or peak-weighted psychoacoustic display smoothing.
 * Does not mutate any underlying solver arrays.
 */
export function smoothFrCurve(
  freqs: number[],
  mags: number[],
  smoothingDenom: DisplaySmoothingDenom | number
): number[] {
  if (smoothingDenom === 0 || !smoothingDenom || freqs.length < 3 || freqs.length !== mags.length) {
    return mags;
  }
  const isVariable = smoothingDenom === "variable";
  const isPsychoacoustic = smoothingDenom === "psychoacoustic";
  if (!isVariable && !isPsychoacoustic && (typeof smoothingDenom !== "number" || smoothingDenom <= 0)) {
    return mags;
  }
  const logF = freqs.map((f) => (f > 0 && Number.isFinite(f) ? Math.log2(f) : Number.NaN));
  const out = new Array<number>(mags.length);

  for (let i = 0; i < freqs.length; i++) {
    const lf = logF[i];
    const centerVal = mags[i];
    if (!Number.isFinite(lf) || !Number.isFinite(centerVal)) {
      out[i] = centerVal;
      continue;
    }

    const halfOct = isVariable
      ? variableHalfOctave(freqs[i])
      : isPsychoacoustic
      ? psychoacousticHalfOctave(freqs[i])
      : 0.5 / Number(smoothingDenom);

    if (isPsychoacoustic) {
      // Peak-weighted power average + mild upper-envelope tracking (1/3 oct bass -> 1/6 oct mids/HF)
      const centerLin = 10.0 ** (centerVal / 10.0);
      let wSum = 1.0;
      let pSum = centerLin;
      let envPeak = centerVal;

      for (let j = i - 1; j >= 0; j--) {
        const lj = logF[j];
        if (!Number.isFinite(lj)) continue;
        const dist = lf - lj;
        if (dist > halfOct) break;
        const val = mags[j];
        if (!Number.isFinite(val)) continue;
        const w = 0.5 * (1.0 + Math.cos((Math.PI * dist) / halfOct));
        if (w > 0) {
          wSum += w;
          pSum += w * (10.0 ** (val / 10.0));
          envPeak = Math.max(envPeak, centerVal + w * (val - centerVal));
        }
      }

      for (let j = i + 1; j < freqs.length; j++) {
        const lj = logF[j];
        if (!Number.isFinite(lj)) continue;
        const dist = lj - lf;
        if (dist > halfOct) break;
        const val = mags[j];
        if (!Number.isFinite(val)) continue;
        const w = 0.5 * (1.0 + Math.cos((Math.PI * dist) / halfOct));
        if (w > 0) {
          wSum += w;
          pSum += w * (10.0 ** (val / 10.0));
          envPeak = Math.max(envPeak, centerVal + w * (val - centerVal));
        }
      }

      const powAvgDb = 10.0 * Math.log10(Math.max(pSum / wSum, 1e-12));
      out[i] = 0.72 * powAvgDb + 0.28 * envPeak;
      continue;
    }

    let wSum = 1.0;
    let vSum = centerVal;

    for (let j = i - 1; j >= 0; j--) {
      const lj = logF[j];
      if (!Number.isFinite(lj)) continue;
      const dist = lf - lj;
      if (dist > halfOct) break;
      const val = mags[j];
      if (!Number.isFinite(val)) continue;
      const w = 0.5 * (1.0 + Math.cos((Math.PI * dist) / halfOct));
      if (w > 0) {
        wSum += w;
        vSum += w * val;
      }
    }

    for (let j = i + 1; j < freqs.length; j++) {
      const lj = logF[j];
      if (!Number.isFinite(lj)) continue;
      const dist = lj - lf;
      if (dist > halfOct) break;
      const val = mags[j];
      if (!Number.isFinite(val)) continue;
      const w = 0.5 * (1.0 + Math.cos((Math.PI * dist) / halfOct));
      if (w > 0) {
        wSum += w;
        vSum += w * val;
      }
    }

    out[i] = vSum / wSum;
  }

  return out;
}
