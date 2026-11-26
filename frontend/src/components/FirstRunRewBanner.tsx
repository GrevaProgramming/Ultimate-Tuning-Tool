import { useState } from "react";
import { api, RewDetectionStatus } from "../api/client";

interface Props {
  status: RewDetectionStatus | null;
  onStatusChange: (status: RewDetectionStatus) => void;
}

export function FirstRunRewBanner({ status, onStatusChange }: Props) {
  const [manualPath, setManualPath] = useState("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);

  if (!status) return null;

  const handleLaunch = async () => {
    setBusy(true);
    setErr(null);
    try {
      const updated = await api.launchRew();
      onStatusChange(updated);
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  };

  const handleSetPath = async () => {
    if (!manualPath.trim()) return;
    setBusy(true);
    setErr(null);
    try {
      const updated = await api.setRewPath(manualPath.trim());
      onStatusChange(updated);
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  };

  if (status.api_reachable) {
    return (
      <div className="banner ok">
        <div>
          <strong>REW Connected</strong> — {status.rew_version || "REST API Active"} ({status.api_url})
        </div>
        <span className="badge ok">API Ready</span>
      </div>
    );
  }

  return (
    <div className={`banner ${status.found && status.api_supported !== false ? "warn" : "danger"}`}>
      <div style={{ flex: "1 1 360px" }}>
        <strong>{status.found ? "REW Detected — API Offline" : "Room EQ Wizard (REW) Not Found"}</strong>
        <div className="muted">
          {status.prompt_message ||
            `Found REW ${status.installed_version || ""} at ${status.executable_path}. Click Launch REW (-api) to connect.`}
        </div>
        {err && <div style={{ color: "var(--danger)", fontSize: "0.85rem", marginTop: "0.3rem" }}>{err}</div>}
      </div>
      <div className="row">
        {status.found && status.api_supported !== false && (
          <button className="btn primary" onClick={handleLaunch} disabled={busy}>
            {busy ? "Starting REW..." : "Launch REW (-api)"}
          </button>
        )}
        <a
          className="btn"
          href={status.download_url}
          target="_blank"
          rel="noreferrer"
          style={{ textDecoration: "none" }}
        >
          Download REW 5.40+
        </a>
        <input
          type="text"
          placeholder="C:\Program Files\REW\roomeqwizard.exe"
          value={manualPath}
          onChange={(e) => setManualPath(e.target.value)}
          style={{ minWidth: "240px" }}
        />
        <button className="btn" onClick={handleSetPath} disabled={busy || !manualPath.trim()}>
          Set Path
        </button>
      </div>
    </div>
  );
}
