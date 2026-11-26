import { useState } from "react";
import { api, GainStagingState, TuningSession } from "../api/client";
import { MicDisciplineBanner } from "../components/MicDisciplineBanner";

interface Props {
  session: TuningSession;
  onSessionUpdate: (s: TuningSession) => void;
  onNext: () => void;
}

export function Step0GainStaging({ session, onSessionUpdate, onNext }: Props) {
  const [form, setForm] = useState<GainStagingState>(session.gain_staging);
  const [saving, setSaving] = useState(false);

  const save = async (advance: boolean) => {
    setSaving(true);
    try {
      const updated = await api.updateGainStaging(session.session_id, form);
      onSessionUpdate(updated);
      if (advance) onNext();
    } finally {
      setSaving(false);
    }
  };

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: "1rem" }}>
      <MicDisciplineBanner
        technique="Pre-Mic Setup"
        instruction="Leave the measurement microphone unplugged for Step 0. Set clean, unclipped electrical signal levels from head unit through DSP to amplifiers before any acoustic sweeps."
      />

      <div className="card">
        <h2>Step 0: Gain Staging Walkthrough</h2>
        <p className="muted">
          Follow the signal chain from source to speakers. Play a 0 dBFS / -5 dBFS 1 kHz (and 50 Hz for sub) test tone
          with all EQ flat.
        </p>

        <div className="grid-2" style={{ marginTop: "0.75rem" }}>
          <div className="card" style={{ background: "var(--bg-elevated)" }}>
            <h3>1. Head Unit Max Clean Output</h3>
            <label className="field" style={{ marginTop: "0.5rem" }}>
              Method
              <select
                value={form.head_unit_method}
                onChange={(e) => setForm({ ...form, head_unit_method: e.target.value })}
              >
                <option value="three_quarter_rule">Safe ~3/4 Volume Rule (No Scope)</option>
                <option value="oscilloscope">Oscilloscope Clipping Detection</option>
              </select>
            </label>
            <p className="muted" style={{ marginTop: "0.5rem" }}>
              {form.head_unit_method === "oscilloscope"
                ? "Probe head unit pre-outs, raise volume until sine wave flattens, then back off 2–3 clicks for clean headroom."
                : "Set head unit volume to ~75% (e.g., 28/40 or 45/62) and back off slightly from the clipping edge to leave clean headroom."}
            </p>
            <label className="field" style={{ marginTop: "0.5rem" }}>
              Max Clean Volume Setting
              <input
                type="text"
                placeholder="e.g. 28 / 40"
                value={form.head_unit_max_clean_volume || ""}
                onChange={(e) => setForm({ ...form, head_unit_max_clean_volume: e.target.value })}
              />
            </label>
            <label className="row" style={{ marginTop: "0.75rem", cursor: "pointer" }}>
              <input
                type="checkbox"
                checked={form.head_unit_verified}
                onChange={(e) => setForm({ ...form, head_unit_verified: e.target.checked })}
              />
              <span>Head unit max clean volume verified</span>
            </label>
          </div>

          <div className="card" style={{ background: "var(--bg-elevated)" }}>
            <h3>2. DSP & Amplifiers Downstream</h3>
            <label className="field" style={{ marginTop: "0.5rem" }}>
              Amp Gain Method
              <select
                value={form.amp_method}
                onChange={(e) => setForm({ ...form, amp_method: e.target.value })}
              >
                <option value="clip_light">Built-in Amplifier Clip Lights</option>
                <option value="oscilloscope">Oscilloscope at Speaker Terminals</option>
                <option value="ear">Conservative Ear Check (Low Gain)</option>
              </select>
            </label>
            <p className="muted" style={{ marginTop: "0.5rem" }}>
              Match DSP input sensitivity to the head unit first, then set each amplifier gain sequentially using clip
              indicators or a scope—backing off just below clipping.
            </p>
            <label className="row" style={{ marginTop: "0.5rem", cursor: "pointer" }}>
              <input
                type="checkbox"
                checked={form.dsp_verified}
                onChange={(e) => setForm({ ...form, dsp_verified: e.target.checked })}
              />
              <span>DSP input/output clip indicators clear</span>
            </label>
            <label className="row" style={{ marginTop: "0.5rem", cursor: "pointer" }}>
              <input
                type="checkbox"
                checked={form.amps_verified}
                onChange={(e) => setForm({ ...form, amps_verified: e.target.checked })}
              />
              <span>All amplifier gains set below clipping</span>
            </label>
          </div>
        </div>

        <label className="field" style={{ marginTop: "0.75rem" }}>
          Gain Staging Notes
          <input
            type="text"
            placeholder="Optional notes (e.g. Sub amp clip light flickers at 45% gain)"
            value={form.notes}
            onChange={(e) => setForm({ ...form, notes: e.target.value })}
          />
        </label>

        <div className="row" style={{ marginTop: "1rem", justifyContent: "flex-end" }}>
          <button className="btn" onClick={() => save(false)} disabled={saving}>
            Save Progress
          </button>
          <button
            className="btn primary"
            onClick={() => save(true)}
            disabled={saving || !(form.head_unit_verified && form.dsp_verified && form.amps_verified)}
          >
            Save & Continue to Step 1
          </button>
        </div>
      </div>
    </div>
  );
}
