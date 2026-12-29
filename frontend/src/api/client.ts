export type DriverType = "tweeter" | "midrange" | "midbass" | "subwoofer" | "full_range";
export type SpeakerSide = "left" | "right" | "center" | "mono";
export type DspMode = "manual" | "helix" | "minidsp";
export type TuningMode = "fresh" | "iterate" | "eq_only";

export interface PresetSnapshotRecord {
  snapshot_id: string;
  session_id: string;
  title: string;
  step_tag: string;
  original_filename: string;
  size_bytes: number;
  starred: boolean;
  notes: string;
  created_at: string;
}

export interface DspChannelState {
  hpf_hz: number | null;
  hpf_slope_db: number | null;
  hpf_type: string | null;
  lpf_hz: number | null;
  lpf_slope_db: number | null;
  lpf_type: string | null;
  delay_ms: number;
  gain_db: number;
  inverted: boolean;
}

export interface ChannelConfig {
  id: string;
  label: string;
  driver_type: DriverType;
  side: SpeakerSide;
  pair_key: string;
  min_safe_hz: number;
  distance_cm: number | null;
  dsp_state: DspChannelState;
}

export interface CalibrationFileInfo {
  filename: string;
  point_count: number;
  min_freq_hz: number;
  max_freq_hz: number;
  sensitivity_offset_db: number | null;
  cal_orientation?: "0deg" | "90deg" | "unknown" | string;
  saved_path?: string | null;
  rew_cal_status?: "loaded_in_rew" | "not_loaded_in_rew" | "unknown";
  user_confirmed_loaded_in_rew?: boolean | null;
}

export interface GainStagingState {
  head_unit_method: string;
  head_unit_max_clean_volume: string | null;
  head_unit_verified: boolean;
  dsp_verified: boolean;
  amp_method: string;
  amps_verified: boolean;
  notes: string;
}

export interface LevelCheckResult {
  target_key: string;
  signal_type: string;
  perception: string;
  recommended_trim_db: number;
  guidance: string;
  timestamp: string;
}

export interface EarCheckResult {
  pair_key: string;
  impulse_delta_ms: number;
  perception: string;
  strong_disagreement: boolean;
  recommend_level_recheck: boolean;
  guidance: string;
  timestamp: string;
}

export interface TuningSession {
  session_id: string;
  name: string;
  vehicle: string;
  topology_preset: string;
  dsp_mode: DspMode;
  tuning_mode?: TuningMode;
  eq_only_submode?: "fresh" | "iterate";
  iterate_eq_strategy?: "bypass" | "subtract_imported" | string;
  imported_peq_by_channel?: Record<string, Array<{ freq_hz: number; gain_db: number; q: number; role?: string }>>;
  input_device: string | null;
  output_device: string | null;
  calibration_file: CalibrationFileInfo | null;
  ambient_baseline_trace_id?: string | null;
  ambient_noise_floor_db?: number | null;
  timing_ref_channel_id?: string | null;
  mic_clipped_backoff_pairs?: Record<string, boolean>;
  custom_target_curve?: TargetCurveSpec | null;
  current_step: number;
  completed_steps: number[];
  dirty_steps: number[];
  gain_staging: GainStagingState;
  channels: ChannelConfig[];
  level_checks: LevelCheckResult[];
  ear_checks: EarCheckResult[];
  selected_target_curve_id: string;
  max_boost_db: number;
  target_level_offset_db?: number | null;
  cut_only?: boolean;
  rolloff_protection?: boolean;
  protective_hpf_enabled?: boolean;
  protective_hpf_hz?: number | null;
  protective_hpf_slope_db?: number;
  detected_lf_rolloff_by_channel?: Record<string, number>;
  detected_hf_rolloff_by_channel?: Record<string, number>;
  protective_hpf_by_channel?: Record<string, { enabled?: boolean; freq_hz: number; slope_db: number }>;
  protective_hpf_applied_during_trace_by_channel?: Record<string, { enabled?: boolean; freq_hz: number; slope_db: number }>;
  max_peq_bands_per_channel?: number | null;
  peq_bands_by_channel?: Record<string, PeqBand[]>;
  peq_applied_during_trace_by_channel?: Record<string, PeqBand[]>;
  last_ta_solve_sig?: Record<string, string>;
  lr_dip_offers_by_pair?: Record<string, LrDipCompensationOffer & { trace_sig?: string }>;
  lr_dip_resolution_by_pair?: Record<
    string,
    {
      status: string;
      trace_sig?: string;
      stronger_channel_id?: string;
      offer?: LrDipCompensationOffer;
    }
  >;
  notes: string;
}

export interface SnrCheckResult {
  baseline_available: boolean;
  passed: boolean;
  signal_median_db: number;
  ambient_median_db: number | null;
  snr_margin_db: number | null;
  min_required_margin_db: number;
  eval_band_hz: [number, number];
  warning: string | null;
}

export interface MicClipCheckResult {
  monitored: boolean;
  peak_dbfs: number | null;
  clipped: boolean;
  threshold_dbfs: number;
  warning: string | null;
}

export interface CrossoverPlotData {
  frequencies_hz: number[];
  raw_db: number[];
  electrical_filter_db: number[];
  combined_acoustic_db: number[];
  target_lr24_db: number[];
  corner_hz: number;
  slope_db: number;
  kind: "hpf" | "lpf";
}

export interface RewDetectionStatus {
  found: boolean;
  executable_path: string | null;
  discovery_source: string | null;
  installed_version: string | null;
  api_supported: boolean | null;
  api_reachable: boolean;
  api_url: string;
  rew_version: string | null;
  pro_license_detected?: boolean | null;
  verified_rew_version?: string;
  version_mismatch?: boolean;
  version_warning?: string | null;
  version_warning_dismissed?: boolean;
  download_url: string;
  prompt_message: string | null;
}

export interface RewAudioDevicesStatus {
  reachable: boolean;
  driver: string | null;
  input_device: string | null;
  output_device: string | null;
  sample_rate_hz: number | null;
  available_inputs?: string[];
  available_outputs?: string[];
  synced_input?: string | null;
  synced_output?: string | null;
  sync_warnings?: string[];
  live_input_rms_dbfs?: number | null;
  live_input_peak_dbfs?: number | null;
  live_input_dead?: boolean;
  live_input_warning?: string | null;
  rew_input_level_pct?: number | null;
  detail: string | null;
}

export interface RewInstallProgress {
  state: "idle" | "downloading" | "installing" | "done" | "error";
  progress_pct: number;
  message: string;
  version: string | null;
  installed_path: string | null;
  error: string | null;
}

export interface AppUpdateCheckResult {
  update_available: boolean;
  current_version: string;
  latest_version: string | null;
  release_name: string | null;
  release_notes: string;
  release_url: string | null;
  installer_url: string | null;
  asset_name: string | null;
  expected_sha256?: string | null;
  error: string | null;
}

export interface AudioDeviceInfo {
  index: number;
  name: string;
  max_input_channels: number;
  max_output_channels: number;
  default_samplerate: number;
  hostapi?: string;
  driver_tier?: number;
  recognized_device_type?: string | null;
  is_default_input: boolean;
  is_default_output: boolean;
  is_recommended_mic: boolean;
  is_top_recommendation?: boolean;
  recommendation_reason?: string | null;
}

export interface MicMeterReading {
  active: boolean;
  device: string | null;
  rms_dbfs: number | null;
  peak_dbfs: number | null;
  clipped: boolean;
  source: string;
}

export interface MicSelfTestResult {
  status: "ok" | "aec_suspected" | "low_signal" | "dead_mic" | "unavailable";
  ambient_rms_dbfs: number | null;
  tone_rms_dbfs: number | null;
  pink_rms_dbfs: number | null;
  tone_delta_db: number | null;
  pink_delta_db: number | null;
  summary: string;
  recommendation: string | null;
}

export interface TraceRecord {
  trace_id: string;
  session_id: string;
  channel_id: string;
  stage: string;
  pass_number: number;
  label: string;
  trigger_method: string;
  has_fr: boolean;
  has_impulse: boolean;
  has_distortion: boolean;
  peak_time_ms: number | null;
  current_hpf_hz?: number | null;
  crossover_thd_pct?: number | null;
  snr_passed?: boolean | null;
  snr_margin_db?: number | null;
  snr_warning?: string | null;
  created_at: string;
}

export interface DspInstructionRow {
  id: string;
  channel_id: string;
  channel_label: string;
  setting: string;
  value: string;
  notes: string;
  confirmed: boolean;
  change_status?: "unchanged" | "adjusted" | "added" | "removed" | null;
  prev_value?: string | null;
}

export interface DspInstructionCard {
  title: string;
  subtitle: string;
  mode: string;
  warning_banner: string | null;
  budget_summary?: string | null;
  rows: DspInstructionRow[];
  copy_text: string;
}

export interface TracePlotData {
  trace_id: string;
  fr?: { frequencies_hz: number[]; magnitude_db: number[]; phase_deg?: number[] };
  distortion?: {
    frequencies_hz: number[];
    thd_percent: number[];
    h2_pct?: number[];
    h3_pct?: number[];
    h5_pct?: number[];
  };
  impulse?: {
    times_ms: number[];
    samples: number[];
    peak_time_ms: number;
    polarity?: "+" | "-";
    distance_cm?: number;
    distance_in?: number;
    etc_times_ms?: number[];
    etc_db?: number[];
    early_reflections?: Array<{
      time_ms: number;
      level_db: number;
      distance_delta_cm: number;
      distance_delta_in?: number;
    }>;
  };
}

export interface TargetCurveSpec {
  id: string;
  name: string;
  rank: number;
  sound_tag: string;
  description: string;
  preview_freqs_hz: number[];
  preview_offsets_db: number[];
}

export interface NullMaskZone {
  center_hz: number;
  low_hz: number;
  high_hz: number;
  depth_db: number;
  reason: string;
}

export interface ReflectionSpikeMarker {
  freq_hz: number;
  prominence_db: number;
  q: number;
  cut_db: number;
  reason: string;
}

export interface PeqBand {
  freq_hz: number;
  gain_db: number;
  q: number;
  role: string;
  notes: string;
  pass_number?: number | null;
  band_index?: number | null;
  change_status?: "unchanged" | "adjusted" | "added" | "removed" | null;
  prev_freq_hz?: number | null;
  prev_gain_db?: number | null;
  prev_q?: number | null;
}

export interface ChannelHeadroomAudit {
  channel_id: string;
  channel_label: string;
  peq_peak_db: number;
  channel_gain_db: number;
  net_peak_db: number;
  peak_freq_hz: number;
  exceeds_zero_dbfs: boolean;
}

export interface SystemHeadroomPlan {
  safe: boolean;
  max_net_peak_db: number;
  limiting_channel_id?: string | null;
  limiting_channel_label?: string | null;
  limiting_freq_hz?: number | null;
  recommended_uniform_trim_db: number;
  channels: ChannelHeadroomAudit[];
}

export interface SolveEqResponse {
  channel_id: string;
  target_curve_id: string;
  max_boost_db: number;
  frequencies_hz: number[];
  raw_db: number[];
  smoothed_db: number[];
  target_db: number[];
  predicted_db: number[];
  null_masks: NullMaskZone[];
  reflection_spikes: ReflectionSpikeMarker[];
  bands: PeqBand[];
  removed_bands?: PeqBand[];
  dsp_card: DspInstructionCard;
  session: TuningSession;
  max_bands_budget?: number;
  rms_before_db?: number | null;
  rms_after_db?: number | null;
  refined_in_place?: boolean;
  is_pass2_refinement?: boolean;
  traces_averaged: number;
  limiting_channel_id?: string | null;
  limiting_channel_label?: string | null;
  target_shift_db: number;
  low_end_capped: boolean;
  detected_lf_rolloff_hz?: number | null;
  detected_hf_rolloff_hz?: number | null;
  protective_hpf_hz?: number | null;
  protective_hpf_slope_db?: number;
  protective_hpf_active?: boolean;
  electrical_peak_db?: number;
  electrical_peak_freq_hz?: number;
  used_imported_peq_subtraction?: boolean;
  pair_target_db?: number[];
  unshifted_target_db?: number[];
  headroom?: SystemHeadroomPlan | null;
  lr_divergence_warning?: string | null;
  lr_dip_compensation_offer?: LrDipCompensationOffer | null;
  warnings?: string[];
}

export interface LrDipCompensationOffer {
  pair_key: string;
  weaker_channel_id: string;
  weaker_channel_label: string;
  stronger_channel_id: string;
  stronger_channel_label: string;
  center_hz: number;
  asymmetry_db: number;
  proposed_cut_db: number;
  proposed_q: number;
  summary: string;
}

export interface MirrorDipResponse {
  pair_key: string;
  status: "applied" | "dismissed" | "undone";
  stronger_channel_id?: string | null;
  bands: PeqBand[];
  frequencies_hz: number[];
  predicted_db: number[];
  dsp_card?: DspInstructionCard | null;
  headroom?: SystemHeadroomPlan | null;
  session: TuningSession;
}

export interface PairTargetCurveDto {
  pair_key: string;
  label: string;
  hpf_hz: number | null;
  lpf_hz: number | null;
  offsets_db: number[];
}

export interface WeakestSpeakerAlignmentDto {
  limiting_channel_id: string;
  limiting_channel_label: string;
  system_offset_db: number;
  median_offset_db: number;
  downward_shift_db: number;
  explanation: string;
}

export interface PairTargetsResponse {
  target_curve_id: string;
  frequencies_hz: number[];
  house_curve_db: number[];
  pairs: PairTargetCurveDto[];
  system_alignment?: WeakestSpeakerAlignmentDto | null;
}

export interface MeasureLevelResponse {
  trace: TraceRecord;
  channel_id: string;
  passband_spl_db: number;
  snr_check?: SnrCheckResult | null;
}

export interface MicLevelPairTrimDto {
  pair_key: string;
  label: string;
  left_channel_id?: string | null;
  left_label?: string | null;
  left_spl_db?: number | null;
  right_channel_id?: string | null;
  right_label?: string | null;
  right_spl_db?: number | null;
  cut_channel_id?: string | null;
  cut_channel_label?: string | null;
  cut_db: number;
  already_balanced: boolean;
  guidance: string;
}

export interface SolveMicLevelsResponse {
  channel_spl_db: Record<string, number>;
  pairs: MicLevelPairTrimDto[];
  dsp_card: DspInstructionCard;
  warnings: string[];
  session: TuningSession;
}

export interface SolveAllEqResponse {
  results: SolveEqResponse[];
  solved_channel_ids: string[];
  skipped_channel_ids: string[];
  limiting_channel_id?: string | null;
  limiting_channel_label?: string | null;
  target_shift_db: number;
  headroom?: SystemHeadroomPlan | null;
  lr_divergence_warnings?: Record<string, string>;
  lr_dip_compensation_offers?: Record<string, LrDipCompensationOffer>;
  session: TuningSession;
  warnings?: string[];
}

export interface SubAlignTrialDto {
  step_index: number;
  delay_ms: number;
  inverted: boolean;
  crossover_band_spl_db: number;
}

export interface SubAlignAdviceDto {
  mode: "max_summation" | "inverted_null";
  crossover_hz: number;
  baseline_delay_ms: number;
  min_delay_ms: number;
  max_delay_ms: number;
  half_cycle_ms: number;
  recommended_delay_ms: number;
  recommended_inverted: boolean;
  next_step_delta_ms: number;
  converged: boolean;
  must_flip_polarity_back: boolean;
  out_of_cycle_guard: boolean;
  best_delay_ms: number;
  best_inverted: boolean;
  best_spl_db: number;
  instruction: string;
  warnings: string[];
}

export interface SubAlignMeasureResponse {
  trial: SubAlignTrialDto;
  advice: SubAlignAdviceDto;
  snr_check?: SnrCheckResult | null;
}

export interface SubAlignApplyResponse {
  dsp_card: DspInstructionCard;
  session: TuningSession;
}

export interface FullSystemVerifyResponse {
  trace: TraceRecord;
  frequencies_hz: number[];
  measured_db: number[];
  target_db: number[];
  target_rms_db: number;
  passed: boolean;
  crossover_warnings: string[];
  lr_balance_warnings: string[];
  snr_check?: SnrCheckResult | null;
  sweep_level_warning?: string | null;
  recommended_volume_action?: "turn_up" | "turn_down" | null;
  rew_free_manual_rta_required?: boolean;
  rew_free_rta_checklist?: string | null;
  session: TuningSession;
}

export interface IterationSummaryResponse {
  session_id: string;
  steps: Array<{
    step_id: number;
    title: string;
    completed: boolean;
    dirty: boolean;
    trace_count: number;
  }>;
  traces: TraceRecord[];
  change_log: Array<{ timestamp: string; change_key: string; summary: string }>;
  dirty_steps: number[];
}

export interface CompareTracesResponse {
  before_label: string;
  after_label: string;
  frequencies_hz: number[];
  before_fr_db: number[];
  after_fr_db: number[];
  target_db: number[];
  before_phase_deg: number[];
  after_phase_deg: number[];
  before_target_rms_db: number | null;
  after_target_rms_db: number | null;
  target_rms_improvement_db: number | null;
  before_mean_phase_abs_deg: number | null;
  after_mean_phase_abs_deg: number | null;
  before_peak_ms: number | null;
  after_peak_ms: number | null;
  peak_shift_ms: number | null;
  warnings?: string[];
}

export interface SolveApfResponse {
  recommendations: Array<{
    pair_key: string;
    target_channel_id: string;
    order: number;
    freq_hz: number;
    q: number | null;
    rms_phase_error_before_deg: number;
    rms_phase_error_after_deg: number;
    linear_delay_stripped_ms: number;
    beneficial?: boolean;
    peak_group_delay_ms?: number;
    rejected_crossover_collateral_damage?: boolean;
    collateral_damage_detail?: string | null;
    frequencies_hz: number[];
    phase_diff_before_deg: number[];
    phase_diff_after_deg: number[];
    apf_group_delay_ms?: number[];
    blauert_ceiling_ms?: number[];
    guidance: string;
  }>;
  dsp_card: DspInstructionCard;
  session: TuningSession;
  warnings?: string[];
}

export interface SolvePhaseResponse {
  intra_pair: Array<{
    pair_key: string;
    left_channel_id: string;
    right_channel_id: string;
    mean_phase_error_before_deg: number;
    mean_phase_error_after_deg: number;
    invert_right_polarity: boolean;
    recommended_delay_tweak_ms: number;
    target_channel_id: string;
    guidance: string;
  }>;
  inter_pair: Array<{
    lower_label: string;
    upper_label: string;
    crossover_hz: number;
    phase_diff_before_deg: number;
    phase_diff_after_deg: number;
    invert_lower_polarity: boolean;
    recommended_delay_tweak_ms: number;
    target_channel_ids: string[];
    guidance: string;
    sum_freqs_hz: number[];
    sum_before_db: number[];
    sum_after_db: number[];
    driver_a_db?: number[];
    driver_b_db?: number[];
    sum_gain_at_xo_db: number;
  }>;
  dsp_card: DspInstructionCard;
  session: TuningSession;
  warnings?: string[];
}

export interface IterationSummaryResponse {
  session_id: string;
  steps: Array<{
    step_id: number;
    title: string;
    completed: boolean;
    dirty: boolean;
    trace_count: number;
  }>;
  traces: TraceRecord[];
  change_log: Array<{ timestamp: string; change_key: string; summary: string }>;
  dirty_steps: number[];
}

export interface CompareTracesResponse {
  before_label: string;
  after_label: string;
  frequencies_hz: number[];
  before_fr_db: number[];
  after_fr_db: number[];
  target_db: number[];
  before_phase_deg: number[];
  after_phase_deg: number[];
  before_target_rms_db: number | null;
  after_target_rms_db: number | null;
  target_rms_improvement_db: number | null;
  before_mean_phase_abs_deg: number | null;
  after_mean_phase_abs_deg: number | null;
  before_peak_ms: number | null;
  after_peak_ms: number | null;
  peak_shift_ms: number | null;
  warnings?: string[];
}

type ApiFetchInit = RequestInit & {
  timeoutMs?: number;
};

let activeCaptureRequests = 0;

export function hasActiveCaptureRequests(): boolean {
  return activeCaptureRequests > 0;
}

function _isCaptureRequest(url: string): boolean {
  return url.includes("/measure/") || url.includes("/verify/");
}

function _defaultTimeoutMs(url: string): number {
  if (
    url.includes("/measure/") ||
    url.includes("/verify/") ||
    url.includes("/rew/launch") ||
    url.includes("/rew/auto-install") ||
    url.includes("/app/update-install")
  ) {
    return 90_000;
  }
  return 15_000;
}

export class ApiError extends Error {
  status: number;
  rewNotRunning: boolean;

  constructor(message: string, status: number, rewNotRunning = false) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.rewNotRunning = rewNotRunning;
  }
}

export function isRewNotRunningError(err: unknown): boolean {
  if (err instanceof ApiError && err.rewNotRunning) return true;
  if (err instanceof Error) {
    const low = err.message.toLowerCase();
    return (
      low.includes("launch rew first") ||
      low.includes("rew_not_running") ||
      low.includes("could not find an open room eq wizard")
    );
  }
  return false;
}

async function apiFetch<T>(url: string, init?: ApiFetchInit): Promise<T> {
  const { timeoutMs, signal: externalSignal, ...rest } = init || {};
  const effectiveTimeoutMs = timeoutMs ?? _defaultTimeoutMs(url);
  const controller = new AbortController();
  const isCapture = _isCaptureRequest(url);
  if (isCapture) {
    activeCaptureRequests += 1;
  }
  let timedOut = false;

  const onExternalAbort = () => controller.abort();
  if (externalSignal) {
    if (externalSignal.aborted) {
      controller.abort();
    } else {
      externalSignal.addEventListener("abort", onExternalAbort, { once: true });
    }
  }

  const timer = window.setTimeout(() => {
    timedOut = true;
    controller.abort();
  }, effectiveTimeoutMs);

  try {
    const resp = await fetch(url, {
      headers: { "Content-Type": "application/json" },
      ...rest,
      signal: controller.signal,
    });
    if (!resp.ok) {
      let msg = `HTTP ${resp.status}`;
      let rewNotRunning = false;
      const rawText = await resp.text();
      if (rawText) {
        try {
          const data = JSON.parse(rawText);
          if (typeof data?.detail === "string") {
            msg = data.detail;
          } else if (data?.detail !== undefined) {
            msg = JSON.stringify(data.detail);
          } else {
            msg = JSON.stringify(data);
          }
          rewNotRunning = Boolean(data?.rew_not_running);
        } catch {
          msg = rawText;
        }
      }
      throw new ApiError(msg, resp.status, rewNotRunning);
    }
    return (await resp.json()) as T;
  } catch (err) {
    if (timedOut) {
      throw new Error(
        `Request timed out after ${Math.round(effectiveTimeoutMs / 1000)}s — check REW and retry.`
      );
    }
    throw err;
  } finally {
    if (isCapture) {
      activeCaptureRequests = Math.max(0, activeCaptureRequests - 1);
    }
    window.clearTimeout(timer);
    if (externalSignal) {
      externalSignal.removeEventListener("abort", onExternalAbort);
    }
  }
}

export const api = {
  getRewStatus: (signal?: AbortSignal) => apiFetch<RewDetectionStatus>("/api/rew/status", { signal }),
  getRewAudioDevices: () => apiFetch<RewAudioDevicesStatus>("/api/rew/audio-devices"),
  syncRewAudioDevices: (input_device: string | null, output_device: string | null) =>
    apiFetch<RewAudioDevicesStatus>("/api/rew/audio-devices/sync", {
      method: "POST",
      body: JSON.stringify({ input_device, output_device }),
    }),
  setRewPath: (executable_path: string) =>
    apiFetch<RewDetectionStatus>("/api/rew/path", {
      method: "POST",
      body: JSON.stringify({ executable_path }),
    }),
  launchRew: () => apiFetch<RewDetectionStatus>("/api/rew/launch", { method: "POST" }),
  startRewAutoInstall: () => apiFetch<RewInstallProgress>("/api/rew/auto-install", { method: "POST" }),
  installVerifiedRew: () => apiFetch<RewInstallProgress>("/api/rew/install-verified", { method: "POST" }),
  dismissRewVersionWarning: (version: string) =>
    apiFetch<RewDetectionStatus>("/api/rew/version-warning/dismiss", {
      method: "POST",
      body: JSON.stringify({ version }),
    }),
  getRewAutoInstallStatus: () => apiFetch<RewInstallProgress>("/api/rew/auto-install/status"),

  checkAppUpdate: () => apiFetch<AppUpdateCheckResult>("/api/app/update-check"),
  installAppUpdate: (
    installer_url: string,
    asset_name = "UTT-Setup-update.exe",
    expected_sha256?: string | null
  ) =>
    apiFetch<{ downloaded: boolean; installer_path: string; launched: boolean }>("/api/app/update-install", {
      method: "POST",
      body: JSON.stringify({
        installer_url,
        asset_name,
        ...(expected_sha256 != null ? { expected_sha256 } : {}),
      }),
    }),

  listSessions: () => apiFetch<TuningSession[]>("/api/sessions"),
  createSession: (
    name: string,
    vehicle: string,
    topology_preset = "2way_front_sub",
    tuning_mode: TuningMode = "fresh",
    eq_only_submode: "fresh" | "iterate" = "fresh"
  ) =>
    apiFetch<TuningSession>("/api/sessions", {
      method: "POST",
      body: JSON.stringify({ name, vehicle, topology_preset, tuning_mode, eq_only_submode }),
    }),
  updateSession: (
    sessionId: string,
    patch: Partial<TuningSession> & {
      rolloff_protection?: boolean;
      protective_hpf_enabled?: boolean;
      protective_hpf_hz?: number | null;
      protective_hpf_slope_db?: number;
    }
  ) =>
    apiFetch<TuningSession>(`/api/sessions/${sessionId}`, {
      method: "PATCH",
      body: JSON.stringify(patch),
    }),
  deleteSession: (sessionId: string) =>
    apiFetch<{ deleted: boolean; session_id: string }>(`/api/sessions/${sessionId}`, {
      method: "DELETE",
    }),
  saveBaselineDsp: (
    sessionId: string,
    channels: Array<{
      channel_id: string;
      hpf_hz?: number | null;
      hpf_slope_db?: number | null;
      hpf_type?: string | null;
      lpf_hz?: number | null;
      lpf_slope_db?: number | null;
      lpf_type?: string | null;
      delay_ms?: number | null;
      gain_db?: number | null;
      inverted?: boolean | null;
    }>,
    set_iterate_mode = true
  ) =>
    apiFetch<TuningSession>(`/api/sessions/${sessionId}/baseline-dsp`, {
      method: "POST",
      body: JSON.stringify({ channels, set_iterate_mode }),
    }),

  updateGainStaging: (sessionId: string, state: GainStagingState) =>
    apiFetch<TuningSession>(`/api/sessions/${sessionId}/gain-staging`, {
      method: "PATCH",
      body: JSON.stringify(state),
    }),

  getAudioDevices: (refresh = false) =>
    apiFetch<{
      inputs: AudioDeviceInfo[];
      outputs: AudioDeviceInfo[];
      saved_input_device?: string | null;
      saved_output_device?: string | null;
    }>(refresh ? "/api/audio/devices?refresh=true" : "/api/audio/devices"),
  saveAudioDevicePreferences: (input_device?: string | null, output_device?: string | null) =>
    apiFetch<{ saved_input_device?: string | null; saved_output_device?: string | null }>(
      "/api/audio/device-preferences",
      {
        method: "POST",
        body: JSON.stringify({ input_device, output_device }),
      }
    ),
  getMicMeter: (device?: string | null) =>
    apiFetch<MicMeterReading>(
      device ? `/api/audio/mic-meter?device=${encodeURIComponent(device)}` : "/api/audio/mic-meter"
    ),
  stopMicMeter: () =>
    apiFetch<{ stopped: boolean }>("/api/audio/mic-meter/stop", { method: "POST" }),
  runMicSelfTest: (payload: { input_device?: string | null; output_device?: string | null; level_dbfs?: number }) =>
    apiFetch<MicSelfTestResult>("/api/audio/mic-self-test", {
      method: "POST",
      body: JSON.stringify(payload),
    }),

  uploadCalibration: (sessionId: string, filename: string, content: string) =>
    apiFetch<CalibrationFileInfo>(`/api/sessions/${sessionId}/calibration`, {
      method: "POST",
      body: JSON.stringify({ filename, content }),
    }),
  setCalibrationRewStatus: (sessionId: string, user_confirmed_loaded_in_rew: boolean) =>
    apiFetch<CalibrationFileInfo>(`/api/sessions/${sessionId}/calibration/rew-status`, {
      method: "PATCH",
      body: JSON.stringify({ user_confirmed_loaded_in_rew }),
    }),
  overrideChannelDsp: (
    sessionId: string,
    channelId: string,
    payload: {
      hpf_hz?: number | null;
      lpf_hz?: number | null;
      delay_ms?: number | null;
      gain_db?: number | null;
      inverted?: boolean;
      clear_hpf?: boolean;
      clear_lpf?: boolean;
    }
  ) =>
    apiFetch<TuningSession>(`/api/sessions/${sessionId}/channels/${channelId}/dsp`, {
      method: "PATCH",
      body: JSON.stringify(payload),
    }),

  updateTopology: (
    sessionId: string,
    payload: {
      topology_preset: string;
      dsp_mode: DspMode;
      input_device: string | null;
      output_device: string | null;
      max_peq_bands_per_channel?: number | null;
      channels?: ChannelConfig[];
    }
  ) =>
    apiFetch<TuningSession>(`/api/sessions/${sessionId}/topology`, {
      method: "PATCH",
      body: JSON.stringify(payload),
    }),

  measureAmbient: (sessionId: string, payload: { duration_s?: number; averages?: number; use_mock: boolean }) =>
    apiFetch<{
      trace: TraceRecord;
      measurement_title: string;
      trigger_method: string;
      fr_points: number;
      snr_check?: SnrCheckResult | null;
      rew_free_manual_rta_required?: boolean;
      rew_free_rta_checklist?: string | null;
    }>(`/api/sessions/${sessionId}/measure/ambient`, {
      method: "POST",
      body: JSON.stringify(payload),
    }),

  measureRaw: (
    sessionId: string,
    payload: {
      channel_id: string;
      highpass_hz?: number;
      start_freq_hz?: number;
      end_freq_hz?: number;
      averages?: number;
      duration_s?: number;
      level_dbfs: number;
      play_pink_noise?: boolean;
      use_mock: boolean;
    }
  ) =>
    apiFetch<{
      trace: TraceRecord;
      measurement_title: string;
      trigger_method: string;
      fr_points: number;
      snr_check?: SnrCheckResult | null;
      wrong_speaker_suspected?: boolean;
      safety_warnings?: string[];
      sweep_level_warning?: string | null;
      recommended_volume_action?: "turn_up" | "turn_down" | null;
      rew_free_manual_rta_required?: boolean;
      rew_free_rta_checklist?: string | null;
    }>(`/api/sessions/${sessionId}/measure/raw`, {
      method: "POST",
      body: JSON.stringify({ ...payload, crossovers_active: false }),
    }),

  measureNearfield: (
    sessionId: string,
    payload: {
      channel_id: string;
      start_freq_hz: number;
      end_freq_hz: number;
      level_dbfs: number;
      use_mock: boolean;
      simulate_clip?: boolean;
      simulate_missing_hpf?: boolean;
      current_hpf_hz?: number | null;
    }
  ) =>
    apiFetch<{
      trace: TraceRecord | null;
      saved: boolean;
      measurement_title: string;
      trigger_method: string;
      snr_check?: SnrCheckResult | null;
      clip_check?: MicClipCheckResult | null;
      missing_starter_hpf?: boolean;
      wrong_speaker_suspected?: boolean;
      safety_warnings?: string[];
      sweep_level_warning?: string | null;
      recommended_volume_action?: "turn_up" | "turn_down" | null;
      nearfield_hpf_guidance?: {
        current_hpf_hz: number | null;
        recommended_hpf_hz: number;
        action: "raise" | "lower" | "hold";
        action_summary: string;
        distortion_spike_hz: number;
        crossover_thd_pct?: number | null;
        eval_window_hz: [number, number] | null;
        recommended_slope_db?: number;
        recommended_filter_type?: string;
        natural_rolloff_db_per_oct?: number;
        rationale: string;
      } | null;
      forgotten_hpf_warning?: string | null;
    }>(`/api/sessions/${sessionId}/measure/nearfield`, {
      method: "POST",
      body: JSON.stringify({ ...payload, crossovers_active: false }),
    }),

  recalculateHpfSlope: (sessionId: string, channelId: string, hpfHz: number) =>
    apiFetch<{
      channel_id: string;
      hpf_hz: number;
      electrical_slope_db: number;
      electrical_type: string;
      natural_rolloff_db_per_oct: number;
      notes: string;
    }>(`/api/sessions/${sessionId}/recalculate-hpf-slope`, {
      method: "POST",
      body: JSON.stringify({ channel_id: channelId, hpf_hz: hpfHz }),
    }),

  solveLowerCrossovers: (
    sessionId: string,
    mic_clipped_by_pair: Record<string, boolean> = {},
    override_safety_warnings = false
  ) =>
    apiFetch<{
      analyses: Array<{
        pair_key: string;
        measured_channel_id: string;
        distortion_spike_hz: number;
        passband_thd_pct: number;
        natural_rolloff_db_per_oct: number;
        electrical_hpf_hz: number;
        electrical_slope_db: number;
        electrical_type: string;
        rationale: string;
        mic_clipped_backoff: boolean;
        slopes_look_good?: boolean;
        status_message?: string | null;
        plot?: CrossoverPlotData | null;
      }>;
      dsp_card: DspInstructionCard;
      session: TuningSession;
      warnings?: string[];
    }>(`/api/sessions/${sessionId}/solve/lower-crossovers`, {
      method: "POST",
      body: JSON.stringify({ mic_clipped_by_pair, override_safety_warnings }),
    }),

  solveRulerTa: (sessionId: string, distances_cm: Record<string, number>) =>
    apiFetch<{ delays_ms: Record<string, number>; dsp_card: DspInstructionCard; session: TuningSession; warnings?: string[] }>(
      `/api/sessions/${sessionId}/ruler-ta`,
      { method: "POST", body: JSON.stringify({ distances_cm }) }
    ),

  startSignal: (
    signal_type: string,
    level_dbfs = -20,
    allow_full_scale = false,
    highpass_hz?: number
  ) =>
    apiFetch<{ playing: boolean; signal_type?: string; level_dbfs?: number }>("/api/audio/signal/start", {
      method: "POST",
      body: JSON.stringify({ signal_type, level_dbfs, allow_full_scale, highpass_hz }),
    }),
  getSignalStatus: () =>
    apiFetch<{ playing: boolean; signal_type: string | null; level_dbfs: number | null }>("/api/audio/signal/status"),
  stopSignal: () => apiFetch<{ playing: boolean }>("/api/audio/signal/stop", { method: "POST" }),
  startChannelIdPink: (
    sessionId: string,
    payload: { channel_id?: string; pair_key?: string; level_dbfs?: number; dry_run?: boolean }
  ) =>
    apiFetch<{
      playing: boolean;
      target_label: string;
      signal_type: string;
      level_dbfs: number;
      highpass_hz: number;
    }>(`/api/sessions/${sessionId}/audio/channel-id`, {
      method: "POST",
      body: JSON.stringify(payload),
    }),

  measureLevel: (
    sessionId: string,
    payload: {
      channel_id: string;
      duration_s?: number;
      averages?: number;
      level_dbfs?: number;
      use_mock: boolean;
    }
  ) =>
    apiFetch<MeasureLevelResponse>(`/api/sessions/${sessionId}/measure/level`, {
      method: "POST",
      body: JSON.stringify(payload),
    }),

  solveMicLevels: (sessionId: string) =>
    apiFetch<SolveMicLevelsResponse>(`/api/sessions/${sessionId}/solve/mic-levels`, {
      method: "POST",
    }),

  submitLevelCheck: (sessionId: string, target_key: string, signal_type: string, perception: string) =>
    apiFetch<TuningSession>(`/api/sessions/${sessionId}/level-check`, {
      method: "POST",
      body: JSON.stringify({ target_key, signal_type, perception }),
    }),

  measureListeningPosition: (
    sessionId: string,
    payload: {
      channel_id: string;
      start_freq_hz: number;
      end_freq_hz: number;
      level_dbfs: number;
      pass_number: number;
      use_mock: boolean;
    }
  ) =>
    apiFetch<{
      trace: TraceRecord | null;
      peak_time_ms: number | null;
      snr_check?: SnrCheckResult | null;
      impulse_blurred?: boolean;
      safety_warnings?: string[];
      sweep_level_warning?: string | null;
      recommended_volume_action?: "turn_up" | "turn_down" | null;
    }>(
      `/api/sessions/${sessionId}/measure/listening-position`,
      {
        method: "POST",
        body: JSON.stringify({
          ...payload,
          crossovers_active: true,
          use_acoustic_timing_ref: true,
        }),
      }
    ),

  solveImpulseTa: (sessionId: string, pass_number: number, include_midbass = true) =>
    apiFetch<{
      pass_number: number;
      delays_ms: Record<string, number>;
      delay_deltas?: Record<string, { before_ms: number; delta_ms: number; after_ms: number }>;
      dsp_card: DspInstructionCard;
      session: TuningSession;
      warnings?: string[];
    }>(`/api/sessions/${sessionId}/solve/impulse-ta`, {
      method: "POST",
      body: JSON.stringify({ pass_number, include_midbass }),
    }),

  submitEarCheck: (sessionId: string, pair_key: string, perception: string) =>
    apiFetch<EarCheckResult>(`/api/sessions/${sessionId}/ear-check`, {
      method: "POST",
      body: JSON.stringify({ pair_key, perception }),
    }),

  listTraces: (sessionId: string) => apiFetch<TraceRecord[]>(`/api/sessions/${sessionId}/traces`),
  getTracePlot: (sessionId: string, traceId: string) =>
    apiFetch<TracePlotData>(`/api/sessions/${sessionId}/traces/${traceId}/plot`),

  getTargets: () => apiFetch<TargetCurveSpec[]>("/api/targets"),
  getPairTargets: (sessionId: string) => apiFetch<PairTargetsResponse>(`/api/sessions/${sessionId}/pair-targets`),
  importTargetCurve: (sessionId: string, filename: string, content: string, name?: string) =>
    apiFetch<{ curve: TargetCurveSpec; session: TuningSession }>(
      `/api/sessions/${sessionId}/target-curve/import`,
      { method: "POST", body: JSON.stringify({ filename, content, name }) }
    ),
  updateTargetCurve: (sessionId: string, target_curve_id: string, max_boost_db: number) =>
    apiFetch<TuningSession>(`/api/sessions/${sessionId}/target-curve`, {
      method: "PATCH",
      body: JSON.stringify({ target_curve_id, max_boost_db }),
    }),
  measureMmm: (
    sessionId: string,
    payload: { channel_id: string; duration_s: number; averages: number; use_mock: boolean }
  ) =>
    apiFetch<{
      trace: TraceRecord;
      measurement_title: string;
      trigger_method: string;
      snr_check?: SnrCheckResult | null;
      wrong_speaker_suspected?: boolean;
      safety_warnings?: string[];
      sweep_level_warning?: string | null;
      recommended_volume_action?: "turn_up" | "turn_down" | null;
      rew_free_manual_rta_required?: boolean;
      rew_free_rta_checklist?: string | null;
    }>(`/api/sessions/${sessionId}/measure/mmm`, { method: "POST", body: JSON.stringify(payload) }),
  resetChannelMmmTraces: (sessionId: string, channelId: string, preservePeq = false) =>
    apiFetch<{ deleted_count: number; channel_id: string; headroom?: SystemHeadroomPlan; session: TuningSession }>(
      `/api/sessions/${sessionId}/channels/${encodeURIComponent(channelId)}/mmm-traces${preservePeq ? "?preserve_peq=true" : ""}`,
      { method: "DELETE" }
    ),
  solveEq: (
    sessionId: string,
    payload: {
      channel_id: string;
      target_curve_id?: string;
      max_boost_db?: number;
      max_bands?: number;
      target_level_offset_db?: number | null;
      cut_only?: boolean;
      rolloff_protection?: boolean;
      protective_hpf_enabled?: boolean;
      protective_hpf_hz?: number | null;
      protective_hpf_slope_db?: number;
      higher_accuracy?: boolean;
      power_averages?: number;
      use_weakest_speaker_leveling?: boolean;
      refine_in_place?: boolean;
      append_refinement?: boolean;
    }
  ) =>
    apiFetch<SolveEqResponse>(`/api/sessions/${sessionId}/solve/eq`, {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  solveAllEq: (
    sessionId: string,
    payload: {
      target_curve_id?: string;
      max_boost_db?: number;
      max_bands?: number;
      target_level_offset_db?: number | null;
      cut_only?: boolean;
      rolloff_protection?: boolean;
      protective_hpf_enabled?: boolean;
      protective_hpf_hz?: number | null;
      protective_hpf_slope_db?: number;
      higher_accuracy?: boolean;
      power_averages?: number;
      use_weakest_speaker_leveling?: boolean;
      refine_in_place?: boolean;
      append_refinement?: boolean;
    }
  ) =>
    apiFetch<SolveAllEqResponse>(`/api/sessions/${sessionId}/solve/eq-all`, {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  applyMirrorDip: (
    sessionId: string,
    payload: { pair_key: string; apply: boolean; undo?: boolean; max_bands?: number }
  ) =>
    apiFetch<MirrorDipResponse>(`/api/sessions/${sessionId}/eq/mirror-dip`, {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  importChannelPeq: (sessionId: string, channelId: string, filename: string, content: string) =>
    apiFetch<TuningSession>(`/api/sessions/${sessionId}/channels/${encodeURIComponent(channelId)}/import-peq`, {
      method: "POST",
      body: JSON.stringify({ filename, content }),
    }),
  clearChannelPeq: (sessionId: string, channelId: string) =>
    apiFetch<TuningSession>(`/api/sessions/${sessionId}/channels/${encodeURIComponent(channelId)}/import-peq`, {
      method: "DELETE",
    }),
  solveUpperCrossovers: (sessionId: string) =>
    apiFetch<{
      analyses: Array<{
        channel_id: string;
        next_up_channel_id: string | null;
        natural_hf_rolloff_db_per_oct: number;
        electrical_lpf_hz: number | null;
        electrical_slope_db: number | null;
        electrical_type: string | null;
        notes: string;
        slopes_look_good?: boolean;
        status_message?: string | null;
        plot?: CrossoverPlotData | null;
      }>;
      dsp_card: DspInstructionCard;
      session: TuningSession;
      warnings?: string[];
    }>(`/api/sessions/${sessionId}/solve/upper-crossovers`, { method: "POST" }),
  measurePhase: (
    sessionId: string,
    payload: {
      channel_id: string;
      start_freq_hz: number;
      end_freq_hz: number;
      level_dbfs: number;
      use_mock: boolean;
    }
  ) =>
    apiFetch<{
      trace: TraceRecord;
      snr_check?: SnrCheckResult | null;
      wrong_speaker_suspected?: boolean;
      safety_warnings?: string[];
      sweep_level_warning?: string | null;
      recommended_volume_action?: "turn_up" | "turn_down" | null;
    }>(`/api/sessions/${sessionId}/measure/phase`, {
      method: "POST",
      body: JSON.stringify({ ...payload, crossovers_active: true }),
    }),
  solvePhase: (sessionId: string) =>
    apiFetch<SolvePhaseResponse>(`/api/sessions/${sessionId}/solve/phase`, { method: "POST" }),
  measureSubAlign: (
    sessionId: string,
    payload: {
      mode: "max_summation" | "inverted_null";
      trial_delay_ms: number;
      trial_inverted: boolean;
      history: SubAlignTrialDto[];
      crossover_hz_override?: number | null;
      use_mock: boolean;
    }
  ) =>
    apiFetch<SubAlignMeasureResponse>(`/api/sessions/${sessionId}/phase/sub-align/measure`, {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  applySubAlign: (sessionId: string, payload: { delay_ms: number; inverted: boolean }) =>
    apiFetch<SubAlignApplyResponse>(`/api/sessions/${sessionId}/phase/sub-align/apply`, {
      method: "POST",
      body: JSON.stringify(payload),
    }),

  getIterationSummary: (sessionId: string) =>
    apiFetch<IterationSummaryResponse>(`/api/sessions/${sessionId}/iteration-summary`),
  compareTraces: (sessionId: string, before_trace_id: string, after_trace_id: string) =>
    apiFetch<CompareTracesResponse>(`/api/sessions/${sessionId}/compare-traces`, {
      method: "POST",
      body: JSON.stringify({ before_trace_id, after_trace_id }),
    }),
  solveApf: (sessionId: string, pair_key?: string) =>
    apiFetch<SolveApfResponse>(`/api/sessions/${sessionId}/solve/apf`, {
      method: "POST",
      body: JSON.stringify({ pair_key: pair_key || null }),
    }),
  verifyFullSystem: (
    sessionId: string,
    payload: { duration_s?: number; averages?: number; use_mock: boolean }
  ) =>
    apiFetch<FullSystemVerifyResponse>(`/api/sessions/${sessionId}/verify/full-system`, {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  getTuningSheet: (sessionId: string) =>
    apiFetch<{ filename: string; content: string }>(`/api/sessions/${sessionId}/export/tuning-sheet`),
  getHeadroom: (sessionId: string) => apiFetch<SystemHeadroomPlan>(`/api/sessions/${sessionId}/headroom`),
  applyHeadroomTrim: (sessionId: string) =>
    apiFetch<{
      applied_trim_db: number;
      headroom: SystemHeadroomPlan;
      dsp_card: DspInstructionCard;
      session: TuningSession;
    }>(`/api/sessions/${sessionId}/headroom/apply-trim`, { method: "POST" }),
  getChannelPeqUrl: (sessionId: string, channelId: string) =>
    `/api/sessions/${sessionId}/export/peq/${encodeURIComponent(channelId)}`,
  getMiniDspBiquadUrl: (sessionId: string, channelId: string, sampleRate = 96000, bank: "peq" | "xo_apf" = "peq") =>
    `/api/sessions/${sessionId}/export/minidsp/${encodeURIComponent(channelId)}?sample_rate=${sampleRate}&bank=${bank}`,
  getHelixRewPeqUrl: (sessionId: string, channelId: string) =>
    `/api/sessions/${sessionId}/export/helix/${encodeURIComponent(channelId)}`,
  getHelixManualSheetUrl: (sessionId: string) => `/api/sessions/${sessionId}/export/helix-sheet`,
  getEqualizerApoUrl: (sessionId: string, channelId: string) =>
    `/api/sessions/${sessionId}/export/equalizer-apo/${encodeURIComponent(channelId)}`,
  getEqualizerApoSessionUrl: (sessionId: string) => `/api/sessions/${sessionId}/export/equalizer-apo`,
  getEqualizerApoText: async (sessionId: string, channelId?: string): Promise<string> => {
    const url = channelId
      ? `/api/sessions/${sessionId}/export/equalizer-apo/${encodeURIComponent(channelId)}`
      : `/api/sessions/${sessionId}/export/equalizer-apo`;
    const resp = await fetch(url);
    if (!resp.ok) {
      throw new Error(`Failed to fetch Equalizer APO config (HTTP ${resp.status})`);
    }
    return resp.text();
  },
  getPeaceText: async (sessionId: string): Promise<string> => {
    const resp = await fetch(`/api/sessions/${sessionId}/export/peace`);
    if (!resp.ok) throw new Error(`Failed to fetch Peace preset (HTTP ${resp.status})`);
    return resp.text();
  },
  getFletcherText: async (sessionId: string): Promise<string> => {
    const resp = await fetch(`/api/sessions/${sessionId}/export/fletcher`);
    if (!resp.ok) throw new Error(`Failed to fetch Fletcher EQ export (HTTP ${resp.status})`);
    return resp.text();
  },
  getGoldhornText: async (sessionId: string): Promise<string> => {
    const resp = await fetch(`/api/sessions/${sessionId}/export/goldhorn`);
    if (!resp.ok) throw new Error(`Failed to fetch Goldhorn sheet (HTTP ${resp.status})`);
    return resp.text();
  },
  getRewSessionText: async (sessionId: string): Promise<string> => {
    const resp = await fetch(`/api/sessions/${sessionId}/export/rew-session`);
    if (!resp.ok) throw new Error(`Failed to fetch combined REW PEQ (HTTP ${resp.status})`);
    return resp.text();
  },
  getGenericCsvText: async (sessionId: string): Promise<string> => {
    const resp = await fetch(`/api/sessions/${sessionId}/export/csv`);
    if (!resp.ok) throw new Error(`Failed to fetch CSV PEQ table (HTTP ${resp.status})`);
    return resp.text();
  },
  getChannelPeqText: async (sessionId: string, channelId: string): Promise<string> => {
    const resp = await fetch(`/api/sessions/${sessionId}/export/peq/${encodeURIComponent(channelId)}`);
    if (!resp.ok) throw new Error(`Failed to fetch REW PEQ (HTTP ${resp.status})`);
    return resp.text();
  },
  getMiniDspBiquadText: async (
    sessionId: string,
    channelId: string,
    sampleRate = 96000,
    bank: "peq" | "xo_apf" = "peq"
  ): Promise<string> => {
    const resp = await fetch(
      `/api/sessions/${sessionId}/export/minidsp/${encodeURIComponent(channelId)}?sample_rate=${sampleRate}&bank=${bank}`
    );
    if (!resp.ok) throw new Error(`Failed to fetch MiniDSP biquads (HTTP ${resp.status})`);
    return resp.text();
  },
  getHelixManualSheetText: async (sessionId: string): Promise<string> => {
    const resp = await fetch(`/api/sessions/${sessionId}/export/helix-sheet`);
    if (!resp.ok) throw new Error(`Failed to fetch Helix sheet (HTTP ${resp.status})`);
    return resp.text();
  },
  getHelixRewPeqText: async (sessionId: string, channelId: string): Promise<string> => {
    const resp = await fetch(`/api/sessions/${sessionId}/export/helix/${encodeURIComponent(channelId)}`);
    if (!resp.ok) throw new Error(`Failed to fetch Helix REW PEQ (HTTP ${resp.status})`);
    return resp.text();
  },
  saveGenericExportToDisk: (
    sessionId: string,
    payload: { filename: string; content: string; prefer_eqapo_dir?: boolean; prefer_fletcher_dir?: boolean }
  ) =>
    apiFetch<{ saved_path: string; bytes_written: number }>(
      `/api/sessions/${sessionId}/export/save-text`,
      {
        method: "POST",
        body: JSON.stringify(payload),
      }
    ),
  saveEqualizerApoToDisk: (
    sessionId: string,
    payload: { channel_id?: string; target_path?: string; filename?: string } = {}
  ) =>
    apiFetch<{ saved_path: string; bytes_written: number; content: string }>(
      `/api/sessions/${sessionId}/export/equalizer-apo/save`,
      {
        method: "POST",
        body: JSON.stringify(payload),
      }
    ),
  getAllPeqZipUrl: (sessionId: string) => `/api/sessions/${sessionId}/export/peq-zip`,
  getSessionBackupUrl: (sessionId: string) => `/api/sessions/${sessionId}/backup`,
  importSessionBackup: (filename: string, content_base64: string) =>
    apiFetch<TuningSession>("/api/sessions/import", {
      method: "POST",
      body: JSON.stringify({ filename, content_base64 }),
    }),
  listPresets: (sessionId: string, starredOnly = false) =>
    apiFetch<PresetSnapshotRecord[]>(`/api/sessions/${sessionId}/presets?starred_only=${starredOnly}`),
  uploadPreset: (
    sessionId: string,
    payload: {
      title?: string;
      step_tag: string;
      filename: string;
      content_base64: string;
      starred?: boolean;
      notes?: string;
    }
  ) =>
    apiFetch<PresetSnapshotRecord>(`/api/sessions/${sessionId}/presets`, {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  updatePreset: (
    sessionId: string,
    snapshotId: string,
    patch: { starred?: boolean; title?: string; notes?: string }
  ) =>
    apiFetch<PresetSnapshotRecord>(`/api/sessions/${sessionId}/presets/${snapshotId}`, {
      method: "PATCH",
      body: JSON.stringify(patch),
    }),
  deletePreset: (sessionId: string, snapshotId: string) =>
    apiFetch<{ deleted: boolean }>(`/api/sessions/${sessionId}/presets/${snapshotId}`, {
      method: "DELETE",
    }),
  getPresetDownloadUrl: (sessionId: string, snapshotId: string) =>
    `/api/sessions/${sessionId}/presets/${snapshotId}/download`,
};

export type ExportSaveTargetHint = "eqapo" | "peace" | "fletcher" | "downloads";

export interface DesktopPyWebViewBridge {
  api?: {
    save_text_file?: (
      defaultFilename: string,
      content: string,
      defaultDir?: string | null,
      targetHint?: ExportSaveTargetHint | string | null
    ) => Promise<{ saved: boolean; cancelled?: boolean; permission_denied?: boolean; path?: string; error?: string }>;
  };
}

export async function saveExportTextFile(
  sessionId: string,
  defaultFilename: string,
  content: string,
  targetHint: ExportSaveTargetHint = "downloads"
): Promise<{ savedPath: string | null; cancelled: boolean }> {
  const pyw = (window as unknown as { pywebview?: DesktopPyWebViewBridge }).pywebview;
  const preferEqapoDir = targetHint === "eqapo" || targetHint === "peace";
  const preferFletcherDir = targetHint === "fletcher";

  if (pyw?.api?.save_text_file) {
    const dlg = await pyw.api.save_text_file(defaultFilename, content, null, targetHint);
    if (dlg.cancelled) {
      return { savedPath: null, cancelled: true };
    }
    if (dlg.permission_denied) {
      throw new Error(
        dlg.error || "Permission denied writing to the selected folder. Choose Downloads or another writable folder."
      );
    }
    if (dlg.saved && dlg.path) {
      return { savedPath: dlg.path, cancelled: false };
    }
    const saved = await api.saveGenericExportToDisk(sessionId, {
      filename: defaultFilename,
      content,
      prefer_eqapo_dir: preferEqapoDir,
      prefer_fletcher_dir: preferFletcherDir,
    });
    return { savedPath: saved.saved_path, cancelled: false };
  }

  try {
    const blob = new Blob([content], { type: "text/plain;charset=utf-8" });
    const objUrl = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = objUrl;
    link.download = defaultFilename;
    link.style.display = "none";
    document.body.appendChild(link);
    link.click();
    link.remove();
    window.setTimeout(() => URL.revokeObjectURL(objUrl), 2000);
    return { savedPath: defaultFilename, cancelled: false };
  } catch {
    const saved = await api.saveGenericExportToDisk(sessionId, {
      filename: defaultFilename,
      content,
      prefer_eqapo_dir: preferEqapoDir,
      prefer_fletcher_dir: preferFletcherDir,
    });
    return { savedPath: saved.saved_path, cancelled: false };
  }
}

export async function exportEqualizerApoFile(
  sessionId: string,
  channelId?: string
): Promise<{ savedPath: string | null; cancelled: boolean; content: string }> {
  const defaultFilename = channelId ? `${channelId}_EQAPO.txt` : "EqualizerAPO_UTT.txt";
  const content = await api.getEqualizerApoText(sessionId, channelId);
  const res = await saveExportTextFile(sessionId, defaultFilename, content, "eqapo");
  return { ...res, content };
}
