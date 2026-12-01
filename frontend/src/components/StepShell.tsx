import { ReactNode, useEffect, useState } from "react";

export interface StepTag {
  label: string;
  tone?: "ok" | "warn" | "info" | "muted";
  tooltip: string;
}

export interface ExtraAccordionSpec {
  title: string;
  badge?: string;
  defaultOpen?: boolean;
  content: ReactNode;
}

interface Props {
  step: number;
  title: string;
  subtitle: string;
  stepTitle?: string;
  tags?: StepTag[];
  guideContent: ReactNode;
  headerRight?: ReactNode;
  defaultGuideOpen?: boolean;
  defaultStepOpen?: boolean;
  hideDefaultStepAccordion?: boolean;
  extraAccordions?: ExtraAccordionSpec[];
  children?: ReactNode;
}

export function StepShell({
  step,
  title,
  subtitle,
  stepTitle,
  tags = [],
  guideContent,
  headerRight,
  defaultGuideOpen = false,
  defaultStepOpen = false,
  hideDefaultStepAccordion = false,
  extraAccordions = [],
  children,
}: Props) {
  const [guideOpen, setGuideOpen] = useState(defaultGuideOpen);
  const [stepOpen, setStepOpen] = useState(defaultStepOpen);

  // Reset accordions cleanly to collapsed whenever switching steps
  useEffect(() => {
    setGuideOpen(defaultGuideOpen);
    setStepOpen(defaultStepOpen);
  }, [step, defaultGuideOpen, defaultStepOpen]);

  return (
    <div className="step-shell">
      <header className="step-shell-header">
        <div style={{ flex: "1 1 360px" }}>
          <div className="step-kicker">STEP {String(step).padStart(2, "0")} / 10</div>
          <div className="step-title-row">
            <h2>{title}</h2>
          </div>
          <p className="step-directive">{subtitle}</p>
        </div>
        {headerRight && <div className="row" style={{ gap: "0.45rem" }}>{headerRight}</div>}
      </header>

      <details
        className="step-accordion"
        open={guideOpen}
        onToggle={(e) => setGuideOpen((e.currentTarget as HTMLDetailsElement).open)}
      >
        <summary>
          <span className="step-accordion-title">1. Step Guide</span>
          {tags.length > 0 && (
            <div className="step-tag-bar" onClick={(e) => e.stopPropagation()}>
              {tags.map((tag, idx) => (
                <span key={`${tag.label}-${idx}`} className="tag-hover-wrap" tabIndex={0}>
                  <span className={`badge ${tag.tone || "muted"}`} title={tag.tooltip}>
                    {tag.label}
                  </span>
                  <span className="tag-hover-tip" role="tooltip">
                    {tag.tooltip}
                  </span>
                </span>
              ))}
            </div>
          )}
        </summary>
        <div className="step-accordion-body">{guideContent}</div>
      </details>

      {!hideDefaultStepAccordion && (
        <details
          className="step-accordion"
          open={stepOpen}
          onToggle={(e) => setStepOpen((e.currentTarget as HTMLDetailsElement).open)}
        >
          <summary>
            <span className="step-accordion-title">2. {stepTitle || title}</span>
            <span className="flap-badge">{stepOpen ? "Open" : "Expand to run"}</span>
          </summary>
          <div className="step-accordion-body">{children}</div>
        </details>
      )}

      {extraAccordions.map((acc, idx) => (
        <details key={`${acc.title}-${idx}`} className="step-accordion" open={Boolean(acc.defaultOpen)}>
          <summary>
            <span className="step-accordion-title">{acc.title}</span>
            {acc.badge && <span className="flap-badge">{acc.badge}</span>}
          </summary>
          <div className="step-accordion-body">{acc.content}</div>
        </details>
      ))}
    </div>
  );
}
