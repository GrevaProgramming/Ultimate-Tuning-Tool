"""Exporters for REW Generic PEQ .txt filter files and printable Full-Car Tuning Sheets."""

from __future__ import annotations

import io
from typing import Any
import zipfile

from backend.session.models import ChannelConfig, TuningSession


def format_rew_generic_peq_txt(
    channel: ChannelConfig,
    bands: list[dict[str, Any]],
    session_name: str = "",
) -> str:
    """Format PEQ bands in standard REW Generic Equalizer .txt syntax.

    Compatible with Helix DSP PC-Tool, MiniDSP, Equalizer APO, and REW filter import.
    """
    lines = [
        f"Filter Settings file",
        f"",
        f"Room EQ V5.40",
        f"Dated: REW Car Tuner Export",
        f"Notes: {session_name + ' - ' if session_name else ''}{channel.label} ({channel.id})",
        f"",
        f"Equaliser: Generic",
    ]
    for idx, b in enumerate(bands, start=1):
        freq = float(b.get("freq_hz", 1000.0))
        gain = float(b.get("gain_db", 0.0))
        q_val = float(b.get("q", 1.0))
        lines.append(
            f"Filter {idx:>2d}: ON  PK       Fc {freq:>8.1f} Hz  Gain {gain:>+6.2f} dB  Q {q_val:>5.2f}"
        )
    if not bands:
        lines.append("Filter  1: None")
    lines.append("")
    return "\n".join(lines)


def format_full_car_tuning_sheet(session: TuningSession) -> str:
    """Build a human-readable, copyable/printable Full-Car DSP Tuning Sheet."""
    lines = [
        "=" * 72,
        f"REW CAR TUNER — FULL-CAR DSP TUNING SHEET",
        f"Session : {session.name} ({session.vehicle or 'Vehicle Unspecified'})",
        f"Topology: {session.topology_preset} | DSP Mode: {session.dsp_mode.value}",
        f"Target  : {session.selected_target_curve_id} (Max Boost: +{session.max_boost_db:.1f} dB)",
        f"Timing Ref: {session.timing_ref_channel_id or 'Loopback / Unspecified'}",
        "=" * 72,
        "",
    ]

    for ch in session.channels:
        st = ch.dsp_state
        hpf = (
            f"{st.hpf_hz:.0f} Hz @ {st.hpf_slope_db or 24} dB/oct {st.hpf_type or 'LR'}"
            if st.hpf_hz is not None
            else "OFF / Full-Range"
        )
        lpf = (
            f"{st.lpf_hz:.0f} Hz @ {st.lpf_slope_db or 24} dB/oct {st.lpf_type or 'LR'}"
            if st.lpf_hz is not None
            else "OFF / Bypass"
        )
        pol = "INVERTED (180°)" if st.inverted else "Normal (0°)"
        lines.append(f"[{ch.id}] {ch.label} ({ch.driver_type.value})")
        lines.append(
            f"  HPF: {hpf} | LPF: {lpf} | Delay: {st.delay_ms:.2f} ms | "
            f"Gain Trim: {st.gain_db:+.1f} dB | Polarity: {pol}"
        )
        bands = session.peq_bands_by_channel.get(ch.id, [])
        if bands:
            lines.append(f"  PEQ Bands ({len(bands)}):")
            for idx, b in enumerate(bands, start=1):
                lines.append(
                    f"    #{idx:>2d}: {float(b['freq_hz']):>7.1f} Hz | {float(b['gain_db']):>+5.1f} dB | "
                    f"Q={float(b['q']):>4.1f} ({b.get('role', 'peq')})"
                )
        else:
            lines.append("  PEQ Bands: (none solved yet)")
        lines.append("")

    if session.apf_recommendations:
        lines.append("All-Pass Filters (Optional / Step 9):")
        for apf in session.apf_recommendations:
            q_str = f", Q={apf['q']:.2f}" if apf.get("q") else ""
            lines.append(
                f"  - {apf.get('target_channel_id', apf.get('pair_key'))}: "
                f"{apf.get('order')}st/nd-order APF @ {apf.get('freq_hz')} Hz{q_str}"
            )
        lines.append("")

    lines.append("=" * 72)
    return "\n".join(lines)


def build_peq_export_zip(session: TuningSession) -> bytes:
    """Create an in-memory .zip archive of per-channel REW PEQ .txt files + tuning sheet."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
        for ch in session.channels:
            bands = session.peq_bands_by_channel.get(ch.id, [])
            content = format_rew_generic_peq_txt(ch, bands, session_name=session.name)
            zf.writestr(f"{ch.id}_PEQ.txt", content)
        zf.writestr("Full_Car_Tuning_Sheet.txt", format_full_car_tuning_sheet(session))
    return buf.getvalue()
