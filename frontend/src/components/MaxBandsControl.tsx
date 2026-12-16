import { ReactNode, useEffect, useState } from "react";
import { MAX_BAND_PRESETS, simplifyNextBudget } from "../utils/peqCurves";
import { AdvancedSettingsCog } from "./AdvancedSettingsCog";

interface Props {
  budget: number;
  usedBands?: number | null;
  rmsBeforeDb?: number | null;
  rmsAfterDb?: number | null;
  canSimplify: boolean;
  busy: boolean;
  targetLevelOffsetDb: number | null;
  cutOnly: boolean;
  onSelectBudget: (nextBudget: number) => void;
  onSimplify: (nextBudget: number) => void;
  onChangeTargetLevel: (nextOffsetDb: number | null) => void;
  onToggleCutOnly: (nextCutOnly: boolean) => void;
  extraSettings?: ReactNode;
}

export function MaxBandsControl({
  budget,
  usedBands,
  rmsBeforeDb,
  rmsAfterDb,
  canSimplify,
  busy,
  targetLevelOffsetDb,
  cutOnly,
  onSelectBudget,
  onSimplify,
  onChangeTargetLevel,
  onToggleCutOnly,
  extraSettings,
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

  const curOffset = targetLevelOffsetDb ?? 0;
  const stepTargetLevel = (delta: number) => {
    const nextVal = Math.max(-12, Math.min(12, Math.round(curOffset + delta)));
    onChangeTargetLevel(nextVal);
  };

  return (
    <div
      style={{
        display: "flex",
        flexDirection: "column",
        gap: "0.4rem",
        padding: "0.45rem 0.6rem",
        borderRadius: "6px",
        border: "1px solid var(--border)",
        background: "rgba(18, 22, 29, 0.72)",
      }}
    >
      <div className="row" style={{ gap: "0.45rem", flexWrap: "wrap", alignItems: "center" }}>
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

        {cutOnly && (
          <span className="badge ok" style={{ fontSize: "0.72rem" }}>
            Cut-Only (&le; 0 dB)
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

      <div
        className="row"
        style={{
          gap: "0.45rem",
          flexWrap: "wrap",
          alignItems: "center",
          paddingTop: "0.3rem",
          borderTop: "1px solid rgba(255,255,255,0.06)",
          fontSize: "0.76rem",
        }}
      >
        <span
          className="muted"
          style={{ fontWeight: 600 }}
          title="Shift the target curve up or down in 1 dB steps (Auto anchors around the middle of the usable passband)"
        >
          Target Level:
        </span>
        <button
          type="button"
          className={`btn sm ${targetLevelOffsetDb === null ? "primary" : ""}`}
          style={{ padding: "0.14rem 0.45rem", fontSize: "0.72rem" }}
          onClick={() => onChangeTargetLevel(null)}
        >
          Auto
        </button>
        <button
          type="button"
          className="btn sm"
          aria-label="Lower Target Level by 1 dB"
          style={{ padding: "0.14rem 0.42rem", fontSize: "0.72rem" }}
          onClick={() => stepTargetLevel(-1)}
        >
          -1 dB
        </button>
        <span className="mono" style={{ minWidth: "52px", textAlign: "center" }}>
          {targetLevelOffsetDb === null
            ? "Auto"
            : `${targetLevelOffsetDb >= 0 ? "+" : ""}${targetLevelOffsetDb.toFixed(0)} dB`}
        </span>
        <button
          type="button"
          className="btn sm"
          aria-label="Raise Target Level by 1 dB"
          style={{ padding: "0.14rem 0.42rem", fontSize: "0.72rem" }}
          onClick={() => stepTargetLevel(1)}
        >
          +1 dB
        </button>

        <div style={{ marginLeft: "auto" }}>
          <AdvancedSettingsCog label="EQ Settings">
            <label
              className="row"
              style={{ gap: "0.4rem", cursor: "pointer", fontSize: "0.8rem" }}
              title="Restricts all EQ filters to <= 0.0 dB net gain so no Preamp / Master Level Trim is required."
            >
              <input
                type="checkbox"
                checked={cutOnly}
                onChange={(e) => onToggleCutOnly(e.target.checked)}
              />
              <span>
                <strong>Cut-Only Mode (&le; 0 dB)</strong> — no preamp/trim needed
              </span>
            </label>
            {extraSettings}
          </AdvancedSettingsCog>
        </div>
      </div>
    </div>
  );
}
