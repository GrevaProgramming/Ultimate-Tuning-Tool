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
  sessions?: TuningSession[];
  open: boolean;
  onSessionUpdate: (s: TuningSession) => void;
  onSwitchSession?: (s: TuningSession, isNew?: boolean) => void;
  onClose: () => void;
}

export function LaunchModeModal({ session, sessions = [], open, onSessionUpdate, onSwitchSession, onClose }: Props) {
  const [busy, setBusy] = useState(false);
  const [eqOnlyExpanded, setEqOnlyExpanded] = useState(session?.tuning_mode === "eq_only");
  const [eqSubmode, setEqSubmode] = useState<"fresh" | "iterate">(
    session?.eq_only_submode === "iterate" ? "iterate" : "fresh"
  );

  if (!open || !session) return null;

  const choose = async (mode: TuningMode, submode: "fresh" | "iterate" = eqSubmode) => {
    setBusy(true);
    try {
      const targetIsEqOnly = mode === "eq_only";
      const currentIsEqOnly = session.tuning_mode === "eq_only";

      // Strictly isolate EQ Only into its own dedicated session so Normal car sessions and traces never bleed
      if (targetIsEqOnly && !currentIsEqOnly) {
        const existingEq = sessions.find((s) => s.tuning_mode === "eq_only");
        let target: TuningSession;
        let isNew = false;
        if (existingEq) {
          const eqPatch: Partial<TuningSession> = {};
          if (existingEq.eq_only_submode !== submode) {
            eqPatch.eq_only_submode = submode;
          }
          if (existingEq.current_step < 0 || existingEq.current_step > 4) {
            eqPatch.current_step = 0;
          }
          target =
            Object.keys(eqPatch).length > 0
              ? await api.updateSession(existingEq.session_id, eqPatch)
              : existingEq;
        } else {
          target = await api.createSession("EQ Only Session", "Room / Desktop EQ", "stereo_2_0", "eq_only", submode);
          isNew = true;
        }
        markLaunchModeModalSeen(session.session_id);
        markLaunchModeModalSeen(target.session_id);
        if (onSwitchSession) {
          onSwitchSession(target, isNew);
        } else {
          onSessionUpdate(target);
        }
        onClose();
        return;
      }

      if (!targetIsEqOnly && currentIsEqOnly) {
        const existingNorm = sessions.find((s) => s.tuning_mode !== "eq_only");
        let target: TuningSession;
        let isNew = false;
        if (existingNorm) {
          target =
            existingNorm.tuning_mode !== mode
              ? await api.updateSession(existingNorm.session_id, { tuning_mode: mode })
              : existingNorm;
        } else {
          target = await api.createSession("Daily Driver Tune", "My Vehicle", "2way_front_sub", mode);
          isNew = true;
        }
        markLaunchModeModalSeen(session.session_id);
        markLaunchModeModalSeen(target.session_id);
        if (onSwitchSession) {
          onSwitchSession(target, isNew);
        } else {
          onSessionUpdate(target);
        }
        onClose();
        return;
      }

      const patch: Partial<TuningSession> = {};
      if (mode !== session.tuning_mode) {
        patch.tuning_mode = mode;
      }
      if (mode === "eq_only") {
        patch.eq_only_submode = submode;
        if (session.current_step < 0 || session.current_step > 4) {
          patch.current_step = 0;
        }
      }
      if (Object.keys(patch).length > 0) {
        const updated = await api.updateSession(session.session_id, patch);
        onSessionUpdate(updated);
      }
      markLaunchModeModalSeen(session.session_id);
      onClose();
    } finally {
      setBusy(false);
    }
  };

  return (
    <div role="dialog" aria-modal="true" aria-label="Select Tuning Mode" className="utt-modal-backdrop">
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
          How would you like to tune this system?
        </h3>
        <div className="muted" style={{ fontSize: "0.86rem" }}>
          Choose full Fresh or Iterate tuning for full DSP setup, or pick EQ Only for a fast 4-step room-EQ loop
          with 2.0 / 2.1 presets and Equalizer APO export.
        </div>

        <div className="grid-2">
          <button
            type="button"
            className={`method-card ${session.tuning_mode === "fresh" ? "active" : ""}`}
            disabled={busy}
            onClick={() => choose("fresh")}
          >
            <strong style={{ color: "var(--text-heading)", fontSize: "0.95rem" }}>Fresh Tune</strong>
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
            <strong style={{ color: "var(--text-heading)", fontSize: "0.95rem" }}>Iterate</strong>
            <span className="muted" style={{ fontSize: "0.8rem" }}>
              Refines an existing tune — preserves crossovers, calculates deltas, and avoids EQ stacking.
            </span>
          </button>
        </div>

        <div
          className={`method-card ${eqOnlyExpanded || session.tuning_mode === "eq_only" ? "active" : ""}`}
          style={{ width: "100%", textAlign: "left", cursor: "pointer" }}
          onClick={() => setEqOnlyExpanded(true)}
        >
          <div className="row" style={{ justifyContent: "space-between", width: "100%" }}>
            <strong style={{ color: "var(--text-heading)", fontSize: "0.95rem" }}>EQ Only (4-Step Streamlined)</strong>
            <span className="badge ok">2.0 / 2.1 · EqAPO</span>
          </div>
          <span className="muted" style={{ fontSize: "0.8rem" }}>
            Hides Time Alignment, Phase, and Near-Field HPF discovery. Capture room noise floor, pick target &amp;
            2.0/2.1 layout, enter existing crossovers, then measure &amp; export PEQ.
          </span>

          {eqOnlyExpanded && (
            <div
              style={{
                display: "flex",
                flexDirection: "column",
                gap: "0.5rem",
                marginTop: "0.55rem",
                paddingTop: "0.55rem",
                borderTop: "1px solid var(--border-hairline)",
                width: "100%",
              }}
              onClick={(e) => e.stopPropagation()}
            >
              <span style={{ fontSize: "0.8rem", color: "var(--text-heading)", fontWeight: 600 }}>
                In EQ Only mode, are you starting Fresh or Iterating on an existing EQ?
              </span>
              <div className="row" style={{ gap: "0.45rem", flexWrap: "wrap" }}>
                <button
                  type="button"
                  className={`btn sm ${eqSubmode === "fresh" ? "primary" : ""}`}
                  disabled={busy}
                  onClick={() => setEqSubmode("fresh")}
                >
                  Fresh (Blank EQ)
                </button>
                <button
                  type="button"
                  className={`btn sm ${eqSubmode === "iterate" ? "primary" : ""}`}
                  disabled={busy}
                  onClick={() => setEqSubmode("iterate")}
                >
                  Iterating (Refine Existing EQ)
                </button>
                <button
                  type="button"
                  className="btn sm primary"
                  style={{ marginLeft: "auto" }}
                  disabled={busy}
                  onClick={() => choose("eq_only", eqSubmode)}
                >
                  Start EQ Only ({eqSubmode === "iterate" ? "Iterate" : "Fresh"}) →
                </button>
              </div>
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
