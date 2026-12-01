import { ChangeEvent, useRef, useState } from "react";
import { api, PresetSnapshotRecord } from "../api/client";

interface Props {
  sessionId: string;
  stepTag: string;
  promptText: string;
  onSaved?: (rec: PresetSnapshotRecord) => void;
}

export async function fileToBase64(file: File): Promise<string> {
  const buf = await file.arrayBuffer();
  const bytes = new Uint8Array(buf);
  let bin = "";
  for (let i = 0; i < bytes.length; i++) {
    bin += String.fromCharCode(bytes[i]);
  }
  return btoa(bin);
}

export function PresetBackupPrompt({ sessionId, stepTag, promptText, onSaved }: Props) {
  const [dismissed, setDismissed] = useState(false);
  const [busy, setBusy] = useState(false);
  const [saved, setSaved] = useState<PresetSnapshotRecord | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const fileRef = useRef<HTMLInputElement | null>(null);

  if (dismissed) return null;

  const handleFile = async (e: ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    if (!file) return;
    setBusy(true);
    setErr(null);
    try {
      const b64 = await fileToBase64(file);
      const rec = await api.uploadPreset(sessionId, {
        step_tag: stepTag,
        filename: file.name,
        content_base64: b64,
      });
      setSaved(rec);
      onSaved?.(rec);
    } catch (ex) {
      setErr(ex instanceof Error ? ex.message : String(ex));
    } finally {
      setBusy(false);
      if (fileRef.current) fileRef.current.value = "";
    }
  };

  return (
    <div
      className="ch-row"
      style={{
        padding: "0.5rem 0.75rem",
        fontSize: "0.82rem",
        justifyContent: "space-between",
        background: "rgba(255, 255, 255, 0.02)",
      }}
    >
      <div className="row" style={{ gap: "0.5rem", flex: "1 1 260px" }}>
        <span className="badge info">Preset Vault</span>
        <span>
          {saved ? (
            <>
              Saved <strong>{saved.title}</strong> ({saved.original_filename})
            </>
          ) : (
            promptText
          )}
        </span>
        {err && <span style={{ color: "var(--danger)" }}>{err}</span>}
      </div>

      <div className="row" style={{ gap: "0.4rem" }}>
        <input
          ref={fileRef}
          type="file"
          accept=".afpx,.xml,.json,.bin,.txt,.dsp,.zip"
          style={{ display: "none" }}
          onChange={handleFile}
        />
        <button type="button" className="btn sm" disabled={busy} onClick={() => fileRef.current?.click()}>
          {busy ? "Saving..." : saved ? "Save Another" : "Upload Preset"}
        </button>
        {!saved && (
          <button type="button" className="btn sm" onClick={() => setDismissed(true)}>
            Skip (Proceed)
          </button>
        )}
      </div>
    </div>
  );
}
