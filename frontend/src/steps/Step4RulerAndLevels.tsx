import { useEffect, useState } from "react";
import {
  api,
  DspInstructionCard,
  LevelCheckResult,
  MicLevelPairTrimDto,
  SolveMicLevelsResponse,
  TuningSession,
} from "../api/client";
import { ChannelMutePrompt, isFastModeEnabled, MutePromptTarget } from "../components/ChannelMutePrompt";
import { DetailFlap, InfoTip } from "../components/Disclosure";
import { ManualDspCard } from "../components/ManualDspCard";
import { StepShell } from "../components/StepShell";
import { VisualGuide } from "../components/VisualGuide";

interface Props {
  session: TuningSession;
  useMock: boolean;
  onSessionUpdate: (s: TuningSession) => void;
  onNext: () => void;
}

const BAND_ORDER: Record<string, number> = {
  tweeter: 0,
  midrange: 1,
  midbass: 2,
  full_range: 2,
  subwoofer: 3,
};

export function Step4RulerAndLevels({ session, useMock, onSessionUpdate, onNext }: Props) {
  const [distances, setDistances] = useState<Record<string, number>>({});
  const [unit, setUnit] = useState<"cm" | "in">("cm");
  const [rulerCard, setRulerCard] = useState<DspInstructionCard | null>(null);
  const [rulerWarnings, setRulerWarnings] = useState<string[]>([]);

  const [measuringId, setMeasuringId] = useState<string | null>(null);
  const [splByCh, setSplByCh] = useState<Record<string, number>>({});
  const [micLevelRes, setMicLevelRes] = useState<SolveMicLevelsResponse | null>(null);

  const [playingPair, setPlayingPair] = useState<string | null>(null);
  const [levelPass, setLevelPass] = useState<number>(1);
  const [passChecked, setPassChecked] = useState<Record<string, LevelCheckResult>>({});
  const [mutePrompt, setMutePrompt] = useState<MutePromptTarget | null>(null);
  const [err, setErr] = useState<string | null>(null);

  useEffect(() => {
    const init: Record<string, number> = {};
    session.channels.forEach((ch, idx) => {
      init[ch.id] = ch.distance_cm ?? (ch.side === "left" ? 95 : ch.side === "right" ? 135 : 165) + idx * 2;
    });
    setDistances(init);
  }, [session.session_id]);

  const orderedPairs = [...new Set(session.channels.map((c) => c.pair_key))].sort((a, b) => {
    const chA = session.channels.find((c) => c.pair_key === a);
    const chB = session.channels.find((c) => c.pair_key === b);
    return (BAND_ORDER[chA?.driver_type || "midbass"] ?? 2) - (BAND_ORDER[chB?.driver_type || "midbass"] ?? 2);
  });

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

  const executeMicMeasure = async (channelId: string) => {
    setErr(null);
    setMeasuringId(channelId);
    try {
      const res = await api.measureLevel(session.session_id, {
        channel_id: channelId,
        duration_s: 4.0,
        averages: 16,
        level_dbfs: -20,
        use_mock: useMock,
      });
      setSplByCh((prev) => ({ ...prev, [channelId]: res.passband_spl_db }));
    } catch (ex) {
      setErr(ex instanceof Error ? ex.message : String(ex));
    } finally {
      setMeasuringId(null);
    }
  };

  const handleMicLevelMeasure = (channelId: string) => {
    const ch = session.channels.find((c) => c.id === channelId);
    if (!ch) return;
    if (isFastModeEnabled(session.session_id)) {
      executeMicMeasure(channelId);
      return;
    }
    setMutePrompt({
      targetLabel: ch.label,
      channelId: ch.id,
      actionLabel: `Measure Level (${ch.label})`,
      onReady: () => executeMicMeasure(channelId),
    });
  };

  const handleSolveMicLevels = async () => {
    setErr(null);
    try {
      const res = await api.solveMicLevels(session.session_id);
      setMicLevelRes(res);
      setSplByCh((prev) => ({ ...prev, ...res.channel_spl_db }));
      onSessionUpdate(res.session);
    } catch (ex) {
      setErr(ex instanceof Error ? ex.message : String(ex));
    }
  };

  const startPairNoise = async (pairKey: string) => {
    setErr(null);
    try {
      const isMono = session.channels.filter((c) => c.pair_key === pairKey).length <= 1;
      await api.startSignal(isMono ? "pink_mono" : "uncorrelated_pink", -20);
      setPlayingPair(pairKey);
    } catch (ex) {
      setErr(ex instanceof Error ? ex.message : String(ex));
    }
  };

  const handleGuidedPairPlay = (pairKey: string) => {
    const pchs = session.channels.filter((c) => c.pair_key === pairKey);
    const label = pchs.length > 1 ? `both ${pairKey} speakers (L & R)` : pchs[0]?.label || pairKey;
    if (isFastModeEnabled(session.session_id)) {
      startPairNoise(pairKey);
      return;
    }
    setMutePrompt({
      targetLabel: label,
      pairKey,
      actionLabel: "Play Uncorrelated Pink Noise",
      onReady: () => startPairNoise(pairKey),
    });
  };

  const handleStop = async () => {
    await api.stopSignal().catch(() => {});
    setPlayingPair(null);
  };

  const handleFeedback = async (pairKey: string, perception: "centered" | "left" | "right") => {
    setErr(null);
    try {
      const isMono = session.channels.filter((c) => c.pair_key === pairKey).length <= 1;
      const sig = isMono ? "pink_mono" : "uncorrelated_pink";
      const updated = await api.submitLevelCheck(session.session_id, pairKey, sig, perception);
      onSessionUpdate(updated);
      const latest = updated.level_checks[updated.level_checks.length - 1];
      if (latest) {
        setPassChecked((prev) => ({ ...prev, [pairKey]: latest }));
      }
      if (perception === "centered" && playingPair === pairKey) {
        await handleStop();
      }
    } catch (ex) {
      setErr(ex instanceof Error ? ex.message : String(ex));
    }
  };

  const handleStartIteratePass = async () => {
    await handleStop();
    setPassChecked({});
    setMicLevelRes(null);
    setLevelPass((p) => p + 1);
  };

  return (
    <>
      <ChannelMutePrompt
        sessionId={session.session_id}
        target={mutePrompt}
        onClose={() => setMutePrompt(null)}
      />

      <StepShell
        step={4}
        title={`Ruler TA & Level Match (Pass ${levelPass})`}
        subtitle="1) Set distance-based baseline delays, 2) match L/R levels with the mic (-dB trims), and 3) verify by ear."
        stepTitle="Ruler TA & Levels"
        headerRight={
          <select aria-label="Distance units" value={unit} onChange={(e) => setUnit(e.target.value as "cm" | "in")}>
            <option value="cm">cm</option>
            <option value="in">inches</option>
          </select>
        }
        tags={[
          {
            label: "Tape + Stationary Mic",
            tone: "ok",
            tooltip: "Measure cone distances with a tape measure, then mount the mic at head center for Section 2 Mic Leveling.",
          },
          {
            label: "Cut-Only (-dB)",
            tone: "info",
            tooltip: "Always turn down the louder speaker in each pair — never boost gains here.",
          },
          {
            label: "Comfortably Loud · VOL LOCK",
            tone: "warn",
            tooltip:
              "Steps 0 & 3 are the only max-clean-volume steps. Set a comfortably loud level and NEVER touch master volume during Section 2 Mic Leveling or Section 3 Ear Check (UTT's 15 dB SNR check alerts you if too quiet).",
          },
        ]}
        guideContent={
          <div style={{ display: "flex", flexDirection: "column", gap: "0.65rem", fontSize: "0.84rem" }}>
            <ol style={{ margin: 0, paddingLeft: "1.2rem", display: "grid", gap: "0.25rem" }}>
              <li>
                <strong>Ruler TA:</strong> Measure distance from head center straight to each speaker cone (add 2–3 cm
                if measuring to a grille), then click Calculate Baseline Delays below.
              </li>
              <li>
                <strong>Level Set with Mic (Comfortably Loud):</strong> Mute all other speakers and measure each
                channel at head center using a comfortably loud locked volume (not max clean volume; UTT&apos;s automatic
                15 dB SNR check alerts if too quiet). Press Calculate Exact Level Trims below — UTT computes the exact{" "}
                <code>-dB</code> attenuation needed on the louder side of each pair.
              </li>
              <li>
                <strong>Level Check by Ear (Verification):</strong> After entering mic trims into your DSP, run this
                verification pass with uncorrelated pink noise (never touch master volume!) to confirm center imaging.
              </li>
            </ol>
            <VisualGuide variant="ruler_distance" />
          </div>
        }
      >
        {err && <div className="banner danger">{err}</div>}

        {/* 1. Ruler TA */}
        <DetailFlap summary="1. Ruler TA (Distance Baseline Delays)" badge={`${session.channels.length} ch`} defaultOpen>
          <div style={{ display: "flex", flexDirection: "column", gap: "0.7rem" }}>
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
              <button
                className="btn primary"
                onClick={handleRulerSolve}
                title="Press after taking measurements"
              >
                Calculate Baseline Delays
              </button>
            </div>

            {rulerWarnings.map((w, i) => (
              <div key={`rw-${i}`} className="banner warn">
                {w}
              </div>
            ))}
            {rulerCard && <ManualDspCard card={rulerCard} />}
          </div>
        </DetailFlap>

        {/* 2. Level Set with Mic */}
        <DetailFlap
          summary="2. Level Set with Mic (Automated Cut-Only dB Match)"
          badge={`${Object.keys(splByCh).length}/${session.channels.length} measured`}
        >
          <div style={{ display: "flex", flexDirection: "column", gap: "0.6rem" }}>
            <div className="banner warn">
              <span>
                <strong>Comfortably Loud · Do NOT touch master volume</strong> between channels (Steps 0 &amp; 3 are the
                only max-volume steps; UTT&apos;s 15 dB SNR check alerts you if volume is too quiet). Mute all other
                speakers, measure each driver at head center, then click <strong>Calculate Exact Level Trims</strong>{" "}
                below.
              </span>
            </div>

            {session.channels.map((ch) => {
              const spl = splByCh[ch.id];
              const trimInfo: MicLevelPairTrimDto | undefined = micLevelRes?.pairs.find(
                (p) => p.cut_channel_id === ch.id
              );
              return (
                <div key={ch.id} className="ch-row">
                  <div className="row" style={{ gap: "0.45rem" }}>
                    <strong>{ch.label}</strong>
                    {spl != null ? (
                      <span className="badge ok">{spl.toFixed(1)} dB SPL</span>
                    ) : (
                      <span className="badge muted">Pending</span>
                    )}
                    {trimInfo && !trimInfo.already_balanced && (
                      <span className="badge warn">Cut -{trimInfo.cut_db.toFixed(1)} dB</span>
                    )}
                  </div>

                  <button
                    type="button"
                    className={`btn sm ${spl != null ? "" : "primary"}`}
                    disabled={measuringId !== null}
                    onClick={() => handleMicLevelMeasure(ch.id)}
                  >
                    {measuringId === ch.id ? "Measuring..." : spl != null ? "Re-measure Level" : "Measure Level (Mic)"}
                  </button>
                </div>
              );
            })}

            <div className="row" style={{ justifyContent: "flex-end" }}>
              <button
                type="button"
                className="btn primary"
                onClick={handleSolveMicLevels}
                title="Press after taking measurements"
              >
                Calculate Exact Level Trims
              </button>
            </div>

            {micLevelRes?.warnings.map((w, i) => (
              <div key={`mlw-${i}`} className="banner warn">
                {w}
              </div>
            ))}

            {(() => {
              const measuredStereoPairs = orderedPairs
                .map((pk) => {
                  const leftCh = session.channels.find((c) => c.pair_key === pk && c.side === "left");
                  const rightCh = session.channels.find((c) => c.pair_key === pk && c.side === "right");
                  if (!leftCh || !rightCh) return null;
                  const lSpl = splByCh[leftCh.id];
                  const rSpl = splByCh[rightCh.id];
                  if (lSpl == null && rSpl == null) return null;
                  return { pk, leftCh, rightCh, lSpl, rSpl };
                })
                .filter((x): x is NonNullable<typeof x> => x !== null);

              if (measuredStereoPairs.length === 0) return null;
              return (
                <div
                  className="card sub"
                  style={{ display: "flex", flexDirection: "column", gap: "0.55rem", padding: "0.65rem 0.75rem" }}
                >
                  <div className="row" style={{ justifyContent: "space-between", flexWrap: "wrap", gap: "0.35rem" }}>
                    <strong style={{ fontSize: "0.84rem" }}>L vs. R Passband SPL Balance (K-Weighted)</strong>
                    <span className="muted" style={{ fontSize: "0.75rem" }}>
                      Shaded green center = ±1.0 dB matched target zone
                    </span>
                  </div>
                  {measuredStereoPairs.map(({ pk, leftCh, rightCh, lSpl, rSpl }) => {
                    const trimInfo = micLevelRes?.pairs.find((p) => p.pair_key === pk);
                    const bothMeasured = lSpl != null && rSpl != null;
                    const avgSpl = bothMeasured ? 0.5 * (lSpl + rSpl) : (lSpl ?? rSpl ?? 0);
                    const deltaLR = bothMeasured ? lSpl - rSpl : 0;
                    const maxRangeDb = Math.max(4.0, Math.abs(deltaLR) * 0.65 + 0.5);
                    const pctForOffset = (offDb: number) =>
                      Math.max(4, Math.min(96, 50 + (offDb / (2 * maxRangeDb)) * 90));
                    const lPct = lSpl != null ? pctForOffset(lSpl - avgSpl) : null;
                    const rPct = rSpl != null ? pctForOffset(rSpl - avgSpl) : null;
                    const zoneHalfWidthPct = (0.5 / (2 * maxRangeDb)) * 90;
                    const matched = bothMeasured && Math.abs(deltaLR) <= 1.0;

                    return (
                      <div key={`lr-bar-${pk}`} style={{ display: "flex", flexDirection: "column", gap: "0.24rem" }}>
                        <div
                          className="row"
                          style={{
                            justifyContent: "space-between",
                            fontSize: "0.77rem",
                            flexWrap: "wrap",
                            gap: "0.35rem",
                          }}
                        >
                          <span style={{ textTransform: "capitalize", fontWeight: 600 }}>{pk}</span>
                          <div className="row" style={{ gap: "0.45rem", flexWrap: "wrap" }}>
                            <span className="mono" style={{ color: "#38bdf8" }}>
                              L: {lSpl != null ? `${lSpl.toFixed(1)} dB` : "—"}
                            </span>
                            <span className="mono" style={{ color: "#f59e0b" }}>
                              R: {rSpl != null ? `${rSpl.toFixed(1)} dB` : "—"}
                            </span>
                            {bothMeasured && (
                              <span className={`badge ${matched ? "ok" : "warn"}`} style={{ fontSize: "0.71rem" }}>
                                {matched
                                  ? `Matched (${deltaLR >= 0 ? "+" : ""}${deltaLR.toFixed(1)} dB)`
                                  : trimInfo && trimInfo.cut_channel_id
                                  ? `Trim ${trimInfo.cut_channel_id === leftCh.id ? "Left" : "Right"} -${trimInfo.cut_db.toFixed(1)} dB`
                                  : `${deltaLR > 0 ? "L louder" : "R louder"} (${deltaLR >= 0 ? "+" : ""}${deltaLR.toFixed(1)} dB)`}
                              </span>
                            )}
                          </div>
                        </div>
                        <div
                          style={{
                            position: "relative",
                            height: "18px",
                            background: "#0b0e14",
                            border: "1px solid rgba(255,255,255,0.10)",
                            borderRadius: "999px",
                            overflow: "hidden",
                          }}
                        >
                          <div
                            style={{
                              position: "absolute",
                              top: 0,
                              bottom: 0,
                              left: `${50 - zoneHalfWidthPct}%`,
                              width: `${zoneHalfWidthPct * 2}%`,
                              background: "rgba(52, 211, 153, 0.16)",
                              borderLeft: "1px dashed rgba(52, 211, 153, 0.45)",
                              borderRight: "1px dashed rgba(52, 211, 153, 0.45)",
                            }}
                          />
                          <div
                            style={{
                              position: "absolute",
                              top: 2,
                              bottom: 2,
                              left: "50%",
                              width: "1px",
                              background: "rgba(255,255,255,0.22)",
                            }}
                          />
                          {lPct != null && (
                            <div
                              title={`${leftCh.label}: ${lSpl?.toFixed(1)} dB SPL`}
                              style={{
                                position: "absolute",
                                top: "50%",
                                left: `${lPct}%`,
                                transform: "translate(-50%, -50%)",
                                width: 11,
                                height: 11,
                                borderRadius: "999px",
                                background: "#38bdf8",
                                border: "1.5px solid #090a0c",
                              }}
                            />
                          )}
                          {rPct != null && (
                            <div
                              title={`${rightCh.label}: ${rSpl?.toFixed(1)} dB SPL`}
                              style={{
                                position: "absolute",
                                top: "50%",
                                left: `${rPct}%`,
                                transform: "translate(-50%, -50%)",
                                width: 11,
                                height: 11,
                                borderRadius: "999px",
                                background: "#f59e0b",
                                border: "1.5px solid #090a0c",
                              }}
                            />
                          )}
                        </div>
                      </div>
                    );
                  })}
                </div>
              );
            })()}

            {micLevelRes && (
              <div style={{ display: "flex", flexDirection: "column", gap: "0.5rem" }}>
                {micLevelRes.pairs.map((p) => (
                  <div key={p.pair_key} className={`banner ${p.already_balanced ? "ok" : "info"}`}>
                    <span>{p.guidance}</span>
                  </div>
                ))}
                {micLevelRes.dsp_card.rows.length > 0 && <ManualDspCard card={micLevelRes.dsp_card} />}
              </div>
            )}
          </div>
        </DetailFlap>

        {/* 3. Level Check by Ear */}
        <DetailFlap
          summary={`3. Level Check by Ear (Verification Pass ${levelPass})`}
          badge={`${Object.keys(passChecked).length}/${orderedPairs.length} checked`}
        >
          <div style={{ display: "flex", flexDirection: "column", gap: "0.55rem" }}>
            <div className="banner info">
              <div className="row" style={{ gap: "0.4rem" }}>
                <span>
                  <strong>Verification Only (Run AFTER Section 2 Mic Leveling):</strong> Keep your master volume locked.
                  Verify only the selected pair is unmuted and confirm center imaging by ear.
                </span>
                <InfoTip
                  label="Why verify by ear after mic leveling"
                  text="Left/right ear reflections or asymmetry occasionally cause a slight perceptual pull even when RTA RMS matches; a 0.5 dB ear verification catches that."
                />
              </div>
              {playingPair && (
                <button type="button" className="btn sm danger" onClick={handleStop}>
                  Stop Noise ({playingPair})
                </button>
              )}
            </div>

            {orderedPairs.map((pk) => {
              const pchs = session.channels.filter((c) => c.pair_key === pk);
              const res = passChecked[pk];
              const isPlaying = playingPair === pk;
              const isMono = pchs.length <= 1;
              const pullDirection = res && res.perception !== "centered" ? res.perception : null;
              return (
                <div
                  key={pk}
                  className={`ch-row ${pullDirection ? "warn" : ""}`}
                  style={{ flexDirection: "column", alignItems: "stretch", gap: "0.45rem" }}
                >
                  <div className="row" style={{ justifyContent: "space-between", gap: "0.5rem" }}>
                    <div className="row" style={{ gap: "0.45rem" }}>
                      <strong style={{ textTransform: "capitalize" }}>{pk}</strong>
                      <span className="muted" style={{ fontSize: "0.78rem" }}>
                        ({pchs.map((c) => c.label).join(" + ")})
                      </span>
                      {!res && <span className="badge muted">Pending</span>}
                      {res?.perception === "centered" && <span className="badge ok">✓ Centered</span>}
                      {pullDirection && (
                        <span className="badge warn">
                          Pulls {pullDirection.toUpperCase()} → Cut {pullDirection} by {res.recommended_trim_db.toFixed(1)} dB
                        </span>
                      )}
                    </div>

                    <button
                      type="button"
                      className={`btn sm ${isPlaying ? "danger" : res?.perception === "centered" ? "" : "primary"}`}
                      onClick={() => (isPlaying ? handleStop() : handleGuidedPairPlay(pk))}
                    >
                      {isPlaying ? "Stop" : `Verify ${pk} (Pink)`}
                    </button>
                  </div>

                  {!isMono ? (
                    <div className="row" style={{ justifyContent: "space-between", gap: "0.45rem" }}>
                      <span className="muted" style={{ fontSize: "0.78rem" }}>
                        Where does sound sit? (Cut louder side only, do NOT change volume):
                      </span>
                      <div className="row" style={{ gap: "0.35rem" }}>
                        <button type="button" className="btn sm" onClick={() => handleFeedback(pk, "left")}>
                          ← Pulls Left (-0.5 dB L)
                        </button>
                        <button type="button" className="btn sm primary" onClick={() => handleFeedback(pk, "centered")}>
                          Centered (0 dB)
                        </button>
                        <button type="button" className="btn sm" onClick={() => handleFeedback(pk, "right")}>
                          Pulls Right (-0.5 dB R) →
                        </button>
                      </div>
                    </div>
                  ) : (
                    <div className="row" style={{ justifyContent: "space-between", gap: "0.45rem" }}>
                      <span className="muted" style={{ fontSize: "0.78rem" }}>
                        Subwoofer verification (cut sub gain if overpowering):
                      </span>
                      <button type="button" className="btn sm primary" onClick={() => handleFeedback(pk, "centered")}>
                        Mark Balanced
                      </button>
                    </div>
                  )}

                  {res && (
                    <div className="muted" style={{ fontSize: "0.78rem" }}>
                      {res.guidance}
                    </div>
                  )}
                </div>
              );
            })}
          </div>
        </DetailFlap>

        <div className="step-footer">
          <div className="step-footer-actions">
            <button type="button" className="btn" onClick={handleStartIteratePass}>
              Pass 2 / Iterate Levels
            </button>
            <button className="btn primary" onClick={onNext}>
              Continue to Step 5 →
            </button>
          </div>
        </div>
      </StepShell>
    </>
  );
}
