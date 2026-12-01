import { ChangeEvent, useEffect, useRef, useState } from "react";
import { api, PresetSnapshotRecord } from "../api/client";
import { fileToBase64 } from "./PresetBackupPrompt";

interface Props {
  sessionId: string;
}

export function PresetVaultPanel({ sessionId }: Props) {
  const [snapshots, setSnapshots] = useState<PresetSnapshotRecord[]>([]);
  const [filterMode, setFilterMode] = useState<"all" | "starred">("all");
  const [customTitle, setCustomTitle] = useState("");
  const [starOnUpload, setStarOnUpload] = useState(false);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const inputRef = useRef<HTMLInputElement | null>(null);

  const load = async () => {
    try {
      const list = await api.listPresets(sessionId, false);
      setSnapshots(list);
    } catch (ex) {
      setErr(ex instanceof Error ? ex.message : String(ex));
    }
  };

  useEffect(() => {
    load();
  }, [sessionId]);

  const handleUpload = async (e: ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    if (!file) return;
    setBusy(true);
    setErr(null);
    try {
      const b64 = await fileToBase64(file);
      await api.uploadPreset(sessionId, {
        title: customTitle.trim() || undefined,
        step_tag: "manual",
        filename: file.name,
        content_base64: b64,
        starred: starOnUpload,
      });
      setCustomTitle("");
      await load();
    } catch (ex) {
      setErr(ex instanceof Error ? ex.message : String(ex));
    } finally {
      setBusy(false);
      if (inputRef.current) inputRef.current.value = "";
    }
  };

  const handleToggleStar = async (rec: PresetSnapshotRecord) => {
    try {
      const updated = await api.updatePreset(sessionId, rec.snapshot_id, { starred: !rec.starred });
      setSnapshots((prev) => prev.map((s) => (s.snapshot_id === updated.snapshot_id ? updated : s)));
    } catch (ex) {
      setErr(ex instanceof Error ? ex.message : String(ex));
    }
  };

  const handleDelete = async (snapshotId: string) => {
    try {
      await api.deletePreset(sessionId, snapshotId);
      setSnapshots((prev) => prev.filter((s) => s.snapshot_id !== snapshotId));
    } catch (ex) {
      setErr(ex instanceof Error ? ex.message : String(ex));
    }
  };

  const starredCount = snapshots.filter((s) => s.starred).length;
  const visible = filterMode === "starred" ? snapshots.filter((s) => s.starred) : snapshots;

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: "0.75rem" }}>
      <div className="row" style={{ justifyContent: "space-between" }}>
        <div>
          <strong>DSP Preset Vault &amp; Saved Setups</strong>
          <div className="muted" style={{ fontSize: "0.8rem" }}>
            Stores up to 20 rolling snapshots automatically. Star (★) any setup to keep it permanently.
          </div>
        </div>
        <div className="utt-tabs">
          <button
            type="button"
            className={`utt-tab ${filterMode === "all" ? "active" : ""}`}
            onClick={() => setFilterMode("all")}
          >
            All Snapshots ({snapshots.length})
          </button>
          <button
            type="button"
            className={`utt-tab ${filterMode === "starred" ? "active" : ""}`}
            onClick={() => setFilterMode("starred")}
          >
            ★ Saved Setups ({starredCount})
          </button>
        </div>
      </div>

      <div className="ch-row" style={{ gap: "0.5rem" }}>
        <input
          type="text"
          placeholder="Optional snapshot label (e.g. SQ Daily Tune v3)"
          value={customTitle}
          onChange={(e) => setCustomTitle(e.target.value)}
          style={{ flex: "1 1 220px" }}
        />
        <label className="row" style={{ fontSize: "0.8rem", gap: "0.35rem", cursor: "pointer" }}>
          <input type="checkbox" checked={starOnUpload} onChange={(e) => setStarOnUpload(e.target.checked)} />
          <span>★ Always Keep</span>
        </label>
        <input
          ref={inputRef}
          type="file"
          accept=".afpx,.xml,.json,.bin,.txt,.dsp,.zip"
          style={{ display: "none" }}
          onChange={handleUpload}
        />
        <button type="button" className="btn primary sm" disabled={busy} onClick={() => inputRef.current?.click()}>
          {busy ? "Uploading..." : "Upload Preset File"}
        </button>
      </div>

      {err && <div className="banner danger">{err}</div>}

      {visible.length === 0 ? (
        <div className="muted" style={{ fontSize: "0.83rem", padding: "0.5rem 0" }}>
          {filterMode === "starred"
            ? "No starred setups yet — click ☆ on any snapshot to mark it as Always Keep."
            : "No DSP preset snapshots saved yet for this vehicle."}
        </div>
      ) : (
        <div style={{ display: "flex", flexDirection: "column", gap: "0.4rem" }}>
          {visible.map((rec) => (
            <div key={rec.snapshot_id} className="ch-row">
              <div style={{ flex: "1 1 280px" }}>
                <div className="row" style={{ gap: "0.45rem" }}>
                  <button
                    type="button"
                    className="btn sm"
                    title={rec.starred ? "Starred (Protected from 20-item limit)" : "Star to Always Keep"}
                    onClick={() => handleToggleStar(rec)}
                    style={{
                      color: rec.starred ? "var(--warn)" : "var(--text-muted)",
                      borderColor: rec.starred ? "var(--warn)" : undefined,
                    }}
                  >
                    {rec.starred ? "★ Keep" : "☆ Star"}
                  </button>
                  <strong>{rec.title}</strong>
                  <span className="badge muted">{rec.original_filename}</span>
                </div>
                <div className="muted mono" style={{ fontSize: "0.75rem", marginTop: "0.2rem" }}>
                  {(rec.size_bytes / 1024).toFixed(1)} KB · {new Date(rec.created_at).toLocaleString()}
                </div>
              </div>
              <div className="row" style={{ gap: "0.4rem" }}>
                <a className="btn sm" href={api.getPresetDownloadUrl(sessionId, rec.snapshot_id)} download>
                  Download
                </a>
                <button type="button" className="btn sm danger" onClick={() => handleDelete(rec.snapshot_id)}>
                  Delete
                </button>
              </div>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}
