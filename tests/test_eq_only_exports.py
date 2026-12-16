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

    # Fletcher EQ: clean standard per-channel REW Filter Settings .txt, excludes removed bands
    fletcher_fl = format_fletcher_eq_txt(session)
    assert "Filter Settings file" in fletcher_fl
    assert "Equaliser: Generic" in fletcher_fl
    assert "Fc    125.0 Hz" in fletcher_fl
    assert "Channel: L" not in fletcher_fl
    assert "2200.0" not in fletcher_fl

    fletcher_fr = format_fletcher_eq_txt(session, channel_id="FR_Main")
    assert "Filter Settings file" in fletcher_fr
    assert "Equaliser: Generic" in fletcher_fr
    assert "Filter  1: ON  PK       Fc    250.0 Hz  Gain  +3.00 dB  Q  1.40" in fletcher_fr
    assert "Channel: L" not in fletcher_fr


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
    assert "fletcher/FL_Main_Fletcher_REW_PEQ.txt" in names
    assert "fletcher/FR_Main_Fletcher_REW_PEQ.txt" in names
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
            (f"/api/sessions/{sid}/export/fletcher", "Filter Settings file"),
            (f"/api/sessions/{sid}/export/fletcher", "Fc    200.0 Hz"),
            (f"/api/sessions/{sid}/export/fletcher?channel_id=FR_Main", "Fc    400.0 Hz"),
            (f"/api/sessions/{sid}/export/goldhorn", "Band\tType\tFreq (Hz)"),
            (f"/api/sessions/{sid}/export/rew-session", "Total Channel Output Gain: -3.0 dB"),
            (f"/api/sessions/{sid}/export/csv", "ChannelID,TotalGain_dB"),
            (f"/api/sessions/{sid}/export/helix-sheet", "HELIX DSP PC-TOOL"),
            (f"/api/sessions/{sid}/export/minidsp/FL_Main?sample_rate=48000&bank=peq", "biquad1,"),
        ]:
            resp = client.get(path)
            assert resp.status_code == 200, f"{path} failed: {resp.text}"
            assert needle in resp.text

        zip_resp = client.get(f"/api/sessions/{sid}/export/peq-zip")
        assert zip_resp.status_code == 200
        assert zip_resp.headers["content-type"] == "application/zip"

        # POST /export/save-text rejects traversal / Windows-illegal / reserved names cleanly
        fake_home = tmp_path / "fake_home"
        fake_downloads = fake_home / "Downloads"
        fake_downloads.mkdir(parents=True, exist_ok=True)
        monkeypatch.setattr(Path, "home", classmethod(lambda cls: fake_home))

        for bad_name in ["", "../evil.txt", "sub/file.txt", "sub\\file.txt", "bad:file?.txt", "CON.txt", "NUL"]:
            bad_resp = client.post(
                f"/api/sessions/{sid}/export/save-text",
                json={"filename": bad_name, "content": "x", "prefer_eqapo_dir": False},
            )
            assert bad_resp.status_code == 400, f"Expected 400 for {bad_name!r}, got {bad_resp.status_code}"

        ok_resp = client.post(
            f"/api/sessions/{sid}/export/save-text",
            json={"filename": "FL_Main_Fletcher_REW_PEQ.txt", "content": "Filter Settings file\n", "prefer_eqapo_dir": False},
        )
        assert ok_resp.status_code == 200
        saved_path = Path(ok_resp.json()["saved_path"]).resolve()
        assert saved_path.parent == fake_downloads.resolve()
        assert saved_path.read_text(encoding="utf-8") == "Filter Settings file\n"
