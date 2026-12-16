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

    def format_peq_bands(
        self,
        channel_label: str,
        channel_id: str,
        bands: list[dict[str, object]],
        max_boost_db: float,
        *,
        removed_bands: Optional[list[dict[str, object]]] = None,
        max_bands_budget: Optional[int] = None,
        protective_hpf: Optional[dict[str, object]] = None,
    ) -> DspInstructionCard:
        rows: list[DspInstructionRow] = []
        if (
            protective_hpf
            and protective_hpf.get("enabled", True)
            and float(protective_hpf.get("freq_hz") or 0.0) > 0.0  # type: ignore[arg-type]
        ):
            hp_fc = float(protective_hpf["freq_hz"])  # type: ignore[arg-type]
            hp_slope = int(protective_hpf.get("slope_db") or 24)  # type: ignore[arg-type]
            q_label = "2x Q=0.71" if hp_slope >= 24 else "Q=0.71"
            rows.append(
                DspInstructionRow(
                    id=f"prot_hpf_{channel_id}",
                    channel_id=channel_id,
                    channel_label=channel_label,
                    setting="Protective HPF",
                    value=f"{hp_fc:.1f} Hz | {hp_slope} dB/oct ({q_label})",
                    notes="Subsonic excursion protection below natural roll-off",
                )
            )
        for idx, b in enumerate(bands, start=1):
            slot = int(b.get("band_index") or idx)  # type: ignore[arg-type]
            freq = float(b["freq_hz"])  # type: ignore[arg-type]
            gain = float(b["gain_db"])  # type: ignore[arg-type]
            q_val = float(b["q"])  # type: ignore[arg-type]
            status = str(b.get("change_status")) if b.get("change_status") else None
            prev_val: Optional[str] = None
            if status == "adjusted" and b.get("prev_gain_db") is not None:
                p_freq = float(b.get("prev_freq_hz") or freq)  # type: ignore[arg-type]
                p_gain = float(b["prev_gain_db"])  # type: ignore[arg-type]
                p_q = float(b.get("prev_q") or q_val)  # type: ignore[arg-type]
                prev_val = f"{p_freq:.1f} Hz | {p_gain:+.1f} dB | Q={p_q:.1f}"
            rows.append(
                DspInstructionRow(
                    id=f"peq_{channel_id}_{slot}_{idx}",
                    channel_id=channel_id,
                    channel_label=channel_label,
                    setting=f"PEQ Band {slot}",
                    value=f"{freq:.1f} Hz | {gain:+.1f} dB | Q={q_val:.1f}",
                    notes=str(b.get("notes", "")),
                    change_status=status,
                    prev_value=prev_val,
                )
            )
        for r_idx, rb in enumerate(removed_bands or [], start=1):
            slot = int(rb.get("band_index") or r_idx)  # type: ignore[arg-type]
            freq = float(rb.get("prev_freq_hz") or rb.get("freq_hz") or 1000.0)  # type: ignore[arg-type]
            gain = float(rb.get("prev_gain_db") or rb.get("gain_db") or 0.0)  # type: ignore[arg-type]
            q_val = float(rb.get("prev_q") or rb.get("q") or 1.0)  # type: ignore[arg-type]
            rows.append(
                DspInstructionRow(
                    id=f"peq_rem_{channel_id}_{slot}_{r_idx}",
                    channel_id=channel_id,
                    channel_label=channel_label,
                    setting=f"PEQ Band {slot}",
                    value="0.0 dB (Remove / Bypass)",
                    notes=str(rb.get("notes") or "Pruned during refinement"),
                    change_status="removed",
                    prev_value=f"{freq:.1f} Hz | {gain:+.1f} dB | Q={q_val:.1f}",
                )
            )
        budget_txt = (
            f"Using {len(bands)} / {max_bands_budget} bands"
            if max_bands_budget is not None
            else None
        )
        return DspInstructionCard(
            title=f"Manual DSP: Enter Unsmoothed-Aware PEQ ({channel_label})",
            subtitle="Apply surgical reflection cuts first, then broad shaping bands. Masked acoustic nulls were skipped.",
            mode=self.mode_name,
            warning_banner=(
                f"Max boost capped at +{max_boost_db:.1f} dB to protect amplifiers from clipping. "
                "Updating EQ alters phase — proceed to Step 8 Phase Alignment afterward."
            ),
            budget_summary=budget_txt,
            rows=rows,
            copy_text=_build_copy_text([r for r in rows if r.change_status != "removed"]),
        )

    def format_upper_crossovers(
        self,
        channels: list[ChannelConfig],
        notes_by_id: dict[str, str],
    ) -> DspInstructionCard:
        rows: list[DspInstructionRow] = []
        for ch in channels:
            dsp = ch.dsp_state
            if dsp.lpf_hz is None:
                val = "OFF / Full-Range"
            else:
                slope_txt = f"{dsp.lpf_slope_db} dB/oct" if dsp.lpf_slope_db else "Bypass"
                val = f"{dsp.lpf_hz:.0f} Hz @ {slope_txt} ({dsp.lpf_type or 'Linkwitz-Riley'})"
            rows.append(
                DspInstructionRow(
                    id=f"lpf_{ch.id}",
                    channel_id=ch.id,
                    channel_label=ch.label,
                    setting="Low-Pass Filter (LPF)",
                    value=val,
                    notes=notes_by_id.get(ch.id, ""),
                )
            )
        return DspInstructionCard(
            title="Manual DSP: Enter Upper Crossovers (LPF)",
            subtitle="Go to your DSP software and enter these Low-Pass settings targeting 24 dB/oct Linkwitz-Riley acoustic slopes.",
            mode=self.mode_name,
            rows=rows,
            copy_text=_build_copy_text(rows),
        )

    def format_phase_alignment(
        self,
        rows: list[DspInstructionRow],
    ) -> DspInstructionCard:
        return DspInstructionCard(
            title="Manual DSP: Phase Alignment (Polarity & Fine Delay)",
            subtitle="Apply these post-EQ Intra-Pair (L vs R) and Inter-Pair (crossover) adjustments.",
            mode=self.mode_name,
            rows=rows,
            copy_text=_build_copy_text(rows),
        )

    def format_apf_recommendations(
        self,
        rows: list[DspInstructionRow],
    ) -> DspInstructionCard:
        return DspInstructionCard(
            title="Manual DSP: Optional Advanced All-Pass Filters (APFs)",
            subtitle="Enter these All-Pass Filter settings only if your DSP supports 1st- or 2nd-order APFs.",
            mode=self.mode_name,
            warning_banner=(
                "ADVANCED / OPTIONAL: Basic DSPs may not include All-Pass Filters. "
                "Skip safely if your DSP only offers delay, polarity, crossovers, and PEQ."
            ),
            rows=rows,
            copy_text=_build_copy_text(rows),
        )
