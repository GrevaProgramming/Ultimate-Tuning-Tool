import { useState } from "react";
import { api, TuningMode, TuningSession } from "../api/client";

const launchKey = (sessionId: string) => `utt_launch_mode_seen_${sessionId}`;

export function hasSeenLaunchModeModal(sessionId: string): boolean {
  try {
    return window.sessionStorage.getItem(launchKey(sessionId)) === "1";
  } catch {
    return true;
  }
}

export function markLaunchModeModalSeen(sessionId: string): void {
  try {
    window.sessionStorage.setItem(launchKey(sessionId), "1");
  } catch {
    // ignore storage errors
  }
}

interface Props {
  session: TuningSession | null;
  open: boolean;
  onSessionUpdate: (s: TuningSession) => void;
  onClose: () => void;
}

export function LaunchModeModal({ session, open, onSessionUpdate, onClose }: Props) {
  const [busy, setBusy] = useState(false);

  if (!open || !session) return null;

  const choose = async (mode: TuningMode) => {
    setBusy(true);
    try {
      if (mode !== session.tuning_mode) {
        const updated = await api.updateSession(session.session_id, { tuning_mode: mode });
        onSessionUpdate(updated);
      }
      markLaunchModeModalSeen(session.session_id);
      onClose();
    } finally {
      setBusy(false);
    }
  };

  return (
    <div role="dialog" aria-modal="true" aria-label="Is this system already tuned?" className="utt-modal-backdrop">
      <div className="utt-modal-card">
        <div className="row" style={{ justifyContent: "space-between" }}>
          <span className="badge info">Welcome · {session.name}</span>
          <button
            type="button"
            className="btn sm"
            onClick={() => {
              markLaunchModeModalSeen(session.session_id);
              onClose();
            }}
          >
            Skip
          </button>
        </div>

        <h3 style={{ margin: 0, fontSize: "1.18rem", color: "var(--text-heading)" }}>
          Is this system already tuned?
        </h3>
        <div className="muted" style={{ fontSize: "0.86rem" }}>
          Tell UTT whether you are starting from a blank DSP slate or refining an existing car tune so delays,
          crossovers, and EQ handle your current DSP settings properly.
        </div>

        <div className="grid-2">
          <button
            type="button"
            className={`method-card ${session.tuning_mode === "fresh" ? "active" : ""}`}
            disabled={busy}
            onClick={() => choose("fresh")}
          >
            <strong style={{ color: "var(--text-heading)", fontSize: "0.95rem" }}>No — Fresh Tune</strong>
            <span className="muted" style={{ fontSize: "0.8rem" }}>
              Starting from zero crossovers, zero delays, and flat EQ.
            </span>
          </button>

          <button
            type="button"
            className={`method-card ${session.tuning_mode === "iterate" ? "active" : ""}`}
            disabled={busy}
            onClick={() => choose("iterate")}
          >
            <strong style={{ color: "var(--text-heading)", fontSize: "0.95rem" }}>
              Yes — Iterate on Existing Tune
            </strong>
            <span className="muted" style={{ fontSize: "0.8rem" }}>
              Calculates TA/Phase deltas cleanly, skips healthy slopes, and avoids EQ stacking.
            </span>
          </button>
        </div>
      </div>
    </div>
  );
}
