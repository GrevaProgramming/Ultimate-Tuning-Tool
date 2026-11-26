import { useEffect, useState } from "react";
import { api, DspInstructionCard, TuningSession } from "../api/client";
import { InfoTip, StepHeader } from "../components/Disclosure";
import { ManualDspCard } from "../components/ManualDspCard";
import { MicDisciplineBanner } from "../components/MicDisciplineBanner";

interface Props {
  session: TuningSession;
  onSessionUpdate: (s: TuningSession) => void;
  onNext: () => void;
}

export function Step4RulerAndLevels({ session, onSessionUpdate, onNext }: Props) {
  const [distances, setDistances] = useState<Record<string, number>>({});
  const [unit, setUnit] = useState<"cm" | "in">("cm");
  const [rulerCard, setRulerCard] = useState<DspInstructionCard | null>(null);
  const [rulerWarnings, setRulerWarnings] = useState<string[]>([]);
  const [playingSignal, setPlayingSignal] = useState<string | null>(null);
  const [activePair, setActivePair] = useState<string>("tweeter");
  const [err, setErr] = useState<string | null>(null);

  useEffect(() => {
    const init: Record<string, number> = {};
    session.channels.forEach((ch, idx) => {
      init[ch.id] = ch.distance_cm ?? (ch.side === "left" ? 95 : ch.side === "right" ? 135 : 165) + idx * 2;
    });
    setDistances(init);
  }, [session.session_id]);

  const pairKeys = [...new Set(session.channels.map((c) => c.pair_key)), "full_system"];

  const handleRulerSolve = async () => {
    setErr(null);
    const cmMap: Record<string, number> = {};
    for (const [k, val] of Object.entries(distances)) {
      cmMap[k] = unit === "in" ? val * 2.54 : val;
    }
    try {
      const res = await api.solveRulerTa(session.session_id, cmMap);
      setRulerCard(res.dsp_card);
      setRulerWarnings(res.warnings || []);
      onSessionUpdate(res.session);
    } catch (ex) {
      setErr(ex instanceof Error ? ex.message : String(ex));
    }
  };

  const handlePlay = async (signalType: string) => {
    setErr(null);
    try {
      await api.startSignal(signalType, -20);
      setPlayingSignal(signalType);
    } catch (ex) {
      setErr(ex instanceof Error ? ex.message : String(ex));
    }
  };

  const handleStop = async () => {
    await api.stopSignal();
    setPlayingSignal(null);
  };

  const handleFeedback = async (perception: "centered" | "left" | "right") => {
    const updated = await api.submitLevelCheck(session.session_id, activePair, playingSignal || "uncorrelated_pink", perception);
    onSessionUpdate(updated);
  };

  const latestCheck = session.level_checks[session.level_checks.length - 1];

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: "0.85rem" }}>
      <MicDisciplineBanner
        technique="Pre-Mic Setup"
        volumeLockReminder
        instruction="Measure distances from headrest center to each driver with a tape measure first, then play uncorrelated pink noise per stereo pair to trim L/R level balance by ear."
      />

      <div className="card" style={{ display: "flex", flexDirection: "column", gap: "0.85rem" }}>
        <StepHeader
          step={4}
          title="Ruler TA & Level Match"
          action="Enter speaker distances for baseline delays, then center L/R levels by ear."
          right={
            <select aria-label="Distance units" value={unit} onChange={(e) => setUnit(e.target.value as "cm" | "in")}>
              <option value="cm">cm</option>
              <option value="in">inches</option>
            </select>
          }
        />

        <div className="grid-2">
          {session.channels.map((ch) => (
            <label key={ch.id} className="field">
              {ch.label} ({unit})
              <input
                type="number"
                step="0.5"
                value={distances[ch.id] ?? 100}
                onChange={(e) => setDistances({ ...distances, [ch.id]: Number(e.target.value) })}
              />
            </label>
          ))}
        </div>

        <div className="row" style={{ justifyContent: "flex-end" }}>
          <button className="btn primary" onClick={handleRulerSolve}>
            Calculate Baseline Delays
          </button>
        </div>

        {rulerWarnings.map((w, i) => (
          <div key={`rw-${i}`} className="banner warn">
            {w}
          </div>
        ))}
        {rulerCard && <ManualDspCard card={rulerCard} />}

        <hr className="divider" />

        <div>
          <div className="row" style={{ gap: "0.4rem", marginBottom: "0.55rem" }}>
            <h3 style={{ margin: 0 }}>L/R Level Match Check</h3>
            <InfoTip
              label="How to level match"
              text="Mute every speaker except the selected stereo pair, play Uncorrelated Pink Noise, and adjust channel gain until the sound sits dead center."
            />
          </div>

          <div className="row">
            <select aria-label="Pair to level check" value={activePair} onChange={(e) => setActivePair(e.target.value)}>
              {pairKeys.map((pk) => (
                <option key={pk} value={pk}>
                  {pk}
                </option>
              ))}
            </select>

            <button className="btn primary" onClick={() => handlePlay("uncorrelated_pink")}>
              {playingSignal === "uncorrelated_pink" ? "Playing Uncorrelated..." : "Play Uncorrelated Pink"}
            </button>
            <button className="btn sm" onClick={() => handlePlay("pink_left")}>
              Left
            </button>
            <button className="btn sm" onClick={() => handlePlay("pink_right")}>
              Right
            </button>
            <button className="btn sm danger" onClick={handleStop} disabled={!playingSignal}>
              Stop
            </button>
          </div>

          <div className="row" style={{ marginTop: "0.75rem" }}>
            <span className="muted">Image sits:</span>
            <button className="btn sm" onClick={() => handleFeedback("left")}>
              ← Left
            </button>
            <button className="btn sm primary" onClick={() => handleFeedback("centered")}>
              Centered
            </button>
            <button className="btn sm" onClick={() => handleFeedback("right")}>
              Right →
            </button>
          </div>

          {err && <div className="banner danger" style={{ marginTop: "0.65rem" }}>{err}</div>}
          {latestCheck && (
            <div className={`banner ${latestCheck.perception === "centered" ? "ok" : "warn"}`} style={{ marginTop: "0.65rem" }}>
              <div>
                <strong>{latestCheck.target_key}:</strong> {latestCheck.guidance}
              </div>
            </div>
          )}
        </div>

        <div className="step-footer">
          <button className="btn primary" onClick={onNext}>
            Continue to Step 5 →
          </button>
        </div>
      </div>
    </div>
  );
}
