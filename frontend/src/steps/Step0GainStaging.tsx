import { useState } from "react";
import { api, GainStagingState, TuningSession } from "../api/client";
import { DetailFlap, InfoTip, StepHeader } from "../components/Disclosure";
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

  const allChecked = form.head_unit_verified && form.dsp_verified && form.amps_verified;

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: "0.85rem" }}>
      <MicDisciplineBanner
        technique="Pre-Mic Setup"
        instruction="Leave your measurement microphone unplugged for Step 0. Play a 0 dBFS / -5 dBFS 1 kHz (and 50 Hz for sub) test tone with all EQ flat to confirm unclipped headroom from head unit to amplifiers."
      />

      <div className="card" style={{ display: "flex", flexDirection: "column", gap: "0.85rem" }}>
        <StepHeader
          step={0}
          title="Gain Staging"
          action="Verify clean, unclipped headroom across your signal chain before sweeping."
          tip="Play a -5 dBFS test tone (1 kHz highs/mids, 50 Hz sub) with all EQ flat, check each stage in order, then check the boxes below."
        />

        <div style={{ display: "flex", flexDirection: "column", gap: "0.5rem" }}>
          <div className="ch-row">
            <label className="row" style={{ cursor: "pointer", flex: "1 1 260px" }}>
              <input
                type="checkbox"
                checked={form.head_unit_verified}
                onChange={(e) => setForm({ ...form, head_unit_verified: e.target.checked })}
              />
              <strong>1. Head Unit max clean volume verified</strong>
              <InfoTip
                label="Head Unit Clean Volume"
                text={
                  form.head_unit_method === "oscilloscope"
                    ? "Probe head unit pre-outs with an oscilloscope, raise volume until the sine wave flattens, then back off 2–3 clicks."
                    : "Use the safe ~75% volume rule (e.g. 28/40 or 45/62) or back off slightly below distortion."
                }
              />
            </label>
            <label className="row" style={{ gap: "0.4rem", fontSize: "0.8rem", color: "var(--text-muted)" }}>
              <span>Max Volume</span>
              <input
                type="text"
                placeholder="e.g. 28 / 40"
                value={form.head_unit_max_clean_volume || ""}
                onChange={(e) => setForm({ ...form, head_unit_max_clean_volume: e.target.value })}
                style={{ width: "120px" }}
              />
            </label>
          </div>

          <label className="ch-row" style={{ cursor: "pointer" }}>
            <span className="row">
              <input
                type="checkbox"
                checked={form.dsp_verified}
                onChange={(e) => setForm({ ...form, dsp_verified: e.target.checked })}
              />
              <strong>2. DSP input &amp; output clip indicators clear</strong>
              <InfoTip
                label="DSP Headroom"
                text="Match DSP input sensitivity to the head unit's max clean output first so DSP clip LEDs stay dark."
              />
            </span>
          </label>

          <label className="ch-row" style={{ cursor: "pointer" }}>
            <span className="row">
              <input
                type="checkbox"
                checked={form.amps_verified}
                onChange={(e) => setForm({ ...form, amps_verified: e.target.checked })}
              />
              <strong>3. All amplifier gains set below clipping</strong>
              <InfoTip
                label="Amplifier Gain"
                text="Set each amplifier gain sequentially using clip lights, an oscilloscope, or conservative ear check—back off just below clipping."
              />
            </span>
          </label>
        </div>

        <DetailFlap summary="Methods & Notes" badge={form.notes ? "Has notes" : undefined}>
          <div className="grid-2">
            <label className="field">
              Head Unit Method
              <select
                value={form.head_unit_method}
                onChange={(e) => setForm({ ...form, head_unit_method: e.target.value })}
              >
                <option value="three_quarter_rule">Safe ~3/4 Volume Rule (No Scope)</option>
                <option value="oscilloscope">Oscilloscope Clipping Detection</option>
              </select>
            </label>

            <label className="field">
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
          </div>

          <label className="field" style={{ marginTop: "0.65rem" }}>
            Notes
            <input
              type="text"
              placeholder="Optional notes (e.g. Sub amp clip light flickers at 45% gain)"
              value={form.notes}
              onChange={(e) => setForm({ ...form, notes: e.target.value })}
            />
          </label>
        </DetailFlap>

        <div className="step-footer">
          <button className="btn" onClick={() => save(false)} disabled={saving}>
            Save Progress
          </button>
          <button className="btn primary" onClick={() => save(true)} disabled={saving || !allChecked}>
            Save &amp; Continue →
          </button>
        </div>
      </div>
    </div>
  );
}
