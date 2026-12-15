import { ReactNode } from "react";

export interface ChannelLegendItem {
  id: string;
  label: string;
  color: string;
}

interface Props {
  items: ChannelLegendItem[];
  hiddenIds: Set<string>;
  onToggle: (id: string) => void;
  onSolo: (id: string) => void;
  onShowAll: () => void;
  trailingContent?: ReactNode;
}

export function ChannelLegendBar({
  items,
  hiddenIds,
  onToggle,
  onSolo,
  onShowAll,
  trailingContent,
}: Props) {
  if (items.length === 0 && !trailingContent) return null;
  const anyHidden = items.some((it) => hiddenIds.has(it.id));

  return (
    <div
      className="row"
      style={{
        gap: "0.4rem",
        flexWrap: "wrap",
        alignItems: "center",
        fontSize: "0.75rem",
        padding: "0.15rem 0.25rem",
      }}
    >
      {anyHidden && (
        <button
          type="button"
          className="btn sm"
          onClick={onShowAll}
          style={{ fontSize: "0.72rem", padding: "0.15rem 0.45rem" }}
        >
          Show All ({items.length})
        </button>
      )}
      {items.map((s) => {
        const isVisible = !hiddenIds.has(s.id);
        return (
          <button
            key={`legend-pill-${s.id}`}
            type="button"
            aria-pressed={isVisible}
            onClick={() => onToggle(s.id)}
            onDoubleClick={() => onSolo(s.id)}
            title={
              isVisible
                ? `Click to hide ${s.label} · Double-click to show only ${s.label}`
                : `Click to show ${s.label} · Double-click to show only ${s.label}`
            }
            style={{
              display: "inline-flex",
              alignItems: "center",
              gap: "0.35rem",
              padding: "0.16rem 0.48rem",
              borderRadius: "999px",
              border: `1px solid ${isVisible ? s.color : "rgba(255,255,255,0.14)"}`,
              background: isVisible ? "rgba(255,255,255,0.08)" : "transparent",
              color: isVisible ? "var(--text)" : "var(--text-muted)",
              opacity: isVisible ? 1 : 0.42,
              fontSize: "0.73rem",
              cursor: "pointer",
            }}
          >
            <span
              style={{
                width: 8,
                height: 8,
                borderRadius: "999px",
                background: s.color,
                opacity: isVisible ? 1 : 0.45,
                display: "inline-block",
              }}
            />
            {s.label}
          </button>
        );
      })}
      {trailingContent}
    </div>
  );
}

export function AllHiddenChartPlaceholder({
  count,
  onShowAll,
}: {
  count: number;
  onShowAll: () => void;
}) {
  return (
    <div
      className="chart-box muted"
      style={{
        minHeight: "170px",
        display: "flex",
        flexDirection: "column",
        alignItems: "center",
        justifyContent: "center",
        gap: "0.55rem",
        textAlign: "center",
      }}
    >
      <span style={{ fontSize: "0.86rem" }}>All speakers hidden — click Show All</span>
      <button type="button" className="btn sm primary" onClick={onShowAll}>
        Show All ({count})
      </button>
    </div>
  );
}
