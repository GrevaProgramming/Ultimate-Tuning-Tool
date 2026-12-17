import { useState } from "react";
import { api, SolveApfResponse, TuningSession } from "../api/client";
import { AcousticChart } from "../components/AcousticChart";
import { ManualDspCard } from "../components/ManualDspCard";
import { StepShell } from "../components/StepShell";

interface Props {
  session: TuningSession;
  onSessionUpdate: (s: TuningSession) => void;
  onNext: () => void;
}

export function Step9ApfOptional({ session, onSessionUpdate, onNext }: Props) {
  const [apfPair, setApfPair] = useState<string>("");
  const [apfRes, setApfRes] = useState<SolveApfResponse | null>(null);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);

  const stereoPairs = [...new Set(session.channels.filter((c) => c.side === "left").map((c) => c.pair_key))];

  const handleSolveApf = async () => {
    setErr(null);
    setBusy(true);
    try {
      const res = await api.solveApf(session.session_id, apfPair || undefined);
      setApfRes(res);
      onSessionUpdate(res.session);
    } catch (ex) {
      setErr(ex instanceof Error ? ex.message : String(ex));
    } finally {
      setBusy(false);
    }
  };

  return (
    <StepShell
      step={9}
      title="All-Pass Filters (Optional)"
      subtitle="Optional advanced pass for DSPs supporting 1st/2nd-order APFs to fix localized L/R phase mismatches."
      stepTitle="Optional APF Optimizer"
      tags={[
        {
          label: "OPTIONAL STEP",
          tone: "info",
          tooltip: "Only needed if your DSP hardware supports All-Pass Filters and L/R phase still diverges across a narrow band. Safe to skip straight to Step 10.",
        },
        {
          label: "Uses Step 8 Phase Sweeps",
          tone: "muted",
          tooltip: "Optimizes residual L - R phase after stripping pure delay using measurements captured in Step 8.",
        },
      ]}
      guideContent={
        <div style={{ display: "flex", flexDirection: "column", gap: "0.55rem", fontSize: "0.84rem" }}>
          <div className="banner info">
            <span>
              <strong>Optional Hardware Feature:</strong> Basic DSPs often do not include All-Pass Filters (APFs). If
              your DSP lacks APFs or your stereo center already sounds rock-solid after Step 8, skip straight to Step 10
              Verification &amp; Export.
            </span>
          </div>
          <ol style={{ margin: 0, paddingLeft: "1.2rem", display: "grid", gap: "0.25rem" }}>
            <li>
              Select all stereo pairs (or one specific pair such as Midbass or Midrange) using the Step 8 stationary-mic
              phase sweeps.
            </li>
            <li>
              Click <strong>Optimize All-Pass Filters</strong> below to strip out delay and calculate any beneficial 1st-
              or 2nd-order APF biquads.
            </li>
          </ol>
        </div>
      }
    >
      {err && <div className="banner danger">{err}</div>}

      <div className="row" style={{ gap: "0.55rem", flexWrap: "wrap" }}>
        <label className="row" style={{ gap: "0.45rem", fontSize: "0.83rem", color: "var(--text-muted)" }}>
          <span>Target Stereo Pair</span>
          <select aria-label="APF stereo pair" value={apfPair} onChange={(e) => setApfPair(e.target.value)}>
            <option value="">All Stereo Pairs</option>
            {stereoPairs.map((pk) => (
              <option key={pk} value={pk}>
                {pk}
              </option>
            ))}
          </select>
        </label>
      </div>

      {/* Solve placed BELOW controls */}
      <div className="row" style={{ justifyContent: "flex-end" }}>
        <button
          className="btn primary"
          onClick={handleSolveApf}
          disabled={busy}
          title="Press after completing Step 8 Phase sweeps"
        >
          {busy ? "Optimizing..." : "Optimize All-Pass Filters"}
        </button>
      </div>

      {apfRes && (
        <div style={{ display: "flex", flexDirection: "column", gap: "0.75rem" }}>
          {apfRes.recommendations.map((r) => (
            <div key={r.pair_key} className="card sub">
              <div className="row" style={{ justifyContent: "space-between", marginBottom: "0.45rem" }}>
                <strong>
                  {r.pair_key} → {r.target_channel_id}
                </strong>
                {r.rejected_crossover_collateral_damage ? (
                  <span className="badge warn">Bypassed — Crossover Protection</span>
                ) : r.beneficial === false ? (
                  <span className="badge muted">Bypassed (No APF Needed)</span>
                ) : (
                  <span className="badge ok">
                    RMS {r.rms_phase_error_before_deg}° → {r.rms_phase_error_after_deg}°
                  </span>
                )}
              </div>
              {r.rejected_crossover_collateral_damage && r.collateral_damage_detail && (
                <div className="banner warn" style={{ marginBottom: "0.55rem", fontSize: "0.8rem" }}>
                  <div>
                    <strong>Crossover Summation Protection:</strong>{" "}
                    {r.collateral_damage_detail.replace(/^rejected_crossover_collateral_damage:\s*/i, "")}
                  </div>
                </div>
              )}
              <p className="muted" style={{ margin: "0 0 0.55rem", fontSize: "0.82rem" }}>
                {r.guidance}
              </p>
              <AcousticChart
                plot={null}
                mode="delta"
                freqsOverrideHz={r.frequencies_hz}
                phaseDeltaBefore={r.phase_diff_before_deg}
                phaseDeltaAfter={r.phase_diff_after_deg}
              />
              {r.apf_group_delay_ms?.length && r.blauert_ceiling_ms?.length ? (
                <div style={{ marginTop: "0.55rem" }}>
                  <AcousticChart
                    plot={null}
                    mode="group_delay"
                    groupDelaySeries={{
                      freqsHz: r.frequencies_hz,
                      groupDelayMs: r.apf_group_delay_ms,
                      ceilingMs: r.blauert_ceiling_ms,
                      peakMs: r.peak_group_delay_ms,
                      label: `${r.pair_key} APF Group Delay vs. Blauert & Laws Audibility Ceiling`,
                    }}
                  />
                </div>
              ) : null}
            </div>
          ))}
          <ManualDspCard card={apfRes.dsp_card} />
        </div>
      )}

      <div className="step-footer">
        <div className="step-footer-actions">
          <button type="button" className="btn primary" onClick={onNext}>
            {apfRes ? "Continue to Step 10 →" : "Skip Optional APF → Step 10"}
          </button>
        </div>
      </div>
    </StepShell>
  );
}
