import { ReactNode, useEffect, useRef, useState } from "react";

interface Props {
  label?: string;
  children: ReactNode;
}

export function AdvancedSettingsCog({ label = "Advanced Settings", children }: Props) {
  const [open, setOpen] = useState(false);
  const wrapRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    if (!open) return;
    const onDown = (e: MouseEvent) => {
      if (wrapRef.current && !wrapRef.current.contains(e.target as Node)) {
        setOpen(false);
      }
    };
    window.addEventListener("mousedown", onDown);
    return () => window.removeEventListener("mousedown", onDown);
  }, [open]);

  return (
    <div className="adv-cog-wrap" ref={wrapRef}>
      <button
        type="button"
        className="icon-btn"
        aria-label={label}
        aria-expanded={open}
        title={label}
        onClick={() => setOpen((v) => !v)}
      >
        ⚙
      </button>
      {open && (
        <div className="adv-cog-panel" role="region" aria-label={label}>
          <div className="banner warn" style={{ padding: "0.45rem 0.6rem", fontSize: "0.76rem" }}>
            <strong>Advanced:</strong> Not for most users — only change if you know what you are doing.
          </div>
          {children}
        </div>
      )}
    </div>
  );
}
