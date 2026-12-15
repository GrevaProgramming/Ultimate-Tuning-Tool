"""Base DSP output contract for rendering actionable instructions or exports."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Optional

from pydantic import BaseModel, Field

from backend.session.models import ChannelConfig


class DspInstructionRow(BaseModel):
    """Single actionable setting row for one DSP channel/slot."""

    id: str
    channel_id: str
    channel_label: str
    setting: str
    value: str
    notes: str = ""
    confirmed: bool = False
    change_status: Optional[str] = None  # "unchanged" | "adjusted" | "added" | "removed"
    prev_value: Optional[str] = None


class DspInstructionCard(BaseModel):
    """Structured instruction card displayed in the UI and copyable by the user."""

    title: str
    subtitle: str
    mode: str = "manual"
    warning_banner: Optional[str] = None
    budget_summary: Optional[str] = None
    rows: list[DspInstructionRow] = Field(default_factory=list)
    copy_text: str = ""


class DspOutputAdapter(ABC):
    """Abstract adapter so Manual DSP, Helix, MiniDSP, etc. share one contract."""

    mode_name: str = "manual"

    @abstractmethod
    def format_lower_crossovers(self, channels: list[ChannelConfig], notes_by_id: dict[str, str]) -> DspInstructionCard:
        """Render Step 3 lower-crossover (HPF-only) instructions."""

    @abstractmethod
    def format_delays(
        self,
        title: str,
        subtitle: str,
        channels: list[ChannelConfig],
        notes_by_id: dict[str, str],
        warning_banner: Optional[str] = None,
    ) -> DspInstructionCard:
        """Render Step 4 ruler or Step 5 impulse TA delay instructions."""

    @abstractmethod
    def format_peq_bands(
        self,
        channel_label: str,
        channel_id: str,
        bands: list[dict[str, object]],
        max_boost_db: float,
        *,
        removed_bands: Optional[list[dict[str, object]]] = None,
        max_bands_budget: Optional[int] = None,
    ) -> DspInstructionCard:
        """Render Step 7 Parametric EQ band instructions."""

    @abstractmethod
    def format_upper_crossovers(
        self,
        channels: list[ChannelConfig],
        notes_by_id: dict[str, str],
    ) -> DspInstructionCard:
        """Render Step 6 upper-crossover (LPF) instructions."""

    @abstractmethod
    def format_phase_alignment(
        self,
        rows: list[DspInstructionRow],
    ) -> DspInstructionCard:
        """Render Step 8 polarity inversion and fine delay phase instructions."""

    @abstractmethod
    def format_apf_recommendations(
        self,
        rows: list[DspInstructionRow],
    ) -> DspInstructionCard:
        """Render Step 9 optional advanced All-Pass Filter (APF) instructions."""
