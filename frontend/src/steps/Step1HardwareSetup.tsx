import { ChangeEvent, useEffect, useRef, useState } from "react";
import { api, AudioDeviceInfo, DspMode, MicMeterReading, MicSelfTestResult, RewAudioDevicesStatus, RewDetectionStatus, TuningSession } from "../api/client";
import { DetailFlap, InfoTip } from "../components/Disclosure";
import { FirstRunRewBanner } from "../components/FirstRunRewBanner";
import { StepShell } from "../components/StepShell";
import { defaultMaxPeqBandsForSession, MAX_BAND_PRESETS } from "../utils/peqCurves";

function devicesRoughlyMatch(selected?: string | null, rewDev?: string | null): boolean {
  if (!selected || !rewDev) return true;
  if (/^default\s+(input|output)$/i.test(rewDev.trim())) return true;
  const norm = (s: string) =>
    s
      .toLowerCase()
      .replace(/excl:|wasapi:|asio:|\(windows wasapi\)|\(wasapi\)|\(windows directsound\)|\(directsound\)|\(wdm-ks\)|\(mme\)/g, " ")
      .replace(/[^a-z0-9]+/g, " ")
      .split(/\s+/)
      .filter((w) => w && w !== "microphone" && w !== "speakers" && w !== "audio")
      .join(" ");
  const a = norm(selected);
  const b = norm(rewDev);
  if (!a || !b) return true;
  return a === b || a.includes(b) || b.includes(a);
}

interface Props {
  session: TuningSession;
  rewStatus: RewDetectionStatus | null;
  onRewStatusChange: (status: RewDetectionStatus) => void;
  onSessionUpdate: (s: TuningSession) => void;
  onNext: () => void;
  eqOnlyMode?: boolean;
}

export function Step1HardwareSetup({
  session,
  rewStatus,
  onRewStatusChange,
  onSessionUpdate,
  onNext,
  eqOnlyMode = false,
}: Props) {
  const [inputs, setInputs] = useState<AudioDeviceInfo[]>([]);
  const [outputs, setOutputs] = useState<AudioDeviceInfo[]>([]);
  const [rewAudio, setRewAudio] = useState<RewAudioDevicesStatus | null>(null);
  const [micMeter, setMicMeter] = useState<MicMeterReading | null>(null);
  const [testingMic, setTestingMic] = useState(false);
  const [devicesRefreshing, setDevicesRefreshing] = useState(false);
  const [micTestResult, setMicTestResult] = useState<MicSelfTestResult | null>(null);
  const [preset, setPreset] = useState(session.topology_preset);
  const [dspMode, setDspMode] = useState<DspMode>(session.dsp_mode);
  const [maxPeqBands, setMaxPeqBands] = useState<number>(() => defaultMaxPeqBandsForSession(session));
  const [inputDev, setInputDev] = useState(session.input_device || "");
  const [outputDev, setOutputDev] = useState(session.output_device || "");
  const inputDevRef = useRef(inputDev);
  const outputDevRef = useRef(outputDev);
  inputDevRef.current = inputDev;
  outputDevRef.current = outputDev;
  const [baselineEdits, setBaselineEdits] = useState<
    Record<
      string,
      {
        hpf: string;
        hpfSlope: number;
        hpfType: string;
        lpf: string;
        lpfSlope: number;
        lpfType: string;
        delay: string;
        gain: string;
        inverted: boolean;
      }
    >
  >({});
  const [peqUploadCh, setPeqUploadCh] = useState<string>(session.channels[0]?.id || "");
  const [statusMsg, setStatusMsg] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const calInputRef = useRef<HTMLInputElement | null>(null);
  const peqInputRef = useRef<HTMLInputElement | null>(null);
  const syncingRewRef = useRef(false);
  const syncSeqRef = useRef(0);
  const testingMicRef = useRef(false);

  const fetchAudioDevices = async (forceRefresh = false) => {
    if (forceRefresh) setDevicesRefreshing(true);
    try {
      const res = await api.getAudioDevices(forceRefresh);
      setInputs(res.inputs);
      setOutputs(res.outputs);
      const curIn = inputDevRef.current;
      if (res.inputs.length > 0 && (!curIn || !res.inputs.some((d) => d.name === curIn))) {
        const savedInMatch =
          res.saved_input_device && res.inputs.some((d) => d.name === res.saved_input_device)
            ? res.saved_input_device
            : null;
        const fallbackIn =
          savedInMatch || res.inputs.find((d) => d.is_top_recommendation)?.name || res.inputs[0].name;
        setMicMeter(null);
        setInputDev(fallbackIn);
      }
      const curOut = outputDevRef.current;
      if (res.outputs.length > 0 && (!curOut || !res.outputs.some((d) => d.name === curOut))) {
        const savedOutMatch =
          res.saved_output_device && res.outputs.some((d) => d.name === res.saved_output_device)
            ? res.saved_output_device
            : null;
        const fallbackOut =
          savedOutMatch || res.outputs.find((d) => d.is_default_output)?.name || res.outputs[0].name;
        setOutputDev(fallbackOut);
      }
    } catch {
      // ignore transient device refresh failures
    } finally {
      if (forceRefresh) setDevicesRefreshing(false);
    }
  };

  useEffect(() => {
    void fetchAudioDevices(false);
    api
      .getRewStatus()
      .then(onRewStatusChange)
      .catch(() => {});

    const onDeviceChange = () => {
      if (!testingMicRef.current && !syncingRewRef.current) {
        void fetchAudioDevices(true);
      }
    };
    const mediaDevs = typeof navigator !== "undefined" ? navigator.mediaDevices : undefined;
    mediaDevs?.addEventListener?.("devicechange", onDeviceChange);

    const timer = window.setInterval(() => {
      if (
        (typeof document !== "undefined" && document.hidden) ||
        testingMicRef.current ||
        syncingRewRef.current
      ) {
        return;
      }
      void fetchAudioDevices(false);
    }, 3000);

    return () => {
      window.clearInterval(timer);
      mediaDevs?.removeEventListener?.("devicechange", onDeviceChange);
    };
  }, []);

  const handleSyncDevicesToRew = async (inName?: string, outName?: string) => {
    const targetIn = (inName ?? inputDev) || null;
    const targetOut = (outName ?? outputDev) || null;
    if (!rewStatus?.api_reachable || (!targetIn && !targetOut)) return;
    const seq = ++syncSeqRef.current;
    syncingRewRef.current = true;
    try {
      await api.stopMicMeter().catch(() => {});
      const synced = await api.syncRewAudioDevices(targetIn, targetOut);
      if (seq !== syncSeqRef.current) return;
      if (synced.reachable === false) {
        setRewAudio(null);
        api
          .getRewStatus()
          .then(onRewStatusChange)
          .catch(() => {});
      } else {
        setRewAudio(synced);
      }
    } catch {
      // ignore background sync failures; status banner reflects mismatch if any
    } finally {
      if (seq === syncSeqRef.current) {
        syncingRewRef.current = false;
      }
    }
  };

  useEffect(() => {
    if (!rewStatus?.api_reachable) {
      setRewAudio(null);
      return;
    }
    if (inputDev || outputDev) {
      handleSyncDevicesToRew(inputDev, outputDev);
    } else {
      api
        .getRewAudioDevices()
        .then(setRewAudio)
        .catch(() => {});
    }
  }, [rewStatus?.api_reachable, inputDev, outputDev]);

  useEffect(() => {
    setMicTestResult(null);
  }, [inputDev, outputDev]);

  const handleRunMicSelfTest = async () => {
    if (testingMicRef.current) return;
    testingMicRef.current = true;
    setTestingMic(true);
    setMicTestResult(null);
    setErr(null);
    try {
      await api.stopMicMeter().catch(() => {});
      const res = await api.runMicSelfTest({
        input_device: inputDev || null,
        output_device: outputDev || null,
      });
      setMicTestResult(res);
    } catch (ex) {
      setErr(ex instanceof Error ? ex.message : String(ex));
    } finally {
      testingMicRef.current = false;
      setTestingMic(false);
    }
  };

  useEffect(() => {
    let cancelled = false;
    let inFlight = false;
    const poll = async () => {
      if (
        cancelled ||
        inFlight ||
        syncingRewRef.current ||
        testingMicRef.current ||
        (typeof document !== "undefined" && document.hidden)
      ) {
        return;
      }
      inFlight = true;
      try {
        const res = await api.getMicMeter(inputDev || null);
        if (!cancelled) setMicMeter(res);
      } catch {
        // ignore transient meter poll errors
      } finally {
        inFlight = false;
      }
    };
    void poll();
    const timer = window.setInterval(poll, 150);
    return () => {
      cancelled = true;
      window.clearInterval(timer);
      api.stopMicMeter().catch(() => {});
    };
  }, [inputDev]);

  useEffect(() => {
    setPreset(session.topology_preset);
    setDspMode(session.dsp_mode);
    setMaxPeqBands(defaultMaxPeqBandsForSession(session));
    if (session.input_device) setInputDev(session.input_device);
    if (session.output_device) setOutputDev(session.output_device);
  }, [session.session_id]);

  useEffect(() => {
    const init: Record<
      string,
      {
        hpf: string;
        hpfSlope: number;
        hpfType: string;
        lpf: string;
        lpfSlope: number;
        lpfType: string;
        delay: string;
        gain: string;
        inverted: boolean;
      }
    > = {};
    for (const ch of session.channels) {
      init[ch.id] = {
        hpf: ch.dsp_state.hpf_hz != null ? String(ch.dsp_state.hpf_hz) : "",
        hpfSlope: ch.dsp_state.hpf_hz != null ? (ch.dsp_state.hpf_slope_db ?? 24) : (ch.dsp_state.hpf_slope_db ?? 0),
        hpfType: ch.dsp_state.hpf_type || "Linkwitz-Riley",
        lpf: ch.dsp_state.lpf_hz != null ? String(ch.dsp_state.lpf_hz) : "",
        lpfSlope: ch.dsp_state.lpf_hz != null ? (ch.dsp_state.lpf_slope_db ?? 24) : (ch.dsp_state.lpf_slope_db ?? 0),
        lpfType: ch.dsp_state.lpf_type || "Linkwitz-Riley",
        delay: ch.dsp_state.delay_ms.toFixed(2),
        gain: ch.dsp_state.gain_db.toFixed(1),
        inverted: ch.dsp_state.inverted,
      };
    }
    setBaselineEdits(init);
    if (!peqUploadCh && session.channels.length > 0) setPeqUploadCh(session.channels[0].id);
  }, [session.session_id, session.channels]);

  const topRecInput = inputs.find((d) => d.is_top_recommendation) || inputs[0];
  const selectedInputObj = inputs.find((d) => d.name === inputDev) || topRecInput;

  const handleCalUpload = async (e: ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    if (!file) return;
    setErr(null);
    try {
      const content = await file.text();
      const info = await api.uploadCalibration(session.session_id, file.name, content);
      onSessionUpdate({ ...session, calibration_file: info });
      setStatusMsg(
        `Loaded ${info.filename} (${info.point_count} pts) — ${
          info.rew_cal_status === "loaded_in_rew"
            ? "Synced in REW"
            : info.rew_cal_status === "not_loaded_in_rew"
            ? "Applied in software"
            : "Confirm status below"
        }.`
      );
    } catch (ex) {
      setErr(ex instanceof Error ? ex.message : String(ex));
    }
  };

  const handleConfirmRewCal = async (alreadyInRew: boolean) => {
    setErr(null);
    try {
      const updatedCal = await api.setCalibrationRewStatus(session.session_id, alreadyInRew);
      onSessionUpdate({ ...session, calibration_file: updatedCal });
      setStatusMsg(
        alreadyInRew
          ? "Confirmed: .cal loaded inside REW (software double-correction disabled)."
          : "Confirmed: REW has no .cal active — calibration will be applied once in UTT."
      );
    } catch (ex) {
      setErr(ex instanceof Error ? ex.message : String(ex));
    }
  };

  const handleSaveBaseline = async () => {
    setErr(null);
    try {
      const payload = session.channels.map((ch) => {
        const ed = baselineEdits[ch.id];
        const hpfSlope = ed ? Number(ed.hpfSlope) : 0;
        const lpfSlope = ed ? Number(ed.lpfSlope) : 0;
        return {
          channel_id: ch.id,
          hpf_hz: hpfSlope === 0 ? null : ed?.hpf.trim() ? Number(ed.hpf) : null,
          hpf_slope_db: hpfSlope,
          hpf_type: hpfSlope === 0 ? null : ed?.hpfType || "Linkwitz-Riley",
          lpf_hz: lpfSlope === 0 ? null : ed?.lpf.trim() ? Number(ed.lpf) : null,
          lpf_slope_db: lpfSlope,
          lpf_type: lpfSlope === 0 ? null : ed?.lpfType || "Linkwitz-Riley",
          delay_ms: ed?.delay.trim() ? Number(ed.delay) : 0,
          gain_db: ed?.gain.trim() ? Number(ed.gain) : 0,
          inverted: Boolean(ed?.inverted),
        };
      });
      const updated = await api.saveBaselineDsp(session.session_id, payload, true);
      onSessionUpdate(updated);
      setStatusMsg("Existing DSP baseline saved — TA, Phase, and Crossover checks will build cleanly from these settings.");
    } catch (ex) {
      setErr(ex instanceof Error ? ex.message : String(ex));
    }
  };

  const handleImportPeq = async (e: ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    if (!file || !peqUploadCh) return;
    setErr(null);
    try {
      const content = await file.text();
      const updated = await api.importChannelPeq(session.session_id, peqUploadCh, file.name, content);
      onSessionUpdate(updated);
      setStatusMsg(`Imported current PEQ filters for ${peqUploadCh}.`);
    } catch (ex) {
      setErr(ex instanceof Error ? ex.message : String(ex));
    } finally {
      if (peqInputRef.current) peqInputRef.current.value = "";
    }
  };

  const handleSave = async (advance: boolean) => {
    setErr(null);
    try {
      const updated = eqOnlyMode
        ? await api.updateTopology(session.session_id, {
            topology_preset: session.topology_preset,
            dsp_mode: session.dsp_mode,
            input_device: inputDev || null,
            output_device: outputDev || null,
            max_peq_bands_per_channel: maxPeqBands,
            channels: session.channels,
          })
        : await api.updateTopology(session.session_id, {
            topology_preset: preset,
            dsp_mode: dspMode,
            input_device: inputDev || null,
            output_device: outputDev || null,
            max_peq_bands_per_channel: maxPeqBands,
          });
      onSessionUpdate(updated);
      if (rewStatus?.api_reachable) {
        api.getRewAudioDevices().then(setRewAudio).catch(() => {});
      }
      if (advance) {
        api.stopMicMeter().catch(() => {});
        onNext();
      }
    } catch (ex) {
      setErr(ex instanceof Error ? ex.message : String(ex));
    }
  };

  return (
    <StepShell
      step={eqOnlyMode ? 0 : 1}
      title={eqOnlyMode ? "EQ Only · Step 0: Hardware & REW Setup" : "Setup: REW, Mic & Topology"}
      subtitle={
        eqOnlyMode
          ? "Connect REW, select your measurement mic & output interface, run Test Mic, and load your .cal file."
          : "Connect REW, select your Recommended WASAPI mic input + serial .cal file, and set speaker topology."
      }
      stepTitle="Hardware & REW Setup"
      tags={[
        {
          label: rewStatus?.api_reachable ? "REW Ready" : "REW Check",
          tone: rewStatus?.api_reachable ? "ok" : "warn",
          tooltip: "Shows whether Room EQ Wizard's local API server is running and reachable.",
        },
        {
          label: selectedInputObj?.is_top_recommendation ? "WASAPI Mic Recommended" : "Check Mic Driver",
          tone: selectedInputObj?.is_top_recommendation ? "ok" : "muted",
          tooltip: "Windows lists each USB mic multiple times; choose WASAPI Exclusive to bypass Windows audio processing.",
        },
        {
          label: eqOnlyMode
            ? `EQ Only · ${session.eq_only_submode === "iterate" ? "Iterate" : "Fresh"}`
            : session.tuning_mode === "iterate"
            ? "Iterate Mode"
            : "Fresh Tune",
          tone: "info",
          tooltip: "Click the mode badge in the top-left brand header anytime to switch modes.",
        },
      ]}
      guideContent={
        <ol style={{ margin: 0, paddingLeft: "1.2rem", display: "grid", gap: "0.28rem", fontSize: "0.84rem" }}>
          <li>
            <strong>Connect REW:</strong> Ensure Room EQ Wizard v5.40+ is installed and running (click Auto-Detect /
            Download below if missing).
          </li>
          <li>
            <strong>Select WASAPI Mic Input:</strong> Pick the <strong>★ [Recommended WASAPI]</strong> device for your
            measurement microphone (such as UMIK-1 or Dayton UMM-6) to bypass Windows sound mixer effects.
          </li>
          <li>
            <strong>Load Your 90° Calibration File:</strong> Download your serial-specific <code>.cal</code> /{" "}
            <code>.txt</code> file from your mic manufacturer&apos;s site and load it here (confirming whether REW
            already has it loaded so it is applied only once).
          </li>
        </ol>
      }
    >
      <FirstRunRewBanner status={rewStatus} onStatusChange={onRewStatusChange} />

      {rewAudio?.reachable && (() => {
        const hasMismatch =
          !devicesRoughlyMatch(inputDev, rewAudio.input_device) ||
          !devicesRoughlyMatch(outputDev, rewAudio.output_device) ||
          Boolean(rewAudio.sync_warnings?.length);
        return (
          <div
            className={`banner ${hasMismatch ? "warn" : "info"}`}
            style={{ flexDirection: "column", alignItems: "stretch", gap: "0.3rem" }}
          >
            <div className="row" style={{ justifyContent: "space-between", flexWrap: "wrap", gap: "0.4rem" }}>
              <strong>
                REW Active Audio Devices ({rewAudio.driver || "Java/WASAPI"})
              </strong>
              <div className="row" style={{ gap: "0.45rem", flexWrap: "wrap" }}>
                <span className="mono" style={{ fontSize: "0.78rem" }}>
                  In: {rewAudio.input_device || "Unspecified"} · Out: {rewAudio.output_device || "Unspecified"}
                </span>
              </div>
            </div>
            {rewAudio.live_input_dead && rewAudio.live_input_warning && (
              <div style={{ fontSize: "0.82rem" }}>
                <strong>Dead / Silent Mic Input:</strong> {rewAudio.live_input_warning}
              </div>
            )}
            {hasMismatch && (
              <div style={{ fontSize: "0.82rem" }}>
                <strong>REW Could Not Auto-Switch Device:</strong> UTT selection (<code>{inputDev || "Default"}</code> /{" "}
                <code>{outputDev || "Default"}</code>) still differs from REW&apos;s active device
                {rewAudio.sync_warnings?.length ? ` (${rewAudio.sync_warnings.join(" ")})` : ""}. Set it once in REW{" "}
                <em>Preferences → Soundcard</em> if your audio driver locks device switching.
              </div>
            )}
          </div>
        );
      })()}

      {!eqOnlyMode && (
        <div className="banner info" style={{ flexDirection: "column", alignItems: "stretch", gap: "0.3rem" }}>
          <div className="row" style={{ justifyContent: "space-between", flexWrap: "wrap", gap: "0.4rem" }}>
            <strong style={{ color: "var(--text-heading)" }}>Cabin &amp; Power Prep (Before Measuring)</strong>
            <span className="badge info">Engine OFF / ACC</span>
          </div>
          <div style={{ fontSize: "0.82rem", color: "#cfd6e2" }}>
            • <strong>Turn AC / HVAC fans completely OFF</strong> and roll all windows up for a quiet noise floor.
            <br />• Use <strong>Engine OFF / Accessory (ACC) mode</strong> for the cleanest low-end cabin baseline —{" "}
            <strong>Battery Warning:</strong> do not stay in ACC longer than ~20 minutes without a battery charger/tender
            (or run the engine for a few minutes between tuning steps).
          </div>
        </div>
      )}

      <div className="grid-2">
        {!eqOnlyMode && (
          <label className="field">
            Speaker Topology Preset
            <select value={preset} onChange={(e) => setPreset(e.target.value)}>
              <option value="2way_front_sub">2-Way Active Front + Subwoofer (5 ch)</option>
              <option value="3way_front_sub">3-Way Active Front + Subwoofer (7 ch)</option>
              <option value="2way_front">2-Way Active Front Only (4 ch)</option>
            </select>
          </label>
        )}

        <div className="field" style={{ minWidth: 0 }}>
          <div className="row" style={{ justifyContent: "space-between", gap: "0.35rem" }}>
            <span>Microphone / Input Device</span>
            <div className="row" style={{ gap: "0.35rem" }}>
              <button
                type="button"
                className="btn sm"
                disabled={devicesRefreshing}
                onClick={() => fetchAudioDevices(true)}
                title="Re-scan plugged-in USB mics and audio interfaces"
              >
                {devicesRefreshing ? "Refreshing..." : "Refresh"}
              </button>
              {selectedInputObj?.is_top_recommendation && <span className="badge ok">Recommended</span>}
              {!selectedInputObj?.is_top_recommendation && topRecInput?.is_top_recommendation && (
                <button
                  type="button"
                  className="btn sm"
                  onClick={() => {
                    setMicMeter(null);
                    setInputDev(topRecInput.name);
                    void api.saveAudioDevicePreferences(topRecInput.name, outputDev || null).catch(() => {});
                  }}
                >
                  Use Recommended ({topRecInput.recognized_device_type || "WASAPI"})
                </button>
              )}
            </div>
          </div>
          <div className="row" style={{ gap: "0.55rem", alignItems: "flex-start" }}>
            <select
              value={inputDev}
              onChange={(e) => {
                const nextIn = e.target.value;
                setMicMeter(null);
                setInputDev(nextIn);
                void api.saveAudioDevicePreferences(nextIn || null, outputDev || null).catch(() => {});
              }}
              style={{ flex: "1 1 0%", minWidth: 0, textOverflow: "ellipsis" }}
            >
              {inputs.length === 0 && <option value="">Default System Input</option>}
              {inputs.map((d) => (
                <option key={d.index} value={d.name}>
                  {d.is_top_recommendation
                    ? `★ [Recommended${d.driver_tier === 0 ? " WASAPI" : ""}] `
                    : d.is_recommended_mic
                    ? "● "
                    : ""}
                  {d.name}
                  {d.hostapi ? ` (${d.hostapi})` : ""}
                </option>
              ))}
            </select>
            {(() => {
              const peak = micMeter?.active ? micMeter.peak_dbfs : null;
              const fillPct =
                peak != null && Number.isFinite(peak) ? Math.max(0, Math.min(100, ((peak + 80) / 80) * 100)) : 0;
              const barColor =
                peak == null
                  ? "var(--border)"
                  : peak > -2
                  ? "#ff4d6d"
                  : peak > -12
                  ? "#e5a93b"
                  : "#4ade80";
              return (
                <div
                  style={{
                    flex: "0 0 148px",
                    display: "flex",
                    flexDirection: "column",
                    gap: "0.3rem",
                  }}
                >
                  <div
                    title="Live mic input meter (-80 to 0 dBFS) — clap or speak to test"
                    aria-label="Live microphone level meter"
                    style={{
                      display: "flex",
                      flexDirection: "column",
                      gap: "0.18rem",
                      padding: "0.28rem 0.45rem",
                      borderRadius: "6px",
                      border: "1px solid var(--border)",
                      background: "var(--bg-input)",
                    }}
                  >
                    <div
                      style={{
                        display: "flex",
                        justifyContent: "space-between",
                        alignItems: "center",
                        fontSize: "0.68rem",
                        color: "var(--text-muted)",
                        lineHeight: 1.1,
                      }}
                    >
                      <span>Mic Level</span>
                      <span className="mono" style={{ color: peak != null ? "var(--text)" : "var(--text-muted)" }}>
                        {peak != null ? `${peak.toFixed(1)} dBFS` : micMeter?.active === false ? "Paused" : "—"}
                      </span>
                    </div>
                    <div
                      style={{
                        width: "100%",
                        height: "6px",
                        borderRadius: "999px",
                        background: "rgba(255, 255, 255, 0.08)",
                        overflow: "hidden",
                      }}
                    >
                      <div
                        style={{
                          width: `${fillPct.toFixed(1)}%`,
                          height: "100%",
                          background: barColor,
                          transition: "width 80ms linear, background-color 120ms ease",
                        }}
                      />
                    </div>
                  </div>
                  <button
                    type="button"
                    className="btn sm"
                    disabled={testingMic}
                    onClick={handleRunMicSelfTest}
                    title="Plays brief 1 kHz tone + pink noise (~4s) to check if Windows Audio Enhancements / Noise Suppression cancels pink noise"
                    style={{ width: "100%", justifyContent: "center" }}
                  >
                    {testingMic ? "Testing Mic (4s)..." : "Test Mic (4s)"}
                  </button>
                </div>
              );
            })()}
          </div>
          {micTestResult && (
            <div
              className={`banner ${micTestResult.status === "ok" ? "info" : "warn"}`}
              style={{
                flexDirection: "column",
                alignItems: "stretch",
                gap: "0.2rem",
                marginTop: "0.35rem",
                fontSize: "0.78rem",
                padding: "0.42rem 0.6rem",
              }}
            >
              <div>
                <strong>
                  {micTestResult.status === "ok"
                    ? "Mic & Pink Noise Check Passed:"
                    : micTestResult.status === "aec_suspected"
                    ? "Windows Noise Cancellation Detected:"
                    : micTestResult.status === "dead_mic"
                    ? "Mic Silent:"
                    : micTestResult.status === "low_signal"
                    ? "No Speaker/Mic Signal Detected:"
                    : "Mic Self-Test:"}
                </strong>{" "}
                {micTestResult.summary}
              </div>
              {micTestResult.recommendation && (
                <div className="muted" style={{ fontSize: "0.75rem" }}>
                  {micTestResult.recommendation}
                </div>
              )}
            </div>
          )}
          {selectedInputObj?.recommendation_reason && (
            <div className="muted" style={{ fontSize: "0.76rem", marginTop: "0.2rem" }}>
              {selectedInputObj.recommendation_reason}
            </div>
          )}
        </div>

        <label className="field">
          Audio Output Interface
          <select
            value={outputDev}
            onChange={(e) => {
              const nextOut = e.target.value;
              setOutputDev(nextOut);
              void api.saveAudioDevicePreferences(inputDev || null, nextOut || null).catch(() => {});
            }}
          >
            {outputs.length === 0 && <option value="">Default System Output</option>}
            {outputs.map((d) => (
              <option key={d.index} value={d.name}>
                {d.is_default_output ? "[Default] " : ""}
                {d.name}
              </option>
            ))}
          </select>
        </label>

        <div className="field">
          <span className="row" style={{ gap: "0.35rem" }}>
            <span>Mic Calibration File (.cal / .txt)</span>
            <InfoTip
              label="Load mic calibration"
              text="Load your 90-degree serial-specific .cal file, then confirm below if REW already loads it so calibration is never applied twice."
            />
          </span>
          <div className="row" style={{ gap: "0.45rem" }}>
            <input
              ref={calInputRef}
              type="file"
              accept=".cal,.txt"
              style={{ display: "none" }}
              onChange={handleCalUpload}
            />
            <button type="button" className="btn" onClick={() => calInputRef.current?.click()}>
              {session.calibration_file ? "Replace .cal" : "Load .cal File"}
            </button>
            {session.calibration_file && (
              <span className="badge ok">
                {session.calibration_file.filename} ({session.calibration_file.point_count} pts)
              </span>
            )}
            {session.calibration_file?.rew_cal_status === "loaded_in_rew" && (
              <span className="badge ok">REW Active</span>
            )}
            {session.calibration_file?.rew_cal_status === "not_loaded_in_rew" && (
              <span className="badge info">Software Cal</span>
            )}
            {session.calibration_file?.cal_orientation === "90deg" && (
              <span className="badge ok">90° cal loaded — point mic straight UP at the ceiling.</span>
            )}
            {session.calibration_file?.cal_orientation === "0deg" && (
              <span className="badge info">0° cal loaded — point mic straight FORWARD toward the windshield/center.</span>
            )}
          </div>
          <div className="muted" style={{ fontSize: "0.76rem", marginTop: "0.2rem" }}>
            Download your serial-specific <code>.cal</code> / <code>.txt</code> file from your mic manufacturer&apos;s
            website using the serial number printed on the mic.
          </div>
        </div>

        <div className="field">
          <span className="row" style={{ gap: "0.35rem" }}>
            <span>Max PEQ Bands / Channel</span>
            <InfoTip
              label="PEQ band budget"
              text="Limit filters to match your DSP processor (e.g. 10 for MiniDSP, 15 for Helix/Equalizer APO, or 5–8 for simple EQs)."
            />
          </span>
          <div className="row" style={{ gap: "0.3rem", flexWrap: "wrap" }}>
            {MAX_BAND_PRESETS.map((p) => (
              <button
                key={p.value}
                type="button"
                className={`btn sm ${maxPeqBands === p.value ? "primary" : ""}`}
                onClick={() => setMaxPeqBands(p.value)}
              >
                {p.label}
              </button>
            ))}
          </div>
        </div>
      </div>

      {session.calibration_file?.rew_cal_status === "unknown" && (
        <div className="banner warn">
          <div>
            <strong>Calibration Guardrail:</strong> Is <code>{session.calibration_file.filename}</code> already loaded
            in REW?
          </div>
          <div className="row" style={{ gap: "0.45rem" }}>
            <button
              className={`btn sm ${session.calibration_file.user_confirmed_loaded_in_rew === true ? "primary" : ""}`}
              onClick={() => handleConfirmRewCal(true)}
            >
              Yes, In REW
            </button>
            <button
              className={`btn sm ${session.calibration_file.user_confirmed_loaded_in_rew === false ? "primary" : ""}`}
              onClick={() => handleConfirmRewCal(false)}
            >
              No, Apply Here
            </button>
          </div>
        </div>
      )}

      {!eqOnlyMode && session.tuning_mode === "iterate" && (
        <DetailFlap
          summary="Existing DSP Baseline (Required for Accurate Iterate Deltas)"
          badge={`${Object.keys(session.imported_peq_by_channel || {}).length} PEQ imported`}
          defaultOpen
        >
          <div style={{ display: "flex", flexDirection: "column", gap: "0.55rem" }}>
            <div className="muted" style={{ fontSize: "0.8rem" }}>
              Enter the current HPF, LPF, Delay, Gain, and Polarity from your DSP software so UTT calculates deltas
              and skips crossovers whose slopes already measure well.
            </div>
            {session.channels.map((ch) => {
              const ed = baselineEdits[ch.id] || {
                hpf: "",
                hpfSlope: 0,
                hpfType: "Linkwitz-Riley",
                lpf: "",
                lpfSlope: 0,
                lpfType: "Linkwitz-Riley",
                delay: "0.00",
                gain: "0.0",
                inverted: false,
              };
              const peqCount = session.imported_peq_by_channel?.[ch.id]?.length || 0;
              return (
                <div key={ch.id} className="ch-row" style={{ flexWrap: "wrap", gap: "0.45rem" }}>
                  <div className="row" style={{ gap: "0.4rem", minWidth: "145px" }}>
                    <strong>{ch.label}</strong>
                    {peqCount > 0 && <span className="badge info">{peqCount} PEQ</span>}
                  </div>
                  <div className="row" style={{ gap: "0.45rem", flexWrap: "wrap" }}>
                    <label className="row" style={{ gap: "0.2rem", fontSize: "0.75rem", color: "var(--text-muted)" }}>
                      HPF
                      <input
                        type="number"
                        placeholder="Bypass"
                        disabled={ed.hpfSlope === 0}
                        aria-label={`${ch.label} Current HPF Hz`}
                        value={ed.hpfSlope === 0 ? "" : ed.hpf}
                        onChange={(e) =>
                          setBaselineEdits({ ...baselineEdits, [ch.id]: { ...ed, hpf: e.target.value } })
                        }
                        style={{ width: "68px" }}
                      />
                      <select
                        aria-label={`${ch.label} HPF Slope`}
                        value={ed.hpfSlope}
                        onChange={(e) =>
                          setBaselineEdits({
                            ...baselineEdits,
                            [ch.id]: { ...ed, hpfSlope: Number(e.target.value) },
                          })
                        }
                        style={{ width: "84px" }}
                      >
                        <option value={0}>Bypass</option>
                        <option value={6}>6 dB/oct</option>
                        <option value={12}>12 dB/oct</option>
                        <option value={18}>18 dB/oct</option>
                        <option value={24}>24 dB/oct</option>
                        <option value={36}>36 dB/oct</option>
                        <option value={48}>48 dB/oct</option>
                      </select>
                      {ed.hpfSlope > 0 && (
                        <select
                          aria-label={`${ch.label} HPF Type`}
                          value={ed.hpfType}
                          onChange={(e) =>
                            setBaselineEdits({ ...baselineEdits, [ch.id]: { ...ed, hpfType: e.target.value } })
                          }
                          style={{ width: "64px" }}
                        >
                          <option value="Linkwitz-Riley">LR</option>
                          <option value="Butterworth">BW</option>
                        </select>
                      )}
                    </label>
                    <label className="row" style={{ gap: "0.2rem", fontSize: "0.75rem", color: "var(--text-muted)" }}>
                      LPF
                      <input
                        type="number"
                        placeholder="Bypass"
                        disabled={ed.lpfSlope === 0}
                        aria-label={`${ch.label} Current LPF Hz`}
                        value={ed.lpfSlope === 0 ? "" : ed.lpf}
                        onChange={(e) =>
                          setBaselineEdits({ ...baselineEdits, [ch.id]: { ...ed, lpf: e.target.value } })
                        }
                        style={{ width: "68px" }}
                      />
                      <select
                        aria-label={`${ch.label} LPF Slope`}
                        value={ed.lpfSlope}
                        onChange={(e) =>
                          setBaselineEdits({
                            ...baselineEdits,
                            [ch.id]: { ...ed, lpfSlope: Number(e.target.value) },
                          })
                        }
                        style={{ width: "84px" }}
                      >
                        <option value={0}>Bypass</option>
                        <option value={6}>6 dB/oct</option>
                        <option value={12}>12 dB/oct</option>
                        <option value={18}>18 dB/oct</option>
                        <option value={24}>24 dB/oct</option>
                        <option value={36}>36 dB/oct</option>
                        <option value={48}>48 dB/oct</option>
                      </select>
                      {ed.lpfSlope > 0 && (
                        <select
                          aria-label={`${ch.label} LPF Type`}
                          value={ed.lpfType}
                          onChange={(e) =>
                            setBaselineEdits({ ...baselineEdits, [ch.id]: { ...ed, lpfType: e.target.value } })
                          }
                          style={{ width: "64px" }}
                        >
                          <option value="Linkwitz-Riley">LR</option>
                          <option value="Butterworth">BW</option>
                        </select>
                      )}
                    </label>
                    <label className="row" style={{ gap: "0.2rem", fontSize: "0.75rem", color: "var(--text-muted)" }}>
                      ms
                      <input
                        type="number"
                        step="0.02"
                        value={ed.delay}
                        onChange={(e) =>
                          setBaselineEdits({ ...baselineEdits, [ch.id]: { ...ed, delay: e.target.value } })
                        }
                        style={{ width: "68px" }}
                      />
                    </label>
                    <label className="row" style={{ gap: "0.2rem", fontSize: "0.75rem", color: "var(--text-muted)" }}>
                      dB
                      <input
                        type="number"
                        step="0.5"
                        value={ed.gain}
                        onChange={(e) =>
                          setBaselineEdits({ ...baselineEdits, [ch.id]: { ...ed, gain: e.target.value } })
                        }
                        style={{ width: "64px" }}
                      />
                    </label>
                    <label className="row" style={{ gap: "0.2rem", fontSize: "0.75rem" }}>
                      <input
                        type="checkbox"
                        checked={ed.inverted}
                        onChange={(e) =>
                          setBaselineEdits({ ...baselineEdits, [ch.id]: { ...ed, inverted: e.target.checked } })
                        }
                      />
                      Inv
                    </label>
                  </div>
                </div>
              );
            })}

            <div className="row" style={{ justifyContent: "space-between", gap: "0.5rem", marginTop: "0.25rem" }}>
              <div className="row" style={{ gap: "0.4rem" }}>
                <select
                  aria-label="Channel for existing PEQ upload"
                  value={peqUploadCh}
                  onChange={(e) => setPeqUploadCh(e.target.value)}
                >
                  {session.channels.map((ch) => (
                    <option key={ch.id} value={ch.id}>
                      {ch.label}
                    </option>
                  ))}
                </select>
                <input
                  ref={peqInputRef}
                  type="file"
                  accept=".txt"
                  style={{ display: "none" }}
                  onChange={handleImportPeq}
                />
                <button type="button" className="btn sm" onClick={() => peqInputRef.current?.click()}>
                  Optional: Import Current REW PEQ (.txt)
                </button>
              </div>

              <button type="button" className="btn primary sm" onClick={handleSaveBaseline}>
                Save Existing DSP Baseline
              </button>
            </div>
          </div>
        </DetailFlap>
      )}

      {!eqOnlyMode && preset !== session.topology_preset && session.completed_steps.some((s) => s >= 2) && (
        <div className="banner warn">
          Switching topology resets existing channel crossovers, delays, and calibration assignments.
        </div>
      )}

      {statusMsg && <div className="status-line">{statusMsg}</div>}
      {err && <div className="banner danger">{err}</div>}

      {!eqOnlyMode && (
        <DetailFlap summary="Advanced DSP Target" badge={dspMode.toUpperCase()}>
          <label className="field">
            DSP Workflow Mode
            <select value={dspMode} onChange={(e) => setDspMode(e.target.value as DspMode)}>
              <option value="manual">Manual / Standard DSP (Full Export Support in Step 10)</option>
              <option value="helix">Helix DSP PC-Tool Pack (REW PEQ .txt + Setup Sheet)</option>
              <option value="minidsp">MiniDSP Biquad Preset Export</option>
            </select>
          </label>
        </DetailFlap>
      )}

      <div className="step-footer">
        <button className="btn" onClick={() => handleSave(false)}>
          Save Setup
        </button>
        <button className="btn primary" onClick={() => handleSave(true)}>
          Save &amp; Continue →
        </button>
      </div>
    </StepShell>
  );
}
