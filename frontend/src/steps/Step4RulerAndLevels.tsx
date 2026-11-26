import { useEffect, useState } from "react";
import { api, DspInstructionCard, TuningSession } from "../api/client";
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
    <div style={{ display: "flex", flexDirection: "column", gap: "1rem" }}>
      <MicDisciplineBanner
        technique="Pre-Mic Setup"
        volumeLockReminder
        instruction="Measure tape-measure distances from headrest center to each speaker first, then use your ears with uncorrelated pink noise (one pair at a time, then full system) at a moderate-to-loud comfortable listening volume to eliminate L/R level skew before impulse TA."
      />

      <div className="card">
        <div className="row" style={{ justifyContent: "space-between" }}>
          <h2>Step 4A: Ruler Method Baseline Time Alignment</h2>
          <select value={unit} onChange={(e) => setUnit(e.target.value as "cm" | "in")}>
            <option value="cm">Centimeters (cm)</option>
            <option value="in">Inches (in)</option>
          </select>
        </div>

        <div className="grid-2" style={{ marginTop: "0.75rem" }}>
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

        <div className="row" style={{ marginTop: "0.85rem" }}>
          <button className="btn primary" onClick={handleRulerSolve}>
            Calculate Baseline Ruler Delays
          </button>
        </div>

        {rulerCard && <ManualDspCard card={rulerCard} />}
      </div>

      <div className="card">
        <h2>Step 4B: Uncorrelated Pink Noise Level Matching & Center Image Check</h2>
        <p className="muted">
          Mute all other pairs except the one being checked, play uncorrelated pink noise, and adjust gain until the
          image sits dead-center.
        </p>

        <div className="row" style={{ marginTop: "0.75rem" }}>
          <label className="field">
            Active Pair / Scope
            <select value={activePair} onChange={(e) => setActivePair(e.target.value)}>
              {pairKeys.map((pk) => (
                <option key={pk} value={pk}>
                  {pk}
                </option>
              ))}
            </select>
          </label>

          <button className="btn primary" onClick={() => handlePlay("uncorrelated_pink")}>
            {playingSignal === "uncorrelated_pink" ? "Playing Uncorrelated Pink..." : "Play Uncorrelated Pink Noise"}
          </button>
          <button className="btn" onClick={() => handlePlay("pink_left")}>
            Left Only
          </button>
          <button className="btn" onClick={() => handlePlay("pink_right")}>
            Right Only
          </button>
          <button className="btn danger" onClick={handleStop} disabled={!playingSignal}>
            Stop Audio
          </button>
        </div>

        <div className="row" style={{ marginTop: "0.9rem" }}>
          <span className="muted">Does this sound centered, pulled Left, or pulled Right?</span>
          <button className="btn" onClick={() => handleFeedback("left")}>
            Pulled Left
          </button>
          <button className="btn primary" onClick={() => handleFeedback("centered")}>
            Centered
          </button>
          <button className="btn" onClick={() => handleFeedback("right")}>
            Pulled Right
          </button>
        </div>

        {err && (
          <div className="banner danger" style={{ marginTop: "0.75rem" }}>
            {err}
          </div>
        )}

        {latestCheck && (
          <div className={`banner ${latestCheck.perception === "centered" ? "ok" : "warn"}`} style={{ marginTop: "0.75rem" }}>
            <div>
              <strong>Latest Check ({latestCheck.target_key}):</strong> {latestCheck.guidance}
            </div>
          </div>
        )}

        <div className="row" style={{ marginTop: "1rem", justifyContent: "flex-end" }}>
          <button className="btn primary" onClick={onNext}>
            Continue to Step 5 (Impulse TA)
          </button>
        </div>
      </div>
    </div>
  );
}
