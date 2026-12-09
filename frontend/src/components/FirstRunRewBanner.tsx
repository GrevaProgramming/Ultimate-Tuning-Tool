import { useEffect, useState } from "react";
import { api, RewDetectionStatus, RewInstallProgress } from "../api/client";
import { DetailFlap } from "./Disclosure";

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

  const handleInstallVerified = async () => {
    setErr(null);
    try {
      const started = await api.installVerifiedRew();
      setInstallProg(started);
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    }
  };

  const handleDismissVersionWarning = async () => {
    const ver = status.rew_version || status.installed_version || "";
    if (!ver) return;
    setBusy(true);
    setErr(null);
    try {
      const updated = await api.dismissRewVersionWarning(ver);
      onStatusChange(updated);
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  };

  const isInstallingRew =
    installProg?.state === "downloading" || installProg?.state === "installing";

  const showVersionGuard = Boolean(status.version_mismatch && !status.version_warning_dismissed);

  if (status.api_reachable) {
    return (
      <div style={{ display: "flex", flexDirection: "column", gap: "0.45rem" }}>
        <div className="status-line">
          <span>
            <span className="step-dot ok" style={{ display: "inline-block", marginRight: "0.45rem" }} />
            REW Connected — {status.rew_version || "REST API Active"}
          </span>
          <span className="mono">{status.api_url}</span>
        </div>

        {showVersionGuard && (
          <div className="banner warn" style={{ flexDirection: "column", alignItems: "stretch", gap: "0.45rem" }}>
            <div style={{ fontSize: "0.84rem" }}>
              <strong>Untested REW Version:</strong>{" "}
              {status.version_warning ||
                `REW ${status.rew_version} detected — UTT is verified on REW v${status.verified_rew_version || "5.40 beta 152"}. Newer REW updates can break API sweeps.`}
            </div>
            {installProg && installProg.state !== "idle" && (
              <div className="muted mono" style={{ fontSize: "0.76rem" }}>
                {installProg.message} ({installProg.progress_pct}%)
              </div>
            )}
            {err && <div style={{ color: "var(--danger)", fontSize: "0.82rem" }}>{err}</div>}
            <div className="row" style={{ gap: "0.5rem", flexWrap: "wrap" }}>
              <button
                type="button"
                className="btn sm primary"
                disabled={busy || isInstallingRew}
                onClick={handleInstallVerified}
              >
                {isInstallingRew ? "Installing Verified REW..." : "Install Verified REW Version"}
              </button>
              <button
                type="button"
                className="btn sm"
                disabled={busy || isInstallingRew}
                onClick={handleDismissVersionWarning}
              >
                Continue Anyway
              </button>
            </div>
          </div>
        )}
      </div>
    );
  }

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: "0.4rem" }}>
      <div className={`banner ${status.found && status.api_supported !== false ? "warn" : "danger"}`}>
        <div style={{ flex: "1 1 280px" }}>
          <strong style={{ color: "var(--text-heading)" }}>
            {status.found ? "REW Detected — API Offline" : "Room EQ Wizard Not Found"}
          </strong>
          <span className="muted" style={{ marginLeft: "0.55rem", fontSize: "0.82rem" }}>
            {status.found
              ? `v${status.installed_version || "5.40+"} ready to launch`
              : "Auto-install REW v5.40+ to capture live sweeps"}
          </span>
          {installProg && installProg.state !== "idle" && (
            <div style={{ marginTop: "0.35rem" }}>
              <div className="muted mono" style={{ fontSize: "0.76rem" }}>
                {installProg.message} ({installProg.progress_pct}%)
              </div>
              <div
                style={{
                  width: "100%",
                  height: "3px",
                  background: "var(--bg-input)",
                  marginTop: "0.2rem",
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
          {err && <div style={{ color: "var(--danger)", fontSize: "0.82rem", marginTop: "0.25rem" }}>{err}</div>}
        </div>

        <div className="row">
          {status.found && status.api_supported !== false ? (
            <button className="btn primary" onClick={handleLaunch} disabled={busy || isInstallingRew}>
              {busy ? "Starting REW..." : "Launch REW (-api)"}
            </button>
          ) : (
            <button className="btn primary" onClick={handleAutoInstall} disabled={busy || isInstallingRew}>
              {isInstallingRew ? "Installing REW..." : "Install REW (1-Click)"}
            </button>
          )}
        </div>
      </div>

      <DetailFlap summary="Manual Path / Download">
        <div className="row" style={{ gap: "0.5rem" }}>
          <input
            type="text"
            placeholder="C:\Program Files\REW\roomeqwizard.exe"
            value={manualPath}
            onChange={(e) => setManualPath(e.target.value)}
            style={{ flex: "1 1 260px" }}
          />
          <button className="btn sm" onClick={handleSetPath} disabled={busy || isInstallingRew || !manualPath.trim()}>
            Set Path
          </button>
          <a className="btn sm" href={status.download_url} target="_blank" rel="noreferrer">
            Download Manually
          </a>
        </div>
        {status.executable_path && (
          <div className="muted mono" style={{ fontSize: "0.75rem", marginTop: "0.45rem" }}>
            Detected: {status.executable_path}
          </div>
        )}
      </DetailFlap>
    </div>
  );
}
