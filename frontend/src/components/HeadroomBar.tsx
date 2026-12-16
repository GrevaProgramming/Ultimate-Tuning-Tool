import { useState } from "react";
import { api, DspInstructionCard, DspInstructionRow, SystemHeadroomPlan, TuningSession } from "../api/client";
import { InfoTip } from "./Disclosure";
import { ManualDspCard } from "./ManualDspCard";
import { PreampTrimBadge } from "./PreampTrimBadge";

function formatSignedDb(val: number): string {
  const fixed = Math.abs(val) < 0.05 ? 0 : val;
  return `${fixed >= 0 ? "+" : ""}${fixed.toFixed(1)} dB`;
}

function buildTrimCardFromHeadroom(headroom: SystemHeadroomPlan): DspInstructionCard | null {
  if (!headroom.channels || headroom.channels.length === 0) return null;
  const hasNonZeroGain = headroom.channels.some((c) => Math.abs(c.channel_gain_db) >= 0.05);
  const needsTrim = !headroom.safe && headroom.recommended_uniform_trim_db < -0.05;
  if (!hasNonZeroGain && !needsTrim) return null;

  let rows: DspInstructionRow[];
  let title: string;
  let subtitle: string;

  if (needsTrim) {
    const includesIsp = Math.abs(headroom.recommended_uniform_trim_db) > headroom.max_net_peak_db + 0.5;
    title = "Manual DSP: Recommended Total Channel Gains (0 dBFS Protection)";
    subtitle = includesIsp
      ? "Set each channel's total output gain in your DSP to these exact values (includes level-matching, uniform trim & -1.0 dB True-Peak/ISP margin — do not subtract again)."
      : "Set each channel's total output gain in your DSP to these exact values (includes level-matching & uniform headroom trim — do not subtract again).";
    rows = headroom.channels.map((ch) => {
      const targetGain = Math.max(-24, Math.round((ch.channel_gain_db + headroom.recommended_uniform_trim_db) * 10) / 10);
      const notes =
        Math.abs(ch.channel_gain_db) >= 0.05
          ? `Was ${formatSignedDb(ch.channel_gain_db)} -> set total to ${formatSignedDb(targetGain)} (${headroom.recommended_uniform_trim_db.toFixed(1)} dB uniform trim; PEQ peak ${formatSignedDb(ch.peq_peak_db)})`
          : `Set total gain to ${formatSignedDb(targetGain)} (PEQ peak ${formatSignedDb(ch.peq_peak_db)})`;
      return {
        id: `trim_${ch.channel_id}`,
        channel_id: ch.channel_id,
        channel_label: ch.channel_label,
        setting: "Total Channel Gain",
        value: formatSignedDb(targetGain),
        notes,
        confirmed: false,
      };
    });
  } else {
    title = "Manual DSP: Total Channel Output Gains (0 dBFS Safe)";
    subtitle =
      "Set each channel's total output gain in your DSP to these exact values (includes level-matching & any uniform headroom trim — do not subtract again).";
    rows = headroom.channels.map((ch) => ({
      id: `trim_${ch.channel_id}`,
      channel_id: ch.channel_id,
      channel_label: ch.channel_label,
      setting: "Total Channel Gain",
      value: formatSignedDb(ch.channel_gain_db),
      notes: `Total DSP gain · PEQ peak ${formatSignedDb(ch.peq_peak_db)} · Net ${ch.net_peak_db >= 0 ? "+" : ""}${ch.net_peak_db.toFixed(1)} dBFS`,
      confirmed: false,
    }));
  }

  const copyLines = [
    "Channel\tSetting\tValue\tNotes",
    ...rows.map((r) => `${r.channel_label}\t${r.setting}\t${r.value}\t${r.notes}`),
  ];

  return {
    title,
    subtitle,
    mode: "manual",
    warning_banner: null,
    rows,
    copy_text: copyLines.join("\n"),
  };
}

interface Props {
  sessionId: string;
  headroom: SystemHeadroomPlan | null;
  onHeadroomUpdate: (h: SystemHeadroomPlan) => void;
  onSessionUpdate: (s: TuningSession) => void;
  onSwitchToCutOnly?: () => void;
}

export function HeadroomBar({
  sessionId,
  headroom,
  onHeadroomUpdate,
  onSessionUpdate,
  onSwitchToCutOnly,
}: Props) {
  const [busy, setBusy] = useState(false);
  const [trimCard, setTrimCard] = useState<DspInstructionCard | null>(null);
  const [err, setErr] = useState<string | null>(null);

  if (!headroom) return null;

  const effectiveTrimCard = headroom.safe
    ? trimCard ?? buildTrimCardFromHeadroom(headroom)
    : buildTrimCardFromHeadroom(headroom);

  const minTrimDb =
    !headroom.safe && headroom.recommended_uniform_trim_db < -0.05
      ? headroom.recommended_uniform_trim_db
      : headroom.channels.reduce(
          (mn, ch) => (ch.channel_gain_db < mn ? ch.channel_gain_db : mn),
          0
        );
  const trimSummary =
    Math.abs(minTrimDb) >= 0.05
      ? `Output Gain Trims (${formatSignedDb(minTrimDb)})`
      : "Output Gain Trims";
  const maxPeqPeak = headroom.channels.reduce((mx, c) => Math.max(mx, c.peq_peak_db), 0);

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
              label="Check 0 dBFS safety"
              text="Keep this peak at or below 0.0 dBFS before exporting. If positive, click Uniform Trim below to bring all speakers down equally."
            />
          </span>
          {headroom.limiting_channel_label && (
            <span className="mono">{headroom.limiting_channel_label}</span>
          )}
        </div>
      ) : (
        <div className="banner warn" style={{ flexWrap: "wrap", gap: "0.45rem" }}>
          <div className="row" style={{ gap: "0.45rem", flex: "1 1 320px", flexWrap: "wrap" }}>
            <span>
              <strong>0 dBFS Clipping Risk:</strong>{" "}
              <code className="mono">+{headroom.max_net_peak_db.toFixed(1)} dB</code>
              {headroom.limiting_freq_hz ? ` @ ${Math.round(headroom.limiting_freq_hz)} Hz` : ""} (
              {headroom.limiting_channel_label || "channel"})
            </span>
            {onSwitchToCutOnly && headroom.recommended_uniform_trim_db < -0.1 && (
              <PreampTrimBadge
                preampDb={headroom.recommended_uniform_trim_db}
                peqPeakDb={maxPeqPeak}
                onSwitchToCutOnly={onSwitchToCutOnly}
              />
            )}
            <InfoTip
              label="Fix clipping risk"
              text={
                Math.abs(headroom.recommended_uniform_trim_db) > headroom.max_net_peak_db + 0.5
                  ? "Click Apply Uniform Trim on the right to pull all channel gains down equally (includes a -1.0 dB True-Peak/ISP margin while keeping L/R imaging unchanged)."
                  : "Click Apply Uniform Trim on the right to pull all channel gains down equally, keeping L/R imaging unchanged."
              }
            />
          </div>
          <button type="button" className="btn sm primary" onClick={handleApplyTrim} disabled={busy}>
            {busy ? "Trimming..." : `Apply ${headroom.recommended_uniform_trim_db.toFixed(1)} dB Uniform Trim`}
          </button>
        </div>
      )}

      {err && <div className="banner danger">{err}</div>}
      {effectiveTrimCard && (
        <ManualDspCard
          card={effectiveTrimCard}
          collapsible
          defaultOpen={false}
          collapsedSummary={trimSummary}
        />
      )}
    </div>
  );
}
