import { useEffect, useId, useState } from "react";
import { DspInstructionCard } from "../api/client";
import { PreampTrimBadge } from "./PreampTrimBadge";

export interface ManualDspChannelTab {
  id: string;
  label: string;
  color: string;
  bandCount?: number;
}

interface Props {
  card: DspInstructionCard;
  channelTabs?: ManualDspChannelTab[];
  activeChannelId?: string;
  onSelectChannel?: (channelId: string) => void;
  requiredPreampDb?: number | null;
  peqPeakDb?: number | null;
  cutOnly?: boolean;
  onSwitchToCutOnly?: () => void;
  collapsible?: boolean;
  defaultOpen?: boolean;
  collapsedSummary?: string;
}

export function ManualDspCard({
  card,
  channelTabs,
  activeChannelId,
  onSelectChannel,
  requiredPreampDb,
  peqPeakDb,
  cutOnly = false,
  onSwitchToCutOnly,
  collapsible = false,
  defaultOpen = true,
  collapsedSummary,
}: Props) {
  const captionId = useId();
  const [checked, setChecked] = useState<Record<string, boolean>>({});
  const [copied, setCopied] = useState(false);
  const [open, setOpen] = useState<boolean>(() => (collapsible ? Boolean(defaultOpen) : true));

  useEffect(() => {
    if (!collapsible) setOpen(true);
  }, [collapsible]);

  const handleCopy = async () => {
    try {
      await navigator.clipboard.writeText(card.copy_text);
      setCopied(true);
      setTimeout(() => setCopied(false), 1800);
    } catch {
      // Fallback ignored in headless webview
    }
  };

  const statusBadge = (status?: string | null) => {
    if (!status) return null;
    if (status === "adjusted") {
      return (
        <span className="badge warn" style={{ fontSize: "0.68rem", marginLeft: "0.35rem" }}>
          Adjusted
        </span>
      );
    }
    if (status === "added") {
      return (
        <span className="badge ok" style={{ fontSize: "0.68rem", marginLeft: "0.35rem" }}>
          New
        </span>
      );
    }
    if (status === "removed") {
      return (
        <span className="badge danger" style={{ fontSize: "0.68rem", marginLeft: "0.35rem" }}>
          Removed
        </span>
      );
    }
    if (status === "unchanged") {
      return (
        <span className="badge muted" style={{ fontSize: "0.68rem", marginLeft: "0.35rem" }}>
          Unchanged
        </span>
      );
    }
    return null;
  };

  const isExpanded = !collapsible || open;

  return (
    <div className="card" style={{ marginTop: "0.75rem" }}>
      {collapsible && (
        <button
          type="button"
          onClick={() => setOpen((v) => !v)}
          aria-expanded={open}
          style={{
            width: "100%",
            display: "flex",
            justifyContent: "space-between",
            alignItems: "center",
            gap: "0.5rem",
            background: "transparent",
            border: "none",
            padding: 0,
            color: "inherit",
            cursor: "pointer",
            textAlign: "left",
          }}
        >
          <span className="row" style={{ gap: "0.45rem", flexWrap: "wrap", alignItems: "center" }}>
            <span className="mono" style={{ opacity: 0.8 }}>
              {open ? "▾" : "▸"}
            </span>
            <strong style={{ fontSize: "0.9rem" }}>{collapsedSummary || card.title}</strong>
            {card.budget_summary && (
              <span className="badge info" style={{ fontSize: "0.72rem" }}>
                {card.budget_summary}
              </span>
            )}
            {cutOnly && (requiredPreampDb == null || requiredPreampDb >= -0.1) && (
              <span className="badge ok" style={{ fontSize: "0.72rem" }}>
                0.0 dB Preamp Required
              </span>
            )}
          </span>
          <span className="muted" style={{ fontSize: "0.75rem" }}>
            {open ? "Hide table" : "Expand"}
          </span>
        </button>
      )}

      {isExpanded && (
        <div style={collapsible ? { marginTop: "0.65rem", paddingTop: "0.55rem", borderTop: "1px solid var(--border)" } : undefined}>
          {channelTabs && channelTabs.length > 1 && onSelectChannel && (
            <div
              className="row"
              role="tablist"
              aria-label="Solved speaker PEQ tables"
              style={{
                gap: "0.35rem",
                flexWrap: "wrap",
                paddingBottom: "0.55rem",
                marginBottom: "0.55rem",
                borderBottom: "1px solid var(--border)",
              }}
            >
              {channelTabs.map((tab) => {
                const isActive = tab.id === activeChannelId;
                return (
                  <button
                    key={tab.id}
                    type="button"
                    role="tab"
                    aria-selected={isActive}
                    className={`btn sm ${isActive ? "primary" : ""}`}
                    onClick={() => onSelectChannel(tab.id)}
                    style={{
                      display: "inline-flex",
                      alignItems: "center",
                      gap: "0.35rem",
                      borderColor: isActive ? tab.color : undefined,
                      backgroundColor: isActive ? `${tab.color}22` : undefined,
                      color: isActive ? "#f8fafc" : undefined,
                    }}
                  >
                    <span
                      aria-hidden="true"
                      style={{
                        width: "8px",
                        height: "8px",
                        borderRadius: "999px",
                        background: tab.color,
                        display: "inline-block",
                        flexShrink: 0,
                      }}
                    />
                    <span>{tab.label}</span>
                    {typeof tab.bandCount === "number" && (
                      <span style={{ opacity: 0.78, fontSize: "0.72rem" }}>({tab.bandCount})</span>
                    )}
                  </button>
                );
              })}
            </div>
          )}
          <div className="row" style={{ justifyContent: "space-between", flexWrap: "wrap", gap: "0.45rem" }}>
            <div>
              <div className="row" style={{ gap: "0.5rem", flexWrap: "wrap", alignItems: "center" }}>
                <h3 style={{ margin: 0 }}>{card.title}</h3>
                {card.budget_summary && (
                  <span className="badge info" style={{ fontSize: "0.72rem" }}>
                    {card.budget_summary}
                  </span>
                )}
                {cutOnly && (requiredPreampDb == null || requiredPreampDb >= -0.1) && (
                  <span className="badge ok" style={{ fontSize: "0.72rem" }}>
                    0.0 dB Preamp Required
                  </span>
                )}
                {requiredPreampDb != null && requiredPreampDb < -0.1 && (
                  <PreampTrimBadge
                    preampDb={requiredPreampDb}
                    peqPeakDb={peqPeakDb}
                    onSwitchToCutOnly={onSwitchToCutOnly}
                  />
                )}
              </div>
              <div className="muted" style={{ fontSize: "0.82rem" }}>
                {card.subtitle}
              </div>
            </div>
            <button type="button" className="btn sm" onClick={handleCopy}>
              {copied ? "Copied" : "Copy Table"}
            </button>
          </div>

          {card.warning_banner && (
            <div className="banner warn" style={{ marginTop: "0.65rem" }}>
              <strong>{card.warning_banner}</strong>
            </div>
          )}

          <div tabIndex={0} role="region" aria-labelledby={captionId} className="table-wrapper">
            <table className="dsp-table">
              <caption id={captionId}>{card.title}</caption>
              <thead>
                <tr>
                  <th>Done</th>
                  <th>Channel / Slot</th>
                  <th>Setting</th>
                  <th>Value</th>
                  <th>Notes</th>
                </tr>
              </thead>
              <tbody>
                {card.rows.map((row) => {
                  const isRemoved = row.change_status === "removed";
                  const isUnchanged = row.change_status === "unchanged";
                  return (
                    <tr
                      key={row.id}
                      style={{
                        opacity: isRemoved ? 0.55 : isUnchanged ? 0.72 : 1,
                        textDecoration: isRemoved ? "line-through" : undefined,
                      }}
                    >
                      <td data-label="Done">
                        <input
                          type="checkbox"
                          aria-label={`Confirm ${row.channel_label} ${row.setting}`}
                          disabled={isRemoved}
                          checked={Boolean(checked[row.id])}
                          onChange={(e) => setChecked((prev) => ({ ...prev, [row.id]: e.target.checked }))}
                        />
                      </td>
                      <th scope="row">{row.channel_label}</th>
                      <td data-label="Setting">
                        <span>{row.setting}</span>
                        {statusBadge(row.change_status)}
                      </td>
                      <td data-label="Value">
                        {row.change_status === "adjusted" && row.prev_value ? (
                          <span className="mono" style={{ fontSize: "0.78rem" }}>
                            <span className="muted" style={{ textDecoration: "line-through", marginRight: "0.35rem" }}>
                              {row.prev_value}
                            </span>
                            <span style={{ color: "#fbbf24" }}>→ {row.value}</span>
                          </span>
                        ) : isRemoved && row.prev_value ? (
                          <span className="mono" style={{ fontSize: "0.78rem" }}>
                            {row.prev_value} → 0.0 dB
                          </span>
                        ) : (
                          <code>{row.value}</code>
                        )}
                      </td>
                      <td data-label="Notes" className="muted">
                        {row.notes}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        </div>
      )}
    </div>
  );
}
