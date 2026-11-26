"""Step 9: Dependency-aware dirty-step tracking across tuning passes."""

from __future__ import annotations

from datetime import datetime, timezone

from backend.session.models import TuningSession

# Upstream change key -> downstream steps that must be re-verified
DEPENDENCY_GRAPH: dict[str, list[int]] = {
    "lower_crossovers": [5, 6, 7, 8],
    "levels": [5],
    "impulse_ta": [8],
    "upper_crossovers": [7, 8],
    "eq": [8],
    "phase": [],
}

CHANGE_LABELS: dict[str, str] = {
    "lower_crossovers": "Lower Crossovers updated — re-verify TA, EQ, and Phase",
    "levels": "Levels updated — re-verify TA Ear-Check",
    "impulse_ta": "Time Alignment updated — re-check Phase Alignment",
    "upper_crossovers": "Upper Crossovers updated — re-check EQ and Phase",
    "eq": "EQ updated — re-check Phase Alignment",
    "phase": "Phase Alignment updated",
}


def record_change_and_flag_downstream(
    session: TuningSession,
    change_key: str,
    detail: str = "",
) -> None:
    """Flag downstream completed/reached steps as dirty and append a change-log entry."""
    downstream = DEPENDENCY_GRAPH.get(change_key, [])
    for step_id in downstream:
        if (step_id in session.completed_steps or session.current_step >= step_id) and step_id not in session.dirty_steps:
            session.dirty_steps.append(step_id)

    summary = CHANGE_LABELS.get(change_key, change_key)
    if detail:
        summary = f"{summary} ({detail})"

    session.change_log.append(
        {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "change_key": change_key,
            "summary": summary,
        }
    )
    if len(session.change_log) > 30:
        session.change_log = session.change_log[-30:]
