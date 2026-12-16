"""Exporters for REW Generic PEQ .txt, MiniDSP biquads, Helix DSP PC-Tool Pack, Equalizer APO, and Tuning Sheets."""

from __future__ import annotations

import csv
import io
import math
from typing import Any, Optional
import zipfile

from backend.acoustic.eq_engine import compute_system_headroom_plan, evaluate_channel_electrical_peak
from backend.session.models import ChannelConfig, TuningSession


def _active_peq_bands(bands: list[dict[str, Any]], min_abs_gain_db: float = 0.05) -> list[dict[str, Any]]:
    """Return active PEQ bands, strictly excluding 'removed' in-place slots and near-zero tweaks."""
    return [
        b
        for b in bands
        if b.get("change_status") != "removed" and abs(float(b.get("gain_db", 0.0))) >= min_abs_gain_db
    ]


def _compute_session_pc_preamp(
    session: TuningSession,
    isp_headroom_db: float = 1.5,
) -> tuple[float, float, float]:
    """Return (uniform_extra_trim_db, effective_global_preamp_db, eff_isp) without double-trimming gain_db."""
    eff_isp = max(0.0, float(isp_headroom_db))
    hr = compute_system_headroom_plan(session.channels, session.peq_bands_by_channel, isp_margin_db=eff_isp)
    needed_trim_db = hr.max_net_peak_db + eff_isp
    uniform_trim_db = -math.ceil(needed_trim_db * 10.0) / 10.0 if needed_trim_db > 0.05 else 0.0
    channel_preamps = [round(float(ch.dsp_state.gain_db) + uniform_trim_db, 2) for ch in session.channels]
    global_preamp_db = min(channel_preamps) if channel_preamps else round(uniform_trim_db, 2)
    return uniform_trim_db, global_preamp_db, eff_isp


def _speed_of_sound_cm_per_ms() -> float:
    return 34.3


def compute_rbj_peaking_biquad(
    freq_hz: float,
    gain_db: float,
    q: float,
    sample_rate: float = 96000.0,
) -> tuple[float, float, float, float, float]:
    """Return MiniDSP-normalized peaking EQ biquad coefficients (b0, b1, b2, -a1, -a2)."""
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


def _crossover_section_qs(slope_db: int, topology: Optional[str]) -> list[Optional[float]]:
    """Return per-section Q factors (None denotes a 1st-order 6 dB/oct section)."""
    topo = (topology or "Linkwitz-Riley").lower()
    slope = int(slope_db or 24)
    is_bw = "butterworth" in topo or "bw" in topo
    if slope <= 6:
        return [None]
    if slope <= 12:
        return [0.7071067811865476 if is_bw else 0.5]
    if slope <= 18:
        return [None, 1.0]
    if slope <= 24:
        return [0.541196100146197, 1.3065629648763766] if is_bw else [0.7071067811865476, 0.7071067811865476]
    if slope <= 36:
        return [None, 1.0, 1.0]
    return [0.541196100146197, 1.3065629648763766, 0.541196100146197, 1.3065629648763766]


def compute_rbj_crossover_biquads(
    kind: str,
    freq_hz: float,
    slope_db: int = 24,
    topology: Optional[str] = "Linkwitz-Riley",
    sample_rate: float = 96000.0,
) -> list[tuple[float, float, float, float, float]]:
    """Return MiniDSP-normalized cascaded HPF/LPF biquad coefficients (b0, b1, b2, -a1, -a2)."""
    fc = min(max(10.0, float(freq_hz)), float(sample_rate) * 0.45)
    w0 = 2.0 * math.pi * fc / float(sample_rate)
    cos_w0 = math.cos(w0)
    sin_w0 = math.sin(w0)
    norm_kind = kind.strip().lower()
    if norm_kind not in ("hpf", "lpf"):
        raise ValueError(f"Unsupported crossover kind '{kind}'. Expected 'hpf' or 'lpf'.")

    biquads: list[tuple[float, float, float, float, float]] = []
    for q_val in _crossover_section_qs(slope_db, topology):
        if q_val is None:
            k = math.tan(w0 / 2.0)
            a0 = 1.0 + k
            if norm_kind == "lpf":
                b0 = k / a0
                b1 = k / a0
            else:
                b0 = 1.0 / a0
                b1 = -1.0 / a0
            a1 = (k - 1.0) / a0
            biquads.append((b0, b1, 0.0, -a1, 0.0))
            continue

        alpha = sin_w0 / (2.0 * q_val)
        a0 = 1.0 + alpha
        a1 = -2.0 * cos_w0
        a2 = 1.0 - alpha
        if norm_kind == "lpf":
            b0 = (1.0 - cos_w0) / 2.0
            b1 = 1.0 - cos_w0
            b2 = (1.0 - cos_w0) / 2.0
        else:
            b0 = (1.0 + cos_w0) / 2.0
            b1 = -(1.0 + cos_w0)
            b2 = (1.0 + cos_w0) / 2.0
        biquads.append((b0 / a0, b1 / a0, b2 / a0, -(a1 / a0), -(a2 / a0)))
    return biquads


def compute_rbj_apf_biquad(
    order: int,
    freq_hz: float,
    q: Optional[float] = 0.707,
    sample_rate: float = 96000.0,
) -> tuple[float, float, float, float, float]:
    """Return MiniDSP-normalized 1st- or 2nd-order APF coefficients (b0, b1, b2, -a1, -a2)."""
    fc = min(max(10.0, float(freq_hz)), float(sample_rate) * 0.45)
    w0 = 2.0 * math.pi * fc / float(sample_rate)
    if int(order) == 1:
        k = math.tan(w0 / 2.0)
        coeff = (k - 1.0) / (k + 1.0)
        return (coeff, 1.0, 0.0, -coeff, 0.0)

    q_val = max(0.1, float(q or 0.707))
    cos_w0 = math.cos(w0)
    alpha = math.sin(w0) / (2.0 * q_val)
    b0 = 1.0 - alpha
    b1 = -2.0 * cos_w0
    b2 = 1.0 + alpha
    a0 = 1.0 + alpha
    a1 = -2.0 * cos_w0
    a2 = 1.0 - alpha
    return (b0 / a0, b1 / a0, b2 / a0, -(a1 / a0), -(a2 / a0))


def _format_biquad_blocks(biquads: list[tuple[float, float, float, float, float]]) -> str:
    """Format pure MiniDSP Device Console biquad blocks with zero comments."""
    if not biquads:
        biquads = [(1.0, 0.0, 0.0, 0.0, 0.0)]
    blocks: list[str] = []
    last_idx = len(biquads)
    for idx, (b0, b1, b2, neg_a1, neg_a2) in enumerate(biquads, start=1):
        end_comma = "," if idx < last_idx else ""
        blocks.append(
            "\n".join(
                [
                    f"biquad{idx},",
                    f"b0={b0:.10f},",
                    f"b1={b1:.10f},",
                    f"b2={b2:.10f},",
                    f"a1={neg_a1:.10f},",
                    f"a2={neg_a2:.10f}{end_comma}",
                ]
            )
        )
    return "\n".join(blocks) + "\n"


def _beneficial_apfs_for_channel(
    channel_id: str,
    apf_recommendations: Optional[list[dict[str, Any]]],
) -> list[dict[str, Any]]:
    if not apf_recommendations:
        return []
    out: list[dict[str, Any]] = []
    for apf in apf_recommendations:
        if not apf.get("beneficial", True):
            continue
        if apf.get("target_channel_id") == channel_id:
            out.append(apf)
    return out


def format_rew_generic_peq_txt(
    channel: ChannelConfig,
    bands: list[dict[str, Any]],
    session_name: str = "",
) -> str:
    """Format PEQ bands in standard REW Generic Equalizer .txt syntax (also native to Helix DSP PC-Tool)."""
    lines = [
        "Filter Settings file",
        "",
        "Room EQ V5.40",
        "Dated: Ultimate Tuning Tool (UTT) Export",
        f"Notes: {session_name + ' - ' if session_name else ''}{channel.label} ({channel.id}) | Channel Gain: {channel.dsp_state.gain_db:+.1f} dB",
        "",
        "Equaliser: Generic",
    ]
    active_bands = _active_peq_bands(bands, min_abs_gain_db=0.0)
    for idx, b in enumerate(active_bands, start=1):
        freq = float(b.get("freq_hz", 1000.0))
        gain = float(b.get("gain_db", 0.0))
        q_val = float(b.get("q", 1.0))
        lines.append(
            f"Filter {idx:>2d}: ON  PK       Fc {freq:>8.1f} Hz  Gain {gain:>+6.2f} dB  Q {q_val:>5.2f}"
        )
    if not active_bands:
        lines.append("Filter  1: None")
    lines.append("")
    return "\n".join(lines)


def format_minidsp_biquads_txt(
    channel: ChannelConfig,
    bands: list[dict[str, Any]],
    sample_rate: int = 96000,
) -> str:
    """Format PEQ bands as pure paste-ready MiniDSP cascaded biquads (zero comments)."""
    del channel  # Signature preserved for direct callers; output must contain zero '#' lines
    sr = 48000 if int(sample_rate) <= 48000 else 96000
    active_bands = _active_peq_bands(bands, min_abs_gain_db=0.0)
    biquads = [
        compute_rbj_peaking_biquad(
            freq_hz=float(b.get("freq_hz", 1000.0)),
            gain_db=float(b.get("gain_db", 0.0)),
            q=float(b.get("q", 1.0)),
            sample_rate=float(sr),
        )
        for b in active_bands
    ]
    return _format_biquad_blocks(biquads)


def format_minidsp_xo_apf_biquads_txt(
    channel: ChannelConfig,
    apf_recommendations: Optional[list[dict[str, Any]]] = None,
    sample_rate: int = 96000,
) -> str:
    """Format HPF/LPF crossovers and Step 9 APFs as pure paste-ready MiniDSP biquads."""
    sr = 48000 if int(sample_rate) <= 48000 else 96000
    st = channel.dsp_state
    biquads: list[tuple[float, float, float, float, float]] = []
    if st.hpf_hz is not None and st.hpf_hz > 0.0:
        biquads.extend(
            compute_rbj_crossover_biquads(
                kind="hpf",
                freq_hz=float(st.hpf_hz),
                slope_db=int(st.hpf_slope_db or 24),
                topology=st.hpf_type,
                sample_rate=float(sr),
            )
        )
    if st.lpf_hz is not None and st.lpf_hz > 0.0:
        biquads.extend(
            compute_rbj_crossover_biquads(
                kind="lpf",
                freq_hz=float(st.lpf_hz),
                slope_db=int(st.lpf_slope_db or 24),
                topology=st.lpf_type,
                sample_rate=float(sr),
            )
        )
    for apf in _beneficial_apfs_for_channel(channel.id, apf_recommendations):
        biquads.append(
            compute_rbj_apf_biquad(
                order=int(apf.get("order", 2)),
                freq_hz=float(apf.get("freq_hz", 500.0)),
                q=apf.get("q"),
                sample_rate=float(sr),
            )
        )
    return _format_biquad_blocks(biquads)


def format_helix_manual_sheet(session: TuningSession) -> str:
    """Build a plain-text Audiotec Fischer Helix DSP PC-Tool manual-entry + REW PEQ import sheet."""
    c_cm_ms = _speed_of_sound_cm_per_ms()
    lines = [
        "=" * 72,
        "ULTIMATE TUNING TOOL (UTT) — HELIX DSP PC-TOOL SETUP SHEET",
        f"Session : {session.name} ({session.vehicle or 'Vehicle Unspecified'})",
        f"Topology: {session.topology_preset}",
        "=" * 72,
        "HOW TO LOAD INTO AUDIOTEC FISCHER DSP PC-TOOL:",
        "  1. For each channel below, enter HPF/LPF, Delay (ms or cm), Level trim, and Polarity.",
        "  2. On the EQ tab of each channel, click 'Import REW Filter Settings' and load:",
        "     helix_dsp_pc_tool/<Channel_ID>_REW_PEQ.txt",
        "  3. If Step 9 All-Pass Filters (APF) are listed below, add them in the APF/Phase tab.",
        "",
    ]
    for ch in session.channels:
        st = ch.dsp_state
        hpf = (
            f"{st.hpf_hz:.1f} Hz | {st.hpf_slope_db or 24} dB/oct | {st.hpf_type or 'Linkwitz-Riley'}"
            if st.hpf_hz is not None
            else "Bypass (OFF)"
        )
        lpf = (
            f"{st.lpf_hz:.1f} Hz | {st.lpf_slope_db or 24} dB/oct | {st.lpf_type or 'Linkwitz-Riley'}"
            if st.lpf_hz is not None
            else "Bypass (OFF)"
        )
        delay_cm = st.delay_ms * c_cm_ms
        pol = "Inverted (180 deg)" if st.inverted else "Normal (0 deg)"
        apfs = _beneficial_apfs_for_channel(ch.id, session.apf_recommendations)
        peq_count = len(_active_peq_bands(session.peq_bands_by_channel.get(ch.id, []), min_abs_gain_db=0.0))

        lines.append(f"[{ch.id}] {ch.label}")
        lines.append(f"  High-Pass (HPF) : {hpf}")
        lines.append(f"  Low-Pass  (LPF) : {lpf}")
        lines.append(f"  Time Alignment  : {st.delay_ms:.2f} ms ({delay_cm:.1f} cm)")
        lines.append(f"  Output Level    : {st.gain_db:+.1f} dB")
        lines.append(f"  Polarity        : {pol}")
        lines.append(f"  REW PEQ Import  : {ch.id}_REW_PEQ.txt ({peq_count} bands)")
        if apfs:
            for apf in apfs:
                q_str = f", Q={float(apf['q']):.2f}" if apf.get("q") else ""
                lines.append(
                    f"  All-Pass (APF)  : {apf.get('order')}st/nd-Order @ {float(apf['freq_hz']):.1f} Hz{q_str}"
                )
        lines.append("")
    lines.append("=" * 72)
    return "\n".join(lines)


def format_equalizer_apo_txt(
    channel: ChannelConfig,
    bands: list[dict[str, Any]],
    apf_recommendations: Optional[list[dict[str, Any]]] = None,
    session_name: str = "",
    extra_preamp_db: Optional[float] = None,
    isp_headroom_db: float = 1.5,
) -> str:
    """Format channel gain, crossovers, PEQ, and Step 9 APF filters in Equalizer APO syntax."""
    st = channel.dsp_state
    active_bands = _active_peq_bands(bands)
    eff_isp = max(0.0, float(isp_headroom_db))
    if extra_preamp_db is None:
        _pk, net_peak_db, _pk_f = evaluate_channel_electrical_peak(active_bands, channel_gain_db=float(st.gain_db))
        needed_trim_db = net_peak_db + eff_isp
        auto_trim_db = -math.ceil(needed_trim_db * 10.0) / 10.0 if needed_trim_db > 0.05 else 0.0
    else:
        auto_trim_db = min(0.0, float(extra_preamp_db))
    effective_preamp_db = round(float(st.gain_db) + auto_trim_db, 2)
    lines = [
        f"# Ultimate Tuning Tool (UTT) Equalizer APO Config — {channel.label} ({channel.id})",
    ]
    if session_name:
        lines.append(f"# Session: {session_name}")
    if auto_trim_db < -0.01:
        lines.append(
            f"# Auto headroom preamp trim ({auto_trim_db:+.2f} dB; includes -{eff_isp:.1f} dB Windows CAudioLimiter/ISP margin)"
            if eff_isp > 0.05
            else f"# Auto headroom preamp trim ({auto_trim_db:+.2f} dB) applied for 0 dBFS safety"
        )
    lines.append(f"Preamp: {effective_preamp_db:+.2f} dB")

    if st.hpf_hz is not None and st.hpf_hz > 0.0:
        for q_val in _crossover_section_qs(int(st.hpf_slope_db or 24), st.hpf_type):
            if q_val is None:
                lines.append(f"Filter: ON HP Fc {st.hpf_hz:.1f} Hz")
            else:
                lines.append(f"Filter: ON HPQ Fc {st.hpf_hz:.1f} Hz Q {q_val:.4f}")

    if st.lpf_hz is not None and st.lpf_hz > 0.0:
        for q_val in _crossover_section_qs(int(st.lpf_slope_db or 24), st.lpf_type):
            if q_val is None:
                lines.append(f"Filter: ON LP Fc {st.lpf_hz:.1f} Hz")
            else:
                lines.append(f"Filter: ON LPQ Fc {st.lpf_hz:.1f} Hz Q {q_val:.4f}")

    distinct_passes = sorted({int(b.get("pass_number") or 1) for b in active_bands}) if active_bands else []
    if len(distinct_passes) > 1:
        for pass_num in distinct_passes:
            header = (
                f"# --- Pass {pass_num} ---"
                if pass_num == 1
                else f"# --- Pass {pass_num} (Additive Refinement) ---"
            )
            lines.append(header)
            for b in active_bands:
                if int(b.get("pass_number") or 1) != pass_num:
                    continue
                freq = float(b.get("freq_hz", 1000.0))
                gain = float(b.get("gain_db", 0.0))
                q_val = float(b.get("q", 1.0))
                lines.append(f"Filter: ON PK Fc {freq:.1f} Hz Gain {gain:+.2f} dB Q {q_val:.2f}")
    else:
        for b in active_bands:
            freq = float(b.get("freq_hz", 1000.0))
            gain = float(b.get("gain_db", 0.0))
            q_val = float(b.get("q", 1.0))
            lines.append(f"Filter: ON PK Fc {freq:.1f} Hz Gain {gain:+.2f} dB Q {q_val:.2f}")

    for apf in _beneficial_apfs_for_channel(channel.id, apf_recommendations):
        freq = float(apf.get("freq_hz", 500.0))
        q_val = float(apf.get("q") or 0.707)
        lines.append(f"Filter: ON AP Fc {freq:.1f} Hz Q {q_val:.4f}")

    lines.append("")
    return "\n".join(lines)


def _equalizer_apo_channel_name(channel: ChannelConfig) -> str:
    """Map a UTT channel onto a valid Equalizer APO Channel directive."""
    if channel.driver_type.value == "subwoofer":
        return "LFE"
    if channel.side.value == "left":
        return "L"
    if channel.side.value == "right":
        return "R"
    if channel.side.value == "center":
        return "C"
    return "all"


def format_equalizer_apo_session_txt(
    session: TuningSession,
    isp_headroom_db: float = 1.5,
) -> str:
    """Format a combined Equalizer APO configuration covering every active channel in the session."""
    uniform_trim_db, _global_preamp, eff_isp = _compute_session_pc_preamp(session, isp_headroom_db=isp_headroom_db)
    sections = [
        f"# Ultimate Tuning Tool (UTT) Equalizer APO Combined Config — {session.name}",
        f"# Target: {session.selected_target_curve_id} · Mode: {session.tuning_mode.value}",
        "",
    ]
    for ch in session.channels:
        sections.append(f"Channel: {_equalizer_apo_channel_name(ch)}")
        sections.append(
            format_equalizer_apo_txt(
                ch,
                session.peq_bands_by_channel.get(ch.id, []),
                apf_recommendations=session.apf_recommendations,
                session_name=session.name,
                extra_preamp_db=uniform_trim_db,
                isp_headroom_db=eff_isp,
            ).rstrip()
        )
        sections.append("")
    return "\n".join(sections)


def format_peace_equalizer_ini(
    session: TuningSession,
    isp_headroom_db: float = 1.5,
) -> str:
    """Format solved session PEQ into a Peace Equalizer (.peace) INI preset with per-channel sections."""
    _uniform_trim_db, global_preamp_db, eff_isp = _compute_session_pc_preamp(
        session, isp_headroom_db=isp_headroom_db
    )
    lines = [
        f"; Ultimate Tuning Tool (UTT) Peace Equalizer Preset — {session.name}",
        "; Install: Copy into C:\\Program Files\\EqualizerAPO\\config\\ and open from Peace GUI (or click Import).",
        f"; PreAmp includes -{eff_isp:.1f} dB Windows CAudioLimiter/ISP headroom protection (no double-trimming).",
        "",
        "[General]",
        f"PreAmp={global_preamp_db:.2f}",
        "",
        "[Speakers]",
    ]
    for idx, ch in enumerate(session.channels):
        lines.append(f"Speaker{idx}={_equalizer_apo_channel_name(ch)}")
        lines.append(f"SpeakerLabel{idx}={ch.label}")
    lines.append("")

    for ch_idx, ch in enumerate(session.channels):
        suffix = "" if ch_idx == 0 else str(ch_idx)
        active_bands = _active_peq_bands(session.peq_bands_by_channel.get(ch.id, []))
        lines.append(f"; --- {ch.label} ({ch.id} -> Channel: {_equalizer_apo_channel_name(ch)}) ---")
        lines.append(f"[Frequencies{suffix}]")
        for b_idx, b in enumerate(active_bands, start=1):
            lines.append(f"Frequency{b_idx}={float(b.get('freq_hz', 1000.0)):.1f}")
        lines.append(f"[Gains{suffix}]")
        for b_idx, b in enumerate(active_bands, start=1):
            lines.append(f"Gain{b_idx}={float(b.get('gain_db', 0.0)):.2f}")
        lines.append(f"[Qualities{suffix}]")
        for b_idx, b in enumerate(active_bands, start=1):
            lines.append(f"Quality{b_idx}={float(b.get('q', 1.0)):.2f}")
        lines.append(f"[FilterTypes{suffix}]")
        for b_idx, _b in enumerate(active_bands, start=1):
            lines.append(f"FilterType{b_idx}=0")
        lines.append("")
    return "\n".join(lines)


def format_fletcher_eq_txt(
    session: TuningSession,
    channel_id: Optional[str] = None,
) -> str:
    """Format a single channel's solved PEQ in standard REW Filter Settings .txt syntax for Fletcher EQ."""
    if channel_id:
        target_ch = next((ch for ch in session.channels if ch.id == channel_id), None)
    else:
        target_ch = session.channels[0] if session.channels else None

    if target_ch is None:
        return "\n".join([
            "Filter Settings file",
            "",
            "Room EQ V5.40",
            "Dated: Ultimate Tuning Tool (UTT) Export",
            f"Notes: {session.name}",
            "",
            "Equaliser: Generic",
            "Filter  1: None",
            "",
        ])

    bands = session.peq_bands_by_channel.get(target_ch.id, [])
    return format_rew_generic_peq_txt(target_ch, bands, session_name=session.name)


def format_goldhorn_manual_sheet(session: TuningSession) -> str:
    """Format a Goldhorn DSP tab-separated Freq/Gain/Q sheet with total channel output gain trims."""
    lines = [
        "=" * 72,
        "ULTIMATE TUNING TOOL (UTT) — GOLDHORN DSP SETUP & PEQ ENTRY SHEET",
        f"Session : {session.name} ({session.vehicle or 'System Unspecified'})",
        f"Topology: {session.topology_preset} | Target: {session.selected_target_curve_id}",
        "=" * 72,
        "HOW TO LOAD INTO GOLDHORN DSP:",
        "  1. Set each channel's Output Gain to Total Gain below to avoid digital clipping.",
        "  2. Use Goldhorn's REW PEQ import with each channel's Generic REW .txt file,",
        "     or copy/enter the tab-separated Band / Freq / Gain / Q rows below.",
        "",
    ]
    for ch in session.channels:
        st = ch.dsp_state
        active_bands = _active_peq_bands(session.peq_bands_by_channel.get(ch.id, []))
        lines.append(f"[{ch.id}] {ch.label}")
        lines.append(f"  Total Channel Output Gain: {st.gain_db:+.1f} dB")
        if st.hpf_hz is not None and st.hpf_hz > 0:
            lines.append(f"  HPF: {st.hpf_hz:.1f} Hz @ {st.hpf_slope_db or 24} dB/oct {st.hpf_type or 'Linkwitz-Riley'}")
        if st.lpf_hz is not None and st.lpf_hz > 0:
            lines.append(f"  LPF: {st.lpf_hz:.1f} Hz @ {st.lpf_slope_db or 24} dB/oct {st.lpf_type or 'Linkwitz-Riley'}")
        lines.append("Band\tType\tFreq (Hz)\tGain (dB)\tQ")
        if not active_bands:
            lines.append("-\tBypass\t0.0\t0.00\t1.00")
        else:
            for idx, b in enumerate(active_bands, start=1):
                lines.append(
                    f"{idx}\tPK\t{float(b.get('freq_hz', 1000.0)):.1f}\t"
                    f"{float(b.get('gain_db', 0.0)):+.2f}\t{float(b.get('q', 1.0)):.2f}"
                )
        lines.append("")
    lines.append("=" * 72)
    return "\n".join(lines)


def format_rew_generic_session_txt(session: TuningSession) -> str:
    """Format a combined multi-channel REW Generic PEQ text document for quick inspection/export."""
    sections: list[str] = []
    for ch in session.channels:
        bands = session.peq_bands_by_channel.get(ch.id, [])
        sections.append(f"# === {ch.label} ({ch.id}) | Total Channel Output Gain: {ch.dsp_state.gain_db:+.1f} dB ===")
        sections.append(format_rew_generic_peq_txt(ch, bands, session_name=session.name).rstrip())
        sections.append("")
    return "\n".join(sections)


def format_generic_peq_csv(session: TuningSession) -> str:
    """Format all active session PEQ bands and total channel gains as CSV."""
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(["Channel", "ChannelID", "TotalGain_dB", "Band", "Type", "Freq_Hz", "Gain_dB", "Q", "Role"])
    for ch in session.channels:
        active_bands = _active_peq_bands(session.peq_bands_by_channel.get(ch.id, []))
        for idx, b in enumerate(active_bands, start=1):
            writer.writerow([
                ch.label,
                ch.id,
                f"{ch.dsp_state.gain_db:+.2f}",
                idx,
                "PK",
                f"{float(b.get('freq_hz', 1000.0)):.1f}",
                f"{float(b.get('gain_db', 0.0)):+.2f}",
                f"{float(b.get('q', 1.0)):.2f}",
                str(b.get("role", "peq")),
            ])
    return buf.getvalue()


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
    """Create a .zip with REW Generic PEQ, MiniDSP PEQ & XO/APF biquads, Helix pack, EqAPO, and Tuning Sheet."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
        for ch in session.channels:
            bands = session.peq_bands_by_channel.get(ch.id, [])
            rew_txt = format_rew_generic_peq_txt(ch, bands, session_name=session.name)
            zf.writestr(f"{ch.id}_PEQ.txt", rew_txt)
            zf.writestr(f"helix_dsp_pc_tool/{ch.id}_REW_PEQ.txt", rew_txt)
            zf.writestr(
                f"minidsp_96k/{ch.id}_peq.txt",
                format_minidsp_biquads_txt(ch, bands, sample_rate=96000),
            )
            zf.writestr(
                f"minidsp_96k/{ch.id}_xo_apf.txt",
                format_minidsp_xo_apf_biquads_txt(
                    ch,
                    apf_recommendations=session.apf_recommendations,
                    sample_rate=96000,
                ),
            )
            zf.writestr(
                f"minidsp_48k/{ch.id}_peq.txt",
                format_minidsp_biquads_txt(ch, bands, sample_rate=48000),
            )
            zf.writestr(
                f"minidsp_48k/{ch.id}_xo_apf.txt",
                format_minidsp_xo_apf_biquads_txt(
                    ch,
                    apf_recommendations=session.apf_recommendations,
                    sample_rate=48000,
                ),
            )
            zf.writestr(f"fletcher/{ch.id}_Fletcher_REW_PEQ.txt", rew_txt)
            zf.writestr(
                f"equalizer_apo/{ch.id}_EQAPO.txt",
                format_equalizer_apo_txt(
                    ch,
                    bands,
                    apf_recommendations=session.apf_recommendations,
                    session_name=session.name,
                ),
            )
        safe_sess = "".join(c if c.isalnum() or c in "-_" else "_" for c in session.name).strip("_") or "utt_tune"
        zf.writestr("helix_dsp_pc_tool/Helix_Manual_Entry_Sheet.txt", format_helix_manual_sheet(session))
        zf.writestr(f"peace/{safe_sess}_Peace.peace", format_peace_equalizer_ini(session))
        zf.writestr(f"goldhorn/{safe_sess}_Goldhorn_Sheet.txt", format_goldhorn_manual_sheet(session))
        zf.writestr("generic_peq.csv", format_generic_peq_csv(session))
        zf.writestr("Full_Car_Tuning_Sheet.txt", format_full_car_tuning_sheet(session))
    return buf.getvalue()
