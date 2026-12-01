"""Unit tests for Phase 2 acoustic solvers, safety locks, and audio test signals."""

from __future__ import annotations

import numpy as np
import pytest

from backend.acoustic.crossovers import (
    build_crossover_plot,
    estimate_natural_rolloff_db_per_oct,
    solve_lower_crossover,
)
from backend.acoustic.distortion import analyze_nearfield_distortion
from backend.acoustic.safety import (
    SafetyViolationError,
    validate_pink_noise_hpf,
    validate_sweep_range,
)
from backend.acoustic.snr import LOW_SNR_WARNING, evaluate_snr
from backend.acoustic.time_align import (
    assess_impulse_clarity,
    compute_impulse_ta_pass,
    compute_ruler_delays,
    evaluate_ear_check,
)
from backend.audio.devices import parse_calibration_file
from backend.audio.generator import SignalType, generate_signal_block
from backend.audio.monitor import MIC_CLIP_WARNING, evaluate_peak_clipping
from backend.session.models import ChannelConfig, DriverType, SpeakerSide, build_topology_channels


def test_speaker_protection_safety_locks() -> None:
    channels = build_topology_channels("3way_front_sub")
    tweeter = next(c for c in channels if c.id == "FL_Tweeter")
    midrange = next(c for c in channels if c.id == "FL_Midrange")

    with pytest.raises(SafetyViolationError):
        validate_sweep_range(tweeter, start_freq_hz=400.0, end_freq_hz=20000.0, crossovers_active=False)

    with pytest.raises(SafetyViolationError):
        validate_sweep_range(midrange, start_freq_hz=80.0, end_freq_hz=12000.0, crossovers_active=False)

    # Allowed once crossovers are active or above safe floor
    validate_sweep_range(tweeter, start_freq_hz=800.0, end_freq_hz=20000.0, crossovers_active=False)
    validate_sweep_range(tweeter, start_freq_hz=500.0, end_freq_hz=20000.0, crossovers_active=True)


def test_nearfield_distortion_and_24db_crossover_solver() -> None:
    freqs = np.geomspace(20.0, 20000.0, 300)
    # Driver with natural 12 dB/oct rolloff below 75 Hz and sharp THD spike below 65 Hz
    mags = 82.0 - 12.0 * np.maximum(0.0, np.log2(75.0 / freqs))
    thd = 0.4 + (15.0 / (1.0 + (freqs / 62.0) ** 4))

    dist_res = analyze_nearfield_distortion(
        frequencies_hz=freqs.tolist(),
        thd_percent=thd.tolist(),
        driver_type=DriverType.MIDBASS,
        min_safe_hz=40.0,
    )
    assert 55.0 <= dist_res.distortion_spike_hz <= 85.0
    assert dist_res.recommended_hpf_hz >= 65.0

    midbass = ChannelConfig(
        id="FL_Midbass",
        label="Front Left Midbass",
        driver_type=DriverType.MIDBASS,
        side=SpeakerSide.LEFT,
        pair_key="midbass",
        min_safe_hz=40.0,
    )
    rolloff = estimate_natural_rolloff_db_per_oct(freqs.tolist(), mags.tolist(), target_hz=70.0)
    assert 9.0 <= rolloff <= 13.5

    xover = solve_lower_crossover(midbass, freqs.tolist(), mags.tolist(), target_hpf_hz=75.0)
    assert xover.electrical_slope_db == 12
    assert xover.electrical_type == "Butterworth"
    assert "Upper Crossover (LPF) OFF" in xover.notes


def test_ruler_and_2pass_impulse_ta_and_ear_check() -> None:
    channels = build_topology_channels("2way_front")
    # FL tweeter at 90 cm, FR tweeter at 130 cm, FL midbass at 105 cm, FR midbass at 140 cm
    delays = compute_ruler_delays(
        {"FL_Tweeter": 90.0, "FR_Tweeter": 130.0, "FL_Midbass": 105.0, "FR_Midbass": 140.0},
        channels,
    )
    assert delays["FR_Midbass"] == 0.0
    assert delays["FL_Tweeter"] > delays["FR_Tweeter"]

    for ch in channels:
        ch.dsp_state.delay_ms = delays[ch.id]

    pass1_delays, notes1 = compute_impulse_ta_pass(
        channels,
        {"FL_Tweeter": 3.10, "FR_Tweeter": 3.45, "FL_Midbass": 3.30, "FR_Midbass": 3.50},
        pass_number=1,
    )
    assert pass1_delays["FL_Tweeter"] > delays["FL_Tweeter"]
    assert "midbass" in notes1["FL_Midbass"].lower()

    ear_bad = evaluate_ear_check("tweeter", left_delay_ms=1.50, right_delay_ms=0.30, perception="left")
    assert ear_bad.strong_disagreement is True
    assert ear_bad.recommend_level_recheck is True

    ear_ok = evaluate_ear_check("tweeter", left_delay_ms=1.50, right_delay_ms=0.30, perception="centered")
    assert ear_ok.strong_disagreement is False


def test_uncorrelated_pink_noise_channels_are_independent_and_safe() -> None:
    rng = np.random.default_rng(42)
    block = generate_signal_block(
        SignalType.UNCORRELATED_PINK,
        frames=48000,
        sample_rate=48000,
        level_dbfs=0.0,  # Should be clamped to -6.0 dBFS ceiling
        rng=rng,
    )
    assert block.shape == (48000, 2)
    corr = float(np.corrcoef(block[:, 0], block[:, 1])[0, 1])
    assert abs(corr) < 0.15
    rms_db = 20.0 * np.log10(float(np.sqrt(np.mean(block[:, 0] ** 2))))
    assert rms_db <= -5.5


def test_parse_calibration_file() -> None:
    sample = (
        '"Sens Factor = -1.25 dB"\n'
        "* UMIK-1 Cal File\n"
        "10.0 -3.2 0.0\n"
        "100.0 0.1 0.0\n"
        "20000.0 1.4 0.0\n"
    )
    info = parse_calibration_file(sample, filename="umik1.txt")
    assert info.point_count == 3
    assert info.min_freq_hz == 10.0
    assert info.max_freq_hz == 20000.0
    assert info.sensitivity_offset_db == -1.25


def test_band_limited_pink_noise_hpf_and_safety() -> None:
    rng = np.random.default_rng(7)
    block = generate_signal_block(
        SignalType.PINK_MONO,
        frames=48000,
        sample_rate=48000,
        level_dbfs=-20.0,
        rng=rng,
        highpass_hz=600.0,
    )
    spec = np.abs(np.fft.rfft(block[:, 0])) ** 2
    freqs = np.fft.rfftfreq(48000, d=1.0 / 48000.0)
    sub_energy = float(np.mean(spec[(freqs >= 30.0) & (freqs <= 200.0)]))
    pass_energy = float(np.mean(spec[(freqs >= 1200.0) & (freqs <= 4800.0)]))
    assert 10.0 * np.log10(max(pass_energy, 1e-12) / max(sub_energy, 1e-12)) > 20.0

    channels = build_topology_channels("3way_front_sub")
    tw = next(c for c in channels if c.id == "FL_Tweeter")
    mr = next(c for c in channels if c.id == "FL_Midrange")
    assert validate_pink_noise_hpf(tw) == 1500.0
    assert validate_pink_noise_hpf(mr) == 100.0
    with pytest.raises(SafetyViolationError):
        validate_pink_noise_hpf(tw, highpass_hz=350.0)


def test_snr_evaluation_and_mic_clipping_backoff() -> None:
    freqs = np.geomspace(20.0, 20000.0, 200)
    amb = np.full_like(freqs, 35.0)
    quiet = np.full_like(freqs, 42.0)
    loud = np.full_like(freqs, 68.0)

    low_res = evaluate_snr(freqs.tolist(), quiet.tolist(), freqs.tolist(), amb.tolist())
    assert low_res.passed is False
    assert low_res.warning == LOW_SNR_WARNING

    ok_res = evaluate_snr(freqs.tolist(), loud.tolist(), freqs.tolist(), amb.tolist())
    assert ok_res.passed is True
    assert ok_res.snr_margin_db is not None and ok_res.snr_margin_db >= 25.0

    thd = 0.5 + (10.0 / (1.0 + (freqs / 65.0) ** 4))
    norm_nf = analyze_nearfield_distortion(freqs.tolist(), thd.tolist(), DriverType.MIDBASS, 40.0, mic_clipped_backoff=False)
    clip_nf = analyze_nearfield_distortion(freqs.tolist(), thd.tolist(), DriverType.MIDBASS, 40.0, mic_clipped_backoff=True)
    assert clip_nf.recommended_hpf_hz > norm_nf.recommended_hpf_hz

    mags = 82.0 - 12.0 * np.maximum(0.0, np.log2(75.0 / freqs))
    plot = build_crossover_plot(freqs.tolist(), mags.tolist(), 80.0, 12, "Butterworth", kind="hpf")
    assert plot is not None
    assert len(plot.frequencies_hz) == len(plot.combined_acoustic_db) == len(plot.target_lr24_db)
    assert plot.combined_acoustic_db[0] < plot.raw_db[0]


def test_auto_mic_clipping_and_impulse_clarity() -> None:
    clipped = evaluate_peak_clipping(-0.4, monitored=True)
    assert clipped.monitored is True
    assert clipped.clipped is True
    assert clipped.warning == MIC_CLIP_WARNING

    clean = evaluate_peak_clipping(-5.2, monitored=True)
    assert clean.clipped is False
    assert clean.warning is None

    # Clean direct impulse
    sr = 48000.0
    clean_ir = np.zeros(512, dtype=np.float64)
    clean_ir[100] = 1.0
    is_blurred_clean, crest_clean = assess_impulse_clarity(clean_ir.tolist(), sample_rate_hz=sr)
    assert is_blurred_clean is False
    assert crest_clean > 10.0

    # Blurred door-reflection impulse (strong delayed secondary arrival)
    blurred_ir = clean_ir.copy()
    blurred_ir[145] = 0.85  # ~0.94 ms delayed reflection nearly as strong as direct peak
    is_blurred, _ = assess_impulse_clarity(blurred_ir.tolist(), sample_rate_hz=sr)
    assert is_blurred is True


def test_calibration_guardrail_never_double_applies_and_peq_exporter() -> None:
    import io
    import zipfile
    from backend.audio.devices import apply_calibration_correction, parse_calibration_file, should_apply_software_cal
    from backend.dsp_targets.exporter import build_peq_export_zip, format_full_car_tuning_sheet, format_rew_generic_peq_txt
    from backend.session.models import TuningSession

    cal_txt = "* Test cal\n20.0 -2.0\n1000.0 0.0\n20000.0 3.0\n"
    cal = parse_calibration_file(cal_txt, filename="umik_test.cal")

    cal.rew_cal_status = "loaded_in_rew"
    assert should_apply_software_cal(cal) is False

    cal.rew_cal_status = "not_loaded_in_rew"
    assert should_apply_software_cal(cal) is True

    cal.rew_cal_status = "unknown"
    cal.user_confirmed_loaded_in_rew = None
    assert should_apply_software_cal(cal) is False
    cal.user_confirmed_loaded_in_rew = True
    assert should_apply_software_cal(cal) is False
    cal.user_confirmed_loaded_in_rew = False
    assert should_apply_software_cal(cal) is True

    corr = apply_calibration_correction([20.0, 1000.0, 20000.0], [70.0, 75.0, 75.0], cal_txt)
    assert corr == [72.0, 75.0, 72.0]

    sess = TuningSession(name="Export Test", vehicle="Civic", topology_preset="2way_front")
    sess.peq_bands_by_channel["FL_Tweeter"] = [
        {"freq_hz": 3200.0, "gain_db": -3.5, "q": 4.2, "role": "surgical_cut"}
    ]
    peq_txt = format_rew_generic_peq_txt(sess.channels[0], sess.peq_bands_by_channel["FL_Tweeter"], session_name=sess.name)
    assert "Equaliser: Generic" in peq_txt
    assert "Fc   3200.0 Hz  Gain  -3.50 dB  Q  4.20" in peq_txt

    sheet = format_full_car_tuning_sheet(sess)
    assert "FULL-CAR DSP TUNING SHEET" in sheet
    assert "FL_Tweeter" in sheet

    zbytes = build_peq_export_zip(sess)
    with zipfile.ZipFile(io.BytesIO(zbytes), "r") as zf:
        names = zf.namelist()
        assert "FL_Tweeter_PEQ.txt" in names
        assert "Full_Car_Tuning_Sheet.txt" in names
