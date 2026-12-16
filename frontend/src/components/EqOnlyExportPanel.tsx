import { useEffect, useMemo, useState } from "react";
import { api, saveExportTextFile, TuningSession } from "../api/client";

type ExportTargetId =
  | "eqapo"
  | "peace"
  | "fletcher"
  | "helix"
  | "minidsp"
  | "goldhorn"
  | "generic";

interface TargetMeta {
  id: ExportTargetId;
  group: "pc" | "dsp";
  name: string;
  subtitle: string;
  ext: string;
  steps: string[];
}

const EXPORT_TARGETS: TargetMeta[] = [
  {
    id: "eqapo",
    group: "pc",
    name: "Equalizer APO",
    subtitle: "Consolidated config.txt",
    ext: ".txt",
    steps: [
      "Save or copy this file into C:\\Program Files\\EqualizerAPO\\config\\ (e.g. UTT_EQ.txt).",
      "Open Equalizer APO Configuration Editor and add an Include pointing to this file (or paste directly into config.txt).",
      "Keep the included Preamp line intact so Windows CAudioLimiter (-1.5 dB ISP margin) never triggers.",
    ],
  },
  {
    id: "peace",
    group: "pc",
    name: "Peace Equalizer",
    subtitle: "Valid .peace INI preset",
    ext: ".peace",
    steps: [
      "Save the .peace preset into C:\\Program Files\\EqualizerAPO\\config\\ (or click Import inside Peace GUI).",
      "Select the imported preset in Peace's preset list; per-channel bands populate automatically.",
      "Do not raise Peace's Pre Amp slider above the exported PreAmp value (-1.5 dB Windows ISP headroom included).",
    ],
  },
  {
    id: "fletcher",
    group: "pc",
    name: "Fletcher EQ",
    subtitle: "Unified L/R preset (.txt)",
    ext: ".txt",
    steps: [
      "Click Download .txt — the save dialog opens directly in %APPDATA%\\Fletcher\\presets\\ (contains separate Channel: L and Channel: R filter banks plus Preamp).",
      "Select the saved preset from Fletcher's preset list (restart Fletcher if it was already open so it picks up the new file). Do not use Fletcher's headphone Import button, which merges L & R into a single shared curve.",
    ],
  },
  {
    id: "helix",
    group: "dsp",
    name: "Helix / Match / Brax",
    subtitle: "DSP PC-Tool Sheet + REW PEQ",
    ext: ".txt",
    steps: [
      "Enter each channel's Total Channel Output Gain (and crossovers if used) in Audiotec Fischer DSP PC-Tool first.",
      "Switch to the channel EQ tab -> Import REW Filter Settings, and load each channel's REW PEQ .txt file.",
      "Confirm output level stays at or below the printed gain trim so the DSP never clips internally.",
    ],
  },
  {
    id: "minidsp",
    group: "dsp",
    name: "MiniDSP (2x4 HD / Flex / C-DSP)",
    subtitle: "Cascaded Biquads or REW .txt",
    ext: ".txt",
    steps: [
      "Select 48 kHz or 96 kHz to match your MiniDSP unit's internal DSP sample rate.",
      "In MiniDSP Device Console -> PEQ -> Advanced / Biquad Programming, click Paste Biquads and apply.",
      "Set each channel's Output Gain to the Total Gain shown above to preserve digital headroom.",
    ],
  },
  {
    id: "goldhorn",
    group: "dsp",
    name: "Goldhorn DSP",
    subtitle: "REW PEQ .txt + Tab Sheet",
    ext: ".txt",
    steps: [
      "Set each output channel's Master/Output Level trim to the Total Channel Output Gain shown above.",
      "Use Goldhorn's REW EQ Import (per-channel REW PEQ tab) or copy/enter the tab-separated Freq / Gain / Q table.",
      "Leave crossover / delay settings unchanged unless updating them separately.",
    ],
  },
  {
    id: "generic",
    group: "dsp",
    name: "Generic DSP / REW / CSV",
    subtitle: "Audison, JL TüN, Mosconi, WiiM",
    ext: ".txt",
    steps: [
      "Pick Combined REW .txt, Per-Channel REW .txt (for DSP import), or CSV Table (for spreadsheets / manual entry).",
      "Set your DSP's per-channel Output Gain trim before entering positive PEQ boosts.",
      "Import into REW-compatible DSP software or enter Freq, Gain, and Q band-by-band.",
    ],
  },
];

interface Props {
  session: TuningSession;
  onBackToEq: () => void;
}

export function EqOnlyExportPanel({ session, onBackToEq }: Props) {
  const safeSess = useMemo(
    () => session.name.replace(/[^a-zA-Z0-9_-]+/g, "_").replace(/^_+|_+$/g, "") || "utt_tune",
    [session.name]
  );

  const solvedChannels = useMemo(
    () =>
      session.channels.filter((ch) => {
        const bands = session.peq_bands_by_channel?.[ch.id] || [];
        return bands.some((b) => b.change_status !== "removed");
      }),
    [session.channels, session.peq_bands_by_channel]
  );

  const [target, setTarget] = useState<ExportTargetId>("eqapo");
  const [selectedChannelId, setSelectedChannelId] = useState<string>("all");
  const [miniSampleRate, setMiniSampleRate] = useState<48000 | 96000>(96000);
  const [miniBank, setMiniBank] = useState<"peq" | "xo_apf" | "rew">("peq");
  const [helixMode, setHelixMode] = useState<"sheet" | "rew">("sheet");
  const [goldhornMode, setGoldhornMode] = useState<"sheet" | "rew">("sheet");
  const [genericMode, setGenericMode] = useState<"rew_all" | "rew_ch" | "csv">("rew_all");

  const [previewText, setPreviewText] = useState<string>("");
  const [loadingPreview, setLoadingPreview] = useState<boolean>(false);
  const [previewError, setPreviewError] = useState<string | null>(null);
  const [copied, setCopied] = useState<boolean>(false);
  const [statusMessage, setStatusMessage] = useState<string | null>(null);

  const activeMeta = EXPORT_TARGETS.find((t) => t.id === target) || EXPORT_TARGETS[0];

  const effectiveChannelId = useMemo(() => {
    const firstId = solvedChannels[0]?.id || session.channels[0]?.id || "";
    if (selectedChannelId === "all") return firstId;
    return session.channels.some((c) => c.id === selectedChannelId) ? selectedChannelId : firstId;
  }, [selectedChannelId, solvedChannels, session.channels]);

  const showChannelTabs =
    (target === "helix" && helixMode === "rew") ||
    target === "minidsp" ||
    (target === "goldhorn" && goldhornMode === "rew") ||
    (target === "generic" && genericMode === "rew_ch");

  const supportsAllTab = false;

  const resolvedFilename = useMemo(() => {
    const chId = effectiveChannelId || "channel";
    switch (target) {
      case "eqapo":
        return `${safeSess}_EqualizerAPO.txt`;
      case "peace":
        return `${safeSess}_Peace.peace`;
      case "fletcher":
        return `${safeSess}_Fletcher.txt`;
      case "helix":
        return helixMode === "sheet" ? `${safeSess}_Helix_Manual_Entry_Sheet.txt` : `${chId}_Helix_REW_PEQ.txt`;
      case "minidsp": {
        const srTag = miniSampleRate === 48000 ? "48k" : "96k";
        if (miniBank === "rew") return `${chId}_PEQ.txt`;
        return `${chId}_minidsp_${srTag}_${miniBank}.txt`;
      }
      case "goldhorn":
        return goldhornMode === "sheet" ? `${safeSess}_Goldhorn_Sheet.txt` : `${chId}_Goldhorn_REW_PEQ.txt`;
      case "generic":
        if (genericMode === "csv") return `${safeSess}_PEQ.csv`;
        if (genericMode === "rew_ch") return `${chId}_PEQ.txt`;
        return `${safeSess}_REW_PEQ_All.txt`;
    }
  }, [
    target,
    safeSess,
    selectedChannelId,
    effectiveChannelId,
    helixMode,
    miniSampleRate,
    miniBank,
    goldhornMode,
    genericMode,
  ]);

  useEffect(() => {
    let cancelled = false;
    setLoadingPreview(true);
    setPreviewError(null);
    setStatusMessage(null);

    const load = async () => {
      try {
        let text = "";
        if (target === "eqapo") {
          text = await api.getEqualizerApoText(session.session_id);
        } else if (target === "peace") {
          text = await api.getPeaceText(session.session_id);
        } else if (target === "fletcher") {
          text = await api.getFletcherText(session.session_id);
        } else if (target === "helix") {
          text =
            helixMode === "sheet" || !effectiveChannelId
              ? await api.getHelixManualSheetText(session.session_id)
              : await api.getHelixRewPeqText(session.session_id, effectiveChannelId);
        } else if (target === "minidsp") {
          if (!effectiveChannelId) {
            text = "# No active channels configured in this session.";
          } else if (miniBank === "rew") {
            text = await api.getChannelPeqText(session.session_id, effectiveChannelId);
          } else {
            text = await api.getMiniDspBiquadText(
              session.session_id,
              effectiveChannelId,
              miniSampleRate,
              miniBank
            );
          }
        } else if (target === "goldhorn") {
          text =
            goldhornMode === "sheet" || !effectiveChannelId
              ? await api.getGoldhornText(session.session_id)
              : await api.getChannelPeqText(session.session_id, effectiveChannelId);
        } else {
          if (genericMode === "csv") {
            text = await api.getGenericCsvText(session.session_id);
          } else if (genericMode === "rew_ch" && effectiveChannelId) {
            text = await api.getChannelPeqText(session.session_id, effectiveChannelId);
          } else {
            text = await api.getRewSessionText(session.session_id);
          }
        }
        if (!cancelled) {
          setPreviewText(text);
        }
      } catch (err) {
        if (!cancelled) {
          setPreviewError(err instanceof Error ? err.message : String(err));
          setPreviewText("");
        }
      } finally {
        if (!cancelled) {
          setLoadingPreview(false);
        }
      }
    };

    void load();
    return () => {
      cancelled = true;
    };
  }, [
    session.session_id,
    session.peq_bands_by_channel,
    session.channels,
    target,
    selectedChannelId,
    effectiveChannelId,
    miniSampleRate,
    miniBank,
    helixMode,
    goldhornMode,
    genericMode,
  ]);

  const parsedPreampLine = useMemo(() => {
    const eqApoMatch = previewText.match(/^Preamp:\s*([+-]?\d+(?:\.\d+)?)\s*dB/m);
    if (eqApoMatch) return `${eqApoMatch[1]} dB`;
    const peaceMatch = previewText.match(/^PreAmp=([+-]?\d+(?:\.\d+)?)/m);
    if (peaceMatch) return `${peaceMatch[1]} dB`;
    return null;
  }, [previewText]);

  const handleCopy = async () => {
    if (!previewText) return;
    try {
      await navigator.clipboard.writeText(previewText);
      setCopied(true);
      setStatusMessage(`Copied ${activeMeta.name} export to clipboard.`);
      window.setTimeout(() => setCopied(false), 1800);
    } catch (err) {
      setPreviewError(err instanceof Error ? err.message : "Clipboard copy failed");
    }
  };

  const handleDownload = async () => {
    if (!previewText) return;
    setPreviewError(null);
    setStatusMessage(null);
    try {
      const targetHint =
        target === "fletcher"
          ? "fletcher"
          : target === "eqapo" || target === "peace"
          ? target
          : "downloads";
      const res = await saveExportTextFile(
        session.session_id,
        resolvedFilename,
        previewText,
        targetHint
      );
      if (res.cancelled) {
        setStatusMessage("Export save cancelled.");
      } else {
        setStatusMessage(`Exported ${resolvedFilename}${res.savedPath ? ` (${res.savedPath})` : ""}`);
      }
    } catch (err) {
      setPreviewError(err instanceof Error ? err.message : String(err));
    }
  };

  if (solvedChannels.length === 0) {
    return (
      <div className="card">
        <div className="banner warn" style={{ justifyContent: "space-between", flexWrap: "wrap", gap: "0.5rem" }}>
          <span>No solved PEQ bands yet. Solve at least one speaker in Step 04 before exporting.</span>
          <button type="button" className="btn sm primary" onClick={onBackToEq}>
            ← Back to Step 04 (Measure &amp; PEQ)
          </button>
        </div>
      </div>
    );
  }

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: "0.9rem" }}>
      {/* Target Picker Card */}
      <div className="card" style={{ display: "flex", flexDirection: "column", gap: "0.85rem" }}>
        <div>
          <div
            style={{
              fontSize: "0.72rem",
              fontWeight: 600,
              letterSpacing: "0.06em",
              textTransform: "uppercase",
              color: "var(--muted)",
              marginBottom: "0.45rem",
            }}
          >
            PC &amp; Software EQ
          </div>
          <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(175px, 1fr))", gap: "0.5rem" }}>
            {EXPORT_TARGETS.filter((t) => t.group === "pc").map((item) => {
              const active = target === item.id;
              return (
                <button
                  key={item.id}
                  type="button"
                  onClick={() => setTarget(item.id)}
                  className={`btn ${active ? "primary" : ""}`}
                  style={{
                    flexDirection: "column",
                    alignItems: "flex-start",
                    textAlign: "left",
                    padding: "0.6rem 0.75rem",
                    height: "auto",
                    gap: "0.18rem",
                  }}
                >
                  <span style={{ fontWeight: 600, fontSize: "0.85rem" }}>{item.name}</span>
                  <span style={{ fontSize: "0.72rem", opacity: active ? 0.9 : 0.72 }}>{item.subtitle}</span>
                </button>
              );
            })}
          </div>
        </div>

        <div>
          <div
            style={{
              fontSize: "0.72rem",
              fontWeight: 600,
              letterSpacing: "0.06em",
              textTransform: "uppercase",
              color: "var(--muted)",
              marginBottom: "0.45rem",
            }}
          >
            Car &amp; Hardware DSPs
          </div>
          <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(175px, 1fr))", gap: "0.5rem" }}>
            {EXPORT_TARGETS.filter((t) => t.group === "dsp").map((item) => {
              const active = target === item.id;
              return (
                <button
                  key={item.id}
                  type="button"
                  onClick={() => setTarget(item.id)}
                  className={`btn ${active ? "primary" : ""}`}
                  style={{
                    flexDirection: "column",
                    alignItems: "flex-start",
                    textAlign: "left",
                    padding: "0.6rem 0.75rem",
                    height: "auto",
                    gap: "0.18rem",
                  }}
                >
                  <span style={{ fontWeight: 600, fontSize: "0.85rem" }}>{item.name}</span>
                  <span style={{ fontSize: "0.72rem", opacity: active ? 0.9 : 0.72 }}>{item.subtitle}</span>
                </button>
              );
            })}
          </div>
        </div>
      </div>

      {/* Headroom / Gain Banner */}
      {activeMeta.group === "pc" ? (
        <div className="banner info" style={{ justifyContent: "space-between", flexWrap: "wrap", gap: "0.5rem" }}>
          <span>
            <strong>Windows CAudioLimiter ISP Protection (-1.5 dB):</strong>{" "}
            {parsedPreampLine ? (
              <>
                Exported Preamp = <strong>{parsedPreampLine}</strong> (includes -1.5 dB inter-sample headroom, no double-trimming).
              </>
            ) : (
              "Includes -1.5 dB inter-sample headroom margin automatically."
            )}
          </span>
          <div className="row" style={{ gap: "0.35rem", flexWrap: "wrap" }}>
            {Object.keys(session.protective_hpf_by_channel || {}).length > 0 && (
              <span
                className="badge info"
                title="Protective subsonic HPF is included in all PC and Hardware DSP exports below"
              >
                Protective HPF Active
              </span>
            )}
            {session.cut_only && <span className="badge ok">Cut-Only Active</span>}
          </div>
        </div>
      ) : (
        <div className="banner info" style={{ justifyContent: "space-between", flexWrap: "wrap", gap: "0.5rem" }}>
          <span>
            <strong>Total Channel Output Gains:</strong>{" "}
            {session.channels.map((ch) => (
              <span
                key={ch.id}
                className="pill"
                style={{ marginLeft: "0.35rem", fontSize: "0.74rem", padding: "0.12rem 0.45rem" }}
              >
                {ch.label}: {ch.dsp_state.gain_db >= 0 ? "+" : ""}
                {ch.dsp_state.gain_db.toFixed(1)} dB
              </span>
            ))}
          </span>
          <div className="row" style={{ gap: "0.35rem", flexWrap: "wrap" }}>
            {Object.keys(session.protective_hpf_by_channel || {}).length > 0 && (
              <span
                className="badge info"
                title="Protective subsonic HPF is included in the exported filters / sheets below"
              >
                Protective HPF Active
              </span>
            )}
            {session.cut_only && <span className="badge ok">Cut-Only (0 dB trim)</span>}
          </div>
        </div>
      )}

      {/* Selected Target Details, Controls, Instructions & Live Preview */}
      <div className="card" style={{ display: "flex", flexDirection: "column", gap: "0.75rem" }}>
        <div className="row" style={{ justifyContent: "space-between", flexWrap: "wrap", gap: "0.6rem" }}>
          <div>
            <div className="card-title" style={{ marginBottom: "0.15rem" }}>
              {activeMeta.name}
            </div>
            <div style={{ fontSize: "0.75rem", color: "var(--muted)" }}>
              Filename: <code>{resolvedFilename}</code>
            </div>
          </div>

          <div className="row" style={{ gap: "0.45rem", flexWrap: "wrap" }}>
            <button type="button" className="btn sm" onClick={handleCopy} disabled={!previewText || loadingPreview}>
              {copied ? "Copied!" : "Copy to Clipboard"}
            </button>
            <button
              type="button"
              className="btn sm primary"
              onClick={handleDownload}
              disabled={!previewText || loadingPreview}
            >
              Download {activeMeta.ext}
            </button>
            <a
              className="btn sm"
              href={api.getAllPeqZipUrl(session.session_id)}
              download={`${safeSess}_PEQ_Export.zip`}
              title="Download all PC & hardware DSP presets together in one .zip archive"
            >
              Download All (.zip)
            </a>
          </div>
        </div>

        {/* Sub-options & Channel switcher */}
        <div className="row" style={{ gap: "0.5rem", flexWrap: "wrap", alignItems: "center" }}>
          {target === "minidsp" && (
            <>
              <div className="row" style={{ gap: "0.25rem" }}>
                <span style={{ fontSize: "0.74rem", color: "var(--muted)" }}>Sample Rate:</span>
                {([48000, 96000] as const).map((sr) => (
                  <button
                    key={sr}
                    type="button"
                    className={`btn sm ${miniSampleRate === sr ? "primary" : ""}`}
                    onClick={() => setMiniSampleRate(sr)}
                  >
                    {sr / 1000} kHz
                  </button>
                ))}
              </div>
              <div className="row" style={{ gap: "0.25rem" }}>
                <span style={{ fontSize: "0.74rem", color: "var(--muted)" }}>Format:</span>
                <button
                  type="button"
                  className={`btn sm ${miniBank === "peq" ? "primary" : ""}`}
                  onClick={() => setMiniBank("peq")}
                >
                  PEQ Biquads
                </button>
                <button
                  type="button"
                  className={`btn sm ${miniBank === "xo_apf" ? "primary" : ""}`}
                  onClick={() => setMiniBank("xo_apf")}
                >
                  XO / APF Biquads
                </button>
                <button
                  type="button"
                  className={`btn sm ${miniBank === "rew" ? "primary" : ""}`}
                  onClick={() => setMiniBank("rew")}
                >
                  REW PEQ (.txt)
                </button>
              </div>
            </>
          )}

          {target === "helix" && (
            <div className="row" style={{ gap: "0.25rem" }}>
              <button
                type="button"
                className={`btn sm ${helixMode === "sheet" ? "primary" : ""}`}
                onClick={() => setHelixMode("sheet")}
              >
                Manual Entry Sheet
              </button>
              <button
                type="button"
                className={`btn sm ${helixMode === "rew" ? "primary" : ""}`}
                onClick={() => setHelixMode("rew")}
              >
                REW PEQ Import (.txt)
              </button>
            </div>
          )}

          {target === "goldhorn" && (
            <div className="row" style={{ gap: "0.25rem" }}>
              <button
                type="button"
                className={`btn sm ${goldhornMode === "sheet" ? "primary" : ""}`}
                onClick={() => setGoldhornMode("sheet")}
              >
                Goldhorn Tab Sheet
              </button>
              <button
                type="button"
                className={`btn sm ${goldhornMode === "rew" ? "primary" : ""}`}
                onClick={() => setGoldhornMode("rew")}
              >
                REW PEQ (.txt)
              </button>
            </div>
          )}

          {target === "generic" && (
            <div className="row" style={{ gap: "0.25rem" }}>
              <button
                type="button"
                className={`btn sm ${genericMode === "rew_all" ? "primary" : ""}`}
                onClick={() => setGenericMode("rew_all")}
              >
                Combined REW (.txt)
              </button>
              <button
                type="button"
                className={`btn sm ${genericMode === "rew_ch" ? "primary" : ""}`}
                onClick={() => setGenericMode("rew_ch")}
              >
                Per-Channel REW (.txt)
              </button>
              <button
                type="button"
                className={`btn sm ${genericMode === "csv" ? "primary" : ""}`}
                onClick={() => setGenericMode("csv")}
              >
                CSV Table (.csv)
              </button>
            </div>
          )}

          {showChannelTabs && (
            <div className="row" style={{ gap: "0.25rem", marginLeft: "auto", flexWrap: "wrap" }}>
              <span style={{ fontSize: "0.74rem", color: "var(--muted)" }}>Channel:</span>
              {supportsAllTab && (
                <button
                  type="button"
                  className={`btn sm ${selectedChannelId === "all" ? "primary" : ""}`}
                  onClick={() => setSelectedChannelId("all")}
                >
                  All Combined
                </button>
              )}
              {session.channels.map((ch) => {
                const isSelected =
                  (selectedChannelId === "all" && !supportsAllTab && ch.id === effectiveChannelId) ||
                  selectedChannelId === ch.id;
                return (
                  <button
                    key={ch.id}
                    type="button"
                    className={`btn sm ${isSelected ? "primary" : ""}`}
                    onClick={() => setSelectedChannelId(ch.id)}
                  >
                    {ch.label}
                  </button>
                );
              })}
            </div>
          )}
        </div>

        {/* Compact How-To Load Strip */}
        <div
          style={{
            background: "rgba(255, 255, 255, 0.03)",
            border: "1px solid var(--border)",
            borderRadius: "6px",
            padding: "0.55rem 0.75rem",
            fontSize: "0.78rem",
          }}
        >
          <div style={{ fontWeight: 600, marginBottom: "0.28rem" }}>How to load in {activeMeta.name}:</div>
          <ol style={{ margin: 0, paddingLeft: "1.15rem", color: "var(--muted)", lineHeight: 1.45 }}>
            {activeMeta.steps.map((s, idx) => (
              <li key={idx}>{s}</li>
            ))}
          </ol>
        </div>

        {statusMessage && <div className="banner ok">{statusMessage}</div>}
        {previewError && <div className="banner danger">{previewError}</div>}

        {/* Syntax-Clean Preview Box */}
        <pre
          data-testid="eq-export-preview"
          style={{
            margin: 0,
            padding: "0.75rem",
            background: "#0d1117",
            color: "#e6edf3",
            border: "1px solid var(--border)",
            borderRadius: "6px",
            fontFamily: "var(--font-mono, ui-monospace, SFMono-Regular, Menlo, Consolas, monospace)",
            fontSize: "0.77rem",
            lineHeight: 1.45,
            maxHeight: "360px",
            overflow: "auto",
            whiteSpace: "pre",
          }}
        >
          {loadingPreview ? "Loading export preview..." : previewText}
        </pre>
      </div>
    </div>
  );
}
