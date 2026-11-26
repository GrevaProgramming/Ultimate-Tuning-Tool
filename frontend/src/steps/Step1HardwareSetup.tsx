import { ChangeEvent, useEffect, useState } from "react";
import { api, AudioDeviceInfo, DspMode, TuningSession } from "../api/client";

interface Props {
  session: TuningSession;
  onSessionUpdate: (s: TuningSession) => void;
  onNext: () => void;
}

export function Step1HardwareSetup({ session, onSessionUpdate, onNext }: Props) {
  const [inputs, setInputs] = useState<AudioDeviceInfo[]>([]);
  const [outputs, setOutputs] = useState<AudioDeviceInfo[]>([]);
  const [preset, setPreset] = useState(session.topology_preset);
  const [dspMode, setDspMode] = useState<DspMode>(session.dsp_mode);
  const [inputDev, setInputDev] = useState(session.input_device || "");
  const [outputDev, setOutputDev] = useState(session.output_device || "");
  const [statusMsg, setStatusMsg] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);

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

  const handleCalUpload = async (e: ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    if (!file) return;
    setErr(null);
    try {
      const content = await file.text();
      const info = await api.uploadCalibration(session.session_id, file.name, content);
      onSessionUpdate({ ...session, calibration_file: info });
      setStatusMsg(
        `Loaded '${info.filename}' (${info.point_count} pts). REW cal status: ${
          info.rew_cal_status === "loaded_in_rew"
            ? "Synced in REW"
            : info.rew_cal_status === "not_loaded_in_rew"
            ? "Will be applied in software"
            : "Unverified (confirm below)"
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
          ? "Confirmed: .cal is loaded inside REW (software double-correction disabled)."
          : "Confirmed: REW has no .cal active — calibration curve will be applied once in Python software."
      );
    } catch (ex) {
      setErr(ex instanceof Error ? ex.message : String(ex));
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
      if (advance) onNext();
    } catch (ex) {
      setErr(ex instanceof Error ? ex.message : String(ex));
    }
  };

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: "1rem" }}>
      <div className="card">
        <h2>Step 1: Hardware, Mic Calibration & System Topology</h2>
        <p className="muted">
          Select your calibrated measurement microphone, load its `.cal` / `.txt` file, and define your car&apos;s
          speaker layout.
        </p>

        <div className="grid-2" style={{ marginTop: "0.75rem" }}>
          <label className="field">
            Microphone / Input Device
            <select value={inputDev} onChange={(e) => setInputDev(e.target.value)}>
              {inputs.length === 0 && <option value="">Default System Input</option>}
              {inputs.map((d) => (
                <option key={d.index} value={d.name}>
                  {d.is_recommended_mic ? "★ [Calibrated Mic] " : ""}
                  {d.name}
                </option>
              ))}
            </select>
          </label>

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
        </div>

        <div className="card" style={{ background: "var(--bg-elevated)", marginTop: "1rem" }}>
          <h3>Microphone Calibration File (.txt / .cal)</h3>
          <p className="muted">
            Download your serial-specific 90-degree calibration file from miniDSP (UMIK-1/2) or Dayton Audio before
            sweeping.
          </p>
          <div className="row" style={{ marginTop: "0.5rem" }}>
            <input type="file" accept=".cal,.txt" onChange={handleCalUpload} />
            {session.calibration_file && (
              <span className="badge ok">
                {session.calibration_file.filename} ({session.calibration_file.point_count} pts)
              </span>
            )}
            {session.calibration_file?.rew_cal_status === "loaded_in_rew" && (
              <span className="badge ok">Loaded in REW (no double-cal)</span>
            )}
            {session.calibration_file?.rew_cal_status === "not_loaded_in_rew" && (
              <span className="badge info">Software Cal Active</span>
            )}
          </div>
          {session.calibration_file?.rew_cal_status === "unknown" && (
            <div className="banner warn" style={{ marginTop: "0.65rem", justifyContent: "space-between" }}>
              <div>
                <strong>Calibration Guardrail:</strong> Is your <code>{session.calibration_file.filename}</code> file
                already loaded inside REW&apos;s Cal Files settings? (Prevents double-correcting by 2–4 dB.)
              </div>
              <div className="row" style={{ gap: "0.45rem" }}>
                <button
                  className={`btn ${session.calibration_file.user_confirmed_loaded_in_rew === true ? "primary" : ""}`}
                  onClick={() => handleConfirmRewCal(true)}
                >
                  Yes, Loaded in REW
                </button>
                <button
                  className={`btn ${session.calibration_file.user_confirmed_loaded_in_rew === false ? "primary" : ""}`}
                  onClick={() => handleConfirmRewCal(false)}
                >
                  No, Apply in Software
                </button>
              </div>
            </div>
          )}
          {statusMsg && <div style={{ color: "var(--ok)", fontSize: "0.85rem", marginTop: "0.4rem" }}>{statusMsg}</div>}
        </div>

        <div className="grid-2" style={{ marginTop: "1rem" }}>
          <label className="field">
            Speaker Topology Preset
            <select value={preset} onChange={(e) => setPreset(e.target.value)}>
              <option value="2way_front_sub">2-Way Active Front + Subwoofer (5 ch)</option>
              <option value="3way_front_sub">3-Way Active Front + Subwoofer (7 ch)</option>
              <option value="2way_front">2-Way Active Front Only (4 ch)</option>
            </select>
          </label>

          <label className="field">
            DSP Target Mode
            <select value={dspMode} onChange={(e) => setDspMode(e.target.value as DspMode)}>
              <option value="manual">Manual / Simple DSP (Step-by-Step Tables)</option>
              <option value="helix" disabled>
                Helix DSP Direct Export (Coming Later)
              </option>
              <option value="minidsp" disabled>
                MiniDSP Direct Export (Coming Later)
              </option>
            </select>
          </label>
        </div>

        {err && (
          <div className="banner danger" style={{ marginTop: "0.75rem" }}>
            {err}
          </div>
        )}

        <div className="row" style={{ marginTop: "1rem", justifyContent: "flex-end" }}>
          <button className="btn" onClick={() => handleSave(false)}>
            Save Setup
          </button>
          <button className="btn primary" onClick={() => handleSave(true)}>
            Save & Continue to Step 2
          </button>
        </div>
      </div>
    </div>
  );
}
