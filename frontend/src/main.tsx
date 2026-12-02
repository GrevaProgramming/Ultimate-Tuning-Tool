import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import App from "./App";
import { ErrorBoundary } from "./components/ErrorBoundary";
import "./styles.css";

function sendClientDiag(payload: Record<string, unknown>) {
  try {
    fetch("/api/internal/diag/client-error", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    }).catch(() => {});
  } catch {
    // Silent diagnostic beacon never interrupts runtime
  }
}

window.addEventListener("error", (ev) => {
  sendClientDiag({
    kind: "window_error",
    message: ev.message || "Unknown window error",
    source: ev.filename,
    lineno: ev.lineno,
    colno: ev.colno,
    stack: ev.error instanceof Error ? ev.error.stack : undefined,
    url: window.location.href,
  });
});

window.addEventListener("unhandledrejection", (ev) => {
  const reason = ev.reason;
  sendClientDiag({
    kind: "unhandled_rejection",
    message: reason instanceof Error ? reason.message : String(reason ?? "Unhandled promise rejection"),
    stack: reason instanceof Error ? reason.stack : undefined,
    url: window.location.href,
  });
});

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <ErrorBoundary>
      <App />
    </ErrorBoundary>
  </StrictMode>
);
