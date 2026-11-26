import { TuningSession } from "../api/client";

interface Props {
  session: TuningSession | null;
  activeStep: number;
  onJumpToStep: (step: number) => void;
}

export function PrerequisiteAlert({ session, activeStep, onJumpToStep }: Props) {
  if (!session) return null;

  const missingGainStaging = activeStep >= 2 && activeStep <= 8 && !session.completed_steps.includes(0);
  const unconfirmedCal =
    [2, 3, 5, 6, 8].includes(activeStep) &&
    session.calibration_file?.rew_cal_status === "unknown" &&
    session.calibration_file?.user_confirmed_loaded_in_rew == null;

  if (!missingGainStaging && !unconfirmedCal) return null;

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: "0.4rem" }}>
      {missingGainStaging && (
        <div className="banner warn">
          <span>Gain staging (Step 0) isn&apos;t verified yet — verify clean headroom before trusting levels or crossovers.</span>
          <button type="button" className="btn sm" onClick={() => onJumpToStep(0)}>
            Go to Step 0
          </button>
        </div>
      )}
      {unconfirmedCal && (
        <div className="banner warn">
          <span>Mic .cal status is unconfirmed — confirm in Step 1 so it isn&apos;t skipped or double-applied.</span>
          <button type="button" className="btn sm" onClick={() => onJumpToStep(1)}>
            Go to Step 1
          </button>
        </div>
      )}
    </div>
  );
}
