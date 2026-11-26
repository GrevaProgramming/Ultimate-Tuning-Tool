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
    <div style={{ display: "flex", flexDirection: "column", gap: "0.5rem" }}>
      <div className="banner info">
        <div>
          <div className="row" style={{ gap: "0.5rem" }}>
            <span className="badge ok">Mic Technique: {technique}</span>
            {muteOthers &&
              (hasRefSpeaker ? (
                <span className="badge warn">
                  KEEP {timingRefChannelLabel} UNMUTED (Timing Ref) — MUTE ALL OTHER SPEAKERS
                </span>
              ) : (
                <span className="badge warn">MUTE ALL OTHER SPEAKERS</span>
              ))}
            {volumeHint && <span className="badge muted">{volumeHint}</span>}
          </div>
          <div style={{ marginTop: "0.4rem", fontSize: "0.9rem" }}>{instruction}</div>
        </div>
      </div>
      {volumeLockReminder && (
        <div className="banner warn" style={{ fontSize: "0.86rem" }}>
          <strong>VOLUME LOCK:</strong> Do NOT change your head unit volume between measurements — altering head unit
          volume throws off level matching and relative SPL alignment across drivers.
        </div>
      )}
    </div>
  );
}
