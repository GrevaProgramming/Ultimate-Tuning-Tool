import { Component, ErrorInfo, ReactNode } from "react";

interface Props {
  children: ReactNode;
}

interface State {
  hasError: boolean;
  errorMessage: string;
  errorStack: string;
}

export class ErrorBoundary extends Component<Props, State> {
  state: State = {
    hasError: false,
    errorMessage: "",
    errorStack: "",
  };

  static getDerivedStateFromError(error: Error): State {
    return {
      hasError: true,
      errorMessage: error.message || "Unexpected rendering error",
      errorStack: error.stack || "",
    };
  }

  componentDidCatch(error: Error, info: ErrorInfo) {
    try {
      fetch("/api/internal/diag/client-error", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          kind: "react_error_boundary",
          message: error.message || "React ErrorBoundary caught exception",
          stack: `${error.stack || ""}\n${info.componentStack || ""}`.trim(),
          url: window.location.href,
        }),
      }).catch(() => {});
    } catch {
      // Never block recovery UI if diagnostics endpoint is unavailable
    }
  }

  render() {
    if (!this.state.hasError) {
      return this.props.children;
    }

    return (
      <div
        role="alert"
        style={{
          minHeight: "100vh",
          display: "flex",
          alignItems: "center",
          justifyContent: "center",
          padding: "2rem",
          background: "var(--bg-canvas, #141820)",
          color: "var(--text, #dce3ee)",
        }}
      >
        <div
          className="card"
          style={{
            maxWidth: "560px",
            width: "100%",
            display: "flex",
            flexDirection: "column",
            gap: "0.85rem",
          }}
        >
          <div className="row" style={{ justifyContent: "space-between" }}>
            <span className="badge danger">Display Recovery</span>
            <button
              type="button"
              className="btn sm primary"
              onClick={() => window.location.reload()}
            >
              Reload App
            </button>
          </div>
          <h2 style={{ margin: 0, fontSize: "1.15rem" }}>
            Something in this view tripped up — your saved car tune is safe.
          </h2>
          <p className="muted" style={{ margin: 0, fontSize: "0.86rem" }}>
            Your measurements and settings are stored on disk. Click <strong>Reload App</strong> to restore the
            interface cleanly.
          </p>
          <details className="utt-flap">
            <summary>
              <span>Technical Details</span>
              <span className="flap-badge">For bug reports</span>
            </summary>
            <div className="utt-flap-body">
              <pre
                className="mono"
                style={{
                  margin: 0,
                  fontSize: "0.75rem",
                  whiteSpace: "pre-wrap",
                  wordBreak: "break-word",
                }}
              >
                {this.state.errorMessage}
                {this.state.errorStack ? `\n\n${this.state.errorStack}` : ""}
              </pre>
            </div>
          </details>
        </div>
      </div>
    );
  }
}
