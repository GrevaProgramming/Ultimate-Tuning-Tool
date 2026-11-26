import { useId, useState } from "react";
import { DspInstructionCard } from "../api/client";

interface Props {
  card: DspInstructionCard;
}

export function ManualDspCard({ card }: Props) {
  const captionId = useId();
  const [checked, setChecked] = useState<Record<string, boolean>>({});
  const [copied, setCopied] = useState(false);

  const handleCopy = async () => {
    try {
      await navigator.clipboard.writeText(card.copy_text);
      setCopied(true);
      setTimeout(() => setCopied(false), 1800);
    } catch {
      // Fallback ignored in headless webview
    }
  };

  return (
    <div className="card" style={{ marginTop: "0.75rem" }}>
      <div className="row" style={{ justifyContent: "space-between" }}>
        <div>
          <h3>{card.title}</h3>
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
            {card.rows.map((row) => (
              <tr key={row.id}>
                <td data-label="Done">
                  <input
                    type="checkbox"
                    aria-label={`Confirm ${row.channel_label} ${row.setting}`}
                    checked={Boolean(checked[row.id])}
                    onChange={(e) => setChecked((prev) => ({ ...prev, [row.id]: e.target.checked }))}
                  />
                </td>
                <th scope="row">{row.channel_label}</th>
                <td data-label="Setting">{row.setting}</td>
                <td data-label="Value">
                  <code>{row.value}</code>
                </td>
                <td data-label="Notes" className="muted">
                  {row.notes}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}
