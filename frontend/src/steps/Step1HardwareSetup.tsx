import { ChangeEvent, useEffect, useRef, useState } from "react";
import { api, AudioDeviceInfo, DspMode, TuningSession } from "../api/client";
import { DetailFlap, InfoTip, StepHeader } from "../components/Disclosure";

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
  const calInputRef = useRef<HTMLInputElement | null>(null);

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
    <div style={{ display: "flex", flexDirection: "column", gap: "0.85rem" }}>
      <div className="card" style={{ display: "flex", flexDirection: "column", gap: "0.9rem" }}>
        <StepHeader
          step={1}
          title="Hardware, Mic & Topology"
          action="Pick your speaker layout, audio devices, and mic calibration file."
          tip="Use your serial-specific 90-degree calibration file (e.g. UMIK-1 / UMIK-2). UTT checks REW automatically so calibration is never applied twice."
        />

        <div className="grid-2">
          <label className="field">
            Speaker Topology Preset
            <select value={preset} onChange={(e) => setPreset(e.target.value)}>
              <option value="2way_front_sub">2-Way Active Front + Subwoofer (5 ch)</option>
              <option value="3way_front_sub">3-Way Active Front + Subwoofer (7 ch)</option>
              <option value="2way_front">2-Way Active Front Only (4 ch)</option>
            </select>
          </label>

          <label className="field">
            Microphone / Input Device
            <select value={inputDev} onChange={(e) => setInputDev(e.target.value)}>
              {inputs.length === 0 && <option value="">Default System Input</option>}
              {inputs.map((d) => (
                <option key={d.index} value={d.name}>
                  {d.is_recommended_mic ? "★ " : ""}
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

          <div className="field">
            <span className="row" style={{ gap: "0.35rem" }}>
              <span>Mic Calibration File (.cal / .txt)</span>
              <InfoTip
                label="Calibration file details"
                text="Download your 90-degree calibration file from miniDSP or Dayton Audio. If loaded in REW already, UTT skips double-correcting in software."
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
              <option value="manual">Manual / Standard DSP (Full Export Support in Step 9)</option>
              <option value="helix">Helix DSP Preset Export (.afpx)</option>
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
      </div>
    </div>
  );
}
