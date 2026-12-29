"""Unit and integration tests for UTT v1.1.0 features:
- REW 1-click auto-installer discovery & status endpoints
- GitHub self-updater version comparison & route
- Direct Helix (.afpx) & MiniDSP biquad exporters
- Portable .utt.zip session backup & import with trace array preservation
"""

from __future__ import annotations

import base64
import io
import math
from pathlib import Path
import zipfile

from fastapi import FastAPI
from fastapi.testclient import TestClient
import httpx
import numpy as np
import pytest

from backend.app import create_app
from backend.config import AppConfig
from backend.dsp_targets.exporter import (
    build_peq_export_zip,
    compute_rbj_apf_biquad,
    compute_rbj_crossover_biquads,
    compute_rbj_peaking_biquad,
    format_equalizer_apo_txt,
    format_helix_manual_sheet,
    format_minidsp_biquads_txt,
    format_minidsp_xo_apf_biquads_txt,
)
from backend.rew_bridge.installer import (
    FALLBACK_REW_INSTALLER_URL,
    discover_latest_rew_installer_url,
    extract_rew_installer_url,
)
from backend.rew_bridge.models import FrequencyResponseData, MeasurementBundle, MeasurementSummary
from backend.session.models import ChannelConfig, DriverType, DspChannelState, SpeakerSide, TraceStage
from backend.session.store import SessionStore
from backend.updater import APP_VERSION, check_for_app_update, parse_semver


def test_rew_installer_url_parser_and_fallback() -> None:
    html = """
    <a href="/installers/REW_windows-x64_5_31_3.exe">Old</a>
    <a href="https://www.roomeqwizard.com/installers/REW_windows-x64_5_40_beta_149.exe">Beta 149</a>
    <a href="/installers/REW_windows-x64_5_40_beta_155.exe">Beta 155</a>
    """
    parsed = extract_rew_installer_url(html)
    assert parsed is not None
    url, ver = parsed
    assert url == "https://www.roomeqwizard.com/installers/REW_windows-x64_5_40_beta_155.exe"
    assert "5.40 beta 155" == ver
    assert extract_rew_installer_url("<html>no installers</html>") is None


@pytest.mark.asyncio
async def test_discover_rew_installer_url_falls_back_cleanly() -> None:
    mock_site = FastAPI()

    @mock_site.get("/installers/")
    @mock_site.get("/")
    def down() -> dict[str, str]:
        return {"empty": "true"}

    transport = httpx.ASGITransport(app=mock_site)
    url, _ver = await discover_latest_rew_installer_url(transport=transport)
    assert url == FALLBACK_REW_INSTALLER_URL


@pytest.mark.asyncio
async def test_app_self_updater_semver_and_mock_release() -> None:
    assert parse_semver("v1.2.3") == (1, 2, 3)
    assert parse_semver("1.10.0") > parse_semver("1.9.5")

    mock_gh = FastAPI()
    state = {"tag": "v1.2.0"}

    @mock_gh.get("/repos/latest")
    def latest() -> dict[str, object]:
        return {
            "tag_name": state["tag"],
            "name": "UTT v1.2.0",
            "body": "Faster tuning",
            "html_url": "https://github.com/GrevaProgramming/Ultimate-Tuning-Tool/releases/tag/v1.2.0",
            "assets": [
                {
                    "name": "UTT-Setup-1.2.0.exe",
                    "browser_download_url": "https://example.invalid/UTT-Setup-1.2.0.exe",
                }
            ],
        }

    transport = httpx.ASGITransport(app=mock_gh)
    res_new = await check_for_app_update(
        current_version="1.1.0",
        api_url="http://gh.mock/repos/latest",
        transport=transport,
    )
    assert res_new.update_available is True
    assert res_new.latest_version == "1.2.0"
    assert res_new.asset_name == "UTT-Setup-1.2.0.exe"

    state["tag"] = f"v{APP_VERSION}"
    res_same = await check_for_app_update(
        current_version=APP_VERSION,
        api_url="http://gh.mock/repos/latest",
        transport=transport,
    )
    assert res_same.update_available is False


def test_minidsp_biquad_helix_pack_and_eqapo_exporters() -> None:
    b0, b1, b2, a1, a2 = compute_rbj_peaking_biquad(1000.0, -4.0, 2.5, sample_rate=96000.0)
    # Valid stable peaking biquad should have finite DC gain ~ 1.0
    dc_gain = (b0 + b1 + b2) / (1.0 - a1 - a2)
    assert abs(dc_gain - 1.0) < 0.02

    # LR24 HPF sections: 2 biquads with zero DC gain
    xo_biquads = compute_rbj_crossover_biquads("hpf", 80.0, slope_db=24, topology="Linkwitz-Riley", sample_rate=96000.0)
    assert len(xo_biquads) == 2
    for xb0, xb1, xb2, xa1, xa2 in xo_biquads:
        assert abs((xb0 + xb1 + xb2) / (1.0 - xa1 - xa2)) < 1e-6

    # 2nd-order APF biquad: unity DC gain
    ab0, ab1, ab2, aa1, aa2 = compute_rbj_apf_biquad(2, 450.0, q=1.0, sample_rate=96000.0)
    assert abs(((ab0 + ab1 + ab2) / (1.0 - aa1 - aa2)) - 1.0) < 1e-6

    ch = ChannelConfig(
        id="FL_Midbass",
        label="Front Left Midbass",
        driver_type=DriverType.MIDBASS,
        side=SpeakerSide.LEFT,
        pair_key="midbass",
        min_safe_hz=40.0,
        dsp_state=DspChannelState(
            hpf_hz=80.0,
            hpf_slope_db=24,
            hpf_type="Linkwitz-Riley",
            lpf_hz=3200.0,
            lpf_slope_db=24,
            lpf_type="Linkwitz-Riley",
            delay_ms=1.45,
            gain_db=-1.0,
            inverted=True,
        ),
    )
    bands = [
        {"freq_hz": 240.0, "gain_db": -3.5, "q": 3.0, "role": "surgical_cut"},
        {"freq_hz": 900.0, "gain_db": 2.0, "q": 1.8, "role": "broad_envelope"},
    ]
    apfs = [{"target_channel_id": "FL_Midbass", "order": 2, "freq_hz": 450.0, "q": 1.0, "beneficial": True}]

    mini_peq = format_minidsp_biquads_txt(ch, bands, sample_rate=96000)
    assert "biquad1," in mini_peq
    assert "biquad2," in mini_peq
    assert "#" not in mini_peq
    assert "a0=" not in mini_peq
    assert "b0=" in mini_peq and "a2=" in mini_peq

    mini_xo_apf = format_minidsp_xo_apf_biquads_txt(ch, apf_recommendations=apfs, sample_rate=96000)
    assert "biquad1," in mini_xo_apf
    assert "biquad5," in mini_xo_apf  # 2 HPF + 2 LPF + 1 APF
    assert "#" not in mini_xo_apf
    assert "a0=" not in mini_xo_apf

    eqapo = format_equalizer_apo_txt(ch, bands, apf_recommendations=apfs, session_name="Civic Type R")
    assert "Auto headroom preamp trim (-2.50 dB" in eqapo
    assert "Preamp: -3.50 dB" in eqapo
    assert "Filter: ON HPQ Fc 80.0 Hz Q 0.7071" in eqapo
    assert "Filter: ON LPQ Fc 3200.0 Hz Q 0.7071" in eqapo
    assert "Filter: ON PK Fc 240.0 Hz Gain -3.50 dB Q 3.00" in eqapo
    assert "Filter: ON AP " not in eqapo
    assert "Filter: ON IIR Order 2 Coefficients " in eqapo
    eb0, eb1, eb2, eneg_a1, eneg_a2 = compute_rbj_apf_biquad(2, 450.0, q=1.0, sample_rate=48000.0)
    assert (
        f"Filter: ON IIR Order 2 Coefficients {eb0:.10f} {eb1:.10f} {eb2:.10f} 1.0000000000 {-eneg_a1:.10f} {-eneg_a2:.10f}"
        in eqapo
    )


def test_session_backup_import_and_v1_1_api_routes(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setenv("REW_CAR_TUNER_DATA_DIR", str(tmp_path / "UTTData"))
    store = SessionStore()
    sess = store.create_session(name="Civic Hatch", vehicle="Honda Civic")
    sess.peq_bands_by_channel["FL_Midbass"] = [
        {"freq_hz": 185.0, "gain_db": -4.0, "q": 3.8, "role": "surgical_cut"}
    ]
    store.save_session(sess)

    bundle = MeasurementBundle(
        summary=MeasurementSummary(id="1", title="FL_Midbass_MMM_Pass1"),
        frequency_response=FrequencyResponseData(
            frequencies_hz=[40.0, 200.0, 1000.0],
            magnitude_db=[76.0, 80.5, 79.0],
            phase_deg=[0.0, -20.0, -45.0],
            start_freq_hz=40.0,
        ),
    )
    tr = store.save_trace(sess.session_id, "FL_Midbass", TraceStage.MMM_EQ, bundle)

    archive_bytes = store.export_session_archive(sess.session_id)
    with zipfile.ZipFile(io.BytesIO(archive_bytes), "r") as zf:
        assert "session.json" in zf.namelist()
        assert f"traces/{tr.trace_id}.npz" in zf.namelist()

    # Re-import into same DB -> assigns fresh session ID + preserves trace data
    imported = store.import_session_archive(archive_bytes)
    assert imported.session_id != sess.session_id
    assert "(Imported)" in imported.name
    imp_traces = store.list_traces(imported.session_id)
    assert len(imp_traces) == 1
    arrs = store.load_trace_arrays(imp_traces[0].trace_id)
    assert arrs["fr_freqs"].tolist() == [40.0, 200.0, 1000.0]

    # HTTP routes verification
    client = TestClient(create_app(AppConfig()))
    mini_resp = client.get(f"/api/sessions/{sess.session_id}/export/minidsp/FL_Midbass?sample_rate=96000")
    assert mini_resp.status_code == 200
    assert "biquad1," in mini_resp.text
    assert "#" not in mini_resp.text
    assert "a0=" not in mini_resp.text

    mini_xo_resp = client.get(
        f"/api/sessions/{sess.session_id}/export/minidsp/FL_Midbass?sample_rate=96000&bank=xo_apf"
    )
    assert mini_xo_resp.status_code == 200
    assert "biquad1," in mini_xo_resp.text
    assert "#" not in mini_xo_resp.text

    helix_resp = client.get(f"/api/sessions/{sess.session_id}/export/helix/FL_Midbass")
    assert helix_resp.status_code == 200
    assert "Equaliser: Generic" in helix_resp.text
    assert "HelixChannelPreset" not in helix_resp.text

    helix_sheet_resp = client.get(f"/api/sessions/{sess.session_id}/export/helix-sheet")
    assert helix_sheet_resp.status_code == 200
    assert "HELIX DSP PC-TOOL SETUP SHEET" in helix_sheet_resp.text

    eqapo_resp = client.get(f"/api/sessions/{sess.session_id}/export/equalizer-apo/FL_Midbass")
    assert eqapo_resp.status_code == 200
    assert "Filter: ON PK Fc" in eqapo_resp.text

    zip_resp = client.get(f"/api/sessions/{sess.session_id}/export/peq-zip")
    assert zip_resp.status_code == 200
    with zipfile.ZipFile(io.BytesIO(zip_resp.content), "r") as zf:
        znames = zf.namelist()
        assert not any(name.endswith(".afpx") for name in znames)
        assert "FL_Midbass_PEQ.txt" in znames
        assert "minidsp_96k/FL_Midbass_peq.txt" in znames
        assert "minidsp_96k/FL_Midbass_xo_apf.txt" in znames
        assert "helix_dsp_pc_tool/FL_Midbass_REW_PEQ.txt" in znames
        assert "helix_dsp_pc_tool/Helix_Manual_Entry_Sheet.txt" in znames
        assert "equalizer_apo/FL_Midbass_EQAPO.txt" in znames

    bak_resp = client.get(f"/api/sessions/{sess.session_id}/backup")
    assert bak_resp.status_code == 200
    imp_http = client.post(
        "/api/sessions/import",
        json={"filename": "civic.utt.zip", "content_base64": base64.b64encode(bak_resp.content).decode("ascii")},
    )
    assert imp_http.status_code == 200
    assert imp_http.json()["session_id"] != sess.session_id

    st_resp = client.get("/api/rew/auto-install/status")
    assert st_resp.status_code == 200
    assert st_resp.json()["state"] == "idle"

    upd_resp = client.get("/api/app/update-check")
    assert upd_resp.status_code == 200
    assert upd_resp.json()["current_version"] == APP_VERSION


def _eval_minidsp_biquads(
    biquads: list[tuple[float, float, float, float, float]],
    freqs_hz: np.ndarray,
    sample_rate: float,
) -> np.ndarray:
    """Evaluate MiniDSP biquads H(z) = (b0 + b1*z^-1 + b2*z^-2) / (1 - a1_mdsp*z^-1 - a2_mdsp*z^-2)."""
    w = 2.0 * np.pi * np.asarray(freqs_hz, dtype=np.float64) / float(sample_rate)
    z1 = np.exp(-1j * w)
    z2 = z1 * z1
    h_total = np.ones_like(z1, dtype=np.complex128)
    for b0, b1, b2, neg_a1, neg_a2 in biquads:
        num = b0 + b1 * z1 + b2 * z2
        # MiniDSP stores a1 = -(a1/a0), a2 = -(a2/a0), so standard denominator 1 + (a1/a0)z^-1 + (a2/a0)z^-2 is 1 - a1_mdsp*z^-1 - a2_mdsp*z^-2
        den = 1.0 - neg_a1 * z1 - neg_a2 * z2
        h_total *= num / den
    return h_total


def test_minidsp_biquad_numeric_frequency_and_phase_response() -> None:
    sweep_freqs = np.geomspace(20.0, 20000.0, 600)

    for sr in (48000.0, 96000.0):
        # 1) LR4 (24 dB/oct): two identical cascaded Q=0.7071 Butterworth sections hitting -3.01 dB each (-6.02 dB total) at fc
        for fc in (250.0, 2500.0):
            for kind, stop_freq in (("lpf", fc * 2.0), ("hpf", fc / 2.0)):
                lr4_biquads = compute_rbj_crossover_biquads(
                    kind=kind,
                    freq_hz=fc,
                    slope_db=24,
                    topology="Linkwitz-Riley",
                    sample_rate=sr,
                )
                assert len(lr4_biquads) == 2
                # Identical cascaded Butterworth 2nd-order sections
                for c1, c2 in zip(lr4_biquads[0], lr4_biquads[1]):
                    assert math.isclose(c1, c2, rel_tol=1e-9, abs_tol=1e-12)

                h_sec0 = _eval_minidsp_biquads([lr4_biquads[0]], np.array([fc]), sr)[0]
                sec_db_at_fc = 20.0 * math.log10(abs(h_sec0))
                assert math.isclose(sec_db_at_fc, -3.0103, abs_tol=0.05), (
                    f"{kind} LR4 section @ {fc} Hz / {sr} Hz = {sec_db_at_fc:.4f} dB"
                )

                h_casc = _eval_minidsp_biquads(lr4_biquads, np.array([fc, stop_freq]), sr)
                casc_fc_db = 20.0 * math.log10(abs(h_casc[0]))
                casc_stop_db = 20.0 * math.log10(abs(h_casc[1]))
                assert math.isclose(casc_fc_db, -6.0206, abs_tol=0.05), (
                    f"{kind} LR4 total @ {fc} Hz / {sr} Hz = {casc_fc_db:.4f} dB"
                )
                warp_ratio = (
                    math.tan(math.pi * stop_freq / sr) / math.tan(math.pi * fc / sr)
                    if kind == "lpf"
                    else math.tan(math.pi * fc / sr) / math.tan(math.pi * stop_freq / sr)
                )
                expected_warped_db = -20.0 * math.log10(1.0 + warp_ratio ** 4)
                assert math.isclose(casc_stop_db, expected_warped_db, abs_tol=0.01), (
                    f"{kind} LR4 1-oct warped stopband @ {stop_freq} Hz / {sr} Hz = {casc_stop_db:.4f} dB (expected {expected_warped_db:.4f})"
                )
                if fc <= 250.0:
                    assert math.isclose(casc_stop_db, -20.0 * math.log10(17.0), abs_tol=0.1)

        # 2) LR2 (12 dB/oct): single Q=0.5 biquad hitting -6.02 dB at fc
        for kind in ("lpf", "hpf"):
            lr2_biquads = compute_rbj_crossover_biquads(
                kind=kind,
                freq_hz=250.0,
                slope_db=12,
                topology="Linkwitz-Riley",
                sample_rate=sr,
            )
            assert len(lr2_biquads) == 1
            h_lr2 = _eval_minidsp_biquads(lr2_biquads, np.array([250.0]), sr)[0]
            lr2_fc_db = 20.0 * math.log10(abs(h_lr2))
            assert math.isclose(lr2_fc_db, -6.0206, abs_tol=0.05), (
                f"{kind} LR2 @ 250 Hz / {sr} Hz = {lr2_fc_db:.4f} dB"
            )

        # 3) 1st-order APF: 0.00 dB flat magnitude across 20 Hz - 20 kHz & -90 deg at fc
        apf1 = compute_rbj_apf_biquad(order=1, freq_hz=500.0, sample_rate=sr)
        h_apf1_sweep = _eval_minidsp_biquads([apf1], sweep_freqs, sr)
        mag_apf1_db = 20.0 * np.log10(np.abs(h_apf1_sweep))
        assert float(np.max(np.abs(mag_apf1_db))) < 0.01

        apf1_dense = np.concatenate([[0.0], np.geomspace(1.0, 500.0, 400)])
        h_apf1_phase = _eval_minidsp_biquads([apf1], apf1_dense, sr)
        unwrapped_apf1_deg = np.rad2deg(np.unwrap(np.angle(h_apf1_phase)))
        # Ensure phase starts at 0 deg at DC rather than +/-180 deg if negative-real at DC (order-1 APF is +1 at DC -> 0 deg? Check DC: (k-1)/(k+1) with z^-1=1 -> (k-1 + 1)/(1 + (k-1)) = k/k = +1 -> 0 deg? Wait: compute (b0+b1)/(1-neg_a1) = ((k-1)/(k+1) + 1) / (1 + (k-1)/(k+1)) = +1 -> 0 deg!)
        # Reference to DC at index 0
        phase1_at_fc = float(unwrapped_apf1_deg[-1] - unwrapped_apf1_deg[0])
        assert math.isclose(phase1_at_fc, -90.0, abs_tol=0.2), (
            f"1st-order APF @ 500 Hz / {sr} Hz phase = {phase1_at_fc:.4f} deg"
        )

        # 4) 2nd-order APF: 0.00 dB flat magnitude across 20 Hz - 20 kHz & -180 deg at fc
        for q_val in (0.707, 2.0):
            apf2 = compute_rbj_apf_biquad(order=2, freq_hz=500.0, q=q_val, sample_rate=sr)
            h_apf2_sweep = _eval_minidsp_biquads([apf2], sweep_freqs, sr)
            mag_apf2_db = 20.0 * np.log10(np.abs(h_apf2_sweep))
            assert float(np.max(np.abs(mag_apf2_db))) < 0.01

            apf2_dense = np.concatenate([[0.0], np.geomspace(1.0, 500.0, 400)])
            h_apf2_phase = _eval_minidsp_biquads([apf2], apf2_dense, sr)
            unwrapped_apf2_deg = np.rad2deg(np.unwrap(np.angle(h_apf2_phase)))
            phase2_at_fc = float(unwrapped_apf2_deg[-1] - unwrapped_apf2_deg[0])
            assert math.isclose(phase2_at_fc, -180.0, abs_tol=0.2), (
                f"2nd-order APF (Q={q_val}) @ 500 Hz / {sr} Hz phase = {phase2_at_fc:.4f} deg"
            )
