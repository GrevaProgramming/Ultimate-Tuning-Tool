"""First-class Manual / Simple DSP adapter with copyable TSV tables."""

from __future__ import annotations

from typing import Optional

from backend.dsp_targets.base import DspInstructionCard, DspInstructionRow, DspOutputAdapter
from backend.session.models import ChannelConfig


def _build_copy_text(rows: list[DspInstructionRow]) -> str:
    lines = ["Channel\tSetting\tValue\tNotes"]
    for row in rows:
        lines.append(f"{row.channel_label}\t{row.setting}\t{row.value}\t{row.notes}")
    return "\n".join(lines)


class ManualDspAdapter(DspOutputAdapter):
    """Generates explicit step-by-step manual DSP instructions for any processor."""

    mode_name = "manual"

    def format_lower_crossovers(
        self,
        channels: list[ChannelConfig],
        notes_by_id: dict[str, str],
    ) -> DspInstructionCard:
        rows: list[DspInstructionRow] = []
        for ch in channels:
            dsp = ch.dsp_state
            if dsp.hpf_hz is None:
                continue
            slope_txt = f"{dsp.hpf_slope_db} dB/oct" if dsp.hpf_slope_db else "Bypass"
            ftype = dsp.hpf_type or "Linkwitz-Riley"
            rows.append(
                DspInstructionRow(
                    id=f"hpf_{ch.id}",
                    channel_id=ch.id,
                    channel_label=ch.label,
                    setting="High-Pass Filter (HPF)",
                    value=f"{dsp.hpf_hz:.0f} Hz @ {slope_txt} ({ftype})",
                    notes=notes_by_id.get(ch.id, "Leave Low-Pass (LPF) OFF until Step 6"),
                )
            )
            rows.append(
                DspInstructionRow(
                    id=f"lpf_off_{ch.id}",
                    channel_id=ch.id,
                    channel_label=ch.label,
                    setting="Low-Pass Filter (LPF)",
                    value="OFF / Bypass",
                    notes="Required so full HF transient remains for Step 5 Impulse TA",
                )
            )

        return DspInstructionCard(
            title="Manual DSP: Enter Lower Crossovers (HPF ONLY)",
            subtitle="Go to your DSP software and enter these exact High-Pass settings per channel.",
            mode=self.mode_name,
            warning_banner=(
                "CRITICAL: Set Lower Crossovers (High-Pass) ONLY. Leave Upper Crossovers (Low-Pass) OFF "
                "until Step 6 so high-frequency transient energy stays intact for accurate Step 5 impulse time alignment."
            ),
            rows=rows,
            copy_text=_build_copy_text(rows),
        )

    def format_delays(
        self,
        title: str,
        subtitle: str,
        channels: list[ChannelConfig],
        notes_by_id: dict[str, str],
        warning_banner: Optional[str] = None,
    ) -> DspInstructionCard:
        rows: list[DspInstructionRow] = []
        for ch in channels:
            rows.append(
                DspInstructionRow(
                    id=f"delay_{ch.id}",
                    channel_id=ch.id,
                    channel_label=ch.label,
                    setting="Time Delay",
                    value=f"{ch.dsp_state.delay_ms:.2f} ms",
                    notes=notes_by_id.get(ch.id, ""),
                )
            )

        return DspInstructionCard(
            title=title,
            subtitle=subtitle,
            mode=self.mode_name,
            warning_banner=warning_banner,
            rows=rows,
            copy_text=_build_copy_text(rows),
        )
