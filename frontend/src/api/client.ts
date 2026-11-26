export type DriverType = "tweeter" | "midrange" | "midbass" | "subwoofer" | "full_range";
export type SpeakerSide = "left" | "right" | "center" | "mono";
export type DspMode = "manual" | "helix" | "minidsp";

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
  input_device: string | null;
  output_device: string | null;
  calibration_file: CalibrationFileInfo | null;
  current_step: number;
  completed_steps: number[];
  dirty_steps: number[];
  gain_staging: GainStagingState;
  channels: ChannelConfig[];
  level_checks: LevelCheckResult[];
  ear_checks: EarCheckResult[];
  notes: string;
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
  download_url: string;
  prompt_message: string | null;
}

export interface AudioDeviceInfo {
  index: number;
  name: string;
  max_input_channels: number;
  max_output_channels: number;
  default_samplerate: number;
  is_default_input: boolean;
  is_default_output: boolean;
  is_recommended_mic: boolean;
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
}

export interface DspInstructionCard {
  title: string;
  subtitle: string;
  mode: string;
  warning_banner: string | null;
  rows: DspInstructionRow[];
  copy_text: string;
}

export interface TracePlotData {
  trace_id: string;
  fr?: { frequencies_hz: number[]; magnitude_db: number[] };
  distortion?: { frequencies_hz: number[]; thd_percent: number[] };
  impulse?: { times_ms: number[]; samples: number[]; peak_time_ms: number };
}

async function apiFetch<T>(url: string, init?: RequestInit): Promise<T> {
  const resp = await fetch(url, {
    headers: { "Content-Type": "application/json" },
    ...init,
  });
  if (!resp.ok) {
    let msg = `HTTP ${resp.status}`;
    try {
      const data = await resp.json();
      msg = data.detail || JSON.stringify(data);
    } catch {
      msg = await resp.text();
    }
    throw new Error(msg);
  }
  return (await resp.json()) as T;
}

export const api = {
  getRewStatus: () => apiFetch<RewDetectionStatus>("/api/rew/status"),
  setRewPath: (executable_path: string) =>
    apiFetch<RewDetectionStatus>("/api/rew/path", {
      method: "POST",
      body: JSON.stringify({ executable_path }),
    }),
  launchRew: () => apiFetch<RewDetectionStatus>("/api/rew/launch", { method: "POST" }),

  listSessions: () => apiFetch<TuningSession[]>("/api/sessions"),
  createSession: (name: string, vehicle: string, topology_preset = "2way_front_sub") =>
    apiFetch<TuningSession>("/api/sessions", {
      method: "POST",
      body: JSON.stringify({ name, vehicle, topology_preset }),
    }),
  updateSession: (sessionId: string, patch: Partial<TuningSession>) =>
    apiFetch<TuningSession>(`/api/sessions/${sessionId}`, {
      method: "PATCH",
      body: JSON.stringify(patch),
    }),

  updateGainStaging: (sessionId: string, state: GainStagingState) =>
    apiFetch<TuningSession>(`/api/sessions/${sessionId}/gain-staging`, {
      method: "PATCH",
      body: JSON.stringify(state),
    }),

  getAudioDevices: () =>
    apiFetch<{ inputs: AudioDeviceInfo[]; outputs: AudioDeviceInfo[] }>("/api/audio/devices"),

  uploadCalibration: (sessionId: string, filename: string, content: string) =>
    apiFetch<CalibrationFileInfo>(`/api/sessions/${sessionId}/calibration`, {
      method: "POST",
      body: JSON.stringify({ filename, content }),
    }),

  updateTopology: (
    sessionId: string,
    payload: {
      topology_preset: string;
      dsp_mode: DspMode;
      input_device: string | null;
      output_device: string | null;
    }
  ) =>
    apiFetch<TuningSession>(`/api/sessions/${sessionId}/topology`, {
      method: "PATCH",
      body: JSON.stringify(payload),
    }),

  measureRaw: (
    sessionId: string,
    payload: {
      channel_id: string;
      start_freq_hz: number;
      end_freq_hz: number;
      level_dbfs: number;
      use_mock: boolean;
    }
  ) =>
    apiFetch<{ trace: TraceRecord; measurement_title: string; trigger_method: string; fr_points: number }>(
      `/api/sessions/${sessionId}/measure/raw`,
      { method: "POST", body: JSON.stringify({ ...payload, crossovers_active: false }) }
    ),

  measureNearfield: (
    sessionId: string,
    payload: {
      channel_id: string;
      start_freq_hz: number;
      end_freq_hz: number;
      level_dbfs: number;
      use_mock: boolean;
    }
  ) =>
    apiFetch<{ trace: TraceRecord; measurement_title: string; trigger_method: string }>(
      `/api/sessions/${sessionId}/measure/nearfield`,
      { method: "POST", body: JSON.stringify({ ...payload, crossovers_active: false }) }
    ),

  solveLowerCrossovers: (sessionId: string) =>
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
      }>;
      dsp_card: DspInstructionCard;
      session: TuningSession;
    }>(`/api/sessions/${sessionId}/solve/lower-crossovers`, {
      method: "POST",
      body: JSON.stringify({}),
    }),

  solveRulerTa: (sessionId: string, distances_cm: Record<string, number>) =>
    apiFetch<{ delays_ms: Record<string, number>; dsp_card: DspInstructionCard; session: TuningSession }>(
      `/api/sessions/${sessionId}/ruler-ta`,
      { method: "POST", body: JSON.stringify({ distances_cm }) }
    ),

  startSignal: (signal_type: string, level_dbfs = -20) =>
    apiFetch<{ playing: boolean }>("/api/audio/signal/start", {
      method: "POST",
      body: JSON.stringify({ signal_type, level_dbfs }),
    }),
  stopSignal: () => apiFetch<{ playing: boolean }>("/api/audio/signal/stop", { method: "POST" }),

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
    apiFetch<{ trace: TraceRecord; peak_time_ms: number | null }>(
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

  solveImpulseTa: (sessionId: string, pass_number: number) =>
    apiFetch<{
      pass_number: number;
      delays_ms: Record<string, number>;
      dsp_card: DspInstructionCard;
      session: TuningSession;
    }>(`/api/sessions/${sessionId}/solve/impulse-ta`, {
      method: "POST",
      body: JSON.stringify({ pass_number }),
    }),

  submitEarCheck: (sessionId: string, pair_key: string, perception: string) =>
    apiFetch<EarCheckResult>(`/api/sessions/${sessionId}/ear-check`, {
      method: "POST",
      body: JSON.stringify({ pair_key, perception }),
    }),

  listTraces: (sessionId: string) => apiFetch<TraceRecord[]>(`/api/sessions/${sessionId}/traces`),
  getTracePlot: (sessionId: string, traceId: string) =>
    apiFetch<TracePlotData>(`/api/sessions/${sessionId}/traces/${traceId}/plot`),
};
