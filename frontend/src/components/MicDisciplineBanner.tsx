interface Props {
  technique: "Stationary Mic" | "Near-Field Mic" | "Moving Mic Method (MMM)" | "Pre-Mic Setup";
  instruction: string;
  muteOthers?: boolean;
  volumeHint?: string;
}

export function MicDisciplineBanner({ technique, instruction, muteOthers = false, volumeHint }: Props) {
  return (
    <div className="banner info">
      <div>
        <div className="row" style={{ gap: "0.5rem" }}>
          <span className="badge ok">Mic Technique: {technique}</span>
          {muteOthers && <span className="badge warn">MUTE ALL OTHER SPEAKERS</span>}
          {volumeHint && <span className="badge muted">{volumeHint}</span>}
        </div>
        <div style={{ marginTop: "0.4rem", fontSize: "0.9rem" }}>{instruction}</div>
      </div>
    </div>
  );
}
