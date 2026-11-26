"""Unit and integration tests for UTT v1.1.0 features:
- REW 1-click auto-installer discovery & status endpoints
- GitHub self-updater version comparison & route
- Direct Helix (.afpx) & MiniDSP biquad exporters
- Portable .utt.zip session backup & import with trace array preservation
"""

from __future__ import annotations

import base64
import io
from pathlib import Path
import zipfile

from fastapi import FastAPI
from fastapi.testclient import TestClient
import httpx
import pytest

from backend.app import create_app
from backend.config import AppConfig
from backend.dsp_targets.exporter import (
    build_peq_export_zip,
    compute_rbj_peaking_biquad,
    format_helix_afpx_xml,
    format_minidsp_biquads_txt,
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


def test_minidsp_biquad_and_helix_afpx_exporters() -> None:
    b0, b1, b2, a1, a2 = compute_rbj_peaking_biquad(1000.0, -4.0, 2.5, sample_rate=96000.0)
    # Valid stable peaking biquad should have finite DC gain ~ 1.0
    dc_gain = (b0 + b1 + b2) / (1.0 - a1 - a2)
    assert abs(dc_gain - 1.0) < 0.02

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
    bands = [{"freq_hz": 240.0, "gain_db": -3.5, "q": 3.0, "role": "surgical_cut"}]

    mini = format_minidsp_biquads_txt(ch, bands, sample_rate=96000)
    assert "biquad1," in mini
    assert "b0=" in mini and "a2=" in mini

    afpx = format_helix_afpx_xml(ch, bands, session_name="Civic Type R")
    assert "<HelixChannelPreset" in afpx
    assert 'delayMs="1.45"' in afpx
    assert 'invertPolarity="true"' in afpx
    assert 'frequencyHz="240.0"' in afpx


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

    helix_resp = client.get(f"/api/sessions/{sess.session_id}/export/helix/FL_Midbass")
    assert helix_resp.status_code == 200
    assert "<HelixChannelPreset" in helix_resp.text

    zip_resp = client.get(f"/api/sessions/{sess.session_id}/export/peq-zip")
    assert zip_resp.status_code == 200
    with zipfile.ZipFile(io.BytesIO(zip_resp.content), "r") as zf:
        znames = zf.namelist()
        assert "FL_Midbass_PEQ.txt" in znames
        assert "minidsp_96k/FL_Midbass_biquads.txt" in znames
        assert "helix_afpx/FL_Midbass.afpx" in znames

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
