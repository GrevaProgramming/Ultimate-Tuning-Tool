interface Props {
  warning?: string | null;
  action?: "turn_up" | "turn_down" | null;
  busy?: boolean;
  onResweep?: () => void;
}

export function SweepLevelBanner({ warning, action, busy, onResweep }: Props) {
  if (!warning) return null;
  const actionLabel =
    action === "turn_down"
      ? "Turn Volume Down & Re-Sweep"
      : action === "turn_up"
      ? "Turn Volume Up & Repeat Sweeps"
      : "Re-Sweep";
  const tone = action === "turn_down" ? "danger" : "warn";

  return (
    <div className={`banner ${tone}`} style={{ justifyContent: "space-between", alignItems: "center", gap: "0.6rem" }}>
      <span style={{ fontSize: "0.84rem" }}>
        <strong>{action === "turn_down" ? "Headroom / Clipping Alert:" : "Sweep Signal Check:"}</strong> {warning}
      </span>
      {onResweep && (
        <button type="button" className="btn sm primary" disabled={busy} onClick={onResweep}>
          {actionLabel}
        </button>
      )}
    </div>
  );
}
