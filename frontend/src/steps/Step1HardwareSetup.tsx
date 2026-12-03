import { ChangeEvent, useEffect, useRef, useState } from "react";
import { api, AudioDeviceInfo, DspMode, RewAudioDevicesStatus, RewDetectionStatus, TuningSession } from "../api/client";
import { DetailFlap, InfoTip } from "../components/Disclosure";
import { FirstRunRewBanner } from "../components/FirstRunRewBanner";
import { StepShell } from "../components/StepShell";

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
}

export function Step1HardwareSetup({
  session,
  rewStatus,
  onRewStatusChange,
  onSessionUpdate,
  onNext,
}: Props) {
  const [inputs, setInputs] = useState<AudioDeviceInfo[]>([]);
  const [outputs, setOutputs] = useState<AudioDeviceInfo[]>([]);
  const [rewAudio, setRewAudio] = useState<RewAudioDevicesStatus | null>(null);
  const [preset, setPreset] = useState(session.topology_preset);
  const [dspMode, setDspMode] = useState<DspMode>(session.dsp_mode);
  const [inputDev, setInputDev] = useState(session.input_device || "");
  const [outputDev, setOutputDev] = useState(session.output_device || "");
  const [baselineEdits, setBaselineEdits] = useState<
    Record<string, { hpf: string; lpf: string; delay: string; gain: string; inverted: boolean }>
  >({});
  const [peqUploadCh, setPeqUploadCh] = useState<string>(session.channels[0]?.id || "");
  const [statusMsg, setStatusMsg] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const calInputRef = useRef<HTMLInputElement | null>(null);
  const peqInputRef = useRef<HTMLInputElement | null>(null);

  useEffect(() => {
    api
      .getAudioDevices()
      .then((res) => {
        setInputs(res.inputs);
        setOutputs(res.outputs);
        if (!inputDev && res.inputs.length > 0) setInputDev(res.inputs[0].name);
        if (!outputDev && res.outputs.length > 0) setOutputDev(res.outputs[0].name);
      })
      .catch(() => {});
  }, []);

  useEffect(() => {
    if (!rewStatus?.api_reachable) {
      setRewAudio(null);
      return;
    }
    api
      .getRewAudioDevices()
      .then(setRewAudio)
      .catch(() => {});
  }, [rewStatus?.api_reachable]);

  useEffect(() => {
    const init: Record<string, { hpf: string; lpf: string; delay: string; gain: string; inverted: boolean }> = {};
    for (const ch of session.channels) {
      init[ch.id] = {
        hpf: ch.dsp_state.hpf_hz != null ? String(ch.dsp_state.hpf_hz) : "",
        lpf: ch.dsp_state.lpf_hz != null ? String(ch.dsp_state.lpf_hz) : "",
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
        return {
          channel_id: ch.id,
          hpf_hz: ed?.hpf.trim() ? Number(ed.hpf) : null,
          lpf_hz: ed?.lpf.trim() ? Number(ed.lpf) : null,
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
      const updated = await api.updateTopology(session.session_id, {
        topology_preset: preset,
        dsp_mode: dspMode,
        input_device: inputDev || null,
        output_device: outputDev || null,
      });
      onSessionUpdate(updated);
      if (rewStatus?.api_reachable) {
        api.getRewAudioDevices().then(setRewAudio).catch(() => {});
      }
      if (advance) onNext();
    } catch (ex) {
      setErr(ex instanceof Error ? ex.message : String(ex));
    }
  };

  return (
    <StepShell
      step={1}
      title="Setup: REW, Mic & Topology"
      subtitle="Connect REW, select your Recommended WASAPI mic input + serial .cal file, and set speaker topology."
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
          label: session.tuning_mode === "iterate" ? "Iterate Mode" : "Fresh Tune",
          tone: "info",
          tooltip: "Click the FRESH / ITERATE badge in the top-left brand header anytime to switch modes.",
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

      {rewAudio?.reachable && (
        <div
          className={`banner ${
            !devicesRoughlyMatch(inputDev, rewAudio.input_device) ||
            !devicesRoughlyMatch(outputDev, rewAudio.output_device)
              ? "warn"
              : "info"
          }`}
          style={{ flexDirection: "column", alignItems: "stretch", gap: "0.25rem" }}
        >
          <div className="row" style={{ justifyContent: "space-between", flexWrap: "wrap", gap: "0.4rem" }}>
            <strong>
              REW Active Audio Devices ({rewAudio.driver || "Java/WASAPI"})
            </strong>
            <span className="mono" style={{ fontSize: "0.78rem" }}>
              In: {rewAudio.input_device || "Unspecified"} · Out: {rewAudio.output_device || "Unspecified"}
            </span>
          </div>
          {(!devicesRoughlyMatch(inputDev, rewAudio.input_device) ||
            !devicesRoughlyMatch(outputDev, rewAudio.output_device)) && (
            <div style={{ fontSize: "0.82rem" }}>
              <strong>Device Mismatch Warning:</strong> UTT selection (<code>{inputDev || "Default"}</code> /{" "}
              <code>{outputDev || "Default"}</code>) differs from REW&apos;s active device. Verify REW{" "}
              <em>Preferences → Soundcard</em> uses your measurement mic (not a built-in laptop mic) before sweeping.
            </div>
          )}
        </div>
      )}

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

      <div className="grid-2">
        <label className="field">
          Speaker Topology Preset
          <select value={preset} onChange={(e) => setPreset(e.target.value)}>
            <option value="2way_front_sub">2-Way Active Front + Subwoofer (5 ch)</option>
            <option value="3way_front_sub">3-Way Active Front + Subwoofer (7 ch)</option>
            <option value="2way_front">2-Way Active Front Only (4 ch)</option>
          </select>
        </label>

        <div className="field" style={{ minWidth: 0 }}>
          <div className="row" style={{ justifyContent: "space-between", gap: "0.35rem" }}>
            <span>Microphone / Input Device</span>
            {selectedInputObj?.is_top_recommendation && <span className="badge ok">Recommended</span>}
            {!selectedInputObj?.is_top_recommendation && topRecInput?.is_top_recommendation && (
              <button type="button" className="btn sm" onClick={() => setInputDev(topRecInput.name)}>
                Use Recommended ({topRecInput.recognized_device_type || "WASAPI"})
              </button>
            )}
          </div>
          <select
            value={inputDev}
            onChange={(e) => setInputDev(e.target.value)}
            style={{ width: "100%", maxWidth: "100%", minWidth: 0, textOverflow: "ellipsis" }}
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
          {selectedInputObj?.recommendation_reason && (
            <div className="muted" style={{ fontSize: "0.76rem", marginTop: "0.2rem" }}>
              {selectedInputObj.recommendation_reason}
            </div>
          )}
        </div>

        <label className="field">
          Audio Output Interface
          <select value={outputDev} onChange={(e) => setOutputDev(e.target.value)}>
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

      {session.tuning_mode === "iterate" && (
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
                lpf: "",
                delay: "0.00",
                gain: "0.0",
                inverted: false,
              };
              const peqCount = session.imported_peq_by_channel?.[ch.id]?.length || 0;
              return (
                <div key={ch.id} className="ch-row">
                  <div className="row" style={{ gap: "0.4rem", minWidth: "155px" }}>
                    <strong>{ch.label}</strong>
                    {peqCount > 0 && <span className="badge info">{peqCount} PEQ</span>}
                  </div>
                  <div className="row" style={{ gap: "0.4rem" }}>
                    <label className="row" style={{ gap: "0.2rem", fontSize: "0.76rem", color: "var(--text-muted)" }}>
                      HPF
                      <input
                        type="number"
                        placeholder="Hz"
                        value={ed.hpf}
                        onChange={(e) =>
                          setBaselineEdits({ ...baselineEdits, [ch.id]: { ...ed, hpf: e.target.value } })
                        }
                        style={{ width: "72px" }}
                      />
                    </label>
                    <label className="row" style={{ gap: "0.2rem", fontSize: "0.76rem", color: "var(--text-muted)" }}>
                      LPF
                      <input
                        type="number"
                        placeholder="Hz"
                        value={ed.lpf}
                        onChange={(e) =>
                          setBaselineEdits({ ...baselineEdits, [ch.id]: { ...ed, lpf: e.target.value } })
                        }
                        style={{ width: "72px" }}
                      />
                    </label>
                    <label className="row" style={{ gap: "0.2rem", fontSize: "0.76rem", color: "var(--text-muted)" }}>
                      ms
                      <input
                        type="number"
                        step="0.02"
                        value={ed.delay}
                        onChange={(e) =>
                          setBaselineEdits({ ...baselineEdits, [ch.id]: { ...ed, delay: e.target.value } })
                        }
                        style={{ width: "78px" }}
                      />
                    </label>
                    <label className="row" style={{ gap: "0.2rem", fontSize: "0.76rem", color: "var(--text-muted)" }}>
                      dB
                      <input
                        type="number"
                        step="0.5"
                        value={ed.gain}
                        onChange={(e) =>
                          setBaselineEdits({ ...baselineEdits, [ch.id]: { ...ed, gain: e.target.value } })
                        }
                        style={{ width: "74px" }}
                      />
                    </label>
                    <label className="row" style={{ gap: "0.2rem", fontSize: "0.76rem" }}>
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

      {preset !== session.topology_preset && session.completed_steps.some((s) => s >= 2) && (
        <div className="banner warn">
          Switching topology resets existing channel crossovers, delays, and calibration assignments.
        </div>
      )}

      {statusMsg && <div className="status-line">{statusMsg}</div>}
      {err && <div className="banner danger">{err}</div>}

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
