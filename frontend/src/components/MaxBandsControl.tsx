import { useEffect, useState } from "react";
import { MAX_BAND_PRESETS, simplifyNextBudget } from "../utils/peqCurves";

interface Props {
  budget: number;
  usedBands?: number | null;
  rmsBeforeDb?: number | null;
  rmsAfterDb?: number | null;
  canSimplify: boolean;
  busy: boolean;
  onSelectBudget: (nextBudget: number) => void;
  onSimplify: (nextBudget: number) => void;
}

export function MaxBandsControl({
  budget,
  usedBands,
  rmsBeforeDb,
  rmsAfterDb,
  canSimplify,
  busy,
  onSelectBudget,
  onSimplify,
}: Props) {
  const nextTighter = simplifyNextBudget(budget);
  const [draft, setDraft] = useState<string>(String(budget));

  useEffect(() => {
    setDraft(String(budget));
  }, [budget]);

  const commitCustomBudget = () => {
    const trimmed = draft.trim();
    if (!trimmed) {
      setDraft(String(budget));
      return;
    }
    const parsed = Number(trimmed);
    if (!Number.isFinite(parsed)) {
      setDraft(String(budget));
      return;
    }
    const clamped = Math.max(1, Math.min(31, Math.round(parsed)));
    setDraft(String(clamped));
    if (clamped !== budget) {
      onSelectBudget(clamped);
    }
  };

  return (
    <div
      className="row"
      style={{
        gap: "0.45rem",
        flexWrap: "wrap",
        alignItems: "center",
        padding: "0.4rem 0.55rem",
        borderRadius: "6px",
        border: "1px solid var(--border)",
        background: "rgba(18, 22, 29, 0.72)",
      }}
    >
      <span
        style={{ fontSize: "0.78rem", color: "var(--text-muted)", fontWeight: 600 }}
        title="Maximum PEQ filters per speaker. Tight budgets keep broad balance and sharp resonant peak cuts while dropping minor tweaks."
      >
        Max Bands / Ch:
      </span>

      <div className="row" style={{ gap: "0.25rem", flexWrap: "wrap", alignItems: "center" }}>
        {MAX_BAND_PRESETS.map((p) => {
          const active = budget === p.value;
          return (
            <button
              key={p.value}
              type="button"
              className={`btn sm ${active ? "primary" : ""}`}
              style={{ minWidth: "34px", padding: "0.18rem 0.48rem", fontSize: "0.75rem" }}
              onClick={() => onSelectBudget(p.value)}
            >
              {p.label}
            </button>
          );
        })}
        <input
          type="number"
          min={1}
          max={31}
          aria-label="Custom max bands per channel"
          title="Enter custom band budget (1-31) and press Enter"
          value={draft}
          onChange={(e) => setDraft(e.target.value)}
          onBlur={commitCustomBudget}
          onKeyDown={(e) => {
            if (e.key === "Enter") {
              e.currentTarget.blur();
            }
          }}
          style={{
            width: "54px",
            padding: "0.16rem 0.32rem",
            fontSize: "0.75rem",
            marginLeft: "0.15rem",
          }}
        />
      </div>

      {busy && (
        <span className="badge info" style={{ fontSize: "0.72rem" }}>
          Solving...
        </span>
      )}

      {usedBands != null && (
        <span className="badge info" style={{ fontSize: "0.73rem" }}>
          Using {usedBands} / {budget} bands
        </span>
      )}

      {rmsBeforeDb != null && rmsAfterDb != null && (
        <span
          className={`badge ${rmsAfterDb <= rmsBeforeDb ? "ok" : "warn"}`}
          style={{ fontSize: "0.73rem" }}
          title="Passband RMS error vs Target curve before and after these filters"
        >
          RMS {rmsBeforeDb.toFixed(1)} → {rmsAfterDb.toFixed(1)} dB
        </span>
      )}

      {canSimplify && (
        <button
          type="button"
          className="btn sm"
          disabled={budget <= 3}
          onClick={() => onSimplify(nextTighter)}
          title={`Re-solve immediately with a tighter ${nextTighter}-band budget (no re-measurement required)`}
          style={{ marginLeft: "auto" }}
        >
          {busy ? "Solving..." : `Simplify → ${nextTighter} bands`}
        </button>
      )}
    </div>
  );
}
