"""Edge-case stress tests and beginner guardrails across Steps 1-9."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient
import numpy as np
import pytest

from backend.acoustic.crossovers import build_crossover_plot
from backend.acoustic.eq_engine import run_unsmoothed_eq_engine
from backend.app import create_app
from backend.config import AppConfig


def _new_client(monkeypatch, tmp_path: Path) -> TestClient:
    monkeypatch.setenv("REW_CAR_TUNER_DATA_DIR", str(tmp_path / "RewCarTuner"))
    return TestClient(create_app(AppConfig()))


def test_topology_save_preserves_state_and_switch_resets_cleanly(monkeypatch, tmp_path: Path) -> None:
    client = _new_client(monkeypatch, tmp_path)
    sess = client.post("/api/sessions", json={"name": "Topo Test", "topology_preset": "2way_front_sub"}).json()
    sid = sess["session_id"]

    # Set a custom HPF & delay on FL_Tweeter and save timing ref
    client.patch(
        f"/api/sessions/{sid}/channels/FL_Tweeter/dsp",
        json={"hpf_hz": 3200.0, "delay_ms": 1.25},
    )
    client.patch(f"/api/sessions/{sid}", json={"timing_ref_channel_id": "FR_Tweeter"})

    # Re-saving the same preset (updating mic/output) must NOT wipe DSP state
    same = client.patch(
        f"/api/sessions/{sid}/topology",
        json={"topology_preset": "2way_front_sub", "dsp_mode": "manual", "input_device": "UMIK-1"},
    )
    assert same.status_code == 200
    tw = next(c for c in same.json()["channels"] if c["id"] == "FL_Tweeter")
    assert tw["dsp_state"]["hpf_hz"] == 3200.0
    assert tw["dsp_state"]["delay_ms"] == 1.25

    # Changing topology preset rebuilds channels and clears orphaned refs cleanly
    changed = client.patch(
        f"/api/sessions/{sid}/topology",
        json={"topology_preset": "3way_front_sub", "dsp_mode": "manual"},
    )
    assert changed.status_code == 200
    assert len(changed.json()["channels"]) == 7
    tw_reset = next(c for c in changed.json()["channels"] if c["id"] == "FL_Tweeter")
    assert tw_reset["dsp_state"]["hpf_hz"] is None
    assert tw_reset["dsp_state"]["delay_ms"] == 0.0


def test_manual_dsp_override_rejects_inverted_unsafe_and_extreme_values(monkeypatch, tmp_path: Path) -> None:
    client = _new_client(monkeypatch, tmp_path)
    sid = client.post("/api/sessions", json={"name": "Override Guard", "topology_preset": "2way_front_sub"}).json()[
        "session_id"
    ]

    # Inverted crossover (LPF <= HPF) -> 422
    inv = client.patch(
        f"/api/sessions/{sid}/channels/FL_Midbass/dsp",
        json={"hpf_hz": 200.0, "lpf_hz": 120.0},
    )
    assert inv.status_code == 422
    assert "LPF" in inv.json()["detail"]

    # Tweeter HPF below min_safe_hz (600 Hz) -> 422
    unsafe_tw = client.patch(
        f"/api/sessions/{sid}/channels/FL_Tweeter/dsp",
        json={"hpf_hz": 200.0},
    )
    assert unsafe_tw.status_code == 422
    assert "safety lock" in unsafe_tw.json()["detail"].lower()

    # Negative or excessive delay -> 422
    bad_delay = client.patch(
        f"/api/sessions/{sid}/channels/FL_Midbass/dsp",
        json={"delay_ms": -1.5},
    )
    assert bad_delay.status_code == 422

    huge_delay = client.patch(
        f"/api/sessions/{sid}/channels/FL_Midbass/dsp",
        json={"delay_ms": 95.0},
    )
    assert huge_delay.status_code == 422

    # Extreme gain -> 422
    bad_gain = client.patch(
        f"/api/sessions/{sid}/channels/FL_Midbass/dsp",
        json={"gain_db": 20.0},
    )
    assert bad_gain.status_code == 422


def test_ruler_ta_validation_and_unit_warnings(monkeypatch, tmp_path: Path) -> None:
    client = _new_client(monkeypatch, tmp_path)
    sid = client.post("/api/sessions", json={"name": "Ruler Guard", "topology_preset": "2way_front_sub"}).json()[
        "session_id"
    ]

    # Non-positive or implausible distance -> 422
    zero = client.post(
        f"/api/sessions/{sid}/ruler-ta",
        json={"distances_cm": {"FL_Tweeter": 0.0, "FR_Tweeter": 120.0}},
    )
    assert zero.status_code == 422

    too_far = client.post(
        f"/api/sessions/{sid}/ruler-ta",
        json={"distances_cm": {"FL_Tweeter": 800.0, "FR_Tweeter": 120.0}},
    )
    assert too_far.status_code == 422

    # Under 25 cm (inches mistake) -> warns clearly
    small = client.post(
        f"/api/sessions/{sid}/ruler-ta",
        json={"distances_cm": {"FL_Tweeter": 18.0, "FR_Tweeter": 20.0}},
    )
    assert small.status_code == 200
    assert any("under 25 cm" in w for w in small.json()["warnings"])

    # Nearly identical distances -> warns clearly
    same = client.post(
        f"/api/sessions/{sid}/ruler-ta",
        json={"distances_cm": {"FL_Tweeter": 100.0, "FR_Tweeter": 100.5}},
    )
    assert same.status_code == 200
    assert any("nearly identical" in w for w in same.json()["warnings"])


def test_impulse_ta_double_solve_is_idempotent_and_warns(monkeypatch, tmp_path: Path) -> None:
    client = _new_client(monkeypatch, tmp_path)
    sid = client.post("/api/sessions", json={"name": "TA Idempotent", "topology_preset": "2way_front_sub"}).json()[
        "session_id"
    ]

    for cid in ("FL_Tweeter", "FR_Tweeter"):
        r = client.post(
            f"/api/sessions/{sid}/measure/listening-position",
            json={"channel_id": cid, "start_freq_hz": 1200.0, "end_freq_hz": 20000.0, "pass_number": 1, "crossovers_active": True, "use_mock": True},
        )
        assert r.status_code == 200

    first = client.post(
        f"/api/sessions/{sid}/solve/impulse-ta",
        json={"pass_number": 1, "measured_peaks_ms": {"FL_Tweeter": 3.0, "FR_Tweeter": 4.2}},
    )
    assert first.status_code == 200
    first_delay = first.json()["delays_ms"]["FL_Tweeter"]
    assert first_delay == pytest.approx(1.2, abs=0.01)

    # Clicking Solve Pass 1 again on the same peaks must NOT add +1.20 ms a second time
    second = client.post(
        f"/api/sessions/{sid}/solve/impulse-ta",
        json={"pass_number": 1, "measured_peaks_ms": {"FL_Tweeter": 3.0, "FR_Tweeter": 4.2}},
    )
    assert second.status_code == 200
    assert second.json()["delays_ms"]["FL_Tweeter"] == first_delay
    assert any("already applied" in w for w in second.json()["warnings"])


def test_phase_double_solve_is_idempotent_and_warns(monkeypatch, tmp_path: Path) -> None:
    client = _new_client(monkeypatch, tmp_path)
    sid = client.post("/api/sessions", json={"name": "Phase Idempotent", "topology_preset": "2way_front_sub"}).json()[
        "session_id"
    ]

    for cid, lo in (("FL_Midbass", 80.0), ("FR_Midbass", 80.0)):
        r = client.post(
            f"/api/sessions/{sid}/measure/phase",
            json={"channel_id": cid, "start_freq_hz": lo, "end_freq_hz": 20000.0, "use_mock": True},
        )
        assert r.status_code == 200

    first = client.post(f"/api/sessions/{sid}/solve/phase")
    assert first.status_code == 200
    mb_r_after_first = next(c for c in first.json()["session"]["channels"] if c["id"] == "FR_Midbass")["dsp_state"]

    # Second solve on same traces must NOT toggle inverted polarity back or re-add delay tweak
    second = client.post(f"/api/sessions/{sid}/solve/phase")
    assert second.status_code == 200
    mb_r_after_second = next(c for c in second.json()["session"]["channels"] if c["id"] == "FR_Midbass")["dsp_state"]
    assert mb_r_after_second["inverted"] == mb_r_after_first["inverted"]
    assert mb_r_after_second["delay_ms"] == mb_r_after_first["delay_ms"]
    assert any("already applied" in w for w in second.json()["warnings"])


def test_step3_and_step6_prerequisite_and_unmeasured_warnings(monkeypatch, tmp_path: Path) -> None:
    client = _new_client(monkeypatch, tmp_path)
    sid = client.post("/api/sessions", json={"name": "Prereq Warn", "topology_preset": "2way_front_sub"}).json()[
        "session_id"
    ]

    # Solving Step 3 with zero near-field sweeps warns about unmeasured pairs
    s3 = client.post(f"/api/sessions/{sid}/solve/lower-crossovers", json={})
    assert s3.status_code == 200
    assert any("No near-field sweep" in w for w in s3.json()["warnings"])

    # Fresh session solving Step 6 before Step 3 HPFs exist emits warning
    sid2 = client.post("/api/sessions", json={"name": "Pre Step3", "topology_preset": "2way_front_sub"}).json()[
        "session_id"
    ]
    s6 = client.post(f"/api/sessions/{sid2}/solve/upper-crossovers")
    assert s6.status_code == 200
    assert any("Step 3 lower crossovers" in w for w in s6.json()["warnings"])


def test_nan_inf_and_same_trace_compare_guardrails(monkeypatch, tmp_path: Path) -> None:
    # Empty/NaN trace raises clear ValueError instead of corrupting outputs
    with pytest.raises(ValueError, match="insufficient valid frequency points"):
        run_unsmoothed_eq_engine([100.0, 200.0, 300.0], [float("nan"), 70.0, float("inf")], "audiofrog_wehmeyer")

    # Partial NaNs still solve cleanly without propagating NaN
    freqs = np.geomspace(50.0, 10000.0, 48).tolist()
    mags = [75.0] * 48
    mags[10] = float("nan")
    eq = run_unsmoothed_eq_engine(freqs, mags, "audiofrog_wehmeyer")
    assert np.all(np.isfinite(eq.predicted_db))

    # Crossover plot safely ignores invalid/too-short traces
    assert build_crossover_plot([100.0], [70.0], 80.0, 24, "Linkwitz-Riley") is None

    # Compare trace against itself emits warning
    client = _new_client(monkeypatch, tmp_path)
    sid = client.post("/api/sessions", json={"name": "Compare Warn", "topology_preset": "2way_front"}).json()[
        "session_id"
    ]
    raw = client.post(
        f"/api/sessions/{sid}/measure/raw",
        json={"channel_id": "FL_Tweeter", "highpass_hz": 800.0, "use_mock": True},
    ).json()
    tid = raw["trace"]["trace_id"]
    cmp = client.post(
        f"/api/sessions/{sid}/compare-traces",
        json={"before_trace_id": tid, "after_trace_id": tid},
    )
    assert cmp.status_code == 200
    assert any("same trace" in w for w in cmp.json()["warnings"])
