import { useState } from "react";
import { api, DspInstructionCard, SystemHeadroomPlan, TuningSession } from "../api/client";
import { InfoTip } from "./Disclosure";
import { ManualDspCard } from "./ManualDspCard";

interface Props {
  sessionId: string;
  headroom: SystemHeadroomPlan | null;
  onHeadroomUpdate: (h: SystemHeadroomPlan) => void;
  onSessionUpdate: (s: TuningSession) => void;
}

export function HeadroomBar({ sessionId, headroom, onHeadroomUpdate, onSessionUpdate }: Props) {
  const [busy, setBusy] = useState(false);
  const [trimCard, setTrimCard] = useState<DspInstructionCard | null>(null);
  const [err, setErr] = useState<string | null>(null);

  if (!headroom) return null;

  const handleApplyTrim = async () => {
    setBusy(true);
    setErr(null);
    try {
      const res = await api.applyHeadroomTrim(sessionId);
      onHeadroomUpdate(res.headroom);
      onSessionUpdate(res.session);
      if (res.applied_trim_db < 0) {
        setTrimCard(res.dsp_card);
      }
    } catch (ex) {
      setErr(ex instanceof Error ? ex.message : String(ex));
    } finally {
      setBusy(false);
    }
  };

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: "0.45rem" }}>
      {headroom.safe ? (
        <div className="status-line">
          <span className="row" style={{ gap: "0.4rem" }}>
            <span className="step-dot ok" />
            <span>
              <strong>0 dBFS Safe</strong> — Max electrical PEQ + gain peak:{" "}
              <code className="mono">
                {headroom.max_net_peak_db >= 0 ? "+" : ""}
                {headroom.max_net_peak_db.toFixed(1)} dBFS
              </code>
            </span>
            <InfoTip
              label="Why 0 dBFS headroom matters"
              text="Even with weakest-speaker leveling, overlapping EQ boosts or channel trim above 0 dB can push the DSP output past 0 dBFS on hot basslines or sine-like tracks."
            />
          </span>
          {headroom.limiting_channel_label && (
            <span className="mono">{headroom.limiting_channel_label}</span>
          )}
        </div>
      ) : (
        <div className="banner warn">
          <div className="row" style={{ gap: "0.45rem", flex: "1 1 320px" }}>
            <span>
              <strong>0 dBFS Clipping Risk:</strong>{" "}
              <code className="mono">+{headroom.max_net_peak_db.toFixed(1)} dB</code>
              {headroom.limiting_freq_hz ? ` @ ${Math.round(headroom.limiting_freq_hz)} Hz` : ""} (
              {headroom.limiting_channel_label || "channel"})
            </span>
            <InfoTip
              label="Zero-clip headroom fix"
              text="A 0 dBFS bassline or sine wave at max clean volume can clip here. Applying a uniform trim pulls every channel down equally so L/R & tonal balance stay identical."
            />
          </div>
          <button type="button" className="btn sm primary" onClick={handleApplyTrim} disabled={busy}>
            {busy ? "Trimming..." : `Apply ${headroom.recommended_uniform_trim_db.toFixed(1)} dB Uniform Trim`}
          </button>
        </div>
      )}

      {err && <div className="banner danger">{err}</div>}
      {trimCard && <ManualDspCard card={trimCard} />}
    </div>
  );
}
