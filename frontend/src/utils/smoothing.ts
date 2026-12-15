export type DisplaySmoothingDenom = 0 | 24 | 12 | 6 | 3;

export const DISPLAY_SMOOTHING_OPTIONS: Array<{ value: DisplaySmoothingDenom; label: string }> = [
  { value: 0, label: "Unsmoothed" },
  { value: 24, label: "1/24 oct" },
  { value: 12, label: "1/12 oct" },
  { value: 6, label: "1/6 oct" },
  { value: 3, label: "1/3 oct" },
];

/**
 * Purely visual fractional-octave Hann-window smoothing in log-frequency space.
 * Does not mutate any underlying solver arrays.
 */
export function smoothFrCurve(
  freqs: number[],
  mags: number[],
  smoothingDenom: DisplaySmoothingDenom | number
): number[] {
  if (!smoothingDenom || smoothingDenom <= 0 || freqs.length < 3 || freqs.length !== mags.length) {
    return mags;
  }
  const halfOct = 0.5 / smoothingDenom;
  const logF = freqs.map((f) => (f > 0 && Number.isFinite(f) ? Math.log2(f) : Number.NaN));
  const out = new Array<number>(mags.length);

  for (let i = 0; i < freqs.length; i++) {
    const lf = logF[i];
    const centerVal = mags[i];
    if (!Number.isFinite(lf) || !Number.isFinite(centerVal)) {
      out[i] = centerVal;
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
