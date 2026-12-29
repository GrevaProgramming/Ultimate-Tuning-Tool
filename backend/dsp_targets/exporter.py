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


def _effective_channel_hpf(
    channel: ChannelConfig,
    protective_hpf: Optional[dict[str, Any]] = None,
) -> tuple[Optional[float], int, Optional[str], bool]:
    """Return (hpf_hz, slope_db, topology, is_protective); explicit crossover HPF always takes precedence."""
    st = channel.dsp_state
    if st.hpf_hz is not None and float(st.hpf_hz) > 0.0:
        return (float(st.hpf_hz), int(st.hpf_slope_db or 24), st.hpf_type, False)
    if (
        protective_hpf
        and protective_hpf.get("enabled", True)
        and float(protective_hpf.get("freq_hz") or 0.0) > 0.0
    ):
        raw_slope = int(protective_hpf.get("slope_db") or 12)
        if raw_slope <= 6:
            slope = 6
        elif raw_slope <= 12:
            slope = 12
        elif raw_slope <= 18:
            slope = 18
        else:
            slope = 24
        return (
            float(protective_hpf["freq_hz"]),
            slope,
            "Linkwitz-Riley" if slope == 24 else "Butterworth",
            True,
        )
    return (None, 24, None, False)


def _compute_session_pc_preamp(
    session: TuningSession,
    isp_headroom_db: float = 1.5,
) -> tuple[float, float, float]:
    """Return (uniform_extra_trim_db, effective_global_preamp_db, eff_isp) without double-trimming gain_db."""
    eff_isp = max(0.0, float(isp_headroom_db))
    hr = compute_system_headroom_plan(
        session.channels,
        session.peq_bands_by_channel,
        isp_margin_db=eff_isp,
        protective_hpf_by_channel=getattr(session, "protective_hpf_by_channel", None),
    )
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
        return (
            [0.5176380902050415, 0.7071067811865476, 1.9318516525781366]
            if is_bw
            else [0.5, 1.0, 1.0]
        )
    return (
        [0.5097955791041592, 0.6013448869350453, 0.8999762231364156, 2.562915447741506]
        if is_bw
        else [0.541196100146197, 1.3065629648763766, 0.541196100146197, 1.3065629648763766]
    )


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
    protective_hpf: Optional[dict[str, Any]] = None,
) -> str:
    """Format PEQ bands (and optional protective HPF) in standard REW Generic Equalizer .txt syntax."""
    lines = [
        "Filter Settings file",
        "",
        "Room EQ V5.40",
        "Dated: Ultimate Tuning Tool (UTT) Export",
        f"Notes: {session_name + ' - ' if session_name else ''}{channel.label} ({channel.id}) | Channel Gain: {channel.dsp_state.gain_db:+.1f} dB",
        "",
        "Equaliser: Generic",
    ]
    filter_idx = 1
    hp_fc, hp_slope, hp_topo, is_prot = _effective_channel_hpf(channel, protective_hpf)
    if is_prot and hp_fc is not None:
        for q_val in _crossover_section_qs(hp_slope, hp_topo):
            if q_val is None:
                lines.append(f"Filter {filter_idx:>2d}: ON  HP       Fc {hp_fc:>8.1f} Hz")
            else:
                lines.append(
                    f"Filter {filter_idx:>2d}: ON  HPQ      Fc {hp_fc:>8.1f} Hz  Q  {float(q_val):>4.2f}"
                )
            filter_idx += 1

    active_bands = _active_peq_bands(bands, min_abs_gain_db=0.0)
    for b in active_bands:
        freq = float(b.get("freq_hz", 1000.0))
        gain = float(b.get("gain_db", 0.0))
        q_val = float(b.get("q", 1.0))
        lines.append(
            f"Filter {filter_idx:>2d}: ON  PK       Fc {freq:>8.1f} Hz  Gain {gain:>+6.2f} dB  Q {q_val:>5.2f}"
        )
        filter_idx += 1
    if filter_idx == 1:
        lines.append("Filter  1: None")
    lines.append("")
    return "\n".join(lines)


def format_minidsp_biquads_txt(
    channel: ChannelConfig,
    bands: list[dict[str, Any]],
    sample_rate: int = 96000,
    protective_hpf: Optional[dict[str, Any]] = None,
) -> str:
    """Format PEQ bands (and optional protective HPF) as pure paste-ready MiniDSP biquads (zero comments)."""
    sr = 48000 if int(sample_rate) <= 48000 else 96000
    biquads: list[tuple[float, float, float, float, float]] = []
    hp_fc, hp_slope, hp_topo, is_prot = _effective_channel_hpf(channel, protective_hpf)
    if is_prot and hp_fc is not None:
        biquads.extend(
            compute_rbj_crossover_biquads(
                kind="hpf",
                freq_hz=hp_fc,
                slope_db=hp_slope,
                topology=hp_topo,
                sample_rate=float(sr),
            )
        )
    active_bands = _active_peq_bands(bands, min_abs_gain_db=0.0)
    biquads.extend(
        compute_rbj_peaking_biquad(
            freq_hz=float(b.get("freq_hz", 1000.0)),
            gain_db=float(b.get("gain_db", 0.0)),
            q=float(b.get("q", 1.0)),
            sample_rate=float(sr),
        )
        for b in active_bands
    )
    return _format_biquad_blocks(biquads)


def format_minidsp_xo_apf_biquads_txt(
    channel: ChannelConfig,
    apf_recommendations: Optional[list[dict[str, Any]]] = None,
    sample_rate: int = 96000,
    protective_hpf: Optional[dict[str, Any]] = None,
) -> str:
    """Format HPF/LPF crossovers (or protective HPF) and Step 9 APFs as pure paste-ready MiniDSP biquads."""
    sr = 48000 if int(sample_rate) <= 48000 else 96000
    st = channel.dsp_state
    biquads: list[tuple[float, float, float, float, float]] = []
    hp_fc, hp_slope, hp_topo, _is_prot = _effective_channel_hpf(channel, protective_hpf)
    if hp_fc is not None:
        biquads.extend(
            compute_rbj_crossover_biquads(
                kind="hpf",
                freq_hz=hp_fc,
                slope_db=hp_slope,
                topology=hp_topo,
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
        hp_fc, hp_slope, hp_topo, is_prot = _effective_channel_hpf(
            ch, session.protective_hpf_by_channel.get(ch.id)
        )
        hpf = (
            f"{hp_fc:.1f} Hz | {hp_slope} dB/oct | {hp_topo or 'Linkwitz-Riley'}"
            f"{' (Protective HPF)' if is_prot else ''}"
            if hp_fc is not None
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
        lines.append(f"  {'Protective HPF' if is_prot else 'High-Pass (HPF)'} : {hpf}")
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
    protective_hpf: Optional[dict[str, Any]] = None,
) -> str:
    """Format channel gain, crossovers, protective HPF, PEQ, and Step 9 APF filters in Equalizer APO syntax."""
    st = channel.dsp_state
    active_bands = _active_peq_bands(bands)
    eff_isp = max(0.0, float(isp_headroom_db))
    hp_fc, hp_slope, hp_topo, _is_prot = _effective_channel_hpf(channel, protective_hpf)
    if extra_preamp_db is None:
        _pk, net_peak_db, _pk_f = evaluate_channel_electrical_peak(
            active_bands,
            channel_gain_db=float(st.gain_db),
            protective_hpf=protective_hpf if _is_prot else None,
        )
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

    if hp_fc is not None:
        for q_val in _crossover_section_qs(hp_slope, hp_topo):
            if q_val is None:
                lines.append(f"Filter: ON HP Fc {hp_fc:.1f} Hz")
            else:
                lines.append(f"Filter: ON HPQ Fc {hp_fc:.1f} Hz Q {q_val:.4f}")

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

    beneficial_apfs = _beneficial_apfs_for_channel(channel.id, apf_recommendations)
    if beneficial_apfs:
        lines.append(
            "# Note: APF IIR coefficients below are calculated for 48 kHz Windows audio; "
            "set your playback device to 48 kHz (or bypass APF)."
        )
    for apf in beneficial_apfs:
        order = 1 if int(apf.get("order") or 2) == 1 else 2
        freq = float(apf.get("freq_hz", 500.0))
        q_val = apf.get("q")
        b0, b1, b2, neg_a1, neg_a2 = compute_rbj_apf_biquad(
            order=order,
            freq_hz=freq,
            q=float(q_val) if q_val is not None else 0.7071,
            sample_rate=48000.0,
        )
        a1 = 0.0 if abs(neg_a1) < 1e-12 else -neg_a1
        a2 = 0.0 if abs(neg_a2) < 1e-12 else -neg_a2
        if order == 1:
            lines.append(
                f"Filter: ON IIR Order 1 Coefficients {b0:.10f} {b1:.10f} 1.0000000000 {a1:.10f}"
            )
        else:
            lines.append(
                f"Filter: ON IIR Order 2 Coefficients {b0:.10f} {b1:.10f} {b2:.10f} 1.0000000000 {a1:.10f} {a2:.10f}"
            )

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
                protective_hpf=session.protective_hpf_by_channel.get(ch.id),
            ).rstrip()
        )
        sections.append("")
    return "\n".join(sections)


def format_peace_equalizer_ini(
    session: TuningSession,
    isp_headroom_db: float = 1.5,
) -> str:
    """Format solved session PEQ into a Peace Equalizer (.peace) INI preset with per-channel sections."""
    uniform_trim_db, global_preamp_db, eff_isp = _compute_session_pc_preamp(
        session, isp_headroom_db=isp_headroom_db
    )
    lines = [
        f"; Ultimate Tuning Tool (UTT) Peace Equalizer Preset — {session.name}",
        "; Install: Copy into C:\\Program Files\\EqualizerAPO\\config\\ and open from Peace GUI (or click Import).",
        f"; PreAmp includes -{eff_isp:.1f} dB Windows CAudioLimiter/ISP headroom protection (no double-trimming).",
    ]
    unique_gains = {round(float(ch.dsp_state.gain_db), 2) for ch in session.channels}
    if len(unique_gains) > 1:
        trim_notes = ", ".join(
            f"{ch.id}={float(ch.dsp_state.gain_db):+.2f} dB (preamp {float(ch.dsp_state.gain_db) + uniform_trim_db:+.2f} dB)"
            for ch in session.channels
        )
        lines.append(
            f"; NOTE: Peace .peace INI supports only a single global [General] PreAmp={global_preamp_db:.2f} dB. "
            f"Per-channel trims ({trim_notes}) require manual Peace slider adjustment or Equalizer APO export."
        )
    lines.extend([
        "",
        "[General]",
        f"PreAmp={global_preamp_db:.2f}",
        "",
        "[Speakers]",
    ])
    for idx, ch in enumerate(session.channels):
        lines.append(f"Speaker{idx}={_equalizer_apo_channel_name(ch)}")
        lines.append(f"SpeakerLabel{idx}={ch.label}")
    lines.append("")

    for ch_idx, ch in enumerate(session.channels):
        suffix = "" if ch_idx == 0 else str(ch_idx)
        hp_fc, hp_slope, hp_topo, is_prot = _effective_channel_hpf(
            ch, session.protective_hpf_by_channel.get(ch.id)
        )
        peace_filters: list[tuple[float, float, float, int]] = []
        if is_prot and hp_fc is not None:
            for q_val in _crossover_section_qs(hp_slope, hp_topo):
                peace_filters.append((hp_fc, 0.0, float(q_val or 0.7071), 7))
        for b in _active_peq_bands(session.peq_bands_by_channel.get(ch.id, [])):
            peace_filters.append((
                float(b.get("freq_hz", 1000.0)),
                float(b.get("gain_db", 0.0)),
                float(b.get("q", 1.0)),
                0,
            ))

        lines.append(f"; --- {ch.label} ({ch.id} -> Channel: {_equalizer_apo_channel_name(ch)}) ---")
        lines.append(f"[Frequencies{suffix}]")
        for b_idx, (freq, _g, _q, _ft) in enumerate(peace_filters, start=1):
            lines.append(f"Frequency{b_idx}={freq:.1f}")
        lines.append(f"[Gains{suffix}]")
        for b_idx, (_f, gain, _q, _ft) in enumerate(peace_filters, start=1):
            lines.append(f"Gain{b_idx}={gain:.2f}")
        lines.append(f"[Qualities{suffix}]")
        for b_idx, (_f, _g, q_val, _ft) in enumerate(peace_filters, start=1):
            lines.append(f"Quality{b_idx}={q_val:.2f}")
        lines.append(f"[FilterTypes{suffix}]")
        for b_idx, (_f, _g, _q, ftype) in enumerate(peace_filters, start=1):
            lines.append(f"FilterType{b_idx}={ftype}")
        lines.append("")
    return "\n".join(lines)


def format_fletcher_eq_txt(
    session: TuningSession,
    isp_headroom_db: float = 1.5,
) -> str:
    """Format a unified stereo Fletcher preset (.txt) containing Channel: all/L/R blocks and Preamp."""
    eff_isp = max(0.0, float(isp_headroom_db))
    stereo_channels = [
        ch
        for ch in session.channels
        if ch.driver_type.value != "subwoofer" and ch.side.value != "mono"
    ]
    if stereo_channels:
        hr_stereo = compute_system_headroom_plan(
            stereo_channels,
            session.peq_bands_by_channel,
            isp_margin_db=eff_isp,
            protective_hpf_by_channel=getattr(session, "protective_hpf_by_channel", None),
        )
        needed_trim_db = hr_stereo.max_net_peak_db + eff_isp
        uniform_trim_db = -math.ceil(needed_trim_db * 10.0) / 10.0 if needed_trim_db > 0.05 else 0.0
    else:
        uniform_trim_db, _global_preamp_db, eff_isp = _compute_session_pc_preamp(
            session, isp_headroom_db=isp_headroom_db
        )

    left_channels = [ch for ch in stereo_channels if ch.side.value == "left"]
    right_channels = [ch for ch in stereo_channels if ch.side.value == "right"]
    left_preamps = [round(float(ch.dsp_state.gain_db) + uniform_trim_db, 2) for ch in left_channels]
    right_preamps = [round(float(ch.dsp_state.gain_db) + uniform_trim_db, 2) for ch in right_channels]
    all_stereo_preamps = [round(float(ch.dsp_state.gain_db) + uniform_trim_db, 2) for ch in stereo_channels]
    l_preamp = min(left_preamps) if left_preamps else round(uniform_trim_db, 2)
    r_preamp = min(right_preamps) if right_preamps else round(uniform_trim_db, 2)
    global_preamp_db = min(all_stereo_preamps) if all_stereo_preamps else round(uniform_trim_db, 2)
    split_lr_preamp = bool(left_preamps and right_preamps and abs(l_preamp - r_preamp) > 0.005)

    left_filters: list[str] = []
    right_filters: list[str] = []
    has_sub = False

    def _append_channel_filters(dest: list[str], ch: ChannelConfig) -> None:
        hp_fc, hp_slope, hp_topo, is_prot = _effective_channel_hpf(
            ch, session.protective_hpf_by_channel.get(ch.id)
        )
        if is_prot and hp_fc is not None:
            for q_val in _crossover_section_qs(hp_slope, hp_topo):
                idx = len(dest) + 1
                if q_val is None:
                    dest.append(f"Filter {idx}: ON HP Fc {hp_fc:.1f} Hz")
                else:
                    dest.append(f"Filter {idx}: ON HPQ Fc {hp_fc:.1f} Hz Gain 0 dB Q {float(q_val):.4f}")
        for b in _active_peq_bands(session.peq_bands_by_channel.get(ch.id, [])):
            idx = len(dest) + 1
            freq = float(b.get("freq_hz", 1000.0))
            gain = float(b.get("gain_db", 0.0))
            q_val = float(b.get("q", 1.0))
            dest.append(f"Filter {idx}: ON PK Fc {freq:.1f} Hz Gain {gain:.2f} dB Q {q_val:.2f}")

    for ch in session.channels:
        if ch.driver_type.value == "subwoofer" or ch.side.value == "mono":
            has_sub = True
            continue
        if ch.side.value == "left":
            _append_channel_filters(left_filters, ch)
        elif ch.side.value == "right":
            _append_channel_filters(right_filters, ch)

    lines = [
        f"# Ultimate Tuning Tool (UTT) Fletcher Preset — {session.name}",
    ]
    if has_sub:
        lines.append("# Note: Subwoofer channel omitted (Fletcher presets support stereo L/R channels)")
    if split_lr_preamp:
        if left_filters or right_filters or split_lr_preamp:
            lines.append("Channel: L")
            lines.append(f"Preamp: {l_preamp:.2f} dB")
            lines.extend(left_filters)
            lines.append("Channel: R")
            lines.append(f"Preamp: {r_preamp:.2f} dB")
            lines.extend(right_filters)
            lines.append("Channel: all")
    else:
        lines.extend([
            "Channel: all",
            f"Preamp: {global_preamp_db:.2f} dB",
        ])
        if left_filters or right_filters:
            lines.append("Channel: L")
            lines.extend(left_filters)
            lines.append("Channel: R")
            lines.extend(right_filters)
            lines.append("Channel: all")

    lines.append("")
    return "\n".join(lines)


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
        hp_fc, hp_slope, hp_topo, is_prot = _effective_channel_hpf(
            ch, session.protective_hpf_by_channel.get(ch.id)
        )
        active_bands = _active_peq_bands(session.peq_bands_by_channel.get(ch.id, []))
        lines.append(f"[{ch.id}] {ch.label}")
        lines.append(f"  Total Channel Output Gain: {st.gain_db:+.1f} dB")
        if hp_fc is not None:
            hp_label = "Protective HPF" if is_prot else "HPF"
            lines.append(f"  {hp_label}: {hp_fc:.1f} Hz @ {hp_slope} dB/oct {hp_topo or 'Linkwitz-Riley'}")
        if st.lpf_hz is not None and st.lpf_hz > 0:
            lines.append(f"  LPF: {st.lpf_hz:.1f} Hz @ {st.lpf_slope_db or 24} dB/oct {st.lpf_type or 'Linkwitz-Riley'}")
        lines.append("Band\tType\tFreq (Hz)\tGain (dB)\tQ")
        band_idx = 1
        if is_prot and hp_fc is not None:
            for q_val in _crossover_section_qs(hp_slope, hp_topo):
                if q_val is None:
                    lines.append(f"{band_idx}\tHP\t{hp_fc:.1f}\t0.00\t-")
                else:
                    lines.append(f"{band_idx}\tHPQ\t{hp_fc:.1f}\t0.00\t{float(q_val):.2f}")
                band_idx += 1
        if not active_bands and band_idx == 1:
            lines.append("-\tBypass\t0.0\t0.00\t1.00")
        else:
            for b in active_bands:
                lines.append(
                    f"{band_idx}\tPK\t{float(b.get('freq_hz', 1000.0)):.1f}\t"
                    f"{float(b.get('gain_db', 0.0)):+.2f}\t{float(b.get('q', 1.0)):.2f}"
                )
                band_idx += 1
        lines.append("")
    lines.append("=" * 72)
    return "\n".join(lines)


def format_rew_generic_session_txt(session: TuningSession) -> str:
    """Format a combined multi-channel REW Generic PEQ text document for quick inspection/export."""
    sections: list[str] = []
    for ch in session.channels:
        bands = session.peq_bands_by_channel.get(ch.id, [])
        prot = session.protective_hpf_by_channel.get(ch.id)
        sections.append(f"# === {ch.label} ({ch.id}) | Total Channel Output Gain: {ch.dsp_state.gain_db:+.1f} dB ===")
        sections.append(
            format_rew_generic_peq_txt(
                ch, bands, session_name=session.name, protective_hpf=prot
            ).rstrip()
        )
        sections.append("")
    return "\n".join(sections)


def format_generic_peq_csv(session: TuningSession) -> str:
    """Format all active session PEQ bands, protective HPFs, and total channel gains as CSV."""
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(["Channel", "ChannelID", "TotalGain_dB", "Band", "Type", "Freq_Hz", "Gain_dB", "Q", "Role"])
    for ch in session.channels:
        idx = 1
        hp_fc, hp_slope, hp_topo, is_prot = _effective_channel_hpf(
            ch, session.protective_hpf_by_channel.get(ch.id)
        )
        if is_prot and hp_fc is not None:
            for q_val in _crossover_section_qs(hp_slope, hp_topo):
                writer.writerow([
                    ch.label,
                    ch.id,
                    f"{ch.dsp_state.gain_db:+.2f}",
                    idx,
                    "HP" if q_val is None else "HPQ",
                    f"{hp_fc:.1f}",
                    "0.00",
                    "" if q_val is None else f"{float(q_val):.2f}",
                    "protective_hpf",
                ])
                idx += 1
        active_bands = _active_peq_bands(session.peq_bands_by_channel.get(ch.id, []))
        for b in active_bands:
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
            idx += 1
    return buf.getvalue()


def format_full_car_tuning_sheet(session: TuningSession) -> str:
    """Build a human-readable, copyable/printable Full-Car DSP Tuning Sheet."""
    hr = compute_system_headroom_plan(
        session.channels,
        session.peq_bands_by_channel,
        protective_hpf_by_channel=getattr(session, "protective_hpf_by_channel", None),
    )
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
            prot = session.protective_hpf_by_channel.get(ch.id)
            rew_txt = format_rew_generic_peq_txt(ch, bands, session_name=session.name, protective_hpf=prot)
            zf.writestr(f"{ch.id}_PEQ.txt", rew_txt)
            zf.writestr(f"helix_dsp_pc_tool/{ch.id}_REW_PEQ.txt", rew_txt)
            zf.writestr(
                f"minidsp_96k/{ch.id}_peq.txt",
                format_minidsp_biquads_txt(ch, bands, sample_rate=96000, protective_hpf=prot),
            )
            zf.writestr(
                f"minidsp_96k/{ch.id}_xo_apf.txt",
                format_minidsp_xo_apf_biquads_txt(
                    ch,
                    apf_recommendations=session.apf_recommendations,
                    sample_rate=96000,
                    protective_hpf=prot,
                ),
            )
            zf.writestr(
                f"minidsp_48k/{ch.id}_peq.txt",
                format_minidsp_biquads_txt(ch, bands, sample_rate=48000, protective_hpf=prot),
            )
            zf.writestr(
                f"minidsp_48k/{ch.id}_xo_apf.txt",
                format_minidsp_xo_apf_biquads_txt(
                    ch,
                    apf_recommendations=session.apf_recommendations,
                    sample_rate=48000,
                    protective_hpf=prot,
                ),
            )
            zf.writestr(
                f"equalizer_apo/{ch.id}_EQAPO.txt",
                format_equalizer_apo_txt(
                    ch,
                    bands,
                    apf_recommendations=session.apf_recommendations,
                    session_name=session.name,
                    protective_hpf=prot,
                ),
            )
        safe_sess = "".join(c if c.isalnum() or c in "-_" else "_" for c in session.name).strip("_") or "utt_tune"
        zf.writestr("helix_dsp_pc_tool/Helix_Manual_Entry_Sheet.txt", format_helix_manual_sheet(session))
        zf.writestr(f"peace/{safe_sess}_Peace.peace", format_peace_equalizer_ini(session))
        zf.writestr(f"fletcher/{safe_sess}_Fletcher.txt", format_fletcher_eq_txt(session))
        zf.writestr(f"goldhorn/{safe_sess}_Goldhorn_Sheet.txt", format_goldhorn_manual_sheet(session))
        zf.writestr("generic_peq.csv", format_generic_peq_csv(session))
        zf.writestr("Full_Car_Tuning_Sheet.txt", format_full_car_tuning_sheet(session))
    return buf.getvalue()
