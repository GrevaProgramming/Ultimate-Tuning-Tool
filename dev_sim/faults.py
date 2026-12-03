"""Adversarial fault injection models and trace/protocol overrides for dev_sim."""

from __future__ import annotations

from typing import Any, Literal, Optional

from pydantic import BaseModel, Field


class CabinNullSpec(BaseModel):
    """Narrow non-minimum-phase cabin cancellation null."""

    freq_hz: float
    depth_db: float = 14.0
    bandwidth_hz: float = 9.0
    channel_ids: list[str] = Field(default_factory=list)


class CabinSpikeSpec(BaseModel):
    """Narrow cabin reflection resonance spike."""

    freq_hz: float
    gain_db: float = 8.5
    bandwidth_hz: float = 18.0
    channel_ids: list[str] = Field(default_factory=list)


class DriverPhysicsSpec(BaseModel):
    """Physical parameters for a single virtual car audio driver."""

    channel_id: str
    driver_type: str  # tweeter | midrange | midbass | subwoofer | full_range
    side: str = "left"  # left | right | center
    distance_cm: float = 100.0
    sensitivity_db: float = 82.0
    fs_hz: float = 60.0
    natural_lf_hz: float = 65.0
    natural_hf_hz: float = 3500.0
    lf_slope_db_oct: float = 12.0
    hf_slope_db_oct: float = 12.0
    breakup_freq_hz: Optional[float] = None
    breakup_peak_db: float = 5.0
    breakup_q: float = 6.0
    polarity_inverted: bool = False
    thd_floor_pct: float = 0.25
    thd_fs_knee_hz: Optional[float] = None
    thd_knee_mult: float = 12.0


class CabinAcousticsSpec(BaseModel):
    """Cabin acoustic environment shared across all drivers."""

    ambient_noise_floor_db: float = 42.0
    nulls: list[CabinNullSpec] = Field(default_factory=list)
    reflection_spikes: list[CabinSpikeSpec] = Field(default_factory=list)
    blurred_impulse_channels: list[str] = Field(default_factory=list)
    double_peak_impulse_channels: list[str] = Field(default_factory=list)
    louder_early_reflection_channels: list[str] = Field(default_factory=list)
    hf_reflection_bump_channels: list[str] = Field(default_factory=list)
    apf_phase_chaos_channels: list[str] = Field(default_factory=list)
    comb_filter_delay_ms: Optional[float] = None
    comb_filter_channels: list[str] = Field(default_factory=list)
    sub_cabin_mode_hz: Optional[float] = None
    sub_cabin_mode_gain_db: float = 11.5
    apf_fixable_shift_channel: Optional[str] = None
    apf_fixable_shift_fc_hz: float = 850.0
    apf_collateral_risk_channels: list[str] = Field(default_factory=list)


class DspConstraintSpec(BaseModel):
    """Optional DSP hardware quantization constraints (step limits)."""

    freq_step_hz: Optional[float] = None
    delay_step_ms: Optional[float] = None
    gain_step_db: Optional[float] = None


class TraceOverrideSpec(BaseModel):
    """Arbitrary override injected onto a specific channel/stage measurement."""

    channel_id: str
    stage: Optional[str] = None  # e.g. raw_baseline, nearfield_distortion, mmm_eq, post_eq_phase, etc.
    pass_number: Optional[int] = None  # None applies to every pass
    custom_frequencies_hz: Optional[list[float]] = None
    custom_magnitude_db: Optional[list[float]] = None
    custom_phase_deg: Optional[list[float]] = None
    custom_impulse_samples: Optional[list[float]] = None
    custom_thd_percent: Optional[list[float]] = None
    inject_nan: bool = False
    inject_inf: bool = False
    mismatch_grid: bool = False
    dead_silent: bool = False
    invert_polarity: bool = False
    clip_nearfield: bool = False
    blur_impulse: bool = False
    double_peak_impulse: bool = False
    wrong_timing_ref: bool = False
    bumped_mic_spike: bool = False
    truncated_axis: bool = False
    noise_floor_override_db: Optional[float] = None


class ProtocolFaultSpec(BaseModel):
    """Faults injected inside the simulated REW REST bridge."""

    pro_licensed: bool = False
    startup_503_count: int = 0
    startup_connect_refused_count: int = 0
    http_500_endpoints: dict[str, int] = Field(default_factory=dict)  # substr -> remaining count (-1 sticky)
    http_403_endpoints: dict[str, int] = Field(default_factory=dict)
    timeout_endpoints: dict[str, int] = Field(default_factory=dict)
    disconnect_endpoints: dict[str, int] = Field(default_factory=dict)
    malformed_base64_endpoints: dict[str, int] = Field(default_factory=dict)
    missing_distortion_columns: bool = False
    missing_cal_file_error: bool = False
    max_measurements_limit: Optional[int] = None
    rew_already_has_cal: bool = False


class HumanChaosSpec(BaseModel):
    """Scripted human/workflow mistakes simulated by the runner."""

    inches_entered_in_cm_field: bool = False
    skip_step0_gain_staging: bool = False
    skip_starter_hpf: bool = False
    skip_step3_nearfield: bool = False
    double_click_solve_ta: bool = False
    double_click_solve_phase: bool = False
    double_click_solve_eq: bool = False
    contradictory_ear_check: Optional[Literal["left", "right"]] = None
    overlapping_peq_boost_test: bool = False
    wrong_speaker_mute_test: bool = False
    step4_mic_level_check: bool = False
    step7_multi_avg_count: int = 1
    sub_align_mode: Optional[Literal["max_summation", "inverted_null"]] = None
    sub_align_xo_override_hz: Optional[float] = None
    cal_fuzz_mode: Optional[
        Literal[
            "valid_90deg",
            "comma_delimited",
            "corrupt_sens",
            "out_of_range",
            "malformed",
            "double_cal_rew",
        ]
    ] = None
    rew_handshake_chaos: bool = False
    exclude_channels: list[str] = Field(default_factory=list)


class SimScenarioConfig(BaseModel):
    """Complete declarative scenario definition for dev_sim."""

    name: str = "custom_scenario"
    description: str = ""
    fuzz_seed: Optional[int] = None
    fuzz_index: Optional[int] = None
    topology_preset: str = "3way_front_sub"
    dsp_mode: str = "manual"
    target_curve_id: str = "audiofrog_wehmeyer"
    skip_cal_file: bool = False
    drivers: list[DriverPhysicsSpec] = Field(default_factory=list)
    cabin: CabinAcousticsSpec = Field(default_factory=CabinAcousticsSpec)
    dsp_constraints: DspConstraintSpec = Field(default_factory=DspConstraintSpec)
    trace_overrides: list[TraceOverrideSpec] = Field(default_factory=list)
    protocol_faults: ProtocolFaultSpec = Field(default_factory=ProtocolFaultSpec)
    human_chaos: HumanChaosSpec = Field(default_factory=HumanChaosSpec)
    expected: dict[str, Any] = Field(default_factory=dict)


class FaultInjector:
    """Mutable runtime fault state used by SimRewState during simulated captures."""

    def __init__(
        self,
        protocol: Optional[ProtocolFaultSpec] = None,
        trace_overrides: Optional[list[TraceOverrideSpec]] = None,
    ) -> None:
        self.protocol: ProtocolFaultSpec = (protocol or ProtocolFaultSpec()).model_copy(deep=True)
        self.trace_overrides: list[TraceOverrideSpec] = [
            o.model_copy(deep=True) for o in (trace_overrides or [])
        ]
        self.fault_log: list[dict[str, Any]] = []

    def reset(
        self,
        protocol: Optional[ProtocolFaultSpec] = None,
        trace_overrides: Optional[list[TraceOverrideSpec]] = None,
    ) -> None:
        self.protocol = (protocol or ProtocolFaultSpec()).model_copy(deep=True)
        self.trace_overrides = [o.model_copy(deep=True) for o in (trace_overrides or [])]
        self.fault_log.clear()

    def _consume_matching(self, table: dict[str, int], path: str, kind: str) -> bool:
        for pattern, count in list(table.items()):
            if pattern in path and count != 0:
                if count > 0:
                    table[pattern] = count - 1
                self.fault_log.append({"kind": kind, "pattern": pattern, "path": path})
                return True
        return False

    def check_timeout(self, path: str) -> bool:
        return self._consume_matching(self.protocol.timeout_endpoints, path, "timeout")

    def check_disconnect(self, path: str) -> bool:
        return self._consume_matching(self.protocol.disconnect_endpoints, path, "disconnect")

    def check_startup_connect_refused(self) -> bool:
        if self.protocol.startup_connect_refused_count > 0:
            self.protocol.startup_connect_refused_count -= 1
            self.fault_log.append({"kind": "startup_connect_refused", "path": "/version"})
            return True
        return False

    def check_startup_503(self) -> bool:
        if self.protocol.startup_503_count > 0:
            self.protocol.startup_503_count -= 1
            self.fault_log.append({"kind": "startup_503", "path": "/version"})
            return True
        return False

    def check_http_500(self, path: str) -> bool:
        return self._consume_matching(self.protocol.http_500_endpoints, path, "http_500")

    def check_http_403(self, path: str) -> bool:
        return self._consume_matching(self.protocol.http_403_endpoints, path, "http_403")

    def check_malformed_base64(self, path: str) -> bool:
        return self._consume_matching(self.protocol.malformed_base64_endpoints, path, "malformed_base64")

    def find_trace_overrides(
        self,
        channel_id: str,
        stage: Optional[str],
        pass_number: Optional[int],
    ) -> list[TraceOverrideSpec]:
        matches: list[TraceOverrideSpec] = []
        for ov in self.trace_overrides:
            if ov.channel_id not in ("*", channel_id):
                continue
            if ov.stage is not None and stage is not None and ov.stage != stage:
                continue
            if ov.pass_number is not None and pass_number is not None and ov.pass_number != pass_number:
                continue
            matches.append(ov)
        return matches
