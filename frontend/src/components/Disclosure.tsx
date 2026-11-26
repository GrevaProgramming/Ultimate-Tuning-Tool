import { ReactNode, useEffect, useId, useState } from "react";

let fallbackWired = false;

/**
 * Switches popover="hint" toggletips to "auto" on beforetoggle in browsers without native "hint" support
 * (per modern-web-guidance: interest-triggered-tooltips fallback).
 */
export function initTooltipFallback() {
  if (fallbackWired || typeof document === "undefined") return;
  fallbackWired = true;
  const probe = document.createElement("div") as HTMLElement & { popover?: string };
  try {
    probe.popover = "hint";
  } catch {
    // ignore
  }
  if (probe.popover !== "hint") {
    document.addEventListener(
      "beforetoggle",
      (ev: Event) => {
        const e = ev as Event & { target: HTMLElement | null; newState?: string };
        const target = e.target;
        if (!target || !target.id) return;
        const isToggletip =
          target.getAttribute("popover") === "hint" &&
          Boolean(document.querySelector(`[popovertarget="${CSS.escape(target.id)}"]`));
        if (e.newState === "open" && isToggletip) {
          target.setAttribute("popover", "auto");
        }
      },
      true
    );
  }
}

export function InfoTip({ label, text }: { label: string; text: string }) {
  const id = useId().replace(/:/g, "");
  const tipId = `tip-${id}`;
  const [expanded, setExpanded] = useState(false);

  useEffect(() => {
    initTooltipFallback();
    const el = document.getElementById(tipId);
    if (!el) return;
    const onToggle = (ev: Event) => {
      const e = ev as Event & { newState?: string };
      setExpanded(e.newState === "open");
    };
    el.addEventListener("toggle", onToggle);
    return () => el.removeEventListener("toggle", onToggle);
  }, [tipId]);

  const attrs = {
    interestfor: tipId,
    popovertarget: tipId,
    popovertargetaction: "show",
  } as Record<string, string>;

  const popAttrs = {
    popover: "hint",
  } as Record<string, string>;

  return (
    <span style={{ display: "inline-flex", alignItems: "center", verticalAlign: "middle" }}>
      <button
        type="button"
        className="tip-trigger"
        aria-label={label}
        aria-expanded={expanded}
        {...attrs}
      >
        ?
      </button>
      <div id={tipId} role="tooltip" className="utt-tip" {...popAttrs}>
        {text}
      </div>
    </span>
  );
}

export function DetailFlap({
  summary,
  badge,
  defaultOpen = false,
  children,
}: {
  summary: string;
  badge?: string;
  defaultOpen?: boolean;
  children: ReactNode;
}) {
  return (
    <details className="utt-flap" open={defaultOpen}>
      <summary>
        <span>{summary}</span>
        {badge && <span className="flap-badge">{badge}</span>}
      </summary>
      <div className="utt-flap-body">{children}</div>
    </details>
  );
}

export function StepHeader({
  step,
  title,
  action,
  tip,
  right,
}: {
  step: number;
  title: string;
  action: string;
  tip?: string;
  right?: ReactNode;
}) {
  return (
    <header className="step-header">
      <div>
        <div className="step-kicker">STEP {String(step).padStart(2, "0")} / 09</div>
        <div className="step-title-row">
          <h2>{title}</h2>
          {tip && <InfoTip label={`About ${title}`} text={tip} />}
        </div>
        <p className="step-directive">{action}</p>
      </div>
      {right && <div className="row">{right}</div>}
    </header>
  );
}
