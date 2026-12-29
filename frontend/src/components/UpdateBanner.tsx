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
    setStatusMsg("Downloading update...");
    try {
      const res = await api.installAppUpdate(
        update.installer_url,
        update.asset_name || "UTT-Setup-update.exe",
        update.expected_sha256
      );
      setStatusMsg(
        res.launched
          ? "Installer launched — restarting UTT shortly."
          : `Downloaded update to ${res.installer_path}.`
      );
    } catch (ex) {
      setErr(ex instanceof Error ? ex.message : String(ex));
      setStatusMsg(null);
    } finally {
      setInstalling(false);
    }
  };

  return (
    <div className="banner info">
      <div className="row" style={{ gap: "0.5rem" }}>
        <strong className="mono" style={{ color: "var(--text-heading)" }}>
          UTT v{update.latest_version} available
        </strong>
        <span className="badge muted">Current v{update.current_version}</span>
        {statusMsg && <span style={{ fontSize: "0.82rem", color: "var(--ok-dot)" }}>{statusMsg}</span>}
        {err && <span style={{ fontSize: "0.82rem", color: "var(--danger)" }}>{err}</span>}
      </div>
      <div className="row" style={{ gap: "0.4rem" }}>
        {update.installer_url && (
          <button className="btn sm primary" onClick={handleInstall} disabled={installing}>
            {installing ? "Updating..." : "Update Now"}
          </button>
        )}
        {update.release_url && (
          <a className="btn sm" href={update.release_url} target="_blank" rel="noreferrer">
            Notes
          </a>
        )}
        <button
          className="btn sm"
          aria-label="Dismiss update"
          onClick={() => setDismissed(true)}
          disabled={installing}
        >
          ×
        </button>
      </div>
    </div>
  );
}
