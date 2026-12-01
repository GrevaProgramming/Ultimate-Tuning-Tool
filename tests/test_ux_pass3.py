"""Tests for Pass 3 UX features: per-pair acoustic target curves and weakest-speaker alignment."""

from __future__ import annotations

import asyncio
import gc
import os
import tempfile

import httpx
import numpy as np
import pytest

from backend.acoustic.targets import compute_pair_target_curve, evaluate_target_curve
from backend.app import create_app
from backend.config import AppConfig
from backend.diagnostics import close_diagnostics_handlers


def test_compute_pair_target_curve_lr24_rolloffs() -> None:
    """Verify compute_pair_target_curve applies 24 dB/oct Linkwitz-Riley HPF/LPF roll-offs to the house curve."""
    freqs = [20.0, 40.0, 80.0, 400.0, 1000.0, 3000.0, 6000.0, 12000.0]
    house = evaluate_target_curve("harman_car", freqs)
    shaped = compute_pair_target_curve("harman_car", freqs, hpf_hz=80.0, lpf_hz=3000.0)

    assert len(shaped) == len(freqs)
    # At 80 Hz HPF corner, LR4 magnitude is 0.5 (-6.02 dB relative to house)
    assert shaped[2] == pytest.approx(house[2] - 6.02, abs=0.15)
    # Passband 400 Hz & 1000 Hz have tiny (-0.11 dB at 1 kHz for 3 kHz LR24) passband roll-off
    assert shaped[3] == pytest.approx(house[3], abs=0.25)
    assert shaped[4] == pytest.approx(house[4] - 0.11, abs=0.05)
    # At 3000 Hz LPF corner, LR4 magnitude is 0.5 (-6.02 dB relative to house)
    assert shaped[5] == pytest.approx(house[5] - 6.02, abs=0.15)
    # Two octaves below HPF (20 Hz) and two octaves above LPF (12 kHz) are heavily attenuated (clipped at -36 dB)
    assert shaped[0] <= house[0] - 35.0
    assert shaped[-1] <= house[-1] - 35.0


def test_pair_targets_endpoint_and_weakest_speaker_eq_payload() -> None:
    """Verify GET /pair-targets and POST /solve/eq-all expose pair targets and weakest-speaker shift."""

    async def _run() -> None:
        old_data = os.environ.get("UTT_DATA_DIR")
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmpdir:
            close_diagnostics_handlers()
            os.environ["UTT_DATA_DIR"] = tmpdir
            app = None
            try:
                app = create_app(AppConfig(data_dir=tmpdir, db_path=os.path.join(tmpdir, "sessions.db")))
                transport = httpx.ASGITransport(app=app)
                async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                    sess_resp = await client.post(
                        "/api/sessions",
                        json={"name": "Pass 3 Test", "topology": "2_way_active_sub"},
                    )
                    assert sess_resp.status_code == 200
                    session = sess_resp.json()
                    sid = session["session_id"]

                    # Pre-measure Check: /pair-targets returns all pairs even before MMM traces exist
                    pre_pairs = await client.get(f"/api/sessions/{sid}/pair-targets")
                    assert pre_pairs.status_code == 200
                    pre_body = pre_pairs.json()
                    assert len(pre_body["frequencies_hz"]) >= 32
                    assert len(pre_body["house_curve_db"]) == len(pre_body["frequencies_hz"])
                    assert len(pre_body["pairs"]) >= 3
                    assert pre_body["system_alignment"] is None

                    # Capture MMM traces on all channels using deterministic mock synthesis
                    for ch in session["channels"]:
                        m_resp = await client.post(
                            f"/api/sessions/{sid}/measure/mmm",
                            json={"channel_id": ch["id"], "averages": 10, "use_mock": True},
                        )
                        assert m_resp.status_code == 200

                    # Post-measure Check: system_alignment must identify weakest driver & explanation
                    post_pairs = await client.get(f"/api/sessions/{sid}/pair-targets")
                    assert post_pairs.status_code == 200
                    post_body = post_pairs.json()
                    align = post_body["system_alignment"]
                    assert align is not None
                    assert align["limiting_channel_id"]
                    assert align["limiting_channel_label"]
                    assert align["downward_shift_db"] >= 0.0
                    assert "weakest speaker" in align["explanation"].lower()

                    # Solve all EQ and verify pair_target_db + unshifted_target_db are present & aligned
                    solve_resp = await client.post(
                        f"/api/sessions/{sid}/solve/eq-all",
                        json={
                            "target_curve_id": session["selected_target_curve_id"],
                            "max_boost_db": 4.5,
                            "use_weakest_speaker_leveling": True,
                        },
                    )
                    assert solve_resp.status_code == 200
                    solved = solve_resp.json()
                    assert len(solved["results"]) == len(session["channels"])
                    for item in solved["results"]:
                        n = len(item["frequencies_hz"])
                        assert len(item["pair_target_db"]) == n
                        assert len(item["unshifted_target_db"]) == n
                        diff = float(np.median(np.asarray(item["unshifted_target_db"]) - np.asarray(item["pair_target_db"])))
                        assert diff == pytest.approx(item["target_shift_db"], abs=0.2)
            finally:
                close_diagnostics_handlers()
                del app
                gc.collect()
                if old_data is None:
                    os.environ.pop("UTT_DATA_DIR", None)
                else:
                    os.environ["UTT_DATA_DIR"] = old_data

    asyncio.run(_run())
