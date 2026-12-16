import { useEffect, useState } from "react";

interface Props {
  preampDb: number;
  peqPeakDb?: number | null;
  onSwitchToCutOnly?: () => void;
  notePrefix?: string;
}

export function PreampTrimBadge({ preampDb, peqPeakDb, onSwitchToCutOnly, notePrefix }: Props) {
  const [open, setOpen] = useState(false);

  useEffect(() => {
    if (!open) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") setOpen(false);
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [open]);

  const peakMag = peqPeakDb ?? Math.abs(preampDb);

  return (
    <div style={{ position: "relative", display: "inline-block" }}>
      <button
        type="button"
        className="badge warn"
        aria-expanded={open}
        onClick={() => setOpen((v) => !v)}
        title="Click to see what Preamp / Level Trim does and how to set it (or switch to Cut-Only Mode)"
        style={{
          cursor: "pointer",
          display: "inline-flex",
          alignItems: "center",
          gap: "0.35rem",
          border: "1px solid rgba(251, 191, 36, 0.55)",
          background: open ? "rgba(251, 191, 36, 0.24)" : "rgba(251, 191, 36, 0.14)",
          padding: "0.24rem 0.55rem",
          fontSize: "0.78rem",
          fontWeight: 600,
        }}
      >
        <span>Preamp / Trim: {preampDb.toFixed(1)} dB</span>
        <span aria-hidden="true" style={{ fontSize: "0.78rem", opacity: 0.9 }}>
          ⓘ
        </span>
      </button>

      {open && (
        <div
          role="dialog"
          aria-label="Preamp and Level Trim explanation"
          style={{
            position: "absolute",
            left: 0,
            top: "calc(100% + 6px)",
            zIndex: 45,
            minWidth: "310px",
            maxWidth: "420px",
            padding: "0.7rem 0.8rem",
            borderRadius: "8px",
            border: "1px solid var(--border-strong)",
            background: "var(--bg-panel, #141922)",
            boxShadow: "0 12px 30px rgba(0, 0, 0, 0.55)",
            display: "flex",
            flexDirection: "column",
            gap: "0.5rem",
            fontSize: "0.8rem",
            color: "#e5ebf5",
            lineHeight: 1.45,
          }}
        >
          <div className="row" style={{ justifyContent: "space-between", alignItems: "center", gap: "0.5rem" }}>
            <strong style={{ color: "var(--text-heading, #f8fafc)" }}>
              What is Preamp / Level Trim ({preampDb.toFixed(1)} dB)?
            </strong>
            <button
              type="button"
              className="btn sm"
              aria-label="Close preamp explanation"
              onClick={() => setOpen(false)}
              style={{ padding: "0.08rem 0.4rem", fontSize: "0.74rem" }}
            >
              ×
            </button>
          </div>
          <div>
            {notePrefix ? `${notePrefix} ` : ""}
            Positive EQ boosts (up to <code className="mono">+{peakMag.toFixed(1)} dB</code>) can push loud signals past{" "}
            <strong>0 dBFS</strong> and cause digital clipping. Lowering the input gain before EQ keeps full musical
            headroom without distortion.
          </div>
          <div className="muted" style={{ fontSize: "0.76rem" }}>
            <strong>Where to find it:</strong> Set <strong>Preamp</strong> / <strong>Preamp Gain</strong> in Equalizer
            APO, Peace, or Fletcher EQ, or lower your DSP&apos;s <strong>Master Gain</strong> /{" "}
            <strong>Channel Output Level</strong> to <code className="mono">{preampDb.toFixed(1)} dB</code>. (Included
            automatically in PC EQ exports.)
          </div>
          {onSwitchToCutOnly && (
            <div style={{ paddingTop: "0.2rem", borderTop: "1px solid var(--border)" }}>
              <button
                type="button"
                className="btn sm primary"
                onClick={() => {
                  setOpen(false);
                  onSwitchToCutOnly();
                }}
                style={{ width: "100%", justifyContent: "center" }}
              >
                I don&apos;t have preamp / level control
              </button>
            </div>
          )}
        </div>
      )}
    </div>
  );
}
