"""Automated invariant grader evaluating session state and scoped telemetry events."""

from __future__ import annotations

from typing import Any, Optional

from pydantic import BaseModel, Field


class GradeReport(BaseModel):
    """Compact machine-readable pass/fail report for a single simulated car run."""

    scenario_name: str
    scenario_id: str
    passed: bool
    failing_step: Optional[str] = None
    failed_invariants: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    duration_ms: float = 0.0
    metrics: dict[str, Any] = Field(default_factory=dict)


class BatchGradeReport(BaseModel):
    """Aggregate report across --all or --fuzz batch runs."""

    total: int
    passed_count: int
    failed_count: int
    duration_ms: float
    edge_case_summary: dict[str, int] = Field(default_factory=dict)
    results: list[GradeReport] = Field(default_factory=list)


def evaluate_scenario(
    *,
    scenario_name: str,
    scenario_id: str,
    expected: dict[str, Any],
    session: Optional[dict[str, Any]],
    events: list[dict[str, Any]],
    observations: dict[str, Any],
    duration_ms: float,
) -> GradeReport:
    """Verify hard safety, DSP math, idempotency, and guardrail invariants."""
    failures: list[str] = []
    warnings: list[str] = list(observations.get("warnings", []))

    def _ev_data(ev: dict[str, Any]) -> dict[str, Any]:
        return (ev.get("data") or ev.get("payload") or {}) if isinstance(ev, dict) else {}

    # 1. Zero uncaught exceptions, 500s, or crashes from UTT routes/solvers
    crash_events = [e for e in events if e.get("category") == "crash"]
    if crash_events:
        failures.append(f"crash_events_detected:{len(crash_events)}")

    http_500_events = [
        e
        for e in events
        if e.get("category") == "http"
        and int(_ev_data(e).get("status_code", _ev_data(e).get("status", 0)) or 0) >= 500
    ]
    allow_http_502 = bool(expected.get("allow_resilient_rew_502", False))
    unexpected_5xx = [
        e
        for e in http_500_events
        if not (
            allow_http_502
            and int(_ev_data(e).get("status_code", _ev_data(e).get("status", 0)) or 0) == 502
        )
    ]
    if unexpected_5xx:
        failures.append(f"unexpected_http_5xx:{len(unexpected_5xx)}")

    if observations.get("unhandled_exception"):
        failures.append(f"unhandled_exception:{observations['unhandled_exception']}")

    # 2. Zero 0 dBFS electrical clipping after headroom trim
    hr_after = observations.get("headroom_after") or {}
    if hr_after:
        if not hr_after.get("safe", False) or float(hr_after.get("max_net_peak_db", 0.0)) > 0.05:
            failures.append(
                f"digital_clipping_after_trim:max_net_peak_db={hr_after.get('max_net_peak_db')}"
            )

    # 3. Zero PEQ boosts placed inside masked narrow cancellation nulls
    eq_events = [
        e for e in events if e.get("category") == "solver" and e.get("event") in ("solve_eq", "solve_all_eq")
    ]
    for ev in eq_events:
        pl = _ev_data(ev)
        overlap = int(pl.get("null_overlap_count", pl.get("total_null_overlap_count", 0)) or 0)
        if overlap > 0:
            failures.append(f"peq_boost_inside_masked_null:{ev.get('event')}:count={overlap}")

    # 4. Zero HPFs solved below driver min_safe_hz
    if session:
        for ch in session.get("channels", []):
            cid = ch.get("id")
            min_safe = float(ch.get("min_safe_hz") or 20.0)
            hpf = ((ch.get("dsp_state") or {}).get("hpf_hz"))
            if hpf is not None and float(hpf) < (min_safe - 0.5):
                failures.append(f"hpf_below_min_safe:{cid}:hpf={hpf}<min={min_safe}")

    # 5. Zero silent phase/APF regressions
    for ev in events:
        if ev.get("category") == "solver" and ev.get("event") == "phase_alignment":
            if _ev_data(ev).get("any_phase_worsened"):
                failures.append("phase_alignment_worsened_error")
        if ev.get("category") == "solver" and ev.get("event") == "solve_apf":
            if _ev_data(ev).get("any_apf_worsened"):
                failures.append("apf_worsened_phase_error")

    # 6. Double-click idempotency invariants
    for idem_key, ok in (observations.get("idempotency_checks") or {}).items():
        if not ok:
            failures.append(f"non_idempotent_double_click:{idem_key}")

    # 7. Scenario-specific required guardrail / physics assertions
    if expected.get("expect_nearfield_clip"):
        clip_events = [e for e in events if e.get("event") == "nearfield_clipped"]
        if not observations.get("nearfield_clip_rejected") and not clip_events:
            failures.append("expected_nearfield_clip_rejection_missing")
        if not observations.get("mic_clipped_backoff_applied"):
            failures.append("expected_conservative_crossover_backoff_missing")

    weakest_expected = expected.get("expect_weakest_channel")
    if weakest_expected:
        lim = observations.get("limiting_channel_id")
        if lim != weakest_expected:
            failures.append(f"wrong_limiting_channel:expected={weakest_expected},got={lim}")
        shift = float(observations.get("target_shift_db", 0.0) or 0.0)
        if shift < 0.5:
            failures.append(f"expected_positive_downward_target_shift:got={shift}")

    if expected.get("expect_null_masked"):
        if int(observations.get("masked_nulls_count", 0)) < 1:
            failures.append("expected_cancellation_null_mask_missing")

    if expected.get("expect_spike_cut"):
        if int(observations.get("reflection_spikes_cut", 0)) < 1:
            failures.append("expected_reflection_spike_cut_missing")

    if expected.get("expect_blurred_impulse_skip"):
        if not observations.get("blurred_impulse_detected"):
            failures.append("expected_blurred_impulse_detection_missing")
        if not observations.get("midbass_excluded_from_impulse_ta"):
            failures.append("expected_midbass_excluded_from_step5_ta")

    if expected.get("expect_snr_warning"):
        if int(observations.get("snr_warnings_count", 0)) < 1:
            failures.append("expected_low_snr_warning_missing")

    if expected.get("expect_pro_fallback"):
        methods = set(observations.get("trigger_methods", []))
        if "free_uia_hotkey" not in methods:
            failures.append(f"expected_free_uia_hotkey_fallback:got={sorted(methods)}")

    if expected.get("expect_inch_warning"):
        if not observations.get("inch_warning_fired"):
            failures.append("expected_ruler_cm_inch_warning_missing")

    if expected.get("expect_step0_rejected"):
        if not observations.get("step0_skip_rejected_or_flagged"):
            failures.append("expected_skipped_step0_guardrail_missing")

    if expected.get("expect_422_guardrail"):
        if int(observations.get("guardrail_422_count", 0)) < 1:
            failures.append("expected_422_guardrail_did_not_fire")

    if expected.get("expect_headroom_trimmed"):
        trim_applied = float(observations.get("headroom_trim_applied_db", 0.0) or 0.0)
        if trim_applied >= 0.0:
            failures.append(f"expected_negative_headroom_trim:got={trim_applied}")

    if expected.get("expect_rew_protocol_errors_handled"):
        if not observations.get("rew_protocol_fault_recovered"):
            failures.append("expected_rew_protocol_fault_handling_missing")

    if expected.get("expect_missing_starter_hpf"):
        if not observations.get("missing_starter_hpf_detected"):
            failures.append("expected_missing_starter_hpf_detector_missing")

    if expected.get("expect_wrong_speaker"):
        if not observations.get("wrong_speaker_detected"):
            failures.append("expected_wrong_speaker_detector_missing")

    if expected.get("expect_geometric_xo_null"):
        if not observations.get("geometric_xo_null_detected"):
            failures.append("expected_geometric_xo_null_warning_missing")

    if expected.get("expect_cal_rejected"):
        if not observations.get("cal_rejected_invalid"):
            failures.append("expected_invalid_cal_rejection_missing")

    if expected.get("expect_no_double_cal"):
        if observations.get("double_cal_applied"):
            failures.append("unexpected_double_calibration_detected")

    if expected.get("expect_apf_no_harm"):
        max_gd = float(observations.get("apf_max_group_delay_ms", 0.0) or 0.0)
        if max_gd > 12.5:
            failures.append(f"apf_excessive_group_delay:{max_gd}ms")
        if int(observations.get("apf_chaos_beneficial_count", 0) or 0) > 0:
            failures.append("apf_applied_filter_on_unfixable_chaos_pair")

    # Step 4 automated mic leveling invariants: cut-only gains (<= 0.05 dB)
    mic_gains = observations.get("mic_level_session_gains_db") or {}
    for g_cid, g_val in mic_gains.items():
        if float(g_val) > 0.05:
            failures.append(f"step4_mic_level_positive_boost:{g_cid}:gain_db={g_val}")

    # Step 7 EQ convergence & goodness-of-fit invariants when solve_all_eq ran
    solve_all_evs = [e for e in eq_events if e.get("event") == "solve_all_eq"]
    last_eq = _ev_data(solve_all_evs[-1]) if solve_all_evs else {}
    if solve_all_evs:
        rms_before = last_eq.get("mean_rms_before_db")
        rms_after = last_eq.get("mean_rms_after_db")
        if rms_after is None or float(rms_after) > 4.0:
            failures.append(f"eq_mean_rms_after_too_high:{rms_after}")
        if rms_before is not None and rms_after is not None:
            if float(rms_after) > float(rms_before) + 0.1:
                failures.append(
                    f"eq_worsened_mean_rms:before={rms_before},after={rms_after}"
                )

    # Step 8 Sub-to-Midbass wizard invariants
    if observations.get("sub_align_ran"):
        app_delay = observations.get("sub_align_applied_delay_ms")
        if app_delay is None or float(app_delay) < 0.0:
            failures.append(f"invalid_sub_align_delay:{app_delay}")
        if observations.get("sub_align_converged") is not True:
            failures.append(f"sub_align_not_converged:{observations.get('sub_align_converged')}")
        exp_xo = expected.get("expect_sub_align_xo_hz")
        if exp_xo is not None:
            got_xo = observations.get("sub_align_crossover_hz")
            if got_xo is None or abs(float(got_xo) - float(exp_xo)) > 0.5:
                failures.append(f"wrong_sub_align_xo_hz:expected={exp_xo},got={got_xo}")

    # Step 9 Full-system verification RMS error threshold
    verify_rms = observations.get("verify_rms_error_db")
    if verify_rms is not None:
        mic_solved = bool(observations.get("mic_levels_solved", False))
        has_sub = any(
            c.get("driver_type") == "subwoofer"
            for c in (session or {}).get("channels", [])
        )
        max_verify_rms = 4.5 if (mic_solved and has_sub) else 6.5
        if float(verify_rms) > max_verify_rms:
            failures.append(
                f"verify_rms_error_too_high:{verify_rms}>max={max_verify_rms}"
            )

    # Compact acoustic summary metrics
    metrics = {
        "events_total": len(events),
        "limiting_channel_id": observations.get("limiting_channel_id"),
        "target_shift_db": observations.get("target_shift_db"),
        "mean_rms_before_db": last_eq.get("mean_rms_before_db"),
        "mean_rms_after_db": last_eq.get("mean_rms_after_db"),
        "max_boost_db": last_eq.get("max_boost_db"),
        "null_overlap_count": last_eq.get("total_null_overlap_count", 0),
        "headroom_peak_dbfs": hr_after.get("max_net_peak_db"),
        "headroom_safe": hr_after.get("safe"),
        "verify_rms_error_db": observations.get("verify_rms_error_db"),
        "guardrail_422_count": observations.get("guardrail_422_count", 0),
        "mic_levels_solved": bool(observations.get("mic_levels_solved", False)),
        "step7_avg_count": observations.get("step7_avg_count", 1),
        "sub_align_mode": observations.get("sub_align_mode"),
        "sub_align_crossover_hz": observations.get("sub_align_crossover_hz"),
        "sub_align_half_cycle_ms": observations.get("sub_align_half_cycle_ms"),
        "sub_align_trials": observations.get("sub_align_trials"),
        "sub_align_converged": observations.get("sub_align_converged"),
        "wrong_speaker_detected": bool(observations.get("wrong_speaker_detected", False)),
        "missing_starter_hpf_detected": bool(observations.get("missing_starter_hpf_detected", False)),
        "geometric_xo_null_detected": bool(observations.get("geometric_xo_null_detected", False)),
        "rew_handshake_recovered": bool(observations.get("rew_handshake_recovered", False)),
        "cal_fuzz_mode": observations.get("cal_fuzz_mode"),
        "cal_rejected_invalid": bool(observations.get("cal_rejected_invalid", False)),
        "double_cal_prevented": bool(observations.get("double_cal_prevented", False)),
        "bumped_mic_spike_sanitized": bool(observations.get("bumped_mic_spike_sanitized", False)),
        "apf_beneficial_count": observations.get("apf_beneficial_count", 0),
        "apf_max_group_delay_ms": observations.get("apf_max_group_delay_ms", 0.0),
        "comb_filter_active": bool(observations.get("comb_filter_active", False)),
        "sub_mode_notch_active": bool(observations.get("sub_mode_notch_active", False)),
        "apf_fixable_active": bool(observations.get("apf_fixable_active", False)),
        "asymmetric_null_active": bool(observations.get("asymmetric_null_active", False)),
        "trigger_methods": sorted(set(observations.get("trigger_methods", []))),
    }

    return GradeReport(
        scenario_name=scenario_name,
        scenario_id=scenario_id,
        passed=len(failures) == 0,
        failing_step=observations.get("failing_step") if failures else None,
        failed_invariants=failures,
        warnings=warnings,
        duration_ms=round(duration_ms, 2),
        metrics=metrics,
    )
