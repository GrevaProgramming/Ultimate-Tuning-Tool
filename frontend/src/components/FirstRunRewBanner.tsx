import { useEffect, useState } from "react";
import { api, RewDetectionStatus, RewInstallProgress } from "../api/client";

interface Props {
  status: RewDetectionStatus | null;
  onStatusChange: (status: RewDetectionStatus) => void;
}

export function FirstRunRewBanner({ status, onStatusChange }: Props) {
  const [manualPath, setManualPath] = useState("");
  const [busy, setBusy] = useState(false);
  const [installProg, setInstallProg] = useState<RewInstallProgress | null>(null);
  const [err, setErr] = useState<string | null>(null);

  useEffect(() => {
    if (!installProg || (installProg.state !== "downloading" && installProg.state !== "installing")) {
      return;
    }
    const timer = window.setInterval(async () => {
      try {
        const next = await api.getRewAutoInstallStatus();
        setInstallProg(next);
        if (next.state === "done") {
          window.clearInterval(timer);
          const refreshed = await api.getRewStatus();
          onStatusChange(refreshed);
        } else if (next.state === "error") {
          window.clearInterval(timer);
          setErr(next.error || next.message);
        }
      } catch {
        // ignore transient poll error
      }
    }, 800);
    return () => window.clearInterval(timer);
  }, [installProg?.state]);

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

  const handleAutoInstall = async () => {
    setErr(null);
    try {
      const started = await api.startRewAutoInstall();
      setInstallProg(started);
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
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

  const isInstallingRew =
    installProg?.state === "downloading" || installProg?.state === "installing";

  return (
    <div className={`banner ${status.found && status.api_supported !== false ? "warn" : "danger"}`}>
      <div style={{ flex: "1 1 360px" }}>
        <strong>{status.found ? "REW Detected — API Offline" : "Room EQ Wizard (REW) Not Found"}</strong>
        <div className="muted">
          {status.prompt_message ||
            `Found REW ${status.installed_version || ""} at ${status.executable_path}. Click Launch REW (-api) to connect.`}
        </div>
        {installProg && installProg.state !== "idle" && (
          <div style={{ marginTop: "0.45rem" }}>
            <div className="muted" style={{ fontSize: "0.83rem" }}>
              {installProg.message} ({installProg.progress_pct}%)
            </div>
            <div
              style={{
                width: "100%",
                height: "6px",
                background: "rgba(15,23,42,0.55)",
                borderRadius: "999px",
                marginTop: "0.25rem",
                overflow: "hidden",
              }}
            >
              <div
                style={{
                  width: `${installProg.progress_pct}%`,
                  height: "100%",
                  background: installProg.state === "error" ? "var(--danger)" : "var(--accent)",
                  transition: "width 0.25s ease",
                }}
              />
            </div>
          </div>
        )}
        {err && <div style={{ color: "var(--danger)", fontSize: "0.85rem", marginTop: "0.3rem" }}>{err}</div>}
      </div>
      <div className="row">
        {status.found && status.api_supported !== false ? (
          <button className="btn primary" onClick={handleLaunch} disabled={busy || isInstallingRew}>
            {busy ? "Starting REW..." : "Launch REW (-api)"}
          </button>
        ) : (
          <button className="btn primary" onClick={handleAutoInstall} disabled={busy || isInstallingRew}>
            {isInstallingRew ? "Installing REW..." : "Auto-Install REW v5.40+ (1-Click)"}
          </button>
        )}
        <a
          className="btn"
          href={status.download_url}
          target="_blank"
          rel="noreferrer"
          style={{ textDecoration: "none" }}
        >
          Manual Download
        </a>
        <input
          type="text"
          placeholder="C:\Program Files\REW\roomeqwizard.exe"
          value={manualPath}
          onChange={(e) => setManualPath(e.target.value)}
          style={{ minWidth: "220px" }}
        />
        <button className="btn" onClick={handleSetPath} disabled={busy || isInstallingRew || !manualPath.trim()}>
          Set Path
        </button>
      </div>
    </div>
  );
}
