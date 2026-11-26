import { ChangeEvent, useEffect, useRef, useState } from "react";
import { api, RewDetectionStatus, TuningSession } from "./api/client";
import { AmbientDitherBackdrop } from "./components/AmbientDitherBackdrop";
import { FirstRunRewBanner } from "./components/FirstRunRewBanner";
import { PrerequisiteAlert } from "./components/PrerequisiteAlert";
import { UpdateBanner } from "./components/UpdateBanner";
import { Step0GainStaging } from "./steps/Step0GainStaging";
import { Step1HardwareSetup } from "./steps/Step1HardwareSetup";
import { Step2RawSweeps } from "./steps/Step2RawSweeps";
import { Step3NearfieldCrossover } from "./steps/Step3NearfieldCrossover";
import { Step4RulerAndLevels } from "./steps/Step4RulerAndLevels";
import { Step5ImpulseTa } from "./steps/Step5ImpulseTa";
import { Step6TargetAndMmm } from "./steps/Step6TargetAndMmm";
import { Step7UnsmoothedEq } from "./steps/Step7UnsmoothedEq";
import { Step8PhaseAlignment } from "./steps/Step8PhaseAlignment";
import { Step9IterationHub } from "./steps/Step9IterationHub";

const STEPS = [
  { id: 0, title: "Gain Staging" },
  { id: 1, title: "Hardware & Mic" },
  { id: 2, title: "Ambient & Raw MMM" },
  { id: 3, title: "Near-Field & HPF" },
  { id: 4, title: "Ruler TA & Levels" },
  { id: 5, title: "Impulse TA" },
  { id: 6, title: "Target Curve & LPF" },
  { id: 7, title: "Unsmoothed EQ" },
  { id: 8, title: "Phase Alignment" },
  { id: 9, title: "Verify & Export" },
];

export function App() {
  const [rewStatus, setRewStatus] = useState<RewDetectionStatus | null>(null);
  const [sessions, setSessions] = useState<TuningSession[]>([]);
  const [activeSession, setActiveSession] = useState<TuningSession | null>(null);
  const [activeStep, setActiveStep] = useState<number>(0);
  const [newVehicle, setNewVehicle] = useState("");
  const [useMock, setUseMock] = useState<boolean>(false);
  const [importErr, setImportErr] = useState<string | null>(null);
  const backupInputRef = useRef<HTMLInputElement | null>(null);

  const bootstrap = async () => {
    const [status, list] = await Promise.all([api.getRewStatus(), api.listSessions()]);
    setRewStatus(status);
    if (list.length > 0) {
      setSessions(list);
      setActiveSession(list[0]);
      setActiveStep(Math.min(9, list[0].current_step));
    } else {
      const created = await api.createSession("Daily Driver Tune", "My Vehicle");
      setSessions([created]);
      setActiveSession(created);
      setActiveStep(0);
    }
  };

  useEffect(() => {
    bootstrap();
  }, []);

  const handleCreateSession = async () => {
    const label = newVehicle.trim() || `Vehicle Tune ${sessions.length + 1}`;
    const created = await api.createSession(label, label);
    setSessions([created, ...sessions]);
    setActiveSession(created);
    setActiveStep(0);
    setNewVehicle("");
    const menu = document.getElementById("session-menu") as (HTMLElement & { hidePopover?: () => void }) | null;
    menu?.hidePopover?.();
  };

  const handleSessionUpdate = (updated: TuningSession) => {
    setActiveSession(updated);
    setSessions((prev) => prev.map((s) => (s.session_id === updated.session_id ? updated : s)));
  };

  const handleImportBackup = async (e: ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    if (!file) return;
    setImportErr(null);
    try {
      const buf = await file.arrayBuffer();
      const bytes = new Uint8Array(buf);
      let bin = "";
      for (let i = 0; i < bytes.length; i++) {
        bin += String.fromCharCode(bytes[i]);
      }
      const b64 = btoa(bin);
      const imported = await api.importSessionBackup(file.name, b64);
      setSessions((prev) => [imported, ...prev]);
      setActiveSession(imported);
      setActiveStep(Math.min(9, imported.current_step));
      const menu = document.getElementById("session-menu") as (HTMLElement & { hidePopover?: () => void }) | null;
      menu?.hidePopover?.();
    } catch (ex) {
      setImportErr(ex instanceof Error ? ex.message : String(ex));
    } finally {
      if (backupInputRef.current) backupInputRef.current.value = "";
    }
  };

  const menuTriggerAttrs = { popovertarget: "session-menu" } as Record<string, string>;
  const menuPopAttrs = { popover: "auto" } as Record<string, string>;

  return (
    <>
      <AmbientDitherBackdrop />
      <div className="app-shell">
        <aside className="sidebar">
          <div className="brand">
            <div>
              <h1>UTT</h1>
              <p>Ultimate Tuning Tool</p>
            </div>
            {useMock && <span className="badge warn">MOCK</span>}
          </div>

          <div className="session-box">
            <div className="session-bar">
              <select
                aria-label="Vehicle Session"
                value={activeSession?.session_id || ""}
                onChange={(e) => {
                  const found = sessions.find((s) => s.session_id === e.target.value);
                  if (found) {
                    setActiveSession(found);
                    setActiveStep(Math.min(9, found.current_step));
                  }
                }}
              >
                {sessions.map((s) => (
                  <option key={s.session_id} value={s.session_id}>
                    {s.name}
                  </option>
                ))}
              </select>
              <button
                type="button"
                className="icon-btn"
                title="Session options"
                aria-label="Session options"
                {...menuTriggerAttrs}
              >
                ⋯
              </button>
            </div>

            <div id="session-menu" className="utt-popover-menu" {...menuPopAttrs}>
              <div className="row" style={{ gap: "0.35rem" }}>
                <input
                  type="text"
                  placeholder="New vehicle name"
                  value={newVehicle}
                  onChange={(e) => setNewVehicle(e.target.value)}
                  style={{ flex: 1, minWidth: 0 }}
                />
                <button type="button" className="btn sm primary" onClick={handleCreateSession}>
                  New
                </button>
              </div>

              <div className="row" style={{ gap: "0.4rem" }}>
                {activeSession && (
                  <a
                    className="btn sm"
                    style={{ flex: 1 }}
                    href={api.getSessionBackupUrl(activeSession.session_id)}
                    download
                  >
                    Backup (.utt.zip)
                  </a>
                )}
                <input
                  ref={backupInputRef}
                  type="file"
                  accept=".zip"
                  style={{ display: "none" }}
                  onChange={handleImportBackup}
                />
                <button
                  type="button"
                  className="btn sm"
                  style={{ flex: 1 }}
                  onClick={() => backupInputRef.current?.click()}
                >
                  Import (.zip)
                </button>
              </div>

              <label
                className="row"
                style={{
                  fontSize: "0.8rem",
                  color: "var(--text-muted)",
                  cursor: "pointer",
                  paddingTop: "0.25rem",
                  borderTop: "1px solid var(--border-hairline)",
                }}
              >
                <input type="checkbox" checked={useMock} onChange={(e) => setUseMock(e.target.checked)} />
                <span>Demo / Offline Mock REW</span>
              </label>

              {importErr && <div style={{ color: "var(--danger)", fontSize: "0.78rem" }}>{importErr}</div>}
            </div>
          </div>

          <nav className="step-nav" aria-label="Tuning Workflow Steps">
            {STEPS.map((st) => {
              const done = activeSession?.completed_steps.includes(st.id);
              const dirty = activeSession?.dirty_steps.includes(st.id);
              return (
                <button
                  key={st.id}
                  type="button"
                  className={`step-btn ${activeStep === st.id ? "active" : ""}`}
                  onClick={() => setActiveStep(st.id)}
                >
                  <span>
                    <span className="step-num">{String(st.id).padStart(2, "0")}</span>
                    {st.title}
                  </span>
                  {dirty ? (
                    <span className="step-dot warn" title="Needs recheck" />
                  ) : done ? (
                    <span className="step-dot ok" title="Done" />
                  ) : null}
                </button>
              );
            })}
          </nav>
        </aside>

        <main className="main-scroll">
          <UpdateBanner />
          <FirstRunRewBanner status={rewStatus} onStatusChange={setRewStatus} />
          <PrerequisiteAlert session={activeSession} activeStep={activeStep} onJumpToStep={setActiveStep} />

          {activeSession && activeStep === 0 && (
            <Step0GainStaging
              session={activeSession}
              onSessionUpdate={handleSessionUpdate}
              onNext={() => setActiveStep(1)}
            />
          )}
          {activeSession && activeStep === 1 && (
            <Step1HardwareSetup
              session={activeSession}
              onSessionUpdate={handleSessionUpdate}
              onNext={() => setActiveStep(2)}
            />
          )}
          {activeSession && activeStep === 2 && (
            <Step2RawSweeps
              session={activeSession}
              useMock={useMock}
              onSessionUpdate={handleSessionUpdate}
              onNext={() => setActiveStep(3)}
            />
          )}
          {activeSession && activeStep === 3 && (
            <Step3NearfieldCrossover
              session={activeSession}
              useMock={useMock}
              onSessionUpdate={handleSessionUpdate}
              onNext={() => setActiveStep(4)}
            />
          )}
          {activeSession && activeStep === 4 && (
            <Step4RulerAndLevels
              session={activeSession}
              onSessionUpdate={handleSessionUpdate}
              onNext={() => setActiveStep(5)}
            />
          )}
          {activeSession && activeStep === 5 && (
            <Step5ImpulseTa
              session={activeSession}
              useMock={useMock}
              onSessionUpdate={handleSessionUpdate}
              onJumpToStep={(s) => setActiveStep(s)}
            />
          )}
          {activeSession && activeStep === 6 && (
            <Step6TargetAndMmm
              session={activeSession}
              useMock={useMock}
              onSessionUpdate={handleSessionUpdate}
              onNext={() => setActiveStep(7)}
            />
          )}
          {activeSession && activeStep === 7 && (
            <Step7UnsmoothedEq
              session={activeSession}
              onSessionUpdate={handleSessionUpdate}
              onNext={() => setActiveStep(8)}
            />
          )}
          {activeSession && activeStep === 8 && (
            <Step8PhaseAlignment
              session={activeSession}
              useMock={useMock}
              onSessionUpdate={handleSessionUpdate}
              onNext={() => setActiveStep(9)}
            />
          )}
          {activeSession && activeStep === 9 && (
            <Step9IterationHub
              session={activeSession}
              useMock={useMock}
              onSessionUpdate={handleSessionUpdate}
              onJumpToStep={(s) => setActiveStep(s)}
            />
          )}
        </main>
      </div>
    </>
  );
}

export default App;
