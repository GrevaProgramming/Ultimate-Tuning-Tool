import { DetailFlap, InfoTip } from "./Disclosure";

interface Props {
  technique: "Stationary Mic" | "Near-Field Mic" | "Moving Mic Method (MMM)" | "Pre-Mic Setup" | "Silent Cabin Baseline";
  instruction: string;
  muteOthers?: boolean;
  timingRefChannelLabel?: string | null;
  volumeHint?: string;
  volumeLockReminder?: boolean;
}

export function MicDisciplineBanner({
  technique,
  instruction,
  muteOthers = false,
  timingRefChannelLabel,
  volumeHint,
  volumeLockReminder = false,
}: Props) {
  const hasRefSpeaker = Boolean(timingRefChannelLabel && timingRefChannelLabel !== "Loopback");
  return (
    <div style={{ display: "flex", flexDirection: "column", gap: "0.35rem" }}>
      <div className="mic-strip">
        <div className="mic-strip-badges">
          <span className="badge ok">{technique}</span>
          {muteOthers &&
            (hasRefSpeaker ? (
              <span className="badge warn">KEEP {timingRefChannelLabel} UNMUTED (Timing Ref) · Mute Others</span>
            ) : (
              <span className="badge warn">MUTE ALL OTHER SPEAKERS</span>
            ))}
          {volumeHint && <span className="badge muted">{volumeHint}</span>}
          {volumeLockReminder && (
            <span className="row" style={{ gap: "0.25rem" }}>
              <span className="badge info">VOL LOCK</span>
              <InfoTip
                label="Keep volume locked"
                text="Leave your head unit volume knob untouched at the same setting across Steps 2–9 so channel levels stay directly comparable."
              />
            </span>
          )}
        </div>
      </div>

      <DetailFlap summary="Measurement guide">
        <div className="muted" style={{ fontSize: "0.84rem" }}>
          {instruction}
        </div>
      </DetailFlap>
    </div>
  );
}
