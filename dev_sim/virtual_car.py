"""Stateful physics-based virtual car engine with closed-loop complex DSP transfer functions."""

from __future__ import annotations

import math
from typing import Any, Iterable, Optional

import numpy as np
from pydantic import BaseModel, Field

from backend.acoustic.phase import first_order_apf_phase_deg, second_order_apf_phase_deg
from backend.dsp_targets.exporter import compute_rbj_peaking_biquad
from dev_sim.faults import (
    CabinAcousticsSpec,
    CabinNullSpec,
    CabinSpikeSpec,
    DriverPhysicsSpec,
    DspConstraintSpec,
    SimScenarioConfig,
    TraceOverrideSpec,
)

SPEED_OF_SOUND_CM_PER_MS = 34.3
SAMPLE_RATE_HZ = 48000.0
DSP_SAMPLE_RATE_HZ = 96000.0
IR_NUM_SAMPLES = 2048


class VirtualDspState(BaseModel):
    """Virtual DSP channel state applied on all subsequent measurements."""

    hpf_hz: Optional[float] = None
    hpf_slope: str = "LR24"
    lpf_hz: Optional[float] = None
    lpf_slope: str = "LR24"
    delay_ms: float = 0.0
    gain_db: float = 0.0
    inverted: bool = False
    peq_bands: list[dict[str, Any]] = Field(default_factory=list)
    apf_bands: list[dict[str, Any]] = Field(default_factory=list)


def _quantize(val: float, step: Optional[float]) -> float:
    if step is None or step <= 0:
        return val
    return round(val / step) * step


def _default_drivers_for_topology(topology_preset: str) -> list[DriverPhysicsSpec]:
    """Return realistic asymmetric LHD vehicle driver physics matching UTT topology presets."""
    tweeters = [
        DriverPhysicsSpec(
            channel_id="FL_Tweeter",
            driver_type="tweeter",
            side="left",
            distance_cm=86.0,
            sensitivity_db=82.0,
            fs_hz=1100.0,
            natural_lf_hz=1500.0,
            natural_hf_hz=18500.0,
            lf_slope_db_oct=12.0,
            hf_slope_db_oct=6.0,
            thd_fs_knee_hz=1700.0,
        ),
        DriverPhysicsSpec(
            channel_id="FR_Tweeter",
            driver_type="tweeter",
            side="right",
            distance_cm=120.0,
            sensitivity_db=82.2,
            fs_hz=1100.0,
            natural_lf_hz=1500.0,
            natural_hf_hz=18500.0,
            lf_slope_db_oct=12.0,
            hf_slope_db_oct=6.0,
            thd_fs_knee_hz=1700.0,
        ),
    ]
    midranges = [
        DriverPhysicsSpec(
            channel_id="FL_Midrange",
            driver_type="midrange",
            side="left",
            distance_cm=92.0,
            sensitivity_db=82.5,
            fs_hz=160.0,
            natural_lf_hz=190.0,
            natural_hf_hz=6500.0,
            breakup_freq_hz=7200.0,
            breakup_peak_db=4.5,
            thd_fs_knee_hz=220.0,
        ),
        DriverPhysicsSpec(
            channel_id="FR_Midrange",
            driver_type="midrange",
            side="right",
            distance_cm=125.0,
            sensitivity_db=82.6,
            fs_hz=160.0,
            natural_lf_hz=190.0,
            natural_hf_hz=6500.0,
            breakup_freq_hz=7200.0,
            breakup_peak_db=4.5,
            thd_fs_knee_hz=220.0,
        ),
    ]
    midbasses = [
        DriverPhysicsSpec(
            channel_id="FL_Midbass",
            driver_type="midbass",
            side="left",
            distance_cm=104.0,
            sensitivity_db=83.2,
            fs_hz=55.0,
            natural_lf_hz=62.0,
            natural_hf_hz=2800.0,
            breakup_freq_hz=3500.0,
            breakup_peak_db=5.5,
            thd_fs_knee_hz=68.0,
        ),
        DriverPhysicsSpec(
            channel_id="FR_Midbass",
            driver_type="midbass",
            side="right",
            distance_cm=136.0,
            sensitivity_db=83.4,
            fs_hz=55.0,
            natural_lf_hz=62.0,
            natural_hf_hz=2800.0,
            breakup_freq_hz=3500.0,
            breakup_peak_db=5.5,
            thd_fs_knee_hz=68.0,
        ),
    ]
    sub = [
        DriverPhysicsSpec(
            channel_id="Subwoofer",
            driver_type="subwoofer",
            side="center",
            distance_cm=176.0,
            sensitivity_db=85.5,
            fs_hz=26.0,
            natural_lf_hz=25.0,
            natural_hf_hz=175.0,
            thd_fs_knee_hz=28.0,
        ),
    ]

    if topology_preset == "3way_front_sub":
        return tweeters + midranges + midbasses + sub
    if topology_preset == "2way_front":
        return tweeters + midbasses
    # Default: "2way_front_sub"
    return tweeters + midbasses + sub


def _default_cabin() -> CabinAcousticsSpec:
    return CabinAcousticsSpec(
        ambient_noise_floor_db=42.0,
        nulls=[CabinNullSpec(freq_hz=185.0, depth_db=14.0, bandwidth_hz=9.0)],
        reflection_spikes=[CabinSpikeSpec(freq_hz=620.0, gain_db=8.5, bandwidth_hz=18.0)],
    )


def _crossover_tf(freqs: np.ndarray, cutoff_hz: float, slope: str, is_hpf: bool) -> np.ndarray:
    """Return complex voltage transfer function H(jw) for LR/BW highpass or lowpass."""
    fc = max(1.0, float(cutoff_hz))
    s = 1j * (freqs / fc)
    slope_up = (slope or "LR24").upper()

    def _bw1() -> np.ndarray:
        return (s / (s + 1.0)) if is_hpf else (1.0 / (s + 1.0))

    def _bw2(q: float = 1.0 / math.sqrt(2.0)) -> np.ndarray:
        denom = (s * s) + (s / q) + 1.0
        return ((s * s) / denom) if is_hpf else (1.0 / denom)

    if slope_up in ("BW6", "1ST"):
        return _bw1()
    if slope_up == "BW12":
        return _bw2(1.0 / math.sqrt(2.0))
    if slope_up == "LR12":
        return _bw2(0.5)
    if slope_up == "BW18":
        return _bw1() * _bw2(1.0)
    if slope_up == "BW24":
        return _bw2(0.5411961) * _bw2(1.306563)
    if slope_up == "LR48":
        h24 = _bw2(1.0 / math.sqrt(2.0)) ** 2
        return h24 * h24
    # Default LR24: cascade two 2nd-order Butterworth sections
    h2 = _bw2(1.0 / math.sqrt(2.0))
    return h2 * h2


def _biquad_freq_response(
    freqs: np.ndarray,
    coeffs: tuple[float, float, float, float, float],
    sample_rate: float = DSP_SAMPLE_RATE_HZ,
) -> np.ndarray:
    """Evaluate complex transfer H(z) of normalized (b0, b1, b2, -a1, -a2) at freqs (Hz)."""
    b0, b1, b2, neg_a1, neg_a2 = coeffs
    a1 = -neg_a1
    a2 = -neg_a2
    w = 2.0 * math.pi * (freqs / float(sample_rate))
    z1 = np.exp(-1j * w)
    z2 = z1 * z1
    num = b0 + b1 * z1 + b2 * z2
    den = 1.0 + a1 * z1 + a2 * z2
    return num / np.where(np.abs(den) > 1e-12, den, 1e-12)


class VirtualCar:
    """Stateful acoustic car model supporting closed-loop DSP updates and phasor summation."""

    def __init__(self, scenario: Optional[SimScenarioConfig] = None) -> None:
        cfg = scenario or SimScenarioConfig()
        self.topology_preset: str = cfg.topology_preset
        drivers = cfg.drivers or _default_drivers_for_topology(cfg.topology_preset)
        self.drivers: dict[str, DriverPhysicsSpec] = {d.channel_id: d.model_copy(deep=True) for d in drivers}
        self.cabin: CabinAcousticsSpec = cfg.cabin.model_copy(deep=True)
        if not cfg.drivers and not cfg.cabin.nulls and not cfg.cabin.reflection_spikes:
            # Keep empty only if scenario explicitly provided a cabin override
            if "cabin" not in cfg.model_fields_set:
                self.cabin = _default_cabin()
        self.dsp_constraints: DspConstraintSpec = cfg.dsp_constraints.model_copy(deep=True)
        self.dsp: dict[str, VirtualDspState] = {cid: VirtualDspState() for cid in self.drivers}
        self.excluded_channels: set[str] = set()

    def reset_from_scenario(self, scenario: SimScenarioConfig) -> None:
        self.__init__(scenario)

    def max_distance_cm(self) -> float:
        if not self.drivers:
            return 175.0
        return max(d.distance_cm for d in self.drivers.values())

    def sync_channel_dsp(
        self,
        channel_id: str,
        *,
        hpf_hz: Optional[float] = None,
        hpf_slope: str = "LR24",
        lpf_hz: Optional[float] = None,
        lpf_slope: str = "LR24",
        delay_ms: float = 0.0,
        gain_db: float = 0.0,
        inverted: bool = False,
        peq_bands: Optional[list[dict[str, Any]]] = None,
        apf_bands: Optional[list[dict[str, Any]]] = None,
    ) -> VirtualDspState:
        """Apply UTT DSP settings to a virtual channel, enforcing optional hardware step quantization."""
        q_freq = self.dsp_constraints.freq_step_hz
        q_delay = self.dsp_constraints.delay_step_ms
        q_gain = self.dsp_constraints.gain_step_db

        quant_peq: list[dict[str, Any]] = []
        for band in peq_bands or []:
            if band.get("enabled", True) is False:
                continue
            b = dict(band)
            b["freq_hz"] = round(_quantize(float(b.get("freq_hz", 1000.0)), q_freq), 2)
            b["gain_db"] = round(_quantize(float(b.get("gain_db", 0.0)), q_gain), 3)
            quant_peq.append(b)

        quant_apf: list[dict[str, Any]] = []
        for apf in apf_bands or []:
            a = dict(apf)
            a["freq_hz"] = round(_quantize(float(a.get("freq_hz", 250.0)), q_freq), 2)
            quant_apf.append(a)

        st = VirtualDspState(
            hpf_hz=_quantize(float(hpf_hz), q_freq) if hpf_hz is not None else None,
            hpf_slope=hpf_slope or "LR24",
            lpf_hz=_quantize(float(lpf_hz), q_freq) if lpf_hz is not None else None,
            lpf_slope=lpf_slope or "LR24",
            delay_ms=max(0.0, _quantize(float(delay_ms), q_delay)),
            gain_db=_quantize(float(gain_db), q_gain),
            inverted=bool(inverted),
            peq_bands=quant_peq,
            apf_bands=quant_apf,
        )
        self.dsp[channel_id] = st
        return st

    def sync_from_session_channels(
        self,
        channels: Iterable[Any],
        peq_bands_by_channel: Optional[dict[str, list[dict[str, Any]]]] = None,
        apf_recommendations: Optional[list[dict[str, Any]]] = None,
    ) -> dict[str, VirtualDspState]:
        """Sync every channel's DSP state from UTT TuningSession (models or dicts)."""
        synced: dict[str, VirtualDspState] = {}
        peq_map = peq_bands_by_channel or {}
        apf_list = apf_recommendations or []

        def _slope_str(ftype: Optional[str], slope_db: Optional[int], fallback: str = "LR24") -> str:
            if not ftype and not slope_db:
                return fallback
            prefix = "BW" if (ftype or "").lower().startswith("butter") else "LR"
            order_db = int(slope_db or 24)
            return f"{prefix}{order_db}"

        for ch in channels:
            cid = ch["id"] if isinstance(ch, dict) else ch.id
            if cid not in self.drivers:
                continue
            ds = ch.get("dsp_state", {}) if isinstance(ch, dict) else ch.dsp_state
            get = (lambda k, d=None: ds.get(k, d)) if isinstance(ds, dict) else (lambda k, d=None: getattr(ds, k, d))
            peq_src = peq_map.get(cid) if cid in peq_map else (get("peq_bands", []) or [])
            peq = [(b if isinstance(b, dict) else b.model_dump()) for b in peq_src]
            apf_src = [a for a in apf_list if a.get("target_channel_id") == cid] or (get("apf_bands", []) or [])
            apf = [(a if isinstance(a, dict) else a.model_dump()) for a in apf_src]
            hpf_slope = get("hpf_slope") or _slope_str(get("hpf_type"), get("hpf_slope_db"), "LR24")
            lpf_slope = get("lpf_slope") or _slope_str(get("lpf_type"), get("lpf_slope_db"), "LR24")
            synced[cid] = self.sync_channel_dsp(
                cid,
                hpf_hz=get("hpf_hz"),
                hpf_slope=hpf_slope,
                lpf_hz=get("lpf_hz"),
                lpf_slope=lpf_slope,
                delay_ms=float(get("delay_ms", 0.0) or 0.0),
                gain_db=float(get("gain_db", 0.0) or 0.0),
                inverted=bool(get("inverted", False)),
                peq_bands=peq,
                apf_bands=apf,
            )
        return synced

    def _raw_driver_complex(self, driver: DriverPhysicsSpec, freqs: np.ndarray) -> np.ndarray:
        """Compute physical acoustic complex response H_acoustic(f) (before DSP & flight delay)."""
        lf_ratio = np.maximum(1.0, driver.natural_lf_hz / np.maximum(freqs, 10.0))
        hf_ratio = np.maximum(1.0, freqs / max(driver.natural_hf_hz, 20.0))
        lf_db = -driver.lf_slope_db_oct * np.log2(lf_ratio)
        hf_db = -driver.hf_slope_db_oct * np.log2(hf_ratio)

        breakup_db = np.zeros_like(freqs)
        if driver.breakup_freq_hz and driver.breakup_freq_hz > 20.0:
            bw = max(10.0, driver.breakup_freq_hz / max(driver.breakup_q, 0.5))
            breakup_db = driver.breakup_peak_db * np.exp(-0.5 * ((freqs - driver.breakup_freq_hz) / bw) ** 2)

        cabin_db = np.zeros_like(freqs)
        non_min_phase_deg = np.zeros_like(freqs)

        for null in self.cabin.nulls:
            if null.channel_ids and driver.channel_id not in null.channel_ids:
                continue
            dip_shape = np.exp(-0.5 * ((freqs - null.freq_hz) / max(null.bandwidth_hz, 2.0)) ** 2)
            cabin_db += -abs(null.depth_db) * dip_shape
            # Non-minimum-phase phase anomaly around cancellation null (sharp ~170 deg jump for deep >=16 dB nulls)
            phase_jump_deg = -170.0 if abs(null.depth_db) >= 16.0 else -45.0
            non_min_phase_deg += phase_jump_deg * dip_shape

        for spike in self.cabin.reflection_spikes:
            if spike.channel_ids and driver.channel_id not in spike.channel_ids:
                continue
            cabin_db += spike.gain_db * np.exp(-0.5 * ((freqs - spike.freq_hz) / max(spike.bandwidth_hz, 2.0)) ** 2)

        if driver.channel_id in self.cabin.hf_reflection_bump_channels:
            cabin_db += 5.5 * np.exp(-0.5 * ((freqs - 4500.0) / 280.0) ** 2)

        if driver.driver_type == "subwoofer" and self.cabin.sub_cabin_mode_hz:
            m_hz = float(self.cabin.sub_cabin_mode_hz)
            m_bw = max(3.5, m_hz * 0.10)
            cabin_db += float(self.cabin.sub_cabin_mode_gain_db) * np.exp(-0.5 * ((freqs - m_hz) / m_bw) ** 2)
            notch_hz = min(115.0, m_hz * 1.65)
            cabin_db += -15.5 * np.exp(-0.5 * ((freqs - notch_hz) / 4.0) ** 2)

        if driver.channel_id in self.cabin.apf_phase_chaos_channels:
            # Multi-wrap non-minimum-phase cabin reflections that 1st/2nd-order APFs cannot improve
            logf = np.log2(np.maximum(freqs, 20.0) / 100.0)
            non_min_phase_deg += 155.0 * np.sin(3.4 * logf) + 115.0 * np.cos(8.7 * logf)
        elif self.cabin.apf_fixable_shift_channel == driver.channel_id:
            # Clean 2nd-order L/R all-pass asymmetry (fixable by Step 9 APF optimizer)
            non_min_phase_deg += second_order_apf_phase_deg(freqs, self.cabin.apf_fixable_shift_fc_hz, 0.9)

        total_db = driver.sensitivity_db + lf_db + hf_db + breakup_db + cabin_db
        mag = np.power(10.0, total_db / 20.0)

        # Minimum-phase approximation from natural slopes + localized non-min-phase null/APF effects
        nat_lp = _crossover_tf(freqs, driver.natural_hf_hz, "BW12", is_hpf=False)
        nat_hp = _crossover_tf(freqs, driver.natural_lf_hz, "BW12", is_hpf=True)
        nat_phase = np.exp(1j * (np.angle(nat_lp * nat_hp) + np.deg2rad(non_min_phase_deg)))
        pol = -1.0 if driver.polarity_inverted else 1.0
        h_out = pol * mag * nat_phase

        # Windshield/dash comb filtering above ~1.1 kHz
        comb_ms = self.cabin.comb_filter_delay_ms
        if comb_ms and comb_ms > 0.0 and driver.driver_type in ("tweeter", "midrange"):
            if not self.cabin.comb_filter_channels or driver.channel_id in self.cabin.comb_filter_channels:
                w_hf = 1.0 / (1.0 + np.power(1100.0 / np.maximum(freqs, 20.0), 4))
                h_comb = 1.0 + 0.50 * np.exp(-1j * 2.0 * math.pi * freqs * (comb_ms / 1000.0))
                h_out = h_out * ((1.0 - w_hf) + w_hf * h_comb)

        return h_out

    def _dsp_complex(
        self,
        channel_id: str,
        freqs: np.ndarray,
        *,
        include_delay: bool = True,
        hpf_override_hz: Optional[float] = None,
    ) -> np.ndarray:
        """Compute full complex DSP transfer function H_dsp(f) for channel_id."""
        st = self.dsp.get(channel_id, VirtualDspState())
        h = np.ones_like(freqs, dtype=np.complex128)

        hpf = hpf_override_hz if hpf_override_hz is not None else st.hpf_hz
        if hpf and hpf > 0.0:
            h *= _crossover_tf(freqs, hpf, st.hpf_slope, is_hpf=True)
        if st.lpf_hz and st.lpf_hz > 0.0:
            h *= _crossover_tf(freqs, st.lpf_hz, st.lpf_slope, is_hpf=False)

        for band in st.peq_bands:
            fc = float(band.get("freq_hz", 1000.0))
            gain = float(band.get("gain_db", 0.0))
            q = float(band.get("q", 1.0))
            coeffs = compute_rbj_peaking_biquad(fc, gain, q, sample_rate=DSP_SAMPLE_RATE_HZ)
            h *= _biquad_freq_response(freqs, coeffs, sample_rate=DSP_SAMPLE_RATE_HZ)

        for apf in st.apf_bands:
            fc = float(apf.get("freq_hz", 250.0))
            order = int(apf.get("order", 1))
            if order >= 2:
                phi = second_order_apf_phase_deg(freqs, fc, float(apf.get("q", 0.71) or 0.71))
            else:
                phi = first_order_apf_phase_deg(freqs, fc)
            h *= np.exp(1j * np.deg2rad(phi))

        h *= 10.0 ** (st.gain_db / 20.0)
        if st.inverted:
            h *= -1.0

        if include_delay and abs(st.delay_ms) > 1e-6:
            h *= np.exp(-1j * 2.0 * math.pi * freqs * (st.delay_ms / 1000.0))

        return h

    def channel_complex_response(
        self,
        channel_id: str,
        freqs: np.ndarray,
        *,
        include_physical_delay: bool = True,
        hpf_override_hz: Optional[float] = None,
        relative_ref_ms: float = 0.0,
    ) -> np.ndarray:
        """Full electro-acoustic complex response at listening position."""
        driver = self.drivers[channel_id]
        h_raw = self._raw_driver_complex(driver, freqs)
        h_dsp = self._dsp_complex(channel_id, freqs, include_delay=True, hpf_override_hz=hpf_override_hz)
        h = h_raw * h_dsp
        if include_physical_delay:
            phys_ms = driver.distance_cm / SPEED_OF_SOUND_CM_PER_MS
            net_phys_s = (phys_ms - relative_ref_ms) / 1000.0
            h *= np.exp(-1j * 2.0 * math.pi * freqs * net_phys_s)
        return h

    def measure_sweep(
        self,
        channel_id: str,
        *,
        start_freq_hz: float = 20.0,
        ppo: int = 96,
        point_count: int = 960,
        level_dbfs: float = -25.0,
        stage: str = "raw_baseline",
        use_acoustic_timing_ref: bool = False,
        overrides: Optional[list[TraceOverrideSpec]] = None,
    ) -> dict[str, Any]:
        """Generate closed-loop FR, phase, IR, and distortion for a single driver sweep."""
        driver = self.drivers[channel_id]
        ovs = overrides or []

        # Mismatched frequency grid override tests resampling resilience
        if any(ov.mismatch_grid for ov in ovs):
            start_freq_hz = 25.0
            ppo = 48
            point_count = 480

        idx = np.arange(point_count, dtype=np.float64)
        freqs = start_freq_hz * np.power(2.0, idx / float(ppo))

        # Physical flight delay + DSP delay relative to farthest driver (so peak lands cleanly ~3..10 ms)
        phys_ms = driver.distance_cm / SPEED_OF_SOUND_CM_PER_MS
        dsp_delay_ms = self.dsp.get(channel_id, VirtualDspState()).delay_ms
        total_arrival_ms = phys_ms + dsp_delay_ms
        # Reference baseline so acoustic timing ref places aligned drivers near 3.2 ms
        ref_baseline_ms = (self.max_distance_cm() / SPEED_OF_SOUND_CM_PER_MS) - 3.2
        if any(ov.wrong_timing_ref for ov in ovs):
            # Timing ref muted -> massive random arrival shift
            ref_baseline_ms -= 18.0
        peak_time_ms = max(0.8, min(36.0, total_arrival_ms - ref_baseline_ms))

        # Complex electro-acoustic response (with timing-ref relative delay for phase consistency)
        h = self.channel_complex_response(
            channel_id,
            freqs,
            include_physical_delay=True,
            relative_ref_ms=ref_baseline_ms if use_acoustic_timing_ref else phys_ms + dsp_delay_ms,
        )
        mags = 20.0 * np.log10(np.maximum(np.abs(h), 1e-12))

        # Apply cabin ambient noise floor elevation in power domain when ambient noise is high
        noise_db = self.cabin.ambient_noise_floor_db
        for ov in ovs:
            if ov.noise_floor_override_db is not None:
                noise_db = ov.noise_floor_override_db
        if noise_db >= 55.0:
            # Acoustic energy sum with loud cabin noise pulls low-SPL bands up toward noise floor
            mags = 10.0 * np.log10(np.power(10.0, mags / 10.0) + np.power(10.0, noise_db / 10.0))

        # Dead silent ("forgot to unmute")
        if any(ov.dead_silent for ov in ovs):
            mags = np.full_like(freqs, float(noise_db) - 5.0)

        # Invert polarity fault
        if any(ov.invert_polarity for ov in ovs):
            h = -h

        phase_deg = ((np.rad2deg(np.angle(h)) + 180.0) % 360.0) - 180.0

        # Synthesize impulse response centered at peak_time_ms
        peak_sample = int(round((peak_time_ms / 1000.0) * SAMPLE_RATE_HZ))
        peak_sample = max(48, min(IR_NUM_SAMPLES - 96, peak_sample))
        t_rel = np.arange(IR_NUM_SAMPLES, dtype=np.float64) - peak_sample
        pol_sign = -1.0 if ((driver.polarity_inverted ^ self.dsp.get(channel_id, VirtualDspState()).inverted) ^ any(ov.invert_polarity for ov in ovs)) else 1.0

        blurred = channel_id in self.cabin.blurred_impulse_channels or any(ov.blur_impulse for ov in ovs)
        double_peak = channel_id in self.cabin.double_peak_impulse_channels or any(ov.double_peak_impulse for ov in ovs)
        louder_reflection = channel_id in self.cabin.louder_early_reflection_channels

        if any(ov.dead_silent for ov in ovs):
            impulse = np.zeros(IR_NUM_SAMPLES, dtype=np.float64)
        elif blurred:
            impulse = pol_sign * np.where(
                t_rel >= 0,
                32.0 * np.exp(-t_rel / 320.0) * np.cos(t_rel * 0.25),
                0.2 * np.sin(t_rel),
            )
        else:
            impulse = pol_sign * np.where(
                t_rel >= 0,
                95.0 * np.exp(-t_rel / 14.0) * np.cos(t_rel * 0.45),
                0.04 * np.sin(t_rel),
            )
            if double_peak or louder_reflection:
                sec_offset = int(round(0.0012 * SAMPLE_RATE_HZ))
                sec_amp = 95.0 * (10.0 ** (3.0 / 20.0)) if louder_reflection else 76.0
                t_sec = np.arange(IR_NUM_SAMPLES, dtype=np.float64) - (peak_sample + sec_offset)
                impulse += pol_sign * np.where(
                    t_sec >= 0,
                    sec_amp * np.exp(-t_sec / 14.0) * np.cos(t_sec * 0.45),
                    0.0,
                )

        # SPL-dependent THD curve (rising sharply below Fs as drive level_dbfs increases)
        drive_scale = 10.0 ** ((float(level_dbfs) - (-20.0)) / 18.0)
        knee_hz = driver.thd_fs_knee_hz or (driver.fs_hz * 1.15)
        dist_rows: list[list[float]] = []
        custom_thd: Optional[list[float]] = None
        for ov in ovs:
            if ov.custom_thd_percent is not None:
                custom_thd = ov.custom_thd_percent

        for k in range(0, 120):
            f = 20.0 * (2.0 ** (k / 12.0))
            if f > 20000.0:
                break
            if custom_thd is not None and k < len(custom_thd):
                thd = float(custom_thd[k])
            else:
                thd = driver.thd_floor_pct + (driver.thd_knee_mult * drive_scale / (1.0 + (f / max(knee_hz, 12.0)) ** 4))
            h2 = thd * 0.65
            h3 = thd * 0.45
            fund_at_f = float(np.interp(f, freqs, mags))
            dist_rows.append([round(f, 2), round(fund_at_f, 2), round(thd, 3), 0.2, round(thd + 0.2, 3), round(h2, 3), round(h3, 3)])

        # Custom trace overrides
        for ov in ovs:
            if ov.custom_frequencies_hz is not None and ov.custom_magnitude_db is not None:
                freqs = np.asarray(ov.custom_frequencies_hz, dtype=np.float64)
                mags = np.asarray(ov.custom_magnitude_db, dtype=np.float64)
                if ov.custom_phase_deg is not None:
                    phase_deg = np.asarray(ov.custom_phase_deg, dtype=np.float64)
                else:
                    phase_deg = np.zeros_like(freqs)
                start_freq_hz = float(freqs[0]) if len(freqs) else start_freq_hz
            elif ov.custom_magnitude_db is not None:
                arr = np.asarray(ov.custom_magnitude_db, dtype=np.float64)
                if len(arr) == len(mags):
                    mags = arr
            if ov.custom_impulse_samples is not None:
                impulse = np.asarray(ov.custom_impulse_samples, dtype=np.float64)
            if ov.inject_nan and len(mags) > 10:
                mags = mags.copy()
                mags[5] = float("nan")
                mags[10] = float("nan")
            if ov.inject_inf and len(mags) > 12:
                mags = mags.copy()
                mags[12] = float("inf")
            if ov.bumped_mic_spike and len(mags) > 80:
                mags = mags.copy()
                sp_idx = min(len(mags) - 5, max(40, len(mags) // 2))
                mags[sp_idx : sp_idx + 2] += 30.0
            if ov.truncated_axis and len(mags) > 10:
                freqs = freqs[:10]
                mags = mags[:10]
                phase_deg = phase_deg[:10]

        clipped = any(ov.clip_nearfield for ov in ovs)
        headroom_db = 0.0 if clipped else 6.5

        return {
            "start_freq_hz": float(start_freq_hz),
            "ppo": int(ppo),
            "frequencies_hz": freqs.tolist(),
            "magnitude_db": mags.tolist(),
            "phase_deg": phase_deg.tolist(),
            "impulse_samples": impulse.tolist(),
            "peak_time_ms": round(peak_time_ms, 3),
            "distortion_rows": dist_rows,
            "metadata": {
                "clipped": clipped,
                "headroom_db": headroom_db,
                "stage": stage,
                "channel_id": channel_id,
            },
        }

    def measure_combined_sweep(
        self,
        channel_ids: list[str],
        *,
        start_freq_hz: float = 20.0,
        ppo: int = 96,
        point_count: int = 960,
        level_dbfs: float = -18.0,
        stage: str = "sub_align",
    ) -> dict[str, Any]:
        """Compute closed-loop complex phasor sum across a subset of active channels (e.g. Sub + Midbass)."""
        idx = np.arange(point_count, dtype=np.float64)
        freqs = start_freq_hz * np.power(2.0, idx / float(ppo))
        ref_baseline_ms = (self.max_distance_cm() / SPEED_OF_SOUND_CM_PER_MS) - 3.2
        h_sum = np.zeros_like(freqs, dtype=np.complex128)
        valid_ids = [cid for cid in channel_ids if cid in self.drivers and cid not in self.excluded_channels]
        for cid in valid_ids:
            h_sum += self.channel_complex_response(
                cid,
                freqs,
                include_physical_delay=True,
                relative_ref_ms=ref_baseline_ms,
            )
        mags = 20.0 * np.log10(np.maximum(np.abs(h_sum), 1e-12))
        noise_db = self.cabin.ambient_noise_floor_db
        if noise_db >= 55.0:
            mags = 10.0 * np.log10(np.power(10.0, mags / 10.0) + np.power(10.0, noise_db / 10.0))
        phase_deg = ((np.rad2deg(np.angle(h_sum)) + 180.0) % 360.0) - 180.0

        peak_ms = 5.5
        peak_sample = int(round((peak_ms / 1000.0) * SAMPLE_RATE_HZ))
        peak_sample = max(48, min(IR_NUM_SAMPLES - 96, peak_sample))
        t_rel = np.arange(IR_NUM_SAMPLES, dtype=np.float64) - peak_sample
        impulse = np.where(
            t_rel >= 0,
            90.0 * np.exp(-t_rel / 16.0) * np.cos(t_rel * 0.42),
            0.04 * np.sin(t_rel),
        )
        return {
            "start_freq_hz": float(start_freq_hz),
            "ppo": int(ppo),
            "frequencies_hz": freqs.tolist(),
            "magnitude_db": mags.tolist(),
            "phase_deg": phase_deg.tolist(),
            "impulse_samples": impulse.tolist(),
            "peak_time_ms": peak_ms,
            "distortion_rows": [],
            "metadata": {
                "clipped": False,
                "headroom_db": 6.5,
                "stage": stage,
                "channel_id": "+".join(valid_ids),
            },
        }

    def measure_rta_spectrum(
        self,
        label: str,
        *,
        active_channel_id: Optional[str] = None,
        highpass_hz: Optional[float] = None,
        overrides: Optional[list[TraceOverrideSpec]] = None,
    ) -> dict[str, Any]:
        """Compute current RTA/MMM magnitude response using live closed-loop DSP state."""
        start_freq_hz = 20.0
        ppo = 96
        point_count = 960
        idx = np.arange(point_count, dtype=np.float64)
        freqs = start_freq_hz * np.power(2.0, idx / float(ppo))
        ovs = overrides or []

        label_low = label.lower()
        noise_db = self.cabin.ambient_noise_floor_db
        for ov in ovs:
            if ov.noise_floor_override_db is not None:
                noise_db = ov.noise_floor_override_db

        if "ambient" in label_low:
            # Ambient cabin pink-weighted noise floor
            mags = noise_db - 2.0 * np.log2(np.maximum(freqs, 20.0) / 100.0)
        elif "full_system" in label_low or active_channel_id == "full_system":
            # Complex phasor sum across all active (non-excluded) channels
            ref_baseline_ms = (self.max_distance_cm() / SPEED_OF_SOUND_CM_PER_MS) - 3.2
            h_sum = np.zeros_like(freqs, dtype=np.complex128)
            for cid in self.drivers:
                if cid in self.excluded_channels:
                    continue
                h_sum += self.channel_complex_response(
                    cid,
                    freqs,
                    include_physical_delay=True,
                    relative_ref_ms=ref_baseline_ms,
                )
            mags = 20.0 * np.log10(np.maximum(np.abs(h_sum), 1e-12))
            if noise_db >= 55.0:
                mags = 10.0 * np.log10(np.power(10.0, mags / 10.0) + np.power(10.0, noise_db / 10.0))
        else:
            cid = active_channel_id or self._infer_channel_from_label(label)
            if cid is None or cid not in self.drivers:
                # Fallback flat trace
                mags = np.full_like(freqs, 78.0)
            else:
                res = self.measure_sweep(
                    cid,
                    start_freq_hz=start_freq_hz,
                    ppo=ppo,
                    point_count=point_count,
                    stage="mmm",
                    use_acoustic_timing_ref=True,
                    overrides=ovs,
                )
                return res

        return {
            "start_freq_hz": start_freq_hz,
            "ppo": ppo,
            "frequencies_hz": freqs.tolist(),
            "magnitude_db": mags.tolist(),
        }

    def _infer_channel_from_label(self, label: str) -> Optional[str]:
        """Match UTT trace label prefix like 'FL_Tweeter_MMM_Pass1' or exact channel ID."""
        low = label.lower()
        # Sort longest ids first so 'fl_mid' matches before 'fl' etc.
        for cid in sorted(self.drivers.keys(), key=len, reverse=True):
            if cid.lower() in low:
                return cid
        # Fallback match by descriptive side + driver type tokens used by SessionStore.format_trace_label
        for cid, drv in self.drivers.items():
            side_tok = drv.side.lower()
            type_tok = drv.driver_type.lower()
            if (side_tok == "center" or side_tok in low or cid[:2].lower() in low) and type_tok in low:
                return cid
        return next(iter(self.drivers.keys()), None)
