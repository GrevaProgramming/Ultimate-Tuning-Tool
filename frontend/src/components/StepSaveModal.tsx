import { ChangeEvent, useRef, useState } from "react";
import { api } from "../api/client";
import { fileToBase64 } from "./PresetBackupPrompt";

const saveOptOutKey = (sessionId: string) => `utt_save_prompt_skip_${sessionId}`;

export function isSavePromptDisabled(sessionId: string): boolean {
  try {
    return window.sessionStorage.getItem(saveOptOutKey(sessionId)) === "1";
  } catch {
    return false;
  }
}

export function setSavePromptDisabled(sessionId: string, disabled: boolean): void {
  try {
    if (disabled) window.sessionStorage.setItem(saveOptOutKey(sessionId), "1");
    else window.sessionStorage.removeItem(saveOptOutKey(sessionId));
  } catch {
    // ignore storage errors
  }
}

export interface PendingStepTransition {
  fromStep: number;
  toStep: number;
  toTitle: string;
  fromTitle: string;
  reason: "enter" | "complete";
}

interface Props {
  sessionId: string;
  pending: PendingStepTransition | null;
  onCancel: () => void;
  onProceed: () => void;
}

export function StepSaveModal({ sessionId, pending, onCancel, onProceed }: Props) {
  const [dontAsk, setDontAsk] = useState(false);
  const [busy, setBusy] = useState(false);
  const [savedNote, setSavedNote] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const fileRef = useRef<HTMLInputElement | null>(null);

  if (!pending) return null;

  const finishAndProceed = () => {
    if (dontAsk) setSavePromptDisabled(sessionId, true);
    setSavedNote(null);
    setErr(null);
    onProceed();
  };

  const handleUploadPreset = async (e: ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    if (!file) return;
    setBusy(true);
    setErr(null);
    try {
      const b64 = await fileToBase64(file);
      const stepTag = pending.reason === "complete" ? `after_step_${pending.fromStep}` : `before_step_${pending.toStep}`;
      await api.uploadPreset(sessionId, {
        step_tag: stepTag,
        filename: file.name,
        content_base64: b64,
      });
      setSavedNote(`Saved ${file.name} to Preset Vault.`);
    } catch (ex) {
      setErr(ex instanceof Error ? ex.message : String(ex));
    } finally {
      setBusy(false);
      if (fileRef.current) fileRef.current.value = "";
    }
  };

  return (
    <div role="dialog" aria-modal="true" aria-label="Save Progress Check" className="utt-modal-backdrop">
      <div className="utt-modal-card">
        <div className="row" style={{ justifyContent: "space-between" }}>
          <span className="badge info">Save Checkpoint</span>
          <button type="button" className="btn sm" onClick={onCancel}>
            Stay Here
          </button>
        </div>

        <h3 style={{ margin: 0, fontSize: "1.08rem", color: "var(--text-heading)" }}>
          {pending.reason === "complete"
            ? `Finished ${pending.fromTitle} — save your work before moving to ${pending.toTitle}?`
            : `Do you want to save your work thus far before starting ${pending.toTitle}?`}
        </h3>

        <div className="muted" style={{ fontSize: "0.84rem" }}>
          Upload your hardware DSP preset snapshot to the Preset Vault or download a session backup so you can roll
          back cleanly if you ever want to compare earlier settings.
        </div>

        {savedNote && <div className="banner ok">{savedNote}</div>}
        {err && <div className="banner danger">{err}</div>}

        <input
          ref={fileRef}
          type="file"
          accept=".afpx,.xml,.json,.bin,.txt,.dsp,.zip"
          style={{ display: "none" }}
          onChange={handleUploadPreset}
        />

        <div className="row" style={{ gap: "0.5rem", flexWrap: "wrap" }}>
          <button type="button" className="btn" disabled={busy} onClick={() => fileRef.current?.click()}>
            {busy ? "Uploading..." : "Upload DSP Preset"}
          </button>
          <a
            className="btn"
            href={api.getSessionBackupUrl(sessionId)}
            download
            onClick={() => setSavedNote("Session backup downloaded.")}
          >
            Download Session Backup (.utt.zip)
          </a>
        </div>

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
            <input type="checkbox" checked={dontAsk} onChange={(e) => setDontAsk(e.target.checked)} />
            <span>Don&apos;t ask again this session</span>
          </label>

          <button type="button" className="btn primary" onClick={finishAndProceed}>
            {savedNote ? `Continue to ${pending.toTitle} →` : `Continue Without Saving →`}
          </button>
        </div>
      </div>
    </div>
  );
}
