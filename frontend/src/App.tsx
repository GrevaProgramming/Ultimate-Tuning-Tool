import { ChangeEvent, useEffect, useRef, useState } from "react";
import { api, hasActiveCaptureRequests, RewDetectionStatus, TuningSession } from "./api/client";
import { AmbientDitherBackdrop } from "./components/AmbientDitherBackdrop";
import { hasSeenLaunchModeModal, LaunchModeModal } from "./components/LaunchModeModal";
import { PrerequisiteAlert } from "./components/PrerequisiteAlert";
import { isSavePromptDisabled, PendingStepTransition, StepSaveModal } from "./components/StepSaveModal";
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
import { Step9ApfOptional } from "./steps/Step9ApfOptional";
import { Step10VerificationHub } from "./steps/Step10VerificationHub";
import { EqOnlyWorkflow } from "./steps/EqOnlyWorkflow";

const STEPS = [
  { id: 0, title: "Gain Staging" },
  { id: 1, title: "Setup" },
  { id: 2, title: "Ambient & Raw MMM" },
  { id: 3, title: "Near-Field & HPF" },
  { id: 4, title: "Ruler TA & Levels" },
  { id: 5, title: "Impulse TA" },
  { id: 6, title: "Target Curve & LPF" },
  { id: 7, title: "Unsmoothed EQ" },
  { id: 8, title: "Phase Alignment" },
  { id: 9, title: "APF Filters (Opt.)" },
  { id: 10, title: "Verify & Export" },
];

const EQ_ONLY_STEPS = [
  { id: 0, title: "Setup" },
  { id: 1, title: "Room Noise Floor" },
  { id: 2, title: "Target & Topology" },
  { id: 3, title: "Current Crossovers" },
  { id: 4, title: "Measure & PEQ Loop" },
  { id: 5, title: "Export" },
];

const hasSolvedEqBands = (sess: TuningSession | null | undefined): boolean =>
  Boolean(
    sess &&
      Object.values(sess.peq_bands_by_channel || {}).some((b) =>
        Array.isArray(b) ? b.some((band) => band.change_status !== "removed") : false
      )
  );

const clampStepForSession = (sess: TuningSession, desiredStep?: number): number => {
  const raw = desiredStep ?? sess.current_step ?? 0;
  if (sess.tuning_mode === "eq_only") {
    const maxStep = hasSolvedEqBands(sess) ? 5 : 4;
    return Math.max(0, Math.min(maxStep, raw));
  }
  return Math.max(0, Math.min(10, raw));
};

export function App() {
  const [rewStatus, setRewStatus] = useState<RewDetectionStatus | null>(null);
  const [sessions, setSessions] = useState<TuningSession[]>([]);
  const [activeSession, setActiveSession] = useState<TuningSession | null>(null);
  const [activeStep, setActiveStep] = useState<number>(0);
  const [step10TabReq, setStep10TabReq] = useState<"verify" | "vault" | undefined>(undefined);
  const [bootLoading, setBootLoading] = useState<boolean>(true);
  const [bootError, setBootError] = useState<string | null>(null);
  const [newVehicle, setNewVehicle] = useState("");
  const [useMock, setUseMock] = useState<boolean>(false);
  const [importErr, setImportErr] = useState<string | null>(null);
  const [showLaunchModal, setShowLaunchModal] = useState(false);
  const [pendingTransition, setPendingTransition] = useState<PendingStepTransition | null>(null);
  const [pendingStep10Tab, setPendingStep10Tab] = useState<"verify" | "vault" | undefined>(undefined);
  const [deleteTarget, setDeleteTarget] = useState<TuningSession | null>(null);
  const [deleteConfirmChecked, setDeleteConfirmChecked] = useState(false);
  const [deleteBusy, setDeleteBusy] = useState(false);
  const [deleteErr, setDeleteErr] = useState<string | null>(null);
  const backupInputRef = useRef<HTMLInputElement | null>(null);

  const openSession = (sess: TuningSession, forceLaunchPrompt = false) => {
    setPendingTransition(null);
    setPendingStep10Tab(undefined);
    setStep10TabReq(undefined);
    setActiveSession(sess);
    setActiveStep(clampStepForSession(sess));
    if (forceLaunchPrompt || !hasSeenLaunchModeModal(sess.session_id)) {
      setShowLaunchModal(true);
    }
  };

  const bootstrap = async () => {
    setBootLoading(true);
    setBootError(null);
    try {
      const [status, list] = await Promise.all([api.getRewStatus(), api.listSessions()]);
      setRewStatus(status);
      if (list.length > 0) {
        setSessions(list);
        openSession(list[0]);
      } else {
        const created = await api.createSession("Daily Driver Tune", "My Vehicle");
        setSessions([created]);
        openSession(created, true);
      }
    } catch (ex) {
      setBootError(ex instanceof Error ? ex.message : String(ex));
    } finally {
      setBootLoading(false);
    }
  };

  useEffect(() => {
    bootstrap();
  }, []);

  useEffect(() => {
    let mounted = true;
    let inFlight: AbortController | null = null;
    const checkNow = () => {
      if (!mounted || document.hidden || hasActiveCaptureRequests()) return;
      inFlight?.abort();
      const controller = new AbortController();
      inFlight = controller;
      api
        .getRewStatus(controller.signal)
        .then((status) => {
          if (mounted && !controller.signal.aborted) {
            setRewStatus(status);
          }
        })
        .catch(() => {
          if (mounted && !controller.signal.aborted) {
            setRewStatus((prev) => (prev ? { ...prev, api_reachable: false } : prev));
          }
        });
    };
    const id = window.setInterval(checkNow, 4000);
    window.addEventListener("focus", checkNow);
    return () => {
      mounted = false;
      window.clearInterval(id);
      window.removeEventListener("focus", checkNow);
      inFlight?.abort();
    };
  }, []);

  const handleCreateSession = async () => {
    const label = newVehicle.trim() || `Vehicle Tune ${sessions.length + 1}`;
    const created = await api.createSession(label, label);
    setSessions([created, ...sessions]);
    openSession(created, true);
    setNewVehicle("");
    const menu = document.getElementById("session-menu") as (HTMLElement & { hidePopover?: () => void }) | null;
    menu?.hidePopover?.();
  };

  const handleSessionUpdate = (updated: TuningSession) => {
    const modeChanged = activeSession?.tuning_mode !== updated.tuning_mode;
    setActiveSession(updated);
    setSessions((prev) => prev.map((s) => (s.session_id === updated.session_id ? updated : s)));
    if (updated.tuning_mode === "eq_only") {
      if (modeChanged || activeStep < 0 || activeStep > 5) {
        setActiveStep(clampStepForSession(updated));
      } else if (activeStep === 5 && !hasSolvedEqBands(updated)) {
        setActiveStep(4);
      }
    } else if (modeChanged) {
      setActiveStep(clampStepForSession(updated));
    }
  };

  const openDeleteModal = (target: TuningSession) => {
    const menu = document.getElementById("session-menu") as (HTMLElement & { hidePopover?: () => void }) | null;
    menu?.hidePopover?.();
    setDeleteConfirmChecked(false);
    setDeleteErr(null);
    setDeleteTarget(target);
  };

  const handleConfirmDeleteSession = async () => {
    if (!deleteTarget || !deleteConfirmChecked) return;
    setDeleteBusy(true);
    setDeleteErr(null);
    try {
      await api.deleteSession(deleteTarget.session_id);
      const remaining = sessions.filter((s) => s.session_id !== deleteTarget.session_id);
      const deletedWasActive = activeSession?.session_id === deleteTarget.session_id;
      setDeleteTarget(null);
      setDeleteConfirmChecked(false);
      if (remaining.length > 0) {
        setSessions(remaining);
        if (deletedWasActive) openSession(remaining[0]);
      } else {
        const created = await api.createSession("Daily Driver Tune", "My Vehicle");
        setSessions([created]);
        openSession(created, true);
      }
    } catch (ex) {
      setDeleteErr(ex instanceof Error ? ex.message : String(ex));
    } finally {
      setDeleteBusy(false);
    }
  };

  const requestStepNavigation = (
    targetStep: number,
    reason: "enter" | "complete" = "enter",
    nextTab?: "verify" | "vault"
  ) => {
    if (!activeSession) return;
    if (activeSession.tuning_mode === "eq_only") {
      const maxEqStep = hasSolvedEqBands(activeSession) ? 5 : 4;
      if (targetStep < 0 || targetStep > maxEqStep || nextTab === "vault") {
        return;
      }
    }
    if (targetStep === activeStep) {
      setStep10TabReq(nextTab);
      setActiveStep(targetStep);
      return;
    }
    if (isSavePromptDisabled(activeSession.session_id)) {
      setStep10TabReq(nextTab);
      setActiveStep(targetStep);
      return;
    }
    const activeStepsList = activeSession.tuning_mode === "eq_only" ? EQ_ONLY_STEPS : STEPS;
    const fromTitle = activeStepsList.find((s) => s.id === activeStep)?.title || `Step ${activeStep}`;
    const toTitle = activeStepsList.find((s) => s.id === targetStep)?.title || `Step ${targetStep}`;
    setPendingStep10Tab(nextTab);
    setPendingTransition({
      fromStep: activeStep,
      toStep: targetStep,
      fromTitle,
      toTitle,
      reason,
    });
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
      openSession(imported);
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
      <LaunchModeModal
        session={activeSession}
        sessions={sessions}
        open={showLaunchModal}
        onSessionUpdate={handleSessionUpdate}
        onSwitchSession={(target, isNew) => {
          if (isNew) {
            setSessions((prev) => [target, ...prev]);
          } else {
            setSessions((prev) => prev.map((s) => (s.session_id === target.session_id ? target : s)));
          }
          setPendingTransition(null);
          setPendingStep10Tab(undefined);
          setStep10TabReq(undefined);
          setActiveSession(target);
          setActiveStep(clampStepForSession(target));
        }}
        onClose={() => setShowLaunchModal(false)}
      />
      {activeSession && (
        <StepSaveModal
          sessionId={activeSession.session_id}
          pending={pendingTransition}
          onCancel={() => setPendingTransition(null)}
          onProceed={() => {
            if (pendingTransition) {
              setStep10TabReq(pendingStep10Tab);
              setActiveStep(pendingTransition.toStep);
              setPendingTransition(null);
              setPendingStep10Tab(undefined);
            }
          }}
        />
      )}
      {deleteTarget && (
        <div role="dialog" aria-modal="true" aria-label="Confirm Permanent Tune Deletion" className="utt-modal-backdrop">
          <div className="utt-modal-card">
            <div className="row" style={{ justifyContent: "space-between" }}>
              <span className="badge danger">Permanent Deletion</span>
              <button
                type="button"
                className="btn sm"
                disabled={deleteBusy}
                onClick={() => setDeleteTarget(null)}
              >
                Cancel
              </button>
            </div>

            <h3 style={{ margin: 0, fontSize: "1.12rem", color: "#ff8ca0" }}>
              ARE YOU REALLY, REALLY SURE?
            </h3>

            <div className="banner danger" style={{ flexDirection: "column", alignItems: "stretch", gap: "0.3rem" }}>
              <strong>Tune: &ldquo;{deleteTarget.name}&rdquo;</strong>
              <span style={{ fontSize: "0.82rem" }}>
                All measurements, solved crossovers/EQ/TA, and saved DSP Preset Vault files for this tune will be{" "}
                <strong>permanently deleted</strong> and cannot be undone.
              </span>
            </div>

            {deleteErr && <div className="banner danger">{deleteErr}</div>}

            <label className="row" style={{ cursor: "pointer", fontSize: "0.84rem", color: "var(--text-heading)" }}>
              <input
                type="checkbox"
                checked={deleteConfirmChecked}
                onChange={(e) => setDeleteConfirmChecked(e.target.checked)}
              />
              <strong>Yes, permanently delete this tune</strong>
            </label>

            <div className="row" style={{ justifyContent: "flex-end", gap: "0.5rem" }}>
              <button
                type="button"
                className="btn"
                disabled={deleteBusy}
                onClick={() => setDeleteTarget(null)}
              >
                Cancel
              </button>
              <button
                type="button"
                className="btn danger"
                disabled={!deleteConfirmChecked || deleteBusy}
                onClick={handleConfirmDeleteSession}
              >
                {deleteBusy ? "Deleting..." : "Delete Forever"}
              </button>
            </div>
          </div>
        </div>
      )}

      <div className="app-shell">
        <aside className="sidebar">
          <div className="brand">
            <div>
              <h1>UTT</h1>
              <p>Ultimate Tuning Tool</p>
            </div>
            <div className="row" style={{ gap: "0.25rem" }}>
              {useMock && <span className="badge warn">MOCK</span>}
              {activeSession && (
                <button
                  type="button"
                  className="badge info"
                  style={{ cursor: "pointer" }}
                  title="Change Fresh, Iterate, or EQ Only tuning mode"
                  onClick={() => setShowLaunchModal(true)}
                >
                  {activeSession.tuning_mode === "eq_only"
                    ? "EQ ONLY"
                    : activeSession.tuning_mode === "iterate"
                    ? "ITERATE"
                    : "FRESH"}
                </button>
              )}
            </div>
          </div>

          <div className="session-box">
            <div className="session-bar">
              <select
                aria-label="Vehicle Session"
                value={activeSession?.session_id || ""}
                onChange={(e) => {
                  const found = sessions.find((s) => s.session_id === e.target.value);
                  if (found) openSession(found);
                }}
              >
                {sessions.map((s) => (
                  <option key={s.session_id} value={s.session_id}>
                    {s.tuning_mode === "eq_only" ? `[EQ Only] ${s.name}` : s.name}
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

              {activeSession && (
                <button
                  type="button"
                  className="btn sm danger"
                  style={{ width: "100%", justifyContent: "center" }}
                  title={`Permanently delete tune "${activeSession.name}"`}
                  onClick={() => openDeleteModal(activeSession)}
                >
                  🗑 Delete Current Tune
                </button>
              )}

              {importErr && <div style={{ color: "var(--danger)", fontSize: "0.78rem" }}>{importErr}</div>}
            </div>
          </div>

          <nav className="step-nav" aria-label="Tuning Workflow Steps">
            {(activeSession?.tuning_mode === "eq_only" ? EQ_ONLY_STEPS : STEPS).map((st) => {
              const done = activeSession?.completed_steps.includes(st.id);
              const dirty = activeSession?.dirty_steps.includes(st.id);
              const isEqOnlyExportLocked =
                activeSession?.tuning_mode === "eq_only" &&
                st.id === 5 &&
                !hasSolvedEqBands(activeSession);
              return (
                <button
                  key={st.id}
                  type="button"
                  disabled={isEqOnlyExportLocked}
                  title={isEqOnlyExportLocked ? "Solve at least one speaker's PEQ in Step 04 first" : undefined}
                  className={`step-btn ${activeStep === st.id ? "active" : ""}`}
                  onClick={() => requestStepNavigation(st.id, "enter")}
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

          <div className="sidebar-footer">
            <button
              type="button"
              className="btn sm"
              style={{ justifyContent: "flex-start" }}
              title="Manage REW connection & hardware setup"
              onClick={() => requestStepNavigation(activeSession?.tuning_mode === "eq_only" ? 0 : 1, "enter")}
            >
              <span
                className={`step-dot ${rewStatus?.api_reachable ? "ok" : "warn"}`}
                style={{ display: "inline-block" }}
              />
              <span>{rewStatus?.api_reachable ? "REW Ready" : "REW Setup"}</span>
            </button>

            <button
              type="button"
              className="btn sm"
              style={{ justifyContent: "center" }}
              disabled={activeSession?.tuning_mode === "eq_only"}
              title={
                activeSession?.tuning_mode === "eq_only"
                  ? "Preset Vault is available in Full Tuning mode"
                  : "Open Measurement & Preset Vault"
              }
              onClick={() => requestStepNavigation(10, "enter", "vault")}
            >
              ★ Vault
            </button>
          </div>
        </aside>

        <main className="main-scroll">
          <UpdateBanner />
          {bootLoading && !activeSession && (
            <div className="banner info">Connecting to Ultimate Tuning Tool backend...</div>
          )}
          {bootError && !activeSession && (
            <div className="banner danger" style={{ justifyContent: "space-between", flexWrap: "wrap", gap: "0.5rem" }}>
              <div>
                <strong>Could not load your vehicle tunes:</strong> {bootError}
              </div>
              <button type="button" className="btn sm primary" onClick={bootstrap}>
                Retry Connection
              </button>
            </div>
          )}
          {activeSession && activeSession.tuning_mode !== "eq_only" && (
            <PrerequisiteAlert
              session={activeSession}
              activeStep={activeStep}
              onJumpToStep={(s) => requestStepNavigation(s, "enter")}
            />
          )}

          {activeSession && activeSession.tuning_mode === "eq_only" && (
            <EqOnlyWorkflow
              key={activeSession.session_id}
              step={Math.max(0, Math.min(5, activeStep)) as 0 | 1 | 2 | 3 | 4 | 5}
              session={activeSession}
              useMock={useMock}
              rewStatus={rewStatus}
              onRewStatusChange={setRewStatus}
              onSessionUpdate={handleSessionUpdate}
              onStepChange={(next) => setActiveStep(clampStepForSession(activeSession, next))}
            />
          )}

          {activeSession && activeSession.tuning_mode !== "eq_only" && activeStep === 0 && (
            <Step0GainStaging
              key={activeSession.session_id}
              session={activeSession}
              onSessionUpdate={handleSessionUpdate}
              onNext={() => requestStepNavigation(1, "complete")}
            />
          )}
          {activeSession && activeSession.tuning_mode !== "eq_only" && activeStep === 1 && (
            <Step1HardwareSetup
              key={activeSession.session_id}
              session={activeSession}
              rewStatus={rewStatus}
              onRewStatusChange={setRewStatus}
              onSessionUpdate={handleSessionUpdate}
              onNext={() => requestStepNavigation(2, "complete")}
            />
          )}
          {activeSession && activeSession.tuning_mode !== "eq_only" && activeStep === 2 && (
            <Step2RawSweeps
              key={activeSession.session_id}
              session={activeSession}
              useMock={useMock}
              rewStatus={rewStatus}
              onRewStatusChange={setRewStatus}
              onGoToSetup={() => requestStepNavigation(1, "enter")}
              onSessionUpdate={handleSessionUpdate}
              onNext={() => requestStepNavigation(3, "complete")}
            />
          )}
          {activeSession && activeSession.tuning_mode !== "eq_only" && activeStep === 3 && (
            <Step3NearfieldCrossover
              key={activeSession.session_id}
              session={activeSession}
              useMock={useMock}
              rewStatus={rewStatus}
              onRewStatusChange={setRewStatus}
              onGoToSetup={() => requestStepNavigation(1, "enter")}
              onSessionUpdate={handleSessionUpdate}
              onNext={() => requestStepNavigation(4, "complete")}
            />
          )}
          {activeSession && activeSession.tuning_mode !== "eq_only" && activeStep === 4 && (
            <Step4RulerAndLevels
              key={activeSession.session_id}
              session={activeSession}
              useMock={useMock}
              onSessionUpdate={handleSessionUpdate}
              onNext={() => requestStepNavigation(5, "complete")}
            />
          )}
          {activeSession && activeSession.tuning_mode !== "eq_only" && activeStep === 5 && (
            <Step5ImpulseTa
              key={activeSession.session_id}
              session={activeSession}
              useMock={useMock}
              rewStatus={rewStatus}
              onRewStatusChange={setRewStatus}
              onGoToSetup={() => requestStepNavigation(1, "enter")}
              onSessionUpdate={handleSessionUpdate}
              onJumpToStep={(s) => requestStepNavigation(s, s === 6 ? "complete" : "enter")}
            />
          )}
          {activeSession && activeSession.tuning_mode !== "eq_only" && activeStep === 6 && (
            <Step6TargetAndMmm
              key={activeSession.session_id}
              session={activeSession}
              useMock={useMock}
              onSessionUpdate={handleSessionUpdate}
              onNext={() => requestStepNavigation(7, "complete")}
            />
          )}
          {activeSession && activeSession.tuning_mode !== "eq_only" && activeStep === 7 && (
            <Step7UnsmoothedEq
              key={activeSession.session_id}
              session={activeSession}
              useMock={useMock}
              onSessionUpdate={handleSessionUpdate}
              onNext={() => requestStepNavigation(8, "complete")}
            />
          )}
          {activeSession && activeSession.tuning_mode !== "eq_only" && activeStep === 8 && (
            <Step8PhaseAlignment
              key={activeSession.session_id}
              session={activeSession}
              useMock={useMock}
              rewStatus={rewStatus}
              onRewStatusChange={setRewStatus}
              onGoToSetup={() => requestStepNavigation(1, "enter")}
              onSessionUpdate={handleSessionUpdate}
              onNext={() => requestStepNavigation(9, "complete")}
            />
          )}
          {activeSession && activeSession.tuning_mode !== "eq_only" && activeStep === 9 && (
            <Step9ApfOptional
              key={activeSession.session_id}
              session={activeSession}
              onSessionUpdate={handleSessionUpdate}
              onNext={() => requestStepNavigation(10, "complete")}
            />
          )}
          {activeSession && activeSession.tuning_mode !== "eq_only" && activeStep === 10 && (
            <Step10VerificationHub
              key={activeSession.session_id}
              session={activeSession}
              useMock={useMock}
              rewStatus={rewStatus}
              onRewStatusChange={setRewStatus}
              onGoToSetup={() => requestStepNavigation(1, "enter")}
              initialTab={step10TabReq}
              onSessionUpdate={handleSessionUpdate}
              onJumpToStep={(s) => requestStepNavigation(s, "enter")}
            />
          )}
        </main>
      </div>
    </>
  );
}

export default App;
