import { ChangeEvent, useEffect, useRef, useState } from "react";
import { api, RewDetectionStatus, TuningSession } from "./api/client";
import { FirstRunRewBanner } from "./components/FirstRunRewBanner";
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
  { id: 0, title: "0. Gain Staging", phase: "P2" },
  { id: 1, title: "1. Hardware & Topology", phase: "P2" },
  { id: 2, title: "2. Ambient & Raw MMM", phase: "P2" },
  { id: 3, title: "3. Near-Field & Lower Xover", phase: "P2" },
  { id: 4, title: "4. Ruler TA & Level Match", phase: "P2" },
  { id: 5, title: "5. 2-Pass Impulse TA", phase: "P2" },
  { id: 6, title: "6. Target Curve & Upper Xover", phase: "P3" },
  { id: 7, title: "7. Unsmoothed EQ Engine", phase: "P3" },
  { id: 8, title: "8. Phase Alignment", phase: "P3" },
  { id: 9, title: "9. Iteration Hub & APF", phase: "P4" },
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
      setActiveStep(Math.min(8, list[0].current_step));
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
    } catch (ex) {
      setImportErr(ex instanceof Error ? ex.message : String(ex));
    } finally {
      if (backupInputRef.current) backupInputRef.current.value = "";
    }
  };

  return (
    <div className="app-shell">
      <aside className="sidebar">
        <div className="brand">
          <h1>Ultimate Tuning Tool</h1>
          <p>UTT • Guided Car Audio DSP &amp; Acoustic Suite</p>
        </div>

        <div className="session-box">
          <label className="field">
            Vehicle Session
            <select
              value={activeSession?.session_id || ""}
              onChange={(e) => {
                const found = sessions.find((s) => s.session_id === e.target.value);
                if (found) {
                  setActiveSession(found);
                  setActiveStep(Math.min(8, found.current_step));
                }
              }}
            >
              {sessions.map((s) => (
                <option key={s.session_id} value={s.session_id}>
                  {s.name}
                </option>
              ))}
            </select>
          </label>
          <div className="row" style={{ gap: "0.4rem" }}>
            <input
              type="text"
              placeholder="New vehicle name"
              value={newVehicle}
              onChange={(e) => setNewVehicle(e.target.value)}
              style={{ flex: 1, minWidth: 0 }}
            />
            <button className="btn" onClick={handleCreateSession}>
              New
            </button>
          </div>
          <label className="row" style={{ fontSize: "0.82rem", cursor: "pointer" }}>
            <input type="checkbox" checked={useMock} onChange={(e) => setUseMock(e.target.checked)} />
            <span>Demo / Offline Mock REW Sweeps</span>
          </label>
          <div className="row" style={{ gap: "0.4rem", marginTop: "0.2rem" }}>
            {activeSession && (
              <a
                className="btn"
                href={api.getSessionBackupUrl(activeSession.session_id)}
                download
                style={{ fontSize: "0.78rem", padding: "0.3rem 0.55rem", textDecoration: "none" }}
              >
                Backup (.zip)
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
              className="btn"
              onClick={() => backupInputRef.current?.click()}
              style={{ fontSize: "0.78rem", padding: "0.3rem 0.55rem" }}
            >
              Import (.zip)
            </button>
          </div>
          {importErr && <div style={{ color: "var(--danger)", fontSize: "0.78rem" }}>{importErr}</div>}
        </div>

        <nav className="step-nav" aria-label="Tuning Workflow Steps">
          {STEPS.map((st) => {
            const locked = st.id > 9;
            const done = activeSession?.completed_steps.includes(st.id);
            const dirty = activeSession?.dirty_steps.includes(st.id);
            return (
              <button
                key={st.id}
                className={`step-btn ${activeStep === st.id ? "active" : ""}`}
                disabled={locked}
                onClick={() => setActiveStep(st.id)}
              >
                <span>{st.title}</span>
                {locked ? (
                  <span className="badge muted">{st.phase}</span>
                ) : dirty ? (
                  <span className="badge warn">Recheck</span>
                ) : done ? (
                  <span className="badge ok">Done</span>
                ) : null}
              </button>
            );
          })}
        </nav>
      </aside>

      <main className="main-scroll">
        <UpdateBanner />
        <FirstRunRewBanner status={rewStatus} onStatusChange={setRewStatus} />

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
  );
}

export default App;
