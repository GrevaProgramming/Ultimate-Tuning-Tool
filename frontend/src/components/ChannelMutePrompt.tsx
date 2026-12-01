import { useEffect, useState } from "react";
import { api } from "../api/client";

export interface MutePromptTarget {
  targetLabel: string;
  channelId?: string;
  pairKey?: string;
  timingRefChannelId?: string | null;
  timingRefLabel?: string | null;
  actionLabel?: string;
  onReady: () => unknown | Promise<unknown>;
}

const storageKey = (sessionId: string) => `utt_fast_mode_${sessionId}`;

export function isFastModeEnabled(sessionId: string): boolean {
  try {
    return window.sessionStorage.getItem(storageKey(sessionId)) === "1";
  } catch {
    return false;
  }
}

export function setFastModeEnabled(sessionId: string, enabled: boolean): void {
  try {
    if (enabled) {
      window.sessionStorage.setItem(storageKey(sessionId), "1");
    } else {
      window.sessionStorage.removeItem(storageKey(sessionId));
    }
  } catch {
    // ignore storage errors
  }
}

interface Props {
  sessionId: string;
  target: MutePromptTarget | null;
  onClose: () => void;
  onFastModeChange?: (enabled: boolean) => void;
}

export function ChannelMutePrompt({ sessionId, target, onClose, onFastModeChange }: Props) {
  const [helpMode, setHelpMode] = useState(false);
  const [playingId, setPlayingId] = useState(false);
  const [statusNote, setStatusNote] = useState<string | null>(null);
  const [fastMode, setFastMode] = useState<boolean>(() => isFastModeEnabled(sessionId));
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    setHelpMode(false);
    setPlayingId(false);
    setStatusNote(null);
  }, [target]);

  if (!target) return null;

  const stopNoise = async () => {
    try {
      await api.stopSignal();
    } catch {
      // ignore if nothing playing
    }
    setPlayingId(false);
  };

  const handleStartHelpMe = async () => {
    setHelpMode(true);
    setStatusNote(null);
    try {
      const res = await api.startChannelIdPink(sessionId, {
        channel_id: target.channelId,
        pair_key: target.pairKey,
      });
      setPlayingId(true);
      setStatusNote(
        `Playing quiet pink noise (${res.highpass_hz.toFixed(0)} Hz HPF @ ${res.level_dbfs.toFixed(0)} dBFS) for ${res.target_label}.`
      );
    } catch (ex) {
      setStatusNote(ex instanceof Error ? ex.message : String(ex));
    }
  };

  const handleConfirmYes = async () => {
    setBusy(true);
    await stopNoise();
    setFastModeEnabled(sessionId, fastMode);
    onFastModeChange?.(fastMode);
    const fn = target.onReady;
    onClose();
    try {
      await fn();
    } finally {
      setBusy(false);
    }
  };

  const handleNoCancel = async () => {
    await stopNoise();
    onClose();
  };

  const hasAcousticRef = Boolean(
    target.timingRefLabel && !target.timingRefLabel.toLowerCase().includes("loopback")
  );
  const sameAsRef = Boolean(
    target.channelId && target.timingRefChannelId && target.channelId === target.timingRefChannelId
  );

  return (
    <div role="dialog" aria-modal="true" aria-label="Did you mute all other speakers?" className="utt-modal-backdrop">
      <div className="utt-modal-card">
        <div className="row" style={{ justifyContent: "space-between" }}>
          <span className="badge info">Pre-Measurement Speaker Check</span>
          <span className="muted" style={{ fontSize: "0.78rem" }}>
            {target.targetLabel}
          </span>
        </div>

        <h3 style={{ margin: 0, fontSize: "1.12rem", color: "var(--text-heading)" }}>
          Did you mute all other speakers?
        </h3>

        <div style={{ fontSize: "0.88rem", color: "var(--text)", lineHeight: 1.5 }}>
          {hasAcousticRef && !sameAsRef ? (
            <>
              Mute every channel in your DSP software except <strong>{target.targetLabel}</strong> (being measured)
              and <strong>{target.timingRefLabel}</strong> (acoustic timing reference chirp).
            </>
          ) : (
            <>
              Mute every channel in your DSP software except <strong>{target.targetLabel}</strong> so only the target
              speaker plays.
            </>
          )}
        </div>

        {helpMode && (
          <div className="banner info" style={{ flexDirection: "column", alignItems: "stretch", gap: "0.5rem" }}>
            <strong>Verify Only {target.targetLabel} Is Audible</strong>
            <div className="muted" style={{ fontSize: "0.82rem" }}>
              Listen closely inside the car while quiet pink noise plays. Put your ear near the other grilles to
              confirm no other speaker is leaking audio, then press confirm below.
            </div>
            {statusNote && (
              <div className="muted mono" style={{ fontSize: "0.76rem" }}>
                {statusNote}
              </div>
            )}
            <div className="row" style={{ justifyContent: "space-between", gap: "0.45rem" }}>
              <button
                type="button"
                className={`btn sm ${playingId ? "danger" : ""}`}
                onClick={playingId ? stopNoise : handleStartHelpMe}
              >
                {playingId ? "Stop Noise" : "Replay Quiet Pink Noise"}
              </button>
              <button type="button" className="btn sm primary" disabled={busy} onClick={handleConfirmYes}>
                Only {target.targetLabel} Is Audible — Start
              </button>
            </div>
          </div>
        )}

        <div
          className="row"
          style={{
            justifyContent: "space-between",
            borderTop: "1px solid var(--border-hairline)",
            paddingTop: "0.65rem",
            flexWrap: "wrap",
            gap: "0.5rem",
          }}
        >
          <label className="row" style={{ fontSize: "0.78rem", gap: "0.35rem", cursor: "pointer", color: "var(--text-muted)" }}>
            <input type="checkbox" checked={fastMode} onChange={(e) => setFastMode(e.target.checked)} />
            <span>Don&apos;t ask again this session</span>
          </label>

          <div className="row" style={{ gap: "0.45rem" }}>
            <button type="button" className="btn" onClick={handleNoCancel}>
              No
            </button>
            <button type="button" className="btn" onClick={handleStartHelpMe}>
              Help Me
            </button>
            <button type="button" className="btn primary" disabled={busy} onClick={handleConfirmYes}>
              Yes
            </button>
          </div>
        </div>
      </div>
    </div>
  );
}
