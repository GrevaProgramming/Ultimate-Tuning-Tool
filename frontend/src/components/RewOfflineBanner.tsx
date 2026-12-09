import { useState } from "react";
import { api, RewDetectionStatus } from "../api/client";

interface Props {
  visible: boolean;
  onLaunched?: (status: RewDetectionStatus) => void;
  onGoToSetup?: () => void;
}

export function RewOfflineBanner({ visible, onLaunched, onGoToSetup }: Props) {
  const [launching, setLaunching] = useState(false);
  const [launchErr, setLaunchErr] = useState<string | null>(null);

  if (!visible) return null;

  const handleLaunch = async () => {
    setLaunchErr(null);
    setLaunching(true);
    try {
      const status = await api.launchRew();
      onLaunched?.(status);
    } catch (ex) {
      setLaunchErr(ex instanceof Error ? ex.message : String(ex));
    } finally {
      setLaunching(false);
    }
  };

  return (
    <div
      className="banner warn"
      role="alert"
      style={{ flexDirection: "column", alignItems: "flex-start", gap: "0.45rem" }}
    >
      <div>
        <strong>Please launch REW first in the Setup tab.</strong>{" "}
        <span style={{ opacity: 0.9 }}>
          Room EQ Wizard is not currently running on 127.0.0.1:4735, so measurements cannot start yet.
        </span>
      </div>
      <div className="row" style={{ gap: "0.5rem", flexWrap: "wrap" }}>
        <button type="button" className="btn sm primary" disabled={launching} onClick={handleLaunch}>
          {launching ? "Launching REW..." : "Launch REW"}
        </button>
        {onGoToSetup && (
          <button type="button" className="btn sm" disabled={launching} onClick={onGoToSetup}>
            Go to Setup Tab →
          </button>
        )}
      </div>
      {launchErr && (
        <div style={{ fontSize: "0.78rem", color: "#ff8ca0" }}>
          Could not launch REW automatically: {launchErr}
        </div>
      )}
    </div>
  );
}
