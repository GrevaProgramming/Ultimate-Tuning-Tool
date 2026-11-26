"""Exporters for REW Generic PEQ .txt, MiniDSP biquads, Helix .afpx XML, and Tuning Sheets."""

from __future__ import annotations

import io
import math
from typing import Any
from xml.sax.saxutils import escape as xml_escape
import zipfile

from backend.acoustic.eq_engine import compute_system_headroom_plan
from backend.session.models import ChannelConfig, TuningSession


def compute_rbj_peaking_biquad(
    freq_hz: float,
    gain_db: float,
    q: float,
    sample_rate: float = 96000.0,
) -> tuple[float, float, float, float, float]:
    """Return MiniDSP-normalized biquad coefficients (b0, b1, b2, -a1, -a2)."""
    if abs(gain_db) < 1e-6:
        return (1.0, 0.0, 0.0, 0.0, 0.0)
    a = 10.0 ** (float(gain_db) / 40.0)
    fc = min(float(freq_hz), float(sample_rate) * 0.45)
    w0 = 2.0 * math.pi * fc / float(sample_rate)
    alpha = math.sin(w0) / (2.0 * max(0.1, float(q)))
    cos_w0 = math.cos(w0)

    b0 = 1.0 + alpha * a
    b1 = -2.0 * cos_w0
    b2 = 1.0 - alpha * a
    a0 = 1.0 + alpha / a
    a1 = -2.0 * cos_w0
    a2 = 1.0 - alpha / a

    # MiniDSP expects a1, a2 negated relative to standard transfer function denominator
    return (
        b0 / a0,
        b1 / a0,
        b2 / a0,
        -(a1 / a0),
        -(a2 / a0),
    )


def format_rew_generic_peq_txt(
    channel: ChannelConfig,
    bands: list[dict[str, Any]],
    session_name: str = "",
) -> str:
    """Format PEQ bands in standard REW Generic Equalizer .txt syntax."""
    lines = [
        "Filter Settings file",
        "",
        "Room EQ V5.40",
        "Dated: Ultimate Tuning Tool (UTT) Export",
        f"Notes: {session_name + ' - ' if session_name else ''}{channel.label} ({channel.id}) | Channel Gain: {channel.dsp_state.gain_db:+.1f} dB",
        "",
        "Equaliser: Generic",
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


def format_minidsp_biquads_txt(
    channel: ChannelConfig,
    bands: list[dict[str, Any]],
    sample_rate: int = 96000,
) -> str:
    """Format PEQ bands as MiniDSP-compatible cascaded biquad text coefficients."""
    sr = 48000 if int(sample_rate) <= 48000 else 96000
    lines = [
        f"# Ultimate Tuning Tool (UTT) MiniDSP Biquad Export ({sr} Hz)",
        f"# Channel: {channel.label} ({channel.id})",
        "",
    ]
    if not bands:
        lines.extend(
            [
                "biquad1,",
                "b0=1.0000000000,",
                "b1=0.0000000000,",
                "b2=0.0000000000,",
                "a1=0.0000000000,",
                "a2=0.0000000000",
            ]
        )
        return "\n".join(lines) + "\n"

    blocks: list[str] = []
    for idx, b in enumerate(bands, start=1):
        b0, b1, b2, neg_a1, neg_a2 = compute_rbj_peaking_biquad(
            freq_hz=float(b.get("freq_hz", 1000.0)),
            gain_db=float(b.get("gain_db", 0.0)),
            q=float(b.get("q", 1.0)),
            sample_rate=float(sr),
        )
        blocks.append(
            "\n".join(
                [
                    f"# Band {idx}: {float(b.get('freq_hz', 1000.0)):.1f} Hz | "
                    f"{float(b.get('gain_db', 0.0)):+.2f} dB | Q={float(b.get('q', 1.0)):.2f}",
                    f"biquad{idx},",
                    f"b0={b0:.10f},",
                    f"b1={b1:.10f},",
                    f"b2={b2:.10f},",
                    f"a1={neg_a1:.10f},",
                    f"a2={neg_a2:.10f}",
                ]
            )
        )
    return "\n".join(lines) + "\n\n".join(blocks) + "\n"


def format_helix_afpx_xml(
    channel: ChannelConfig,
    bands: list[dict[str, Any]],
    session_name: str = "",
) -> str:
    """Format channel crossovers, delay, polarity, gain, and PEQ in Helix .afpx XML."""
    st = channel.dsp_state
    hpf_hz = f"{st.hpf_hz:.1f}" if st.hpf_hz is not None else "0.0"
    hpf_slope = str(st.hpf_slope_db or 24) if st.hpf_hz is not None else "0"
    hpf_type = xml_escape(st.hpf_type or "Linkwitz-Riley") if st.hpf_hz is not None else "Bypass"
    lpf_hz = f"{st.lpf_hz:.1f}" if st.lpf_hz is not None else "0.0"
    lpf_slope = str(st.lpf_slope_db or 24) if st.lpf_hz is not None else "0"
    lpf_type = xml_escape(st.lpf_type or "Linkwitz-Riley") if st.lpf_hz is not None else "Bypass"

    band_lines = []
    for idx, b in enumerate(bands, start=1):
        band_lines.append(
            f'      <Band index="{idx}" enabled="true" frequencyHz="{float(b.get("freq_hz", 1000.0)):.1f}" '
            f'gainDb="{float(b.get("gain_db", 0.0)):.2f}" q="{float(b.get("q", 1.0)):.2f}" '
            f'role="{xml_escape(str(b.get("role", "peq")))}" />'
        )
    bands_block = "\n".join(band_lines)

    return "\n".join(
        [
            '<?xml version="1.0" encoding="utf-8"?>',
            f'<HelixChannelPreset version="1.0" app="Ultimate Tuning Tool" session="{xml_escape(session_name)}">',
            f'  <Channel id="{xml_escape(channel.id)}" label="{xml_escape(channel.label)}" '
            f'driverType="{xml_escape(channel.driver_type.value)}" side="{xml_escape(channel.side.value)}" />',
            "  <Crossover>",
            f'    <HighPass enabled="{str(st.hpf_hz is not None).lower()}" frequencyHz="{hpf_hz}" '
            f'slopeDb="{hpf_slope}" topology="{hpf_type}" />',
            f'    <LowPass enabled="{str(st.lpf_hz is not None).lower()}" frequencyHz="{lpf_hz}" '
            f'slopeDb="{lpf_slope}" topology="{lpf_type}" />',
            "  </Crossover>",
            f'  <Output delayMs="{st.delay_ms:.2f}" gainDb="{st.gain_db:.2f}" '
            f'invertPolarity="{str(st.inverted).lower()}" />',
            f'  <Equalizer bandCount="{len(bands)}">',
            *([bands_block] if bands_block else []),
            "  </Equalizer>",
            "</HelixChannelPreset>",
            "",
        ]
    )


def format_full_car_tuning_sheet(session: TuningSession) -> str:
    """Build a human-readable, copyable/printable Full-Car DSP Tuning Sheet."""
    hr = compute_system_headroom_plan(session.channels, session.peq_bands_by_channel)
    hr_line = (
        f"ZERO-CLIP SAFE (Max Peak: {hr.max_net_peak_db:+.1f} dBFS)"
        if hr.safe
        else (
            f"CLIPPING RISK ({hr.max_net_peak_db:+.1f} dBFS @ {hr.limiting_freq_hz:.0f} Hz on "
            f"{hr.limiting_channel_label}) — Apply {hr.recommended_uniform_trim_db:+.1f} dB uniform trim across all channels"
        )
    )
    lines = [
        "=" * 72,
        "ULTIMATE TUNING TOOL (UTT) — FULL-CAR DSP TUNING SHEET",
        f"Session : {session.name} ({session.vehicle or 'Vehicle Unspecified'})",
        f"Topology: {session.topology_preset} | DSP Mode: {session.dsp_mode.value}",
        f"Target  : {session.selected_target_curve_id} (Max Boost: +{session.max_boost_db:.1f} dB)",
        f"Timing Ref: {session.timing_ref_channel_id or 'Loopback / Unspecified'}",
        f"DIGITAL HEADROOM (0 dBFS CHECK): {hr_line}",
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
    """Create a .zip with REW Generic PEQ .txt, MiniDSP biquads, Helix .afpx, and Tuning Sheet."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
        for ch in session.channels:
            bands = session.peq_bands_by_channel.get(ch.id, [])
            zf.writestr(f"{ch.id}_PEQ.txt", format_rew_generic_peq_txt(ch, bands, session_name=session.name))
            zf.writestr(
                f"minidsp_96k/{ch.id}_biquads.txt",
                format_minidsp_biquads_txt(ch, bands, sample_rate=96000),
            )
            zf.writestr(
                f"minidsp_48k/{ch.id}_biquads.txt",
                format_minidsp_biquads_txt(ch, bands, sample_rate=48000),
            )
            zf.writestr(
                f"helix_afpx/{ch.id}.afpx",
                format_helix_afpx_xml(ch, bands, session_name=session.name),
            )
        zf.writestr("Full_Car_Tuning_Sheet.txt", format_full_car_tuning_sheet(session))
    return buf.getvalue()
