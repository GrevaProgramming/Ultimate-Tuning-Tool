import { PeqBand, TuningSession } from "../api/client";

export interface SpeakerColorFamily {
  raw: string;
  afterEq: string;
  netPeq: string;
}

export const SPEAKER_COLOR_FAMILIES: ReadonlyArray<SpeakerColorFamily> = [
  // 1. Sky
  { raw: "#38bdf8", afterEq: "#bae6fd", netPeq: "#7dd3fc" },
  // 2. Amber
  { raw: "#f59e0b", afterEq: "#fde68a", netPeq: "#fbbf24" },
  // 3. Emerald
  { raw: "#34d399", afterEq: "#a7f3d0", netPeq: "#6ee7b7" },
  // 4. Violet
  { raw: "#a78bfa", afterEq: "#ddd6fe", netPeq: "#c4b5fd" },
  // 5. Rose / Vermilion
  { raw: "#fb7185", afterEq: "#fecdd3", netPeq: "#fda4af" },
  // 6. Gold
  { raw: "#facc15", afterEq: "#fef08a", netPeq: "#fde047" },
  // 7. Periwinkle
  { raw: "#818cf8", afterEq: "#c7d2fe", netPeq: "#a5b4fc" },
];

export const OKABE_ITO_COLORS: ReadonlyArray<string> = SPEAKER_COLOR_FAMILIES.map((f) => f.raw);

export function getSpeakerColorFamily(channelIndex: number): SpeakerColorFamily {
  const idx = ((channelIndex % SPEAKER_COLOR_FAMILIES.length) + SPEAKER_COLOR_FAMILIES.length) % SPEAKER_COLOR_FAMILIES.length;
  return SPEAKER_COLOR_FAMILIES[idx];
}

export const MAX_BAND_PRESETS: ReadonlyArray<{ label: string; value: number }> = [
  { label: "5", value: 5 },
  { label: "8", value: 8 },
  { label: "10", value: 10 },
  { label: "15", value: 15 },
  { label: "20", value: 20 },
  { label: "Full", value: 30 },
];

export function defaultMaxPeqBandsForSession(session: TuningSession): number {
  if (session.max_peq_bands_per_channel && session.max_peq_bands_per_channel >= 1) {
    return session.max_peq_bands_per_channel;
  }
  if (session.tuning_mode === "eq_only" || session.dsp_mode === "helix") {
    return 15;
  }
  return 10;
}

export function simplifyNextBudget(currentBudget: number): number {
  const steps = [30, 20, 15, 10, 8, 5];
  for (const v of steps) {
    if (v < currentBudget) return v;
  }
  return Math.max(3, currentBudget - 2);
}

/**
 * Exact RBJ Audio EQ Cookbook peaking filter magnitude response in dB,
 * matching backend/acoustic/eq_engine.py:rbj_peaking_eq_mag_db.
 */
export function rbjPeakingEqMagDb(
  freqHz: number,
  fcHz: number,
  gainDb: number,
  q: number,
  sampleRate = 48000
): number {
  if (!Number.isFinite(freqHz) || freqHz <= 0 || Math.abs(gainDb) < 1e-6) return 0;
  const a = Math.pow(10, gainDb / 40);
  const w0 = (2 * Math.PI * Math.min(fcHz, sampleRate * 0.45)) / sampleRate;
  const alpha = Math.sin(w0) / (2 * Math.max(0.2, q));
  const cosW0 = Math.cos(w0);

  const b0 = 1 + alpha * a;
  const b1 = -2 * cosW0;
  const b2 = 1 - alpha * a;
  const a0 = 1 + alpha / a;
  const a1 = -2 * cosW0;
  const a2 = 1 - alpha / a;

  const w = (2 * Math.PI * Math.max(1, Math.min(freqHz, sampleRate * 0.49))) / sampleRate;
  const cos1 = Math.cos(-w);
  const sin1 = Math.sin(-w);
  const cos2 = Math.cos(-2 * w);
  const sin2 = Math.sin(-2 * w);

  const numRe = b0 + b1 * cos1 + b2 * cos2;
  const numIm = b1 * sin1 + b2 * sin2;
  const denRe = a0 + a1 * cos1 + a2 * cos2;
  const denIm = a1 * sin1 + a2 * sin2;

  const numMag = Math.hypot(numRe, numIm);
  const denMag = Math.max(1e-12, Math.hypot(denRe, denIm));
  return 20 * Math.log10(Math.max(1e-12, numMag / denMag));
}

export function evaluateBandCurveDb(freqsHz: number[], band: PeqBand): number[] {
  return freqsHz.map((f) => rbjPeakingEqMagDb(f, band.freq_hz, band.gain_db, band.q));
}

export function rbjHpfMagDb(
  freqHz: number,
  fcHz: number,
  slopeDb = 24,
  sampleRate = 48000
): number {
  if (!Number.isFinite(freqHz) || freqHz <= 0 || !Number.isFinite(fcHz) || fcHz <= 0) return 0;
  const q = Math.SQRT1_2;
  const w0 = (2 * Math.PI * Math.min(fcHz, sampleRate * 0.45)) / sampleRate;
  const cosW0 = Math.cos(w0);
  const alpha = Math.sin(w0) / (2 * q);

  const b0 = (1 + cosW0) * 0.5;
  const b1 = -(1 + cosW0);
  const b2 = (1 + cosW0) * 0.5;
  const a0 = 1 + alpha;
  const a1 = -2 * cosW0;
  const a2 = 1 - alpha;

  const w = (2 * Math.PI * Math.max(1, Math.min(freqHz, sampleRate * 0.49))) / sampleRate;
  const cos1 = Math.cos(-w);
  const sin1 = Math.sin(-w);
  const cos2 = Math.cos(-2 * w);
  const sin2 = Math.sin(-2 * w);

  const numRe = b0 + b1 * cos1 + b2 * cos2;
  const numIm = b1 * sin1 + b2 * sin2;
  const denRe = a0 + a1 * cos1 + a2 * cos2;
  const denIm = a1 * sin1 + a2 * sin2;

  const numMag = Math.hypot(numRe, numIm);
  const denMag = Math.max(1e-12, Math.hypot(denRe, denIm));
  const stages = slopeDb <= 12 ? 1 : 2;
  return 20 * stages * Math.log10(Math.max(1e-12, numMag / denMag));
}

export function evaluateCombinedPeqDb(
  freqsHz: number[],
  bands: PeqBand[],
  protectiveHpf?: { enabled?: boolean; freq_hz: number; slope_db: number } | null
): number[] {
  const hasHpf = Boolean(protectiveHpf && protectiveHpf.enabled !== false && protectiveHpf.freq_hz > 0);
  return freqsHz.map((f) => {
    let sum = 0;
    for (const b of bands) {
      if (b.change_status === "removed") continue;
      sum += rbjPeakingEqMagDb(f, b.freq_hz, b.gain_db, b.q);
    }
    if (hasHpf && protectiveHpf) {
      sum += rbjHpfMagDb(f, protectiveHpf.freq_hz, protectiveHpf.slope_db);
    }
    return sum;
  });
}
