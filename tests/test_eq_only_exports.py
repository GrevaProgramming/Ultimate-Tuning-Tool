"""Tests for EQ Only Mode multi-target exports (Equalizer APO, Peace, Fletcher, Helix, MiniDSP, Goldhorn, Generic REW/CSV)."""

from __future__ import annotations

import configparser
import csv
import io
from pathlib import Path
import zipfile

from fastapi.testclient import TestClient
import pytest

from backend.app import create_app
from backend.config import AppConfig
from backend.dsp_targets.exporter import (
    build_peq_export_zip,
    format_equalizer_apo_session_txt,
    format_fletcher_eq_txt,
    format_generic_peq_csv,
    format_goldhorn_manual_sheet,
    format_helix_manual_sheet,
    format_minidsp_biquads_txt,
    format_peace_equalizer_ini,
    format_rew_generic_peq_txt,
    format_rew_generic_session_txt,
)
from backend.session.models import (
    ChannelConfig,
    DriverType,
    DspChannelState,
    SpeakerSide,
    TuningMode,
    TuningSession,
)


def _make_eq_only_session(
    *,
    with_sub: bool = True,
    gain_db: float = -4.9,
    cut_only: bool = False,
) -> TuningSession:
    channels = [
        ChannelConfig(
            id="FL_Main",
            label="Left Main Speaker",
            driver_type=DriverType.FULL_RANGE,
            side=SpeakerSide.LEFT,
            pair_key="main",
            min_safe_hz=20.0,
            dsp_state=DspChannelState(gain_db=gain_db, hpf_hz=80.0 if with_sub else None),
        ),
        ChannelConfig(
            id="FR_Main",
            label="Right Main Speaker",
            driver_type=DriverType.FULL_RANGE,
            side=SpeakerSide.RIGHT,
            pair_key="main",
            min_safe_hz=20.0,
            dsp_state=DspChannelState(gain_db=gain_db, hpf_hz=80.0 if with_sub else None),
        ),
    ]
    peq_by_ch: dict[str, list[dict]] = {
        "FL_Main": [
            {"freq_hz": 125.0, "gain_db": -3.5 if cut_only else 4.9, "q": 1.2, "role": "tonal_shape"},
            {"freq_hz": 750.0, "gain_db": -6.0, "q": 4.5, "role": "reflection_cut"},
            {"freq_hz": 2200.0, "gain_db": 2.4, "q": 3.0, "role": "tonal_shape", "change_status": "removed"},
        ],
        "FR_Main": [
            {"freq_hz": 250.0, "gain_db": -2.5 if cut_only else 3.0, "q": 1.4, "role": "tonal_shape"},
        ],
    }
    if with_sub:
        channels.append(
            ChannelConfig(
                id="Subwoofer",
                label="Subwoofer",
                driver_type=DriverType.SUBWOOFER,
                side=SpeakerSide.MONO,
                pair_key="sub",
                min_safe_hz=20.0,
                dsp_state=DspChannelState(gain_db=gain_db, lpf_hz=80.0),
            )
        )
        peq_by_ch["Subwoofer"] = [
            {"freq_hz": 55.0, "gain_db": -4.2, "q": 2.8, "role": "modal_cut"},
        ]

    return TuningSession(
        session_id="sess_eq_export_test",
        name="Studio 2.1 Reference",
        topology_preset="stereo_2_1" if with_sub else "stereo_2_0",
        tuning_mode=TuningMode.EQ_ONLY,
        eq_only_submode="fresh",
        selected_target_curve_id="harman_2018",
        cut_only=cut_only,
        channels=channels,
        peq_bands_by_channel=peq_by_ch,
    )


def test_pc_software_exports_preserve_isp_without_double_trimming_and_skip_removed() -> None:
    session = _make_eq_only_session(with_sub=True, gain_db=-4.9, cut_only=False)

    # Equalizer APO: gain_db (-4.9) + uniform ISP (-1.5) = -6.40 dB (never -9.8 or double-trimmed)
    eqapo = format_equalizer_apo_session_txt(session)
    assert "Channel: L" in eqapo
    assert "Channel: R" in eqapo
    assert "Channel: LFE" in eqapo
    assert "Preamp: -6.40 dB" in eqapo
    assert "2200.0" not in eqapo

    # Peace INI: valid ConfigParser schema for 2.1 ([General], [Speakers], 1-based numbered sections)
    peace = format_peace_equalizer_ini(session)
    assert "C:\\Program Files\\EqualizerAPO\\config\\" in peace
    assert "2200.0" not in peace

    cp_21 = configparser.ConfigParser(interpolation=None)
    cp_21.optionxform = str  # preserve exact Peace keys like PreAmp, Frequency1
    cp_21.read_string(peace)
    assert cp_21["General"]["PreAmp"] == "-6.40"
    assert cp_21["Speakers"]["Speaker0"] == "L"
    assert cp_21["Speakers"]["Speaker1"] == "R"
    assert cp_21["Speakers"]["Speaker2"] == "LFE"
    assert cp_21["Frequencies"]["Frequency1"] == "125.0"
    assert cp_21["Gains"]["Gain1"] == "4.90"
    assert cp_21["Qualities"]["Quality1"] == "1.20"
    assert cp_21["FilterTypes"]["FilterType1"] == "0"
    assert cp_21["Frequencies1"]["Frequency1"] == "250.0"
    assert cp_21["Gains1"]["Gain1"] == "3.00"
    assert cp_21["Qualities1"]["Quality1"] == "1.40"
    assert cp_21["Frequencies2"]["Frequency1"] == "55.0"

    # Peace INI 2.0 topology omits Speaker2 / [Frequencies2]
    session_20 = _make_eq_only_session(with_sub=False, gain_db=-4.9, cut_only=False)
    cp_20 = configparser.ConfigParser(interpolation=None)
    cp_20.optionxform = str
    cp_20.read_string(format_peace_equalizer_ini(session_20))
    assert cp_20["Speakers"]["Speaker0"] == "L"
    assert cp_20["Speakers"]["Speaker1"] == "R"
    assert "Speaker2" not in cp_20["Speakers"]
    assert "Frequencies1" in cp_20
    assert "Frequencies2" not in cp_20

    # Fletcher EQ: single unified preset containing Channel: all, Preamp, Channel: L, Channel: R, trailing Channel: all
    fletcher = format_fletcher_eq_txt(session)
    assert "Channel: all" in fletcher
    assert "Preamp: -6.40 dB" in fletcher
    assert "Channel: L" in fletcher
    assert "Filter 1: ON PK Fc 125.0 Hz Gain 4.90 dB Q 1.20" in fletcher
    assert "Channel: R" in fletcher
    assert "Filter 1: ON PK Fc 250.0 Hz Gain 3.00 dB Q 1.40" in fletcher
    assert fletcher.strip().endswith("Channel: all")
    assert "Channel: LFE" not in fletcher
    assert "2200.0" not in fletcher


def test_hardware_dsp_exports_goldhorn_minidsp_helix_csv_and_zip() -> None:
    session = _make_eq_only_session(with_sub=False, gain_db=0.0, cut_only=True)
    fl = session.channels[0]
    fl_bands = session.peq_bands_by_channel["FL_Main"]

    # REW Generic PEQ & Goldhorn exclude removed band 2200 Hz
    rew_fl = format_rew_generic_peq_txt(fl, fl_bands, session_name=session.name)
    assert "Fc    125.0 Hz" in rew_fl
    assert "2200.0" not in rew_fl

    goldhorn = format_goldhorn_manual_sheet(session)
    assert "GOLDHORN DSP SETUP" in goldhorn
    assert "Total Channel Output Gain: +0.0 dB" in goldhorn
    assert "Band\tType\tFreq (Hz)\tGain (dB)\tQ" in goldhorn
    assert "1\tPK\t125.0\t-3.50\t1.20" in goldhorn
    assert "2200.0" not in goldhorn

    # Helix sheet excludes removed band from band count
    helix = format_helix_manual_sheet(session)
    assert "FL_Main_REW_PEQ.txt (2 bands)" in helix

    # MiniDSP 48k vs 96k differ and exclude removed band
    mini_48 = format_minidsp_biquads_txt(fl, fl_bands, sample_rate=48000)
    mini_96 = format_minidsp_biquads_txt(fl, fl_bands, sample_rate=96000)
    assert "biquad1," in mini_48
    assert "biquad3," not in mini_48
    assert mini_48 != mini_96

    # Generic REW session + CSV
    rew_all = format_rew_generic_session_txt(session)
    assert "Left Main Speaker (FL_Main)" in rew_all
    assert "Right Main Speaker (FR_Main)" in rew_all

    csv_text = format_generic_peq_csv(session)
    rows = list(csv.reader(io.StringIO(csv_text)))
    assert rows[0] == ["Channel", "ChannelID", "TotalGain_dB", "Band", "Type", "Freq_Hz", "Gain_dB", "Q", "Role"]
    freqs_in_csv = [r[5] for r in rows[1:]]
    assert "125.0" in freqs_in_csv
    assert "750.0" in freqs_in_csv
    assert "250.0" in freqs_in_csv
    assert "2200.0" not in freqs_in_csv

    # Zip archive bundles all new & legacy targets
    zbytes = build_peq_export_zip(session)
    with zipfile.ZipFile(io.BytesIO(zbytes), "r") as zf:
        names = set(zf.namelist())
    assert "generic_peq.csv" in names
    assert any(n.startswith("peace/") and n.endswith(".peace") for n in names)
    assert "fletcher/Studio_2_1_Reference_Fletcher.txt" in names
    assert any(n.startswith("goldhorn/") and n.endswith("_Goldhorn_Sheet.txt") for n in names)


def test_export_routes_roundtrip_for_eq_only_session(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("UTT_DATA_DIR", str(tmp_path / "utt_data"))
    cfg = AppConfig(data_dir=tmp_path / "data", use_mock_rew=True)
    app = create_app(cfg)
    with TestClient(app) as client:
        create_resp = client.post(
            "/api/sessions",
            json={
                "name": "Desk 2.1",
                "topology_preset": "stereo_2_1",
                "tuning_mode": "eq_only",
                "eq_only_submode": "fresh",
            },
        )
        assert create_resp.status_code == 200
        sess = create_resp.json()
        sid = sess["session_id"]

        # Inject solved PEQ bands + persisted uniform gain trim into SQLite via session store
        store = app.state.store
        loaded = store.get_session(sid)
        assert loaded is not None
        for ch in loaded.channels:
            ch.dsp_state.gain_db = -3.0
        loaded.peq_bands_by_channel = {
            "FL_Main": [{"freq_hz": 200.0, "gain_db": 3.0, "q": 1.2, "role": "tonal_shape"}],
            "FR_Main": [{"freq_hz": 400.0, "gain_db": -2.5, "q": 1.8, "role": "tonal_shape"}],
            "Subwoofer": [{"freq_hz": 50.0, "gain_db": -4.0, "q": 2.5, "role": "modal_cut"}],
        }
        store.save_session(loaded)

        for path, needle in [
            (f"/api/sessions/{sid}/export/equalizer-apo", "Preamp: -4.50 dB"),
            (f"/api/sessions/{sid}/export/peace", "PreAmp=-4.50"),
            (f"/api/sessions/{sid}/export/fletcher", "Preamp: -4.50 dB"),
            (f"/api/sessions/{sid}/export/fletcher", "Filter 1: ON PK Fc 200.0 Hz Gain 3.00 dB Q 1.20"),
            (f"/api/sessions/{sid}/export/fletcher", "Filter 1: ON PK Fc 400.0 Hz Gain -2.50 dB Q 1.80"),
            (f"/api/sessions/{sid}/export/goldhorn", "Band\tType\tFreq (Hz)"),
            (f"/api/sessions/{sid}/export/rew-session", "Total Channel Output Gain: -3.0 dB"),
            (f"/api/sessions/{sid}/export/csv", "ChannelID,TotalGain_dB"),
            (f"/api/sessions/{sid}/export/helix-sheet", "HELIX DSP PC-TOOL"),
            (f"/api/sessions/{sid}/export/minidsp/FL_Main?sample_rate=48000&bank=peq", "biquad1,"),
        ]:
            resp = client.get(path)
            assert resp.status_code == 200, f"{path} failed: {resp.text}"
            assert needle in resp.text

        fletcher_resp = client.get(f"/api/sessions/{sid}/export/fletcher")
        assert "Channel: LFE" not in fletcher_resp.text

        zip_resp = client.get(f"/api/sessions/{sid}/export/peq-zip")
        assert zip_resp.status_code == 200
        assert zip_resp.headers["content-type"] == "application/zip"

        # POST /export/save-text rejects traversal / Windows-illegal / reserved names cleanly
        fake_home = tmp_path / "fake_home"
        fake_downloads = fake_home / "Downloads"
        fake_downloads.mkdir(parents=True, exist_ok=True)
        fake_appdata = tmp_path / "fake_appdata"
        fake_fletcher_presets = fake_appdata / "Fletcher" / "presets"
        fake_fletcher_presets.mkdir(parents=True, exist_ok=True)
        monkeypatch.setenv("APPDATA", str(fake_appdata))
        monkeypatch.setattr(Path, "home", classmethod(lambda cls: fake_home))

        for bad_name in ["", "../evil.txt", "sub/file.txt", "sub\\file.txt", "bad:file?.txt", "CON.txt", "NUL"]:
            bad_resp = client.post(
                f"/api/sessions/{sid}/export/save-text",
                json={"filename": bad_name, "content": "x", "prefer_eqapo_dir": False},
            )
            assert bad_resp.status_code == 400, f"Expected 400 for {bad_name!r}, got {bad_resp.status_code}"

        ok_resp = client.post(
            f"/api/sessions/{sid}/export/save-text",
            json={"filename": "Desk_2_1_Fletcher.txt", "content": "Channel: all\n", "prefer_fletcher_dir": True},
        )
        assert ok_resp.status_code == 200
        saved_path = Path(ok_resp.json()["saved_path"]).resolve()
        assert saved_path.parent == fake_fletcher_presets.resolve()
        assert saved_path.read_text(encoding="utf-8") == "Channel: all\n"


def test_desktop_js_api_save_dir_routing_by_target_hint(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import desktop.main as desktop_main
    from desktop.main import DesktopJsApi

    fake_home = tmp_path / "fake_home"
    fake_downloads = fake_home / "Downloads"
    fake_downloads.mkdir(parents=True, exist_ok=True)
    fake_appdata = tmp_path / "fake_appdata"
    fake_fletcher = fake_appdata / "Fletcher" / "presets"
    fake_fletcher.mkdir(parents=True, exist_ok=True)

    monkeypatch.setenv("APPDATA", str(fake_appdata))
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: fake_home))
    # Even when EqualizerAPO\config appears writable, only eqapo/peace/blank hints use it.
    monkeypatch.setattr(desktop_main, "_is_dir_writable", lambda _p: True)

    assert DesktopJsApi._resolve_default_save_dir(None, "fletcher").resolve() == fake_fletcher.resolve()
    assert DesktopJsApi._resolve_default_save_dir(None, "downloads").resolve() == fake_downloads.resolve()
    assert DesktopJsApi._resolve_default_save_dir(None, "helix").resolve() == fake_downloads.resolve()
    assert DesktopJsApi._resolve_default_save_dir(None, "minidsp").resolve() == fake_downloads.resolve()
    assert DesktopJsApi._resolve_default_save_dir(None, "goldhorn").resolve() == fake_downloads.resolve()
    assert DesktopJsApi._resolve_default_save_dir(None, "generic").resolve() == fake_downloads.resolve()

    eqapo_expected = Path("C:/Program Files/EqualizerAPO/config")
    if eqapo_expected.is_dir():
        assert DesktopJsApi._resolve_default_save_dir(None, "eqapo") == eqapo_expected
        assert DesktopJsApi._resolve_default_save_dir(None, "peace") == eqapo_expected

    assert DesktopJsApi._file_types_for_filename("tune.peace")[0].startswith("Peace preset")
    assert DesktopJsApi._file_types_for_filename("tune.csv")[0].startswith("CSV table")
    assert DesktopJsApi._file_types_for_filename("tune.txt")[0].startswith("Text / Preset file")


def test_reset_mmm_traces_clears_stale_eq_only_headroom_trim_and_locks_export(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("UTT_DATA_DIR", str(tmp_path / "utt_data"))
    cfg = AppConfig(data_dir=tmp_path / "data", use_mock_rew=True)
    app = create_app(cfg)
    with TestClient(app) as client:
        create_resp = client.post(
            "/api/sessions",
            json={
                "name": "Stereo 2.0 Trim Reset",
                "topology_preset": "stereo_2_0",
                "tuning_mode": "eq_only",
                "eq_only_submode": "fresh",
            },
        )
        assert create_resp.status_code == 200
        sid = create_resp.json()["session_id"]

        store = app.state.store
        loaded = store.get_session(sid)
        assert loaded is not None
        loaded.applied_headroom_trim_db = -4.9
        for ch in loaded.channels:
            ch.dsp_state.gain_db = -4.9
        loaded.peq_bands_by_channel = {
            "FL_Main": [{"freq_hz": 125.0, "gain_db": 4.9, "q": 1.2, "role": "tonal_shape"}],
            "FR_Main": [{"freq_hz": 250.0, "gain_db": 3.0, "q": 1.4, "role": "tonal_shape"}],
        }
        loaded.detected_lf_rolloff_by_channel = {"FL_Main": 115.0, "FR_Main": 110.0}
        loaded.protective_hpf_by_channel = {
            "FL_Main": {"enabled": True, "freq_hz": 90.0, "slope_db": 12},
            "FR_Main": {"enabled": True, "freq_hz": 90.0, "slope_db": 12},
        }
        loaded.protective_hpf_applied_during_trace_by_channel = {
            "FL_Main": {"enabled": True, "freq_hz": 90.0, "slope_db": 12},
        }
        store.save_session(loaded)

        # Remove FL_Main measurements + PEQ -> stale EQ Only uniform trim & rolloff/HPF reset immediately
        r1 = client.delete(f"/api/sessions/{sid}/channels/FL_Main/mmm-traces")
        assert r1.status_code == 200
        body1 = r1.json()
        assert "FL_Main" not in body1["session"]["peq_bands_by_channel"]
        assert "FL_Main" not in body1["session"]["detected_lf_rolloff_by_channel"]
        assert "FL_Main" not in body1["session"]["protective_hpf_by_channel"]
        assert "FL_Main" not in body1["session"]["protective_hpf_applied_during_trace_by_channel"]
        assert body1["session"]["applied_headroom_trim_db"] == 0.0
        assert all(c["dsp_state"]["gain_db"] == 0.0 for c in body1["session"]["channels"])
        assert "headroom" in body1

        # Remove FR_Main measurements + PEQ -> zero active PEQ bands remain (05 Export re-locks), headroom safe
        r2 = client.delete(f"/api/sessions/{sid}/channels/FR_Main/mmm-traces")
        assert r2.status_code == 200
        body2 = r2.json()
        assert body2["session"]["peq_bands_by_channel"] == {}
        assert body2["session"]["detected_lf_rolloff_by_channel"] == {}
        assert body2["session"]["protective_hpf_by_channel"] == {}
        assert body2["session"]["applied_headroom_trim_db"] == 0.0
        assert all(c["dsp_state"]["gain_db"] == 0.0 for c in body2["session"]["channels"])
        assert body2["headroom"]["safe"] is True


def test_protective_hpf_exports_across_pc_and_hardware_targets() -> None:
    session = _make_eq_only_session(with_sub=False, gain_db=0.0, cut_only=True)
    session.protective_hpf_enabled = True
    session.protective_hpf_slope_db = 24
    session.protective_hpf_by_channel = {
        "FL_Main": {"enabled": True, "freq_hz": 110.0, "slope_db": 24},
        "FR_Main": {"enabled": True, "freq_hz": 110.0, "slope_db": 24},
    }
    fl = session.channels[0]
    fl_prot = session.protective_hpf_by_channel["FL_Main"]

    eqapo = format_equalizer_apo_session_txt(session)
    assert "Filter: ON HPQ Fc 110.0 Hz Q 0.7071" in eqapo

    fletcher = format_fletcher_eq_txt(session)
    assert "Channel: all" in fletcher
    assert "Channel: L" in fletcher
    assert "Channel: R" in fletcher
    assert "Filter 1: ON HPQ Fc 110.0 Hz Gain 0 dB Q 0.7071" in fletcher

    peace = format_peace_equalizer_ini(session)
    cp = configparser.ConfigParser(interpolation=None)
    cp.optionxform = str
    cp.read_string(peace)
    assert cp["Frequencies"]["Frequency1"] == "110.0"
    assert cp["FilterTypes"]["FilterType1"] == "7"
    assert cp["FilterTypes"]["FilterType2"] == "7"
    assert cp["FilterTypes"]["FilterType3"] == "0"
    assert cp["Frequencies1"]["Frequency1"] == "110.0"
    assert cp["FilterTypes1"]["FilterType1"] == "7"

    rew_fl = format_rew_generic_peq_txt(fl, session.peq_bands_by_channel["FL_Main"], protective_hpf=fl_prot)
    assert "Filter  1: ON  HPQ      Fc    110.0 Hz  Q  0.71" in rew_fl

    mini_peq_with_hpf = format_minidsp_biquads_txt(fl, [], sample_rate=96000, protective_hpf=fl_prot)
    assert "biquad1," in mini_peq_with_hpf
    assert "biquad2," in mini_peq_with_hpf

    goldhorn = format_goldhorn_manual_sheet(session)
    assert "Protective HPF: 110.0 Hz @ 24 dB/oct" in goldhorn
    assert "1\tHPQ\t110.0\t0.00\t0.71" in goldhorn

    csv_text = format_generic_peq_csv(session)
    assert ",HPQ,110.0,0.00,0.71,protective_hpf" in csv_text

    # 12 dB/oct Butterworth emits 1 HPQ / Peace FilterType=7 section per channel (24 dB/oct emits 2).
    session_12 = _make_eq_only_session(with_sub=False, gain_db=0.0, cut_only=True)
    session_12.protective_hpf_enabled = True
    session_12.protective_hpf_slope_db = 12
    session_12.protective_hpf_by_channel = {
        "FL_Main": {"enabled": True, "freq_hz": 95.0, "slope_db": 12},
        "FR_Main": {"enabled": True, "freq_hz": 95.0, "slope_db": 12},
    }
    eqapo_12 = format_equalizer_apo_session_txt(session_12)
    assert eqapo_12.count("Filter: ON HPQ Fc 95.0 Hz Q 0.7071") == 2  # 1 per channel (L + R)
    assert eqapo.count("Filter: ON HPQ Fc 110.0 Hz Q 0.7071") == 4  # 2 per channel (L + R)
    fletcher_12 = format_fletcher_eq_txt(session_12)
    assert fletcher_12.count("ON HPQ Fc 95.0 Hz Gain 0 dB Q 0.7071") == 2
    assert "Filter 2: ON PK Fc" in fletcher_12
    peace_12 = format_peace_equalizer_ini(session_12)
    cp_12 = configparser.ConfigParser(interpolation=None)
    cp_12.optionxform = str
    cp_12.read_string(peace_12)
    assert cp_12["FilterTypes"]["FilterType1"] == "7"
    assert cp_12["FilterTypes"]["FilterType2"] == "0"



