import { useEffect, useState } from "react";
import { api, AppUpdateCheckResult } from "../api/client";

export function UpdateBanner() {
  const [update, setUpdate] = useState<AppUpdateCheckResult | null>(null);
  const [dismissed, setDismissed] = useState(false);
  const [installing, setInstalling] = useState(false);
  const [statusMsg, setStatusMsg] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);

  useEffect(() => {
    api
      .checkAppUpdate()
      .then((res) => {
        if (res.update_available) setUpdate(res);
      })
      .catch(() => {});
  }, []);

  if (!update || !update.update_available || dismissed) return null;

  const handleInstall = async () => {
    if (!update.installer_url) return;
    setInstalling(true);
    setErr(null);
    setStatusMsg("Downloading update installer...");
    try {
      const res = await api.installAppUpdate(
        update.installer_url,
        update.asset_name || "UTT-Setup-update.exe"
      );
      setStatusMsg(
        res.launched
          ? "Installer launched — Ultimate Tuning Tool will close briefly and restart with the new version."
          : `Downloaded update to ${res.installer_path}. Run it to complete installation.`
      );
    } catch (ex) {
      setErr(ex instanceof Error ? ex.message : String(ex));
      setStatusMsg(null);
    } finally {
      setInstalling(false);
    }
  };

  return (
    <div className="banner info" style={{ justifyContent: "space-between", marginBottom: "0.75rem" }}>
      <div style={{ flex: "1 1 320px" }}>
        <strong>New UTT Update Available: v{update.latest_version}</strong>{" "}
        <span className="badge ok">Current: v{update.current_version}</span>
        {update.release_name && (
          <div className="muted" style={{ fontSize: "0.84rem", marginTop: "0.2rem" }}>
            {update.release_name}
          </div>
        )}
        {statusMsg && <div style={{ color: "var(--ok)", fontSize: "0.85rem", marginTop: "0.25rem" }}>{statusMsg}</div>}
        {err && <div style={{ color: "var(--danger)", fontSize: "0.85rem", marginTop: "0.25rem" }}>{err}</div>}
      </div>
      <div className="row" style={{ gap: "0.45rem" }}>
        {update.installer_url && (
          <button className="btn primary" onClick={handleInstall} disabled={installing}>
            {installing ? "Updating..." : "Update Now (Auto-Install)"}
          </button>
        )}
        {update.release_url && (
          <a
            className="btn"
            href={update.release_url}
            target="_blank"
            rel="noreferrer"
            style={{ textDecoration: "none" }}
          >
            Release Notes
          </a>
        )}
        <button className="btn" onClick={() => setDismissed(true)} disabled={installing}>
          Dismiss
        </button>
      </div>
    </div>
  );
}
