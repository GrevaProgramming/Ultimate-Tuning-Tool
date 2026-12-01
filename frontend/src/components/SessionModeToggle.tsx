import { useState } from "react";
import { api, TuningMode, TuningSession } from "../api/client";

interface Props {
  session: TuningSession;
  onSessionUpdate: (s: TuningSession) => void;
  compact?: boolean;
}

export function SessionModeToggle({ session, onSessionUpdate, compact = false }: Props) {
  const [busy, setBusy] = useState(false);
  const mode: TuningMode = session.tuning_mode || "fresh";

  const handleSelect = async (next: TuningMode) => {
    if (next === mode) return;
    setBusy(true);
    try {
      const updated = await api.updateSession(session.session_id, { tuning_mode: next });
      onSessionUpdate(updated);
    } finally {
      setBusy(false);
    }
  };

  return (
    <div
      className="ch-row"
      style={{
        padding: compact ? "0.55rem 0.75rem" : "0.75rem 0.9rem",
        justifyContent: "space-between",
        gap: "0.75rem",
      }}
    >
      <div>
        <strong style={{ color: "var(--text-heading)" }}>Is this system already tuned?</strong>
        <div className="muted" style={{ fontSize: "0.8rem", marginTop: "0.15rem" }}>
          {mode === "fresh"
            ? "Fresh Tune — starting from zero crossovers, zero delays, and flat EQ."
            : "Iterate on Existing Tune — checks existing slopes, shows TA/Phase deltas, and avoids EQ stacking."}
        </div>
      </div>

      <div className="utt-tabs" role="group" aria-label="Session Tuning Mode">
        <button
          type="button"
          className={`utt-tab ${mode === "fresh" ? "active" : ""}`}
          disabled={busy}
          onClick={() => handleSelect("fresh")}
        >
          Fresh Tune
        </button>
        <button
          type="button"
          className={`utt-tab ${mode === "iterate" ? "active" : ""}`}
          disabled={busy}
          onClick={() => handleSelect("iterate")}
        >
          Iterate on Existing Tune
        </button>
      </div>
    </div>
  );
}
