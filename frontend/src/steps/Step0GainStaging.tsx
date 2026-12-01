import { useState } from "react";
import { api, GainStagingState, TuningSession } from "../api/client";
import { AdvancedSettingsCog } from "../components/AdvancedSettingsCog";
import { InfoTip } from "../components/Disclosure";
import { StepShell } from "../components/StepShell";

interface Props {
  session: TuningSession;
  onSessionUpdate: (s: TuningSession) => void;
  onNext: () => void;
}

type GainMethodId = "oscilloscope" | "clip_light" | "dmm" | "ear";

const GAIN_METHODS: Array<{
  id: GainMethodId;
  rank: string;
  title: string;
  badge: string;
  tone: "ok" | "info" | "warn" | "muted";
  summary: string;
  canMuteDownstream: boolean;
  steps: string[];
}> = [
  {
    id: "oscilloscope",
    rank: "#1 Best",
    title: "Oscilloscope (O-Scope / DD-1)",
    badge: "Highest Accuracy",
    tone: "ok",
    summary: "Visually detects exact waveform flat-topping at each output stage.",
    canMuteDownstream: true,
    steps: [
      "Keep downstream components (DSP output / amps / speakers) muted or disconnected so you test one component at a time safely.",
      "Play the automatic tone (0 dBFS 1 kHz = zero overlap for Head Unit/Mids/Highs; -5 dBFS 40–50 Hz = +5 dB overlap strictly for Subwoofers).",
      "Upstream Gear (Head Unit / LOC / KEYLOC / Line Driver / DSP): maximizing clean electrical signal (stopping just below clipping) IS the goal here — it gives you the highest signal-to-noise ratio (SNR) and lowest noise floor / hiss.",
      "Final Amplifier Stage ONLY (The Golden Rule): Strictly at the amplifier gain knobs driving speakers, stop raising gain at WHICHEVER limiting factor hits first: (1) Electrical clipping on the scope OR (2) Mechanical/acoustic speaker breakup (sudden bloated/muddy shift, harshness/strain, abnormal cone/door rattling, or mechanical popping/slapping near Xmax — e.g., a 2000W amp driving a 500W sub hits mechanical limits long before the scope clips).",
    ],
  },
  {
    id: "clip_light",
    rank: "#2 Great",
    title: "DSP / Amp Clip Lights",
    badge: "Built-In LEDs",
    tone: "ok",
    summary: "Fast LED clip check on DSP inputs/outputs and modern amplifiers.",
    canMuteDownstream: true,
    steps: [
      "Mute downstream speakers/amps while testing the Head Unit / LOC → DSP input stage so speakers aren't blasted during calibration.",
      "Upstream Gear (Source & DSP): maximizing clean electrical signal (turn up until clip LED flickers, then back off 2 clicks cleanly) IS the goal here — it gives you the best SNR and lowest hiss.",
      "Final Amplifier Stage ONLY (The Golden Rule): Strictly at the amp gain knobs driving speakers, stop raising gain at WHICHEVER limiting factor hits first: (1) Electrical clipping (amp clip/protect LED flickers — back down just until dark) OR (2) Mechanical/acoustic speaker breakup (sudden bloated/muddy shift, harshness/strain, abnormal cone/door rattling, or mechanical popping/slapping near Xmax — e.g., a 2000W amp driving a 500W sub will hit mechanical limits long before the clip LED ever turns on).",
      "Re-verify upstream volume afterward to confirm no earlier stage was bottlenecking the signal.",
    ],
  },
  {
    id: "dmm",
    rank: "#3 Good",
    title: "Multimeter (AC Volts)",
    badge: "Conservative Headroom",
    tone: "info",
    summary: "Calculates AC target voltage from RMS wattage while leaving headroom.",
    canMuteDownstream: true,
    steps: [
      "Disconnect/mute speaker leads while probing upstream/amp terminals with a True-RMS AC voltmeter. For upstream gear (Head Unit / LOC / DSP), maximizing clean electrical voltage just below clip IS the goal for best SNR and lowest hiss.",
      "Calculate nominal amp target VAC = √(Amp RMS Watts × Speaker Ohms) — then back off 10–15% below that number, because amps routinely overrate RMS power even on strong electrical.",
      "Final Amplifier Stage ONLY (The Golden Rule): Play the automatic test tone (0 dBFS zero-overlap for mids/highs, -5 dBFS for subwoofers) and strictly on the amp gain knobs stop at WHICHEVER limiting factor hits first: (1) Your conservative AC voltage target OR (2) Mechanical/acoustic speaker breakup (sudden bloated/muddy shift, harshness/strain, abnormal cone/door rattling, or mechanical popping/slapping near Xmax — e.g., a 2000W amp on a 500W sub reaches mechanical excursion limits well before electrical ceiling).",
    ],
  },
  {
    id: "ear",
    rank: "#4 Last Resort",
    title: "By Ear",
    badge: "Last Resort",
    tone: "warn",
    summary: "Auditory limit check when no scope, clip LED, or DMM is available.",
    canMuteDownstream: false,
    steps: [
      "Play the test tone at low volume first. Upstream Gear (Head Unit / LOC / DSP): maximizing clean signal just below audible source/DSP distortion IS the goal for best SNR and lowest hiss (keep tweeters high-passed for safety!).",
      "Final Amplifier Stage ONLY (The Golden Rule): Slowly raise amp gain while stopping at WHICHEVER hits first: (1) Electrical/dynamic compression (volume stops rising smoothly) OR (2) Mechanical/acoustic speaker breakup (sudden bloated/muddy shift, harshness/strain, abnormal cone/door rattling, or mechanical popping/slapping near Xmax — e.g., a 2000W amp on a 500W sub hits mechanical breakup long before the amp runs out of power).",
      "Immediately back down 2–3 clicks the instant you hear breakup or compression, and record that clean ceiling.",
    ],
  },
];

const TONE_OPTIONS = [
  { id: "sine_1khz", label: "1 kHz Sine (Head Unit / DSP / Mids & Highs)", recommendedDb: 0 },
  { id: "sine_40hz", label: "40 Hz Sine (Subwoofer)", recommendedDb: -5 },
  { id: "sine_50hz", label: "50 Hz Sine (Sub / Midbass)", recommendedDb: -5 },
  { id: "pink_mono", label: "Pink Noise (Full-Band Check)", recommendedDb: -6 },
];

const LEVEL_PRESETS = [
  { db: 0, label: "0 dBFS (Zero Overlap — Head Unit / DSP / Mids & Highs)" },
  { db: -5, label: "-5 dBFS (+5 dB Overlap — Subwoofer Only)" },
  { db: -10, label: "-10 dBFS (+10 dB Heavy Overlap — Advanced / SPL Only)" },
];

function recommendedLevelForTone(toneId: string): number {
  return TONE_OPTIONS.find((t) => t.id === toneId)?.recommendedDb ?? 0;
}

function GainMethodDiagram({ method }: { method: GainMethodId }) {
  return (
    <svg
      viewBox="0 0 210 92"
      width={210}
      height={92}
      role="img"
      aria-label={`Diagram for ${method}`}
      style={{
        flexShrink: 0,
        background: "#090a0c",
        border: "1px solid var(--border-hairline)",
        borderRadius: "5px",
      }}
    >
      {method === "oscilloscope" && (
        <>
          <line x1="16" y1="46" x2="194" y2="46" stroke="#2c333d" strokeDasharray="2 2" />
          <path d="M 18 46 Q 42 12 66 46 T 114 46" fill="none" stroke="#7ee2b8" strokeWidth="1.8" />
          <path d="M 122 46 L 136 22 L 154 22 L 168 46 L 182 70 L 194 70" fill="none" stroke="#ff4d6d" strokeWidth="1.6" strokeDasharray="3 2" />
          <text x="20" y="16" fill="#7ee2b8" fontSize="8.5" fontFamily="Cascadia Mono, Consolas, monospace">CLEAN SINE</text>
          <text x="122" y="16" fill="#ff8ca0" fontSize="8.5" fontFamily="Cascadia Mono, Consolas, monospace">CLIPPED FLAT</text>
          <text x="14" y="84" fill="#7f8896" fontSize="8" fontFamily="Cascadia Mono, Consolas, monospace">O-SCOPE · MUTE DOWNSTREAM</text>
        </>
      )}
      {method === "clip_light" && (
        <>
          <rect x="20" y="22" width="170" height="44" rx="4" fill="none" stroke="#475569" strokeWidth="1.4" />
          <circle cx="52" cy="44" r="9" fill="#7ee2b8" opacity="0.25" stroke="#7ee2b8" strokeWidth="1.5" />
          <circle cx="96" cy="44" r="9" fill="#e5a93b" opacity="0.3" stroke="#e5a93b" strokeWidth="1.5" />
          <circle cx="140" cy="44" r="9" fill="#ff4d6d" opacity="0.3" stroke="#ff4d6d" strokeWidth="1.5" />
          <text x="41" y="61" fill="#7ee2b8" fontSize="7.5" fontFamily="Cascadia Mono, Consolas, monospace">SIGNAL</text>
          <text x="86" y="61" fill="#e5a93b" fontSize="7.5" fontFamily="Cascadia Mono, Consolas, monospace">WARN</text>
          <text x="130" y="61" fill="#ff8ca0" fontSize="7.5" fontFamily="Cascadia Mono, Consolas, monospace">CLIP</text>
          <text x="14" y="84" fill="#7f8896" fontSize="8" fontFamily="Cascadia Mono, Consolas, monospace">BACK OFF UNTIL CLIP LED DARK</text>
        </>
      )}
      {method === "dmm" && (
        <>
          <rect x="40" y="16" width="130" height="50" rx="4" fill="none" stroke="#6c7480" strokeWidth="1.4" />
          <rect x="52" y="24" width="106" height="22" rx="2" fill="#141820" />
          <text x="64" y="39" fill="#f5f7fa" fontSize="12" fontFamily="Cascadia Mono, Consolas, monospace">V AC = √(W×Ω)</text>
          <text x="52" y="58" fill="#e5a93b" fontSize="8" fontFamily="Cascadia Mono, Consolas, monospace">-10% HEADROOM SAFETY</text>
          <text x="14" y="84" fill="#7f8896" fontSize="8" fontFamily="Cascadia Mono, Consolas, monospace">PROBES ON SPKR OUT (UNPLUGGED)</text>
        </>
      )}
      {method === "ear" && (
        <>
          <ellipse cx="105" cy="42" rx="22" ry="26" fill="none" stroke="#94a3b8" strokeWidth="1.4" />
          <path d="M 52 34 Q 44 42 52 50 M 44 28 Q 34 42 44 56" fill="none" stroke="#e5a93b" strokeWidth="1.5" />
          <path d="M 158 34 Q 166 42 158 50 M 166 28 Q 176 42 166 56" fill="none" stroke="#e5a93b" strokeWidth="1.5" />
          <text x="14" y="84" fill="#7f8896" fontSize="8" fontFamily="Cascadia Mono, Consolas, monospace">LAST RESORT · STOP IF HARSH</text>
        </>
      )}
    </svg>
  );
}

export function Step0GainStaging({ session, onSessionUpdate, onNext }: Props) {
  const [form, setForm] = useState<GainStagingState>(session.gain_staging);
  const initialMethod: GainMethodId =
    form.amp_method === "oscilloscope" ||
    form.amp_method === "clip_light" ||
    form.amp_method === "dmm" ||
    form.amp_method === "ear"
      ? (form.amp_method as GainMethodId)
      : "oscilloscope";
  const [selectedMethod, setSelectedMethod] = useState<GainMethodId>(initialMethod);
  const [hpfGateConfirmed, setHpfGateConfirmed] = useState<boolean>(
    Boolean(form.head_unit_verified || form.dsp_verified || form.amps_verified)
  );
  const [toneType, setToneType] = useState("sine_1khz");
  const [customToneLevel, setCustomToneLevel] = useState<number | null>(null);
  const [tonePlaying, setTonePlaying] = useState(false);
  const [toneErr, setToneErr] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);

  const starterHpfRows = [
    {
      band: "Tweeters",
      present: session.channels.some((c) => c.driver_type === "tweeter"),
      hpf: "3,500–4,000 Hz @ 24 dB/oct LR",
    },
    {
      band: "Midranges",
      present: session.channels.some((c) => c.driver_type === "midrange"),
      hpf: "300–400 Hz @ 24 dB/oct LR",
    },
    {
      band: "Midbass / Full-Range",
      present: session.channels.some((c) => c.driver_type === "midbass" || c.driver_type === "full_range"),
      hpf: "80–100 Hz @ 24 dB/oct LR",
    },
    {
      band: "Subwoofer (Subsonic)",
      present: session.channels.some((c) => c.driver_type === "subwoofer"),
      hpf: "25–30 Hz @ 24 dB/oct LR",
    },
  ].filter((r) => r.present);

  const activeToneDb = customToneLevel ?? recommendedLevelForTone(toneType);
  const methodSpec = GAIN_METHODS.find((m) => m.id === selectedMethod) || GAIN_METHODS[0];

  const handleSelectMethod = (m: GainMethodId) => {
    setSelectedMethod(m);
    setForm((prev) => ({
      ...prev,
      head_unit_method: m === "dmm" ? "clip_light" : m,
      amp_method: m,
    }));
  };

  const handleToggleTone = async () => {
    setToneErr(null);
    if (tonePlaying) {
      await api.stopSignal().catch(() => {});
      setTonePlaying(false);
      return;
    }
    try {
      const safeLvl = toneType === "pink_mono" ? Math.min(activeToneDb, -6) : activeToneDb;
      await api.startSignal(toneType, safeLvl, toneType.startsWith("sine_"));
      setTonePlaying(true);
    } catch (ex) {
      setToneErr(ex instanceof Error ? ex.message : String(ex));
    }
  };

  const save = async (advance: boolean) => {
    setSaving(true);
    try {
      if (tonePlaying) {
        await api.stopSignal().catch(() => {});
        setTonePlaying(false);
      }
      const updated = await api.updateGainStaging(session.session_id, form);
      onSessionUpdate(updated);
      if (advance) onNext();
    } finally {
      setSaving(false);
    }
  };

  const allChecked = form.head_unit_verified && form.dsp_verified && form.amps_verified;

  return (
    <StepShell
      step={0}
      title="Gain Staging & Test Tones"
      subtitle="Verify unclipped headroom across every component in your signal chain before plugging in the mic."
      stepTitle="Gain Staging"
      headerRight={
        <AdvancedSettingsCog label="Advanced Test-Tone Level Override">
          <label className="field">
            Override Test-Tone Level (dBFS)
            <select
              aria-label="Advanced test tone level override"
              value={customToneLevel ?? "auto"}
              onChange={(e) => setCustomToneLevel(e.target.value === "auto" ? null : Number(e.target.value))}
            >
              <option value="auto">Automatic Scientific Default (0 dBFS Mids/Highs · -5 dBFS Sub)</option>
              {LEVEL_PRESETS.map((lv) => (
                <option key={lv.db} value={lv.db}>
                  {lv.label}
                </option>
              ))}
            </select>
          </label>
        </AdvancedSettingsCog>
      }
      tags={[
        {
          label: "Pre-Mic Setup",
          tone: "ok",
          tooltip: "Keep the measurement mic unplugged during Step 0 gain staging.",
        },
        {
          label: "0 dBFS Mids/Highs · -5 dBFS Sub",
          tone: "info",
          tooltip: "Lower -dBFS tones create more gain overlap (pushing amp gain higher). Head Unit, DSP, and Mids/Highs use 0 dBFS (zero overlap); -5 dBFS (+5 dB overlap) is reserved strictly for subwoofers.",
        },
        {
          label: `Method: ${methodSpec.title.split(" ")[0]}`,
          tone: "muted",
          tooltip: "Choose your gain-staging tool inside Step 0 below (O-Scope best → By Ear last resort).",
        },
      ]}
      guideContent={
        <div style={{ display: "flex", flexDirection: "column", gap: "0.6rem", fontSize: "0.84rem" }}>
          <div>
            <strong>1. Signal Chain Order — Maximize Clean Upstream Signal First:</strong> Set levels in physical
            order: <code>Head Unit / Source</code> → <code>Optional LOC / KEYLOC / Line Driver</code> →{" "}
            <code>DSP Input &amp; Output</code> → <code>Amplifiers</code>. For all <strong>upstream electronics</strong>{" "}
            before the amplifiers, <strong>maximizing clean electrical voltage</strong> (stopping just below clipping)
            IS the goal — it gives you the best signal-to-noise ratio (SNR) and lowest hiss. Reset all EQ, bass
            boost, and loudness to flat first.
          </div>
          <div>
            <strong>2. Gain Overlap &amp; Tone Levels:</strong> Setting gain to clip on a quieter tone (e.g.{" "}
            <code>-5 dBFS</code> or <code>-10 dBFS</code>) forces you to turn gain <em>higher</em> by that many dB of{" "}
            <strong>overlap</strong>, risking tweeter damage and clipping on 0 dBFS peaks. Head Unit, DSP, mids, and
            tweeters automatically use <code>0 dBFS</code> (<strong>zero overlap</strong>); <code>-5 dBFS</code> (+5 dB
            overlap) is reserved strictly for <strong>subwoofers</strong>.
          </div>
          <div>
            <strong>3. The Golden Rule (Final Amplifier Stage ONLY):</strong> Only at the amplifier gain knobs driving
            speakers do two limiting factors apply — stop at whichever hits first: <strong>(1) Electrical clipping</strong>{" "}
            OR <strong>(2) Mechanical/acoustic speaker breakup</strong> (bloated/muddy shift, harshness/strain,
            abnormal cone/door rattling, or popping/slapping near Xmax).
          </div>
        </div>
      }
    >
      {/* Mandatory Conservative Starter HPF Gate */}
      <div
        className="card sub"
        style={{
          display: "flex",
          flexDirection: "column",
          gap: "0.55rem",
          borderColor: hpfGateConfirmed ? "rgba(126, 226, 184, 0.35)" : "rgba(229, 169, 59, 0.45)",
        }}
      >
        <div className="row" style={{ justifyContent: "space-between" }}>
          <strong style={{ color: "var(--text-heading)" }}>
            Required Safety Gate: Set Conservative Starter HPFs First
          </strong>
          <span className={`badge ${hpfGateConfirmed ? "ok" : "warn"}`}>
            {hpfGateConfirmed ? "Protected ✓" : "Required Before Test Tones"}
          </span>
        </div>
        <div className="muted" style={{ fontSize: "0.81rem" }}>
          Never run gain-staging tones on unprotected speakers. Set these conservative 24 dB/oct Linkwitz-Riley starter
          High-Pass Filters in your DSP before playing any tone:
        </div>
        <div className="grid-2" style={{ gap: "0.4rem" }}>
          {starterHpfRows.map((r) => (
            <div key={r.band} className="ch-row" style={{ padding: "0.42rem 0.65rem" }}>
              <strong style={{ fontSize: "0.82rem" }}>{r.band}</strong>
              <span className="badge info">{r.hpf}</span>
            </div>
          ))}
        </div>
        <label className="row" style={{ cursor: "pointer", fontSize: "0.85rem", color: "var(--text-heading)" }}>
          <input
            type="checkbox"
            checked={hpfGateConfirmed}
            onChange={(e) => setHpfGateConfirmed(e.target.checked)}
          />
          <strong>I have set conservative starter HPFs in my DSP</strong>
        </label>
      </div>

      {/* Interactive Method Picker */}
      <div style={{ display: "flex", flexDirection: "column", gap: "0.55rem" }}>
        <strong style={{ fontSize: "0.9rem", color: "var(--text-heading)" }}>
          Choose Your Gain-Staging Method (Ranked Best to Worst)
        </strong>
        <div className="method-grid">
          {GAIN_METHODS.map((m) => (
            <button
              key={m.id}
              type="button"
              className={`method-card ${selectedMethod === m.id ? "active" : ""}`}
              onClick={() => handleSelectMethod(m.id)}
            >
              <div className="row" style={{ justifyContent: "space-between", width: "100%" }}>
                <span className={`badge ${m.tone}`}>{m.rank}</span>
                <span className="muted" style={{ fontSize: "0.72rem" }}>
                  {m.badge}
                </span>
              </div>
              <strong style={{ color: "var(--text-heading)", fontSize: "0.88rem", marginTop: "0.15rem" }}>
                {m.title}
              </strong>
              <span className="muted" style={{ fontSize: "0.78rem" }}>
                {m.summary}
              </span>
            </button>
          ))}
        </div>

        {/* Method-Specific Guided Walkthrough + Visual */}
        <div className="card sub" style={{ display: "flex", flexWrap: "wrap", gap: "0.85rem", alignItems: "center" }}>
          <GainMethodDiagram method={selectedMethod} />
          <div style={{ flex: "1 1 280px", display: "flex", flexDirection: "column", gap: "0.35rem" }}>
            <div className="row" style={{ gap: "0.45rem" }}>
              <strong style={{ color: "var(--text-heading)" }}>{methodSpec.title} Walkthrough</strong>
              {methodSpec.canMuteDownstream && (
                <span className="badge ok">Downstream Can Stay Muted</span>
              )}
            </div>
            <ol style={{ margin: 0, paddingLeft: "1.15rem", fontSize: "0.82rem", display: "grid", gap: "0.22rem" }}>
              {methodSpec.steps.map((st, idx) => (
                <li key={idx} className="muted" style={{ color: "var(--text)" }}>
                  {st}
                </li>
              ))}
            </ol>
          </div>
          <div className="banner warn" style={{ width: "100%", fontSize: "0.82rem" }}>
            <span>
              <strong>Upstream vs. Final Amp Stage (The Golden Rule):</strong> For <strong>upstream gear</strong> (Head
              Unit, LOC/KEYLOC, Line Driver, DSP), maximizing clean electrical voltage just below clipping{" "}
              <strong>IS</strong> the goal for highest SNR and lowest hiss. The <strong>Golden Rule</strong> applies{" "}
              <strong>ONLY to the final amplifier gain stage</strong> driving your speakers (O-Scope, Clip Lights, and
              DMM cannot warn you if a 2,000W amp is overpowering a 500W sub past Xmax): always stop amp gain at
              whichever hits first — <strong>(1) Electrical clipping</strong> OR{" "}
              <strong>(2) Mechanical/acoustic speaker breakup</strong> (bloated/muddy shift, harshness/strain, abnormal
              cone/door rattle, or popping/slapping near Xmax).
            </span>
          </div>
        </div>
      </div>

      {/* Built-In Test Tone Player */}
      <div className="card sub" style={{ display: "flex", flexDirection: "column", gap: "0.55rem" }}>
        <div className="row" style={{ justifyContent: "space-between", gap: "0.5rem" }}>
          <div className="row" style={{ gap: "0.45rem" }}>
            <strong>In-App Test Tone Generator</strong>
            <InfoTip
              label="Test tone level rule"
              text="Head unit, DSP, mids, and tweeters use 0 dBFS (zero gain overlap) so dynamic peaks never clip. Subwoofer tones (40/50 Hz) use -5 dBFS (+5 dB overlap). Only change inside the top-right Advanced cog if you know why."
            />
          </div>
          <span className="badge info">Level: {activeToneDb} dBFS {customToneLevel == null ? "(Auto)" : "(Custom)"}</span>
        </div>

        <div className="row" style={{ gap: "0.5rem", flexWrap: "wrap" }}>
          <select aria-label="Test tone signal" value={toneType} onChange={(e) => setToneType(e.target.value)}>
            {TONE_OPTIONS.map((t) => (
              <option key={t.id} value={t.id}>
                {t.label}
              </option>
            ))}
          </select>

          <button
            type="button"
            className={`btn ${tonePlaying ? "danger" : "primary"}`}
            disabled={!hpfGateConfirmed}
            title={hpfGateConfirmed ? "Start or stop test tone" : "Confirm conservative starter HPFs above first"}
            onClick={handleToggleTone}
          >
            {tonePlaying ? "Stop Test Tone" : `Play ${TONE_OPTIONS.find((t) => t.id === toneType)?.id === "pink_mono" ? "Pink Noise" : "Test Tone"}`}
          </button>
        </div>
        {toneErr && <div style={{ color: "var(--danger)", fontSize: "0.8rem" }}>{toneErr}</div>}
      </div>

      {/* Signal Chain Checklist */}
      <div style={{ display: "flex", flexDirection: "column", gap: "0.5rem" }}>
        <div className="ch-row">
          <label className="row" style={{ cursor: "pointer", flex: "1 1 260px" }}>
            <input
              type="checkbox"
              checked={form.head_unit_verified}
              onChange={(e) => setForm({ ...form, head_unit_verified: e.target.checked })}
            />
            <strong>1. Source / Head Unit (+ any LOC or OEM corrector) clean max verified</strong>
          </label>
          <label className="row" style={{ gap: "0.4rem", fontSize: "0.8rem", color: "var(--text-muted)" }}>
            <span>Max Volume</span>
            <input
              type="text"
              placeholder="e.g. 28 / 40"
              value={form.head_unit_max_clean_volume || ""}
              onChange={(e) => setForm({ ...form, head_unit_max_clean_volume: e.target.value })}
              style={{ width: "120px" }}
            />
          </label>
        </div>

        <label className="ch-row" style={{ cursor: "pointer" }}>
          <span className="row">
            <input
              type="checkbox"
              checked={form.dsp_verified}
              onChange={(e) => setForm({ ...form, dsp_verified: e.target.checked })}
            />
            <strong>2. DSP input &amp; output clip indicators clear</strong>
          </span>
        </label>

        <label className="ch-row" style={{ cursor: "pointer" }}>
          <span className="row">
            <input
              type="checkbox"
              checked={form.amps_verified}
              onChange={(e) => setForm({ ...form, amps_verified: e.target.checked })}
            />
            <strong>3. All amplifier gains set below clipping (with headroom margin)</strong>
          </span>
        </label>
      </div>

      <label className="field">
        Optional Gain-Staging Notes
        <input
          type="text"
          placeholder="e.g. Verified clean max volume 28/40 with O-Scope; sub amp set at -5 dBFS"
          value={form.notes}
          onChange={(e) => setForm({ ...form, notes: e.target.value })}
        />
      </label>

      <div className="step-footer">
        <div className="step-footer-actions">
          <button className="btn" onClick={() => save(false)} disabled={saving}>
            Save Progress
          </button>
          <button
            className="btn primary"
            onClick={() => save(true)}
            disabled={saving || !allChecked || !hpfGateConfirmed}
          >
            Save &amp; Continue →
          </button>
        </div>
      </div>
    </StepShell>
  );
}
