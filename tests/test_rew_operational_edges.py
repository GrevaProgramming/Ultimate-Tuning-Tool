"""Operational edge cases for REW installer reuse, device body fallback, and safe minimize."""

from __future__ import annotations

import asyncio

import httpx

from backend.config import AppConfig
from backend.rew_bridge import automation, installer
from backend.rew_bridge.client import RewApiClient


def test_install_dir_reuses_existing_custom_install(tmp_path):
    exe_dir = tmp_path / "Permanent downloads" / "REW"
    exe_dir.mkdir(parents=True)
    exe = exe_dir / "roomeqwizard.exe"
    exe.write_bytes(b"MZ")
    cfg = AppConfig(rew_executable_path=str(exe))
    assert installer.resolve_rew_install_dir(cfg) == exe_dir


def test_device_post_falls_back_to_name_body_when_device_key_rejected():
    seen: list[object] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and request.url.path.endswith("-device"):
            import json

            body = json.loads(request.content)
            seen.append(body)
            if isinstance(body, dict) and "name" in body:
                return httpx.Response(200, json={})
            return httpx.Response(422, json={"error": "bad body"})
        return httpx.Response(404)

    async def run() -> tuple[bool, list[str]]:
        client = RewApiClient("http://rew.mock", transport=httpx.MockTransport(handler))
        async with client:
            return await client.set_active_audio_devices(input_device="Mic A", output_device=None)

    pushed, warns = asyncio.run(run())
    assert pushed is True
    assert {"device": "Mic A"} in seen and {"name": "Mic A"} in seen
    assert warns == []


def test_device_post_refusal_reports_warning_once_without_retry_storm():
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            calls["n"] += 1
            return httpx.Response(403)
        return httpx.Response(404)

    async def run() -> tuple[bool, list[str]]:
        client = RewApiClient("http://rew.mock", transport=httpx.MockTransport(handler))
        async with client:
            return await client.set_active_audio_devices(input_device="Mic A", output_device=None)

    pushed, warns = asyncio.run(run())
    assert pushed is False
    assert calls["n"] == 1
    assert len(warns) == 1


def test_safe_minimize_skips_when_rew_dialog_still_open(monkeypatch):
    shown: list[int] = []

    class _User32:
        @staticmethod
        def ShowWindow(hwnd, cmd):
            shown.append(hwnd)

    class _Win:
        user32 = _User32()

    monkeypatch.setattr(automation.os, "name", "nt")
    monkeypatch.setattr(automation.ctypes, "windll", _Win(), raising=False)
    monkeypatch.setattr(
        automation,
        "_discover_rew_windows",
        lambda: (1, {10}, [(1, 10, "REW v5.40"), (2, 10, "Make a measurement")]),
    )
    assert automation._safe_minimize_rew(1) is False
    assert shown == []

    monkeypatch.setattr(automation, "_discover_rew_windows", lambda: (1, {10}, [(1, 10, "REW v5.40")]))
    assert automation._safe_minimize_rew(1) is True
    assert shown == [1]


def test_uac_installer_command_quotes_spaces_in_dir(tmp_path):
    exe = tmp_path / "REW setup.exe"
    target = tmp_path / "Permanent downloads" / "REW"
    cmd = installer.build_uac_installer_command(exe, target)
    assert f'-ArgumentList \'-q -dir "{target}"\'' in cmd
    assert f"-FilePath '{exe}'" in cmd
    assert "-Verb RunAs -Wait -PassThru" in cmd


def test_resolve_sd_device_disambiguates_duplicate_windows_hostapi_names():
    from backend.audio.devices import resolve_sd_device

    class _FakeSd:
        @staticmethod
        def query_hostapis():
            return [{"name": "MME"}, {"name": "Windows DirectSound"}, {"name": "Windows WASAPI"}]

        @staticmethod
        def query_devices():
            return [
                {"name": "Speaker (Realtek(R) Audio)", "max_input_channels": 0, "max_output_channels": 2, "hostapi": 0},
                {"name": "Speaker (Realtek(R) Audio)", "max_input_channels": 0, "max_output_channels": 2, "hostapi": 1},
                {"name": "Speaker (Realtek(R) Audio)", "max_input_channels": 0, "max_output_channels": 2, "hostapi": 2},
            ]

    assert resolve_sd_device(_FakeSd(), "Speaker (Realtek(R) Audio)", "output") == 2


def test_rew_540_live_schema_202_device_sync_samplerate_and_warnings():
    import json

    state = {"in": "Default Device", "out": "Default Device"}

    def handler(request: httpx.Request) -> httpx.Response:
        p = request.url.path
        if request.method == "GET":
            if p == "/audio/driver":
                return httpx.Response(200, json={"driver": "Java"})
            if p == "/audio/samplerate":
                return httpx.Response(200, json={"value": 48000.0, "unit": "Hz"})
            if p == "/audio/java/input-devices":
                return httpx.Response(200, json=["Default Device", "Processed Maono (VB-Audio Voicemeeter VAIO)"])
            if p == "/audio/java/output-devices":
                return httpx.Response(200, json=["Default Device", "Speaker (Realtek(R) Audio)"])
            if p == "/audio/java/input-device":
                return httpx.Response(200, json={"device": state["in"]})
            if p == "/audio/java/output-device":
                return httpx.Response(200, json={"device": state["out"]})
            if p == "/application/warnings":
                return httpx.Response(200, json=[{"message": "SNR too low during measurement"}])
            if p in ("/application/last-warning", "/application/last-error"):
                return httpx.Response(200, json={})
            if p == "/application/errors":
                return httpx.Response(200, json=[])
        if request.method == "POST":
            body = json.loads(request.content)
            if p == "/audio/java/input-device" and isinstance(body, dict) and "device" in body:
                state["in"] = body["device"]
                return httpx.Response(202, json={"message": f"Selecting {state['in']}"})
            if p == "/audio/java/output-device" and isinstance(body, dict) and "device" in body:
                state["out"] = body["device"]
                return httpx.Response(202, json={"message": f"Selecting {state['out']}"})
        return httpx.Response(404)

    async def run():
        async with RewApiClient("http://rew.mock", transport=httpx.MockTransport(handler)) as c:
            synced = await c.sync_audio_devices(
                "Processed Maono (VB-Audio Voicemeeter VAIO)",
                "Speaker (Realtek(R) Audio)",
            )
            warns = await c.get_application_warnings()
            return synced, warns

    synced, warns = asyncio.run(run())
    assert synced.sample_rate_hz == 48000.0
    assert synced.input_device == "Processed Maono (VB-Audio Voicemeeter VAIO)"
    assert synced.output_device == "Speaker (Realtek(R) Audio)"
    assert synced.sync_warnings == []
    assert any("SNR too low" in w for w in warns)


def test_resolve_sd_device_strictly_filters_direction_for_same_named_duplex_devices():
    from backend.audio.devices import resolve_sd_device

    class _FakeSd:
        @staticmethod
        def query_hostapis():
            return [{"name": "MME"}, {"name": "Windows WASAPI"}]

        @staticmethod
        def query_devices():
            return [
                {"name": "Voicemeeter VAIO", "max_input_channels": 2, "max_output_channels": 0, "hostapi": 1},
                {"name": "Voicemeeter VAIO", "max_input_channels": 0, "max_output_channels": 8, "hostapi": 1},
                {"name": "Voicemeeter VAIO", "max_input_channels": 0, "max_output_channels": 8, "hostapi": 0},
                {"name": "UMIK-1", "max_input_channels": 2, "max_output_channels": 0, "hostapi": 1},
            ]

    assert resolve_sd_device(_FakeSd(), "Voicemeeter VAIO", "input") == 0
    assert resolve_sd_device(_FakeSd(), "Voicemeeter VAIO", "output") == 1
    assert resolve_sd_device(_FakeSd(), "UMIK-1", "output") == "UMIK-1"


def test_clean_html_and_single_combined_sweep_warning():
    from backend.acoustic.safety import evaluate_sweep_snr_and_headroom
    from backend.rew_bridge.client import clean_rew_warning_text

    cleaned = clean_rew_warning_text("<html>SNR too low<br><br>Turn level up</html>")
    assert cleaned == "SNR too low Turn level up"

    rep = evaluate_sweep_snr_and_headroom(
        channel_label="Front Left Tweeter",
        peak_dbfs=-52.0,
        rew_warnings=["<html>Very low signal<br/><br/>level on measured</html>"],
    )
    assert rep.low_snr is True
    assert len(rep.warnings) == 1
    assert "<br" not in rep.warnings[0] and "<html>" not in rep.warnings[0]
    assert "-52.0 dBFS" in rep.warnings[0]
    assert "Very low signal level on measured" in rep.warnings[0]


def test_find_measure_window_skips_spl_popups_and_update_dismiss_uses_safe_buttons(monkeypatch):
    monkeypatch.setattr(automation.os, "name", "nt")

    blockers_only = [
        (1, 10, "REW v5.40 Beta 152"),
        (2, 10, "SPL not calibrated"),
        (3, 10, "Very low signal level on measured"),
    ]
    assert automation._find_measure_window({10}, 1, set(), 0.06, enum_fn=lambda: blockers_only) is None

    with_measure = blockers_only + [(4, 10, "Make a measurement")]
    assert automation._find_measure_window({10}, 1, set(), 0.06, enum_fn=lambda: with_measure) == 4

    seen_buttons: list[tuple[str, ...]] = []

    def _fake_click(pid: int, title: str, buttons: tuple[str, ...]) -> bool:
        seen_buttons.append(buttons)
        return True

    monkeypatch.setattr(automation, "_discover_rew_windows", lambda enum_fn=None: (1, {10}, [(1, 10, "REW v5.40"), (5, 10, "Update Available")]))
    closed = automation.WindowsUiaSweepTrigger().dismiss_blocking_dialogs(click_fn=_fake_click)
    assert closed == 1
    assert seen_buttons == [("Later", "No", "Skip", "Close", "Cancel")]
    assert all("download" not in b.lower() and "update" not in b.lower() for grp in seen_buttons for b in grp)


def test_match_builtin_laptop_mic_prefers_non_exclusive_and_selects_java_input_channel():
    import json
    from backend.rew_bridge.client import match_rew_audio_device

    builtin_avail = [
        "Default Device",
        "EXCL: Laptop Mic (Built in) (Intel® Smart Sound Technology for Digital Microphones)",
        "Laptop Mic (Built in) (Intel® Smart Sound Technology for Digital Microphones)",
    ]
    chosen = match_rew_audio_device(
        "Laptop Mic (Built in) (Intel® Smart Sound Technology for Digital Microphones) (Windows WASAPI)",
        builtin_avail,
    )
    assert chosen == "Laptop Mic (Built in) (Intel® Smart Sound Technology for Digital Microphones)"

    ext_avail = ["EXCL: UMIK-1 Gain: 18dB", "UMIK-1 Gain: 18dB"]
    assert match_rew_audio_device("Microphone (2- UMIK-1 Gain: 18dB) (Windows WASAPI)", ext_avail) == "EXCL: UMIK-1 Gain: 18dB"

    state = {"in_dev": "Default Device", "out_dev": "Default Device", "in_sel": "", "in_ch": 0, "out_sel": ""}

    def handler(request: httpx.Request) -> httpx.Response:
        p = request.url.path
        if request.method == "GET":
            if p == "/audio/driver":
                return httpx.Response(200, json={"driver": "Java"})
            if p == "/audio/samplerate":
                return httpx.Response(200, json={"value": 48000.0, "unit": "Hz"})
            if p == "/audio/java/input-devices":
                return httpx.Response(200, json=builtin_avail)
            if p == "/audio/java/output-devices":
                return httpx.Response(200, json=["Default Device", "Speaker (Realtek(R) Audio)"])
            if p == "/audio/java/input-device":
                return httpx.Response(200, json={"device": state["in_dev"]})
            if p == "/audio/java/output-device":
                return httpx.Response(200, json={"device": state["out_dev"]})
            if p == "/audio/java/inputs":
                return httpx.Response(200, json=["Left", "Right"])
            if p == "/audio/java/input":
                return httpx.Response(200, json={"input": state["in_sel"]})
            if p == "/audio/java/input-channel":
                return httpx.Response(200, json={"channel": state["in_ch"]})
            if p == "/audio/java/outputs":
                return httpx.Response(200, json=["L+R"])
            if p == "/audio/java/output":
                return httpx.Response(200, json={"output": state["out_sel"]})
        if request.method == "POST":
            body = json.loads(request.content)
            if p == "/audio/java/input-device":
                state["in_dev"] = body["device"]
                return httpx.Response(202, json={"message": "Selecting"})
            if p == "/audio/java/output-device":
                state["out_dev"] = body["device"]
                return httpx.Response(202, json={"message": "Selecting"})
            if p == "/audio/java/input":
                state["in_sel"] = body["input"]
                return httpx.Response(200, json={})
            if p == "/audio/java/input-channel":
                state["in_ch"] = body["channel"]
                return httpx.Response(200, json={})
            if p == "/audio/java/output":
                state["out_sel"] = body["output"]
                return httpx.Response(200, json={})
        return httpx.Response(404)

    async def run():
        async with RewApiClient("http://rew.mock", transport=httpx.MockTransport(handler)) as c:
            return await c.sync_audio_devices(
                "Laptop Mic (Built in) (Intel® Smart Sound Technology for Digital Microphones)",
                "Speaker (Realtek(R) Audio)",
            )

    res = asyncio.run(run())
    assert res.input_device == "Laptop Mic (Built in) (Intel® Smart Sound Technology for Digital Microphones)"
    assert state["in_sel"] == "Left"
    assert state["in_ch"] == 1
    assert state["out_sel"] == "L+R"


def test_sweep_coordinator_never_retries_trigger_on_timeout():
    import pytest
    from backend.config import TriggerMode
    from backend.rew_bridge.models import SweepRequest

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/measurements":
            return httpx.Response(200, json=[])
        if request.method == "POST":
            return httpx.Response(401, json={"error": "Pro required"})
        return httpx.Response(404)

    class _CountTrigger:
        def __init__(self) -> None:
            self.measure_calls = 0

        def dismiss_blocking_dialogs(self) -> int:
            return 0

        def trigger_rew_measure(self) -> None:
            self.measure_calls += 1

        def trigger_rew_rta(self, action: str = "toggle") -> None:
            pass

    trig = _CountTrigger()

    async def run() -> None:
        cfg = AppConfig(trigger_mode=TriggerMode.AUTO, sweep_timeout_seconds=0.15)
        async with RewApiClient("http://rew.mock", transport=httpx.MockTransport(handler)) as c:
            coord = automation.SweepCoordinator(c, cfg, uia_trigger=trig, poll_interval_s=0.02)
            with pytest.raises(TimeoutError):
                await coord.capture_sweep(SweepRequest(label="OneShot", timeout_seconds=0.12))

    asyncio.run(run())
    assert trig.measure_calls == 1


def test_post_sweep_warning_dismiss_accepts_ok_or_enter_never_wm_close(monkeypatch):
    monkeypatch.setattr(automation.os, "name", "nt")
    monkeypatch.setattr(
        automation,
        "_discover_rew_windows",
        lambda enum_fn=None: (1, {10}, [(1, 10, "REW v5.40"), (7, 10, "Very low signal level on measured")]),
    )

    posted: list[tuple[int, int]] = []

    class _User32:
        @staticmethod
        def PostMessageW(hwnd, msg, _w, _l):
            posted.append((hwnd, msg))

    class _Win:
        user32 = _User32()

    monkeypatch.setattr(automation.ctypes, "windll", _Win(), raising=False)

    seen_buttons: list[tuple[str, ...]] = []
    entered: list[int] = []
    trig = automation.WindowsUiaSweepTrigger()

    closed1 = trig.dismiss_blocking_dialogs(
        click_fn=lambda _p, _t, btns: (seen_buttons.append(btns) or True),
        accept_key_fn=lambda h: entered.append(h),
    )
    assert closed1 == 1
    assert seen_buttons == [("OK", "Continue", "Yes")]
    assert posted == []

    # When UIA fails on Java Swing modal, Enter is sent instead of WM_CLOSE/Cancel.
    closed2 = trig.dismiss_blocking_dialogs(
        click_fn=lambda _p, _t, _b: False,
        accept_key_fn=lambda h: entered.append(h),
    )
    assert closed2 == 1
    assert entered == [7]
    assert posted == []
    assert any("Very low signal level" in w for w in trig.last_dismissed_warnings)


def test_probe_live_input_levels_parses_rew540_arrays_and_flags_dead_mic():
    import json

    cmds: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        p = request.url.path
        if request.method == "GET":
            if p == "/audio/driver":
                return httpx.Response(200, json={"driver": "Java"})
            if p == "/audio/samplerate":
                return httpx.Response(200, json={"value": 48000.0, "unit": "Hz"})
            if p == "/audio/java/input-devices":
                return httpx.Response(200, json=["Laptop Mic (Built in)"])
            if p == "/audio/java/output-devices":
                return httpx.Response(200, json=["Speaker (Realtek(R) Audio)"])
            if p == "/audio/java/input-device":
                return httpx.Response(200, json={"device": "Laptop Mic (Built in)"})
            if p == "/audio/java/output-device":
                return httpx.Response(200, json={"device": "Speaker (Realtek(R) Audio)"})
            if p == "/input-levels/last-levels":
                return httpx.Response(200, json={"unit": "dBFS", "rms": [-94.2, -93.8], "peak": [-92.5, -91.9]})
        if request.method == "POST":
            body = json.loads(request.content)
            if p == "/input-levels/command":
                cmds.append(body.get("command", ""))
                return httpx.Response(200, json={})
            return httpx.Response(202, json={"message": "ok"})
        return httpx.Response(404)

    async def run():
        async with RewApiClient("http://rew.mock", transport=httpx.MockTransport(handler)) as c:
            return await c.sync_audio_devices("Laptop Mic (Built in)", "Speaker (Realtek(R) Audio)")

    synced = asyncio.run(run())
    assert cmds == ["Start", "Stop"]
    assert synced.live_input_rms_dbfs == -93.8
    assert synced.live_input_peak_dbfs == -91.9
    assert synced.live_input_dead is True
    assert synced.live_input_warning is not None and "-91.9 dBFS" in synced.live_input_warning


def test_probe_live_input_levels_401_on_rew_free_degrades_cleanly_without_false_dead_flag():
    def handler(request: httpx.Request) -> httpx.Response:
        p = request.url.path
        if request.method == "GET":
            if p == "/audio/driver":
                return httpx.Response(200, json={"driver": "Java"})
            if p == "/audio/samplerate":
                return httpx.Response(200, json={"value": 48000.0, "unit": "Hz"})
            if p == "/audio/java/input-devices":
                return httpx.Response(200, json=["Laptop Mic (Built in)"])
            if p == "/audio/java/output-devices":
                return httpx.Response(200, json=["Speaker (Realtek(R) Audio)"])
            if p == "/audio/java/input-device":
                return httpx.Response(200, json={"device": "Laptop Mic (Built in)"})
            if p == "/audio/java/output-device":
                return httpx.Response(200, json={"device": "Speaker (Realtek(R) Audio)"})
        if request.method == "POST":
            if p == "/input-levels/command":
                return httpx.Response(401, json={"error": "Pro required"})
            return httpx.Response(202, json={"message": "ok"})
        return httpx.Response(404)

    async def run():
        async with RewApiClient("http://rew.mock", transport=httpx.MockTransport(handler)) as c:
            return await c.sync_audio_devices(
                "Laptop Mic (Built in)",
                "Speaker (Realtek(R) Audio)",
                registry_level_fn=lambda: 1.0,
            )

    synced = asyncio.run(run())
    assert synced.live_input_rms_dbfs is None
    assert synced.live_input_peak_dbfs is None
    assert synced.live_input_dead is False
    assert synced.rew_input_level_pct == 100
    assert synced.live_input_warning is None


def test_sync_does_not_emit_low_registry_gain_warning():
    def handler(request: httpx.Request) -> httpx.Response:
        p = request.url.path
        if request.method == "GET":
            if p == "/audio/driver":
                return httpx.Response(200, json={"driver": "Java"})
            if p == "/audio/java/input-devices":
                return httpx.Response(200, json=["Laptop Mic (Built in)"])
            if p == "/audio/java/output-devices":
                return httpx.Response(200, json=["Speaker (Realtek(R) Audio)"])
            if p == "/audio/java/input-device":
                return httpx.Response(200, json={"device": "Laptop Mic (Built in)"})
            if p == "/audio/java/output-device":
                return httpx.Response(200, json={"device": "Speaker (Realtek(R) Audio)"})
        if request.method == "POST":
            if p == "/input-levels/command":
                return httpx.Response(401, json={"error": "Pro required"})
            return httpx.Response(202, json={"message": "ok"})
        return httpx.Response(404)

    async def run():
        async with RewApiClient("http://rew.mock", transport=httpx.MockTransport(handler)) as c:
            return await c.sync_audio_devices(
                "Laptop Mic (Built in)",
                "Speaker (Realtek(R) Audio)",
                registry_level_fn=lambda: 0.25,
            )

    synced = asyncio.run(run())
    assert synced.live_input_dead is False
    assert synced.rew_input_level_pct == 25
    assert synced.live_input_warning is None


def test_startup_watcher_runs_nonblocking_and_stops_cleanly():
    from backend.rew_bridge import launcher

    seen: list[object] = []
    asyncio.run(
        launcher._watch_rew_startup_dialogs(
            caller_hwnd=123,
            duration_s=0.15,
            interval_s=0.05,
            check_fn=lambda h: seen.append(h),
        )
    )
    assert len(seen) >= 2 and all(x == 123 for x in seen)


def test_schedule_rew_startup_watcher_cancels_previous_task_and_cleans_up():
    import threading
    from backend.rew_bridge import launcher

    seen_threads: list[int] = []

    def _sync_check(hwnd):
        seen_threads.append(threading.get_ident())

    async def run():
        main_tid = threading.get_ident()
        t1 = launcher.schedule_rew_startup_watcher(100, duration_s=1.0, interval_s=0.5, check_fn=_sync_check)
        t2 = launcher.schedule_rew_startup_watcher(200, duration_s=0.08, interval_s=0.04, check_fn=_sync_check)
        assert launcher._startup_watcher_task is t2
        await asyncio.sleep(0)
        assert t1.cancelled() or t1.done()
        await t2
        await asyncio.sleep(0)
        assert launcher._startup_watcher_task is None
        assert len(seen_threads) >= 1 and all(tid != main_tid for tid in seen_threads)

    asyncio.run(run())


def test_sync_suppresses_stale_low_registry_gain_warning_when_live_peak_is_healthy():
    import json

    def handler(request: httpx.Request) -> httpx.Response:
        p = request.url.path
        if request.method == "GET":
            if p == "/audio/driver":
                return httpx.Response(200, json={"driver": "Java"})
            if p == "/audio/java/input-devices":
                return httpx.Response(200, json=["Processed Maono (VB-Audio Voicemeeter VAIO)"])
            if p == "/audio/java/output-devices":
                return httpx.Response(200, json=["Speaker (Realtek(R) Audio)"])
            if p == "/audio/java/input-device":
                return httpx.Response(200, json={"device": "Processed Maono (VB-Audio Voicemeeter VAIO)"})
            if p == "/audio/java/output-device":
                return httpx.Response(200, json={"device": "Speaker (Realtek(R) Audio)"})
            if p == "/input-levels/last-levels":
                return httpx.Response(200, json={"unit": "dBFS", "rms": [-49.0], "peak": [-42.5]})
        if request.method == "POST":
            return httpx.Response(202, json={"message": "ok"})
        return httpx.Response(404)

    async def run():
        async with RewApiClient("http://rew.mock", transport=httpx.MockTransport(handler)) as c:
            return await c.sync_audio_devices(
                "Processed Maono (VB-Audio Voicemeeter VAIO)",
                "Speaker (Realtek(R) Audio)",
                registry_level_fn=lambda: 0.25,
            )

    synced = asyncio.run(run())
    assert synced.live_input_peak_dbfs == -42.5
    assert synced.live_input_dead is False
    assert synced.rew_input_level_pct == 25
    assert synced.live_input_warning is None


def test_prepare_rew_registry_before_launch_sets_update_gain_and_framestate():
    from backend.rew_bridge.launcher import prepare_rew_registry_before_launch

    store: dict[str, str] = {"lastinputlevel": "0.25", "framestate": "6"}

    class _FakeKey:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return None

    class _FakeReg:
        HKEY_CURRENT_USER = 1
        KEY_READ = 2
        KEY_SET_VALUE = 4
        REG_SZ = 1

        def CreateKeyEx(self, _hive, _subkey, _res, _access):
            return _FakeKey()

        def QueryValueEx(self, _key, name):
            if name not in store:
                raise OSError("missing")
            return store[name], self.REG_SZ

        def SetValueEx(self, _key, name, _res, _type, val):
            store[name] = str(val)

    changes = prepare_rew_registry_before_launch(reg_module=_FakeReg())
    assert changes == {"checkforupdates": True, "lastinputlevel": True, "framestate": True}
    assert store["checkforupdates"] == "false"
    assert store["lastinputlevel"] == "1.0"
    assert store["framestate"] == "0"


def test_dismiss_blocking_dialogs_matches_new_rew_version_available():
    from backend.rew_bridge.automation import WindowsUiaSweepTrigger

    clicked: list[tuple[int, str, tuple[str, ...]]] = []
    trig = WindowsUiaSweepTrigger()
    closed = trig.dismiss_blocking_dialogs(
        enum_fn=lambda: [(1001, 555, "New REW version available"), (1002, 555, "REW V5.40 Beta 152")],
        click_fn=lambda pid, title, buttons: clicked.append((pid, title, buttons)) or True,
    )
    assert closed == 1
    assert clicked[0][1] == "New REW version available"
    assert clicked[0][2] == ("Later", "No", "Skip", "Close", "Cancel")


def test_configure_rta_mmm_requests_fractional_octave_and_hann():
    import json

    seen_payloads: list[dict[str, object]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and request.url.path == "/rta/configuration":
            seen_payloads.append(json.loads(request.content.decode("utf-8")))
            return httpx.Response(200, json={"message": "Configuration updated"})
        return httpx.Response(404)

    async def run():
        async with RewApiClient("http://rew.mock", transport=httpx.MockTransport(handler)) as c:
            return await c.configure_rta_mmm(averages=30)

    out = asyncio.run(run())
    assert len(seen_payloads) == 1
    sent = seen_payloads[0]
    assert sent["mode"] == "RTA 1/48 octave"
    assert sent["window"] == "Hann"
    assert sent["fftLength"] == "16k"
    assert sent["stopAtValue"] == 30
    assert out["mode"] == "RTA 1/48 octave"


def test_live_mic_meter_and_api_endpoints_read_and_stop(monkeypatch):
    import numpy as np
    from fastapi.testclient import TestClient
    from backend.app import create_app
    from backend.audio.monitor import LiveMicMeter
    from backend.config import AppConfig

    class _FakeStream:
        def __init__(self, *, samplerate, channels, dtype, device, blocksize, callback):
            self.callback = callback
            self.stopped = False
            self.closed = False

        def start(self):
            samples = np.full((128, 1), 0.1, dtype=np.float32)  # -20.0 dBFS
            self.callback(samples, 128, None, None)

        def stop(self):
            self.stopped = True

        def close(self):
            self.closed = True

    class _FakeSd:
        InputStream = _FakeStream

        @staticmethod
        def query_devices(device=None, kind=None):
            all_devs = [
                {"name": "Raw Maono (PD200X Podcast Microphone)", "max_input_channels": 2, "max_output_channels": 0, "default_samplerate": 48000.0},
            ]
            if device is None:
                return all_devs
            return all_devs[int(device)]

    meter = LiveMicMeter(idle_timeout_s=2.0, sd_module=_FakeSd())
    reading = meter.read("Raw Maono (PD200X Podcast Microphone)")
    assert reading["active"] is True
    assert reading["source"] == "local_sounddevice"
    assert abs(reading["peak_dbfs"] - (-20.0)) < 0.2
    meter.stop()
    assert meter.is_active is False

    app = create_app(AppConfig())
    app.state.mic_meter = meter
    with TestClient(app) as client:
        r1 = client.get("/api/audio/mic-meter", params={"device": "Raw Maono (PD200X Podcast Microphone)"})
        assert r1.status_code == 200
        d1 = r1.json()
        assert d1["active"] is True
        assert abs(d1["peak_dbfs"] - (-20.0)) < 0.2

        r2 = client.post("/api/audio/mic-meter/stop")
        assert r2.status_code == 200
        assert r2.json() == {"stopped": True}
        assert meter.is_active is False


def test_live_mic_meter_suspended_blocks_concurrent_poll_during_sync_and_capture():
    import numpy as np
    from fastapi.testclient import TestClient
    from backend.app import create_app
    from backend.audio.monitor import LiveMicMeter
    from backend.config import AppConfig

    open_calls = 0

    class _FakeStream:
        def __init__(self, *, samplerate, channels, dtype, device, blocksize, callback):
            self.callback = callback

        def start(self):
            samples = np.full((64, 1), 0.1, dtype=np.float32)
            self.callback(samples, 64, None, None)

        def stop(self):
            pass

        def close(self):
            pass

    class _CountingSd:
        @staticmethod
        def InputStream(**kwargs):
            nonlocal open_calls
            open_calls += 1
            return _FakeStream(**kwargs)

        @staticmethod
        def query_devices(device=None, kind=None):
            all_devs = [
                {"name": "UMIK-1", "max_input_channels": 1, "max_output_channels": 0, "default_samplerate": 48000.0},
            ]
            return all_devs if device is None else all_devs[int(device)]

    meter = LiveMicMeter(idle_timeout_s=2.0, sd_module=_CountingSd())

    # Initial poll opens once
    assert meter.read("UMIK-1")["active"] is True
    assert open_calls == 1

    # While suspended, direct reads and HTTP /api/audio/mic-meter must NOT reopen sounddevice
    app = create_app(AppConfig())
    app.state.mic_meter = meter
    with TestClient(app) as client:
        with meter.suspended():
            assert meter.is_active is False
            assert meter.is_suspended is True
            r_direct = meter.read("UMIK-1")
            assert r_direct["active"] is False
            assert r_direct["source"] == "suspended"

            r_http = client.get("/api/audio/mic-meter", params={"device": "UMIK-1"})
            assert r_http.status_code == 200
            assert r_http.json()["active"] is False
            assert r_http.json()["source"] == "suspended"
            assert open_calls == 1

        # After suspended exits, meter resumes cleanly
        r_after = client.get("/api/audio/mic-meter", params={"device": "UMIK-1"})
        assert r_after.status_code == 200
        assert r_after.json()["active"] is True
        assert open_calls == 2

        # Also verify POST /api/rew/audio-devices/sync holds suspended() for its entire execution
        observed_during_sync: list[tuple[bool, bool, str]] = []

        def sync_handler(request: httpx.Request) -> httpx.Response:
            observed_during_sync.append((meter.is_active, meter.is_suspended, meter.read("UMIK-1")["source"]))
            p = request.url.path
            if p == "/audio/driver":
                return httpx.Response(200, json={"driver": "Java"})
            if p == "/audio/java/input-devices":
                return httpx.Response(200, json=["UMIK-1"])
            if p == "/audio/java/output-devices":
                return httpx.Response(200, json=["Speaker (Realtek(R) Audio)"])
            if p == "/audio/java/input-device":
                return httpx.Response(200, json={"device": "UMIK-1"})
            if p == "/audio/java/output-device":
                return httpx.Response(200, json={"device": "Speaker (Realtek(R) Audio)"})
            return httpx.Response(202, json={"message": "ok"})

        app.state.rew_transport = httpx.MockTransport(sync_handler)
        r_sync = client.post(
            "/api/rew/audio-devices/sync",
            json={"input_device": "UMIK-1", "output_device": "Speaker (Realtek(R) Audio)"},
        )
        assert r_sync.status_code == 200
        assert observed_during_sync and all(
            (not active and susp and src == "suspended") for active, susp, src in observed_during_sync
        )
        assert open_calls == 2
        assert meter.is_suspended is False
        meter.stop()


def test_rta_1_48_octave_480_bin_pipeline_sanitization_and_snr(tmp_path):
    import base64
    import numpy as np
    from backend.acoustic.snr import evaluate_snr
    from backend.rew_bridge.models import MeasurementBundle, MeasurementSummary
    from backend.routes_phase2 import _check_trace_snr
    from backend.session.store import SessionStore
    from backend.session.models import TraceStage

    ppo = 48
    n_bins = 480
    freqs = 20.0 * (2.0 ** (np.arange(n_bins, dtype=np.float64) / float(ppo)))
    amb_mag = 36.0 - 2.5 * np.log2(np.maximum(freqs / 40.0, 0.5))
    drv_mag = 74.0 - np.where(freqs < 2000.0, 18.0 * np.log2(2000.0 / freqs), 0.0)
    # Inject a 2-bin +30 dB bumped-mic spike near 1 kHz
    spike_idx = int(np.argmin(np.abs(freqs - 1000.0)))
    drv_mag_spiked = drv_mag.copy()
    drv_mag_spiked[spike_idx : spike_idx + 2] += 30.0
    phases = np.zeros(n_bins, dtype=np.float32)

    def _encode(arr: np.ndarray) -> str:
        return base64.b64encode(np.asarray(arr, dtype=">f4").tobytes()).decode("ascii")

    amb_payload = {"startFreq": 20.0, "ppo": ppo, "magnitude": _encode(amb_mag), "phase": _encode(phases), "smoothing": "None", "unit": "SPL"}
    drv_payload = {"startFreq": 20.0, "ppo": ppo, "magnitude": _encode(drv_mag_spiked), "phase": _encode(phases), "smoothing": "None", "unit": "SPL"}

    step = {"mode": "amb"}

    def seq_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/rta/captured-data":
            return httpx.Response(200, json=amb_payload if step["mode"] == "amb" else drv_payload)
        return httpx.Response(404)

    async def run():
        async with RewApiClient("http://rew.mock", transport=httpx.MockTransport(seq_handler)) as c:
            step["mode"] = "amb"
            amb_fr = await c.get_rta_captured_data()
            step["mode"] = "drv"
            drv_fr = await c.get_rta_captured_data()
            return amb_fr, drv_fr

    amb_fr, drv_fr = asyncio.run(run())
    assert amb_fr is not None and drv_fr is not None
    assert len(amb_fr.frequencies_hz) == 480
    assert len(drv_fr.frequencies_hz) == 480
    # 2-bin +30 dB spike was clamped without disturbing the passband (>= 2 kHz)
    assert drv_fr.magnitude_db[spike_idx] < float(drv_mag[spike_idx]) + 5.0
    assert abs(float(np.median(np.asarray(drv_fr.magnitude_db)[freqs >= 2500.0])) - 74.0) < 0.2

    # Verify _check_trace_snr (480-bin vs 480-bin) and linear sweep vs 480-bin ambient interpolation
    store = SessionStore(tmp_path / "s.db", projects_dir=tmp_path / "projects")
    sess = store.create_session("Test", "Car", "2way_front_sub")
    amb_trace = store.save_trace(
        sess.session_id,
        "cabin_ambient",
        TraceStage.AMBIENT_BASELINE,
        MeasurementBundle(summary=MeasurementSummary(id="amb", title="Ambient"), frequency_response=amb_fr),
        trigger_method="pro_api",
        pass_number=1,
    )
    sess.ambient_baseline_trace_id = amb_trace.trace_id
    tw_ch = next(c for c in sess.channels if c.id == "FL_Tweeter")

    snr_rta = _check_trace_snr(
        store,
        sess,
        MeasurementBundle(summary=MeasurementSummary(id="drv", title="Tweeter"), frequency_response=drv_fr),
        tw_ch,
    )
    assert snr_rta is not None and snr_rta.passed is True
    assert snr_rta.snr_margin_db is not None and snr_rta.snr_margin_db > 35.0

    # Also check linear 4096-bin sweep interpolated against 480-bin 1/48-octave ambient baseline
    lin_freqs = np.linspace(1000.0, 20000.0, 4096).tolist()
    lin_mags = [74.0] * len(lin_freqs)
    snr_sweep = evaluate_snr(
        signal_freqs_hz=lin_freqs,
        signal_spl_db=lin_mags,
        ambient_freqs_hz=amb_fr.frequencies_hz,
        ambient_spl_db=amb_fr.magnitude_db,
        band_hz=(1500.0, 14000.0),
    )
    assert snr_sweep.passed is True
    assert snr_sweep.snr_margin_db is not None and snr_sweep.snr_margin_db > 35.0


def test_mmm_coordinator_prefers_rew_generator_and_falls_back_to_local_player():
    import base64
    import json
    import numpy as np
    from backend.audio.generator import SignalType
    from backend.config import AppConfig, TriggerMode
    from backend.rew_bridge.automation import MmmCoordinator

    freqs = 14.648 * (2.0 ** (np.arange(513, dtype=np.float64) / 48.0))
    mags = np.full(513, 72.0, dtype=np.float32)
    b64_mag = base64.b64encode(np.asarray(mags, dtype=">f4").tobytes()).decode("ascii")
    rta_data = {"startFreq": 14.648, "ppo": 48, "magnitude": b64_mag, "phase": "", "smoothing": "None", "unit": "SPL"}

    class _FakePlayer:
        def __init__(self):
            self.starts = 0
            self.stops = 0
            self.calls: list[dict[str, object]] = []

        def start(self, **kwargs):
            self.starts += 1
            self.calls.append(dict(kwargs))

        def stop(self):
            self.stops += 1

    class _DummyUia:
        last_dismissed_warnings = []

        def dismiss_blocking_dialogs(self):
            return 0

        def trigger_rew_rta(self, _action="toggle"):
            return None

    # Case A: REW /generator/* works for full-range PINK_MONO -> REW generator plays/stops, local player untouched
    gen_calls: list[tuple[str, object]] = []

    def gen_ok_handler(request: httpx.Request) -> httpx.Response:
        p = request.url.path
        body = json.loads(request.content.decode("utf-8")) if request.content else None
        if p.startswith("/generator"):
            gen_calls.append((p, body))
            return httpx.Response(200, json={"message": "ok"})
        if p == "/rta/configuration":
            return httpx.Response(200, json={"message": "Configuration updated"})
        if p == "/rta/command":
            return httpx.Response(202, json={"message": "ok"})
        if p == "/rta/status":
            return httpx.Response(200, json={"enabled": True, "running": False})
        if p == "/rta/captured-data":
            return httpx.Response(200, json=rta_data)
        if p.startswith("/application/") or p.startswith("/input-levels"):
            return httpx.Response(200, json={})
        return httpx.Response(404)

    async def run_a():
        player = _FakePlayer()
        async with RewApiClient("http://rew.mock", transport=httpx.MockTransport(gen_ok_handler)) as c:
            coord = MmmCoordinator(client=c, config=AppConfig(trigger_mode=TriggerMode.AUTO), signal_player=player, uia_trigger=_DummyUia())
            res, _ = await coord.capture_mmm(
                label="FullSystem_Mono_MMM",
                duration_s=0.05,
                averages=20,
                level_dbfs=-20.0,
                signal_type=SignalType.PINK_MONO,
                play_pink_noise=True,
                highpass_hz=None,
            )
        return res, player

    res_a, player_a = asyncio.run(run_a())
    assert res_a.has_frequency_response is True
    assert player_a.starts == 0
    assert ("/generator/signal", {"signal": "pinknoise"}) in gen_calls
    cfg_body = next(b for p, b in gen_calls if p == "/generator/signals/pinknoise/configuration")
    assert cfg_body == {"type": "Full range"}
    assert ("/generator/level", {"value": -20.0, "unit": "dBFS"}) in gen_calls
    assert ("/generator/command", {"command": "Play"}) in gen_calls
    assert ("/generator/command", {"command": "Stop"}) in gen_calls

    # Case B: /generator/signal returns 401 -> clean fallback to local signal_player
    def gen_401_handler(request: httpx.Request) -> httpx.Response:
        p = request.url.path
        if p == "/generator/signal":
            return httpx.Response(401, json={"error": "Pro required"})
        if p == "/rta/configuration":
            return httpx.Response(200, json={"message": "Configuration updated"})
        if p == "/rta/command":
            return httpx.Response(202, json={"message": "ok"})
        if p == "/rta/status":
            return httpx.Response(200, json={"enabled": True, "running": False})
        if p == "/rta/captured-data":
            return httpx.Response(200, json=rta_data)
        if p.startswith("/application/") or p.startswith("/input-levels"):
            return httpx.Response(200, json={})
        return httpx.Response(404)

    async def run_b():
        player = _FakePlayer()
        async with RewApiClient("http://rew.mock", transport=httpx.MockTransport(gen_401_handler)) as c:
            coord = MmmCoordinator(client=c, config=AppConfig(trigger_mode=TriggerMode.AUTO), signal_player=player, uia_trigger=_DummyUia())
            await coord.capture_mmm(
                label="FullSystem_Mono_Fallback",
                duration_s=0.05,
                averages=20,
                level_dbfs=-20.0,
                signal_type=SignalType.PINK_MONO,
                play_pink_noise=True,
                highpass_hz=None,
            )
        return player

    player_b = asyncio.run(run_b())
    assert player_b.starts == 1
    assert player_b.stops >= 1


def test_mmm_coordinator_uses_local_player_for_routed_or_bandlimited_pink_and_aborts_bad_rew_config():
    import base64
    import json
    import numpy as np
    from backend.audio.generator import SignalType
    from backend.config import AppConfig, TriggerMode
    from backend.rew_bridge.automation import MmmCoordinator

    mags = np.full(513, 72.0, dtype=np.float32)
    b64_mag = base64.b64encode(np.asarray(mags, dtype=">f4").tobytes()).decode("ascii")
    rta_data = {"startFreq": 14.648, "ppo": 48, "magnitude": b64_mag, "phase": "", "smoothing": "None", "unit": "SPL"}

    class _FakePlayer:
        def __init__(self):
            self.calls: list[dict[str, object]] = []
            self.stops = 0

        def start(self, **kwargs):
            self.calls.append(dict(kwargs))

        def stop(self):
            self.stops += 1

    class _DummyUia:
        last_dismissed_warnings = []

        def dismiss_blocking_dialogs(self):
            return 0

        def trigger_rew_rta(self, _action="toggle"):
            return None

    gen_paths: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        p = request.url.path
        if p.startswith("/generator"):
            gen_paths.append(p)
            return httpx.Response(200, json={"message": "ok"})
        if p == "/rta/configuration":
            return httpx.Response(200, json={"message": "Configuration updated"})
        if p == "/rta/command":
            return httpx.Response(202, json={"message": "ok"})
        if p == "/rta/status":
            return httpx.Response(200, json={"enabled": True, "running": False})
        if p == "/rta/captured-data":
            return httpx.Response(200, json=rta_data)
        if p.startswith("/application/") or p.startswith("/input-levels"):
            return httpx.Response(200, json={})
        return httpx.Response(404)

    async def run_routed():
        player_tw = _FakePlayer()
        player_unc = _FakePlayer()
        async with RewApiClient("http://rew.mock", transport=httpx.MockTransport(handler)) as c:
            coord_tw = MmmCoordinator(client=c, config=AppConfig(trigger_mode=TriggerMode.AUTO), signal_player=player_tw, uia_trigger=_DummyUia())
            await coord_tw.capture_mmm(
                label="FL_Tweeter_Raw",
                duration_s=0.05,
                averages=10,
                level_dbfs=-22.0,
                signal_type=SignalType.PINK_LEFT,
                play_pink_noise=True,
                highpass_hz=1500.0,
            )
            coord_unc = MmmCoordinator(client=c, config=AppConfig(trigger_mode=TriggerMode.AUTO), signal_player=player_unc, uia_trigger=_DummyUia())
            await coord_unc.capture_mmm(
                label="Full_Uncorrelated",
                duration_s=0.05,
                averages=10,
                level_dbfs=-20.0,
                signal_type=SignalType.UNCORRELATED_PINK,
                play_pink_noise=True,
                highpass_hz=None,
            )
        return player_tw, player_unc

    player_tw, player_unc = asyncio.run(run_routed())
    assert gen_paths == []
    assert len(player_tw.calls) == 1
    assert player_tw.calls[0]["signal_type"] == SignalType.PINK_LEFT
    assert player_tw.calls[0]["highpass_hz"] == 1500.0
    assert player_tw.stops >= 1
    assert len(player_unc.calls) == 1
    assert player_unc.calls[0]["signal_type"] == SignalType.UNCORRELATED_PINK
    assert player_unc.stops >= 1

    # Also verify start_pink_noise_generator never calls Play when /configuration returns 400 or /level returns 422.
    bad_cfg_calls: list[str] = []

    def bad_cfg_handler(request: httpx.Request) -> httpx.Response:
        bad_cfg_calls.append(request.url.path)
        if request.url.path == "/generator/signal":
            return httpx.Response(200, json={"message": "ok"})
        if request.url.path == "/generator/signals/pinknoise/configuration":
            return httpx.Response(400, json={"error": "Unsupported field"})
        return httpx.Response(200, json={"message": "ok"})

    bad_lvl_calls: list[str] = []

    def bad_lvl_handler(request: httpx.Request) -> httpx.Response:
        bad_lvl_calls.append(request.url.path)
        if request.url.path == "/generator/level":
            return httpx.Response(422, json={"error": "Invalid level"})
        return httpx.Response(200, json={"message": "ok"})

    async def run_bad():
        async with RewApiClient("http://rew.mock", transport=httpx.MockTransport(bad_cfg_handler)) as c1:
            ok1 = await c1.start_pink_noise_generator(level_dbfs=-20.0, highpass_hz=1500.0)
        async with RewApiClient("http://rew.mock", transport=httpx.MockTransport(bad_lvl_handler)) as c2:
            ok2 = await c2.start_pink_noise_generator(level_dbfs=-20.0, highpass_hz=1500.0)
        return ok1, ok2

    ok1, ok2 = asyncio.run(run_bad())
    assert ok1 is False and "/generator/command" not in bad_cfg_calls
    assert ok2 is False and "/generator/command" not in bad_lvl_calls


def test_mic_self_test_detects_aec_ducking_and_api_endpoint():
    from fastapi.testclient import TestClient
    from backend.app import create_app
    from backend.audio.monitor import evaluate_mic_self_test, run_mic_self_test
    from backend.config import AppConfig

    ok_res = evaluate_mic_self_test(-62.0, -34.0, -35.5)
    assert ok_res.status == "ok"
    assert ok_res.tone_delta_db == 28.0
    assert ok_res.pink_delta_db == 26.5

    aec_tone_gap = evaluate_mic_self_test(-62.0, -40.0, -61.5)
    assert aec_tone_gap.status == "aec_suspected"
    assert aec_tone_gap.recommendation and "Enable audio enhancements" in aec_tone_gap.recommendation

    aec_ducked = evaluate_mic_self_test(-52.0, -48.0, -61.0)
    assert aec_ducked.status == "aec_suspected"

    aec_mid_tone = evaluate_mic_self_test(-60.0, -55.0, -59.5)
    assert aec_mid_tone.status == "aec_suspected"

    low_res = evaluate_mic_self_test(-62.0, -60.5, -60.0)
    assert low_res.status == "low_signal"
    assert "no speaker/mic signal detected" in low_res.summary.lower()

    flat_res = evaluate_mic_self_test(-60.0, -60.0, -60.0)
    assert flat_res.status == "low_signal"
    assert "no speaker/mic signal detected" in flat_res.summary.lower()

    dead_res = evaluate_mic_self_test(-92.0, -91.5, -92.0)
    assert dead_res.status == "dead_mic"

    class _StubPlayer:
        def __init__(self):
            self.signals = []
            self.stopped = 0

        def start(self, signal_type, **_kwargs):
            self.signals.append(signal_type)

        def stop(self):
            self.stopped += 1

    stub_player = _StubPlayer()
    levels_iter = iter([(-62.0, -54.0), (-39.0, -35.0), (-63.5, -55.0)])
    orig_sleep = __import__("time").sleep
    __import__("time").sleep = lambda _s: None
    try:
        self_res = run_mic_self_test(
            stub_player,
            input_device="Raw Maono (PD200X Podcast Microphone)",
            output_device="Speaker (Realtek(R) Audio)",
            probe_fn=lambda _dev, duration_s=0.5: next(levels_iter),
        )
    finally:
        __import__("time").sleep = orig_sleep

    assert self_res.status == "aec_suspected"
    assert len(stub_player.signals) == 2
    assert stub_player.stopped >= 2

    app = create_app(AppConfig())
    app.state.rew_transport = httpx.MockTransport(lambda _req: httpx.Response(200, json={}))
    with TestClient(app) as client:
        resp = client.post(
            "/api/audio/mic-self-test",
            json={"input_device": "Raw Maono", "output_device": "Speaker"},
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["status"] == "ok"
        assert body["tone_delta_db"] == 28.0
        assert body["pink_delta_db"] == 26.0


def test_get_rta_captured_data_decodes_rew_419_bin_hybrid_rta_axis_accurately():
    import base64
    import numpy as np
    import pytest
    from backend.rew_bridge.codec import build_rew_rta_frequency_axis

    expected_freqs = np.array(build_rew_rta_frequency_axis(48, 48000.0, 16384), dtype=np.float64)
    assert len(expected_freqs) == 419
    assert expected_freqs[0] == pytest.approx(8.7890625, abs=1e-4)
    assert expected_freqs[-1] >= 23000.0

    idx_1k = int(np.argmin(np.abs(expected_freqs - 1000.0)))
    idx_5k = int(np.argmin(np.abs(expected_freqs - 5000.0)))
    mags = np.full(419, 32.0, dtype=np.float32)
    # Realistic +18 dB Hann-windowed tone peaks (below the +22 dB <=4-bin bumped-mic spike clamp).
    mags[idx_1k - 1 : idx_1k + 2] = np.array([42.0, 50.5, 42.0], dtype=np.float32)
    mags[idx_5k - 1 : idx_5k + 2] = np.array([40.0, 48.0, 40.0], dtype=np.float32)
    b64_mag = base64.b64encode(np.asarray(mags, dtype=">f4").tobytes()).decode("ascii")
    payload = {
        "unit": "SPL",
        "smoothing": "None",
        "startFreq": 8.7890625,
        "ppo": 48,
        "magnitude": b64_mag,
        "phase": "",
    }

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/rta/captured-data":
            return httpx.Response(200, json=payload)
        return httpx.Response(404)

    async def run():
        async with RewApiClient("http://rew.mock", transport=httpx.MockTransport(handler)) as c:
            return await c.get_rta_captured_data()

    fr = asyncio.run(run())
    assert fr is not None
    assert len(fr.frequencies_hz) == 419
    assert fr.frequencies_hz[0] == pytest.approx(8.7890625, abs=1e-3)
    assert fr.frequencies_hz[-1] >= 20000.0 and fr.frequencies_hz[-1] <= 24000.0

    f_arr = np.asarray(fr.frequencies_hz, dtype=np.float64)
    m_arr = np.asarray(fr.magnitude_db, dtype=np.float64)
    band_1k = (f_arr >= 800.0) & (f_arr <= 1200.0)
    band_5k = (f_arr >= 4000.0) & (f_arr <= 6000.0)
    peak_1k = float(f_arr[band_1k][np.argmax(m_arr[band_1k])])
    peak_5k = float(f_arr[band_5k][np.argmax(m_arr[band_5k])])
    assert abs(peak_1k - 1000.0) / 1000.0 <= 0.015
    assert abs(peak_5k - 5000.0) / 5000.0 <= 0.015


def test_passband_aware_snr_passes_loud_highpassed_tweeter_and_ignores_stale_post_stop_peak(tmp_path):
    import base64
    import numpy as np
    from backend.acoustic.snr import evaluate_snr
    from backend.audio.generator import SignalType
    from backend.config import AppConfig, TriggerMode
    from backend.rew_bridge.automation import MmmCoordinator
    from backend.rew_bridge.codec import build_rew_rta_frequency_axis
    from backend.rew_bridge.models import FrequencyResponseData, MeasurementBundle, MeasurementSummary, SweepResult
    from backend.routes_phase2 import _finalize_sweep_snr_and_warnings
    from backend.session.models import ChannelConfig, DriverType, DspChannelState, SpeakerSide, TraceStage, TuningSession
    from backend.session.store import SessionStore

    freqs = np.asarray(build_rew_rta_frequency_axis(48, 48000.0, 16384), dtype=np.float64)
    amb_mag = np.full_like(freqs, 24.0)
    # Loud high-passed tweeter: +25 dB lift above 1.5 kHz, 0 dB lift below 1.5 kHz
    sig_mag = np.where(freqs >= 1500.0, 49.0, 24.0)

    # 1. evaluate_snr strictly evaluates inside [highpass_hz, hi] so out-of-band energy does not penalize.
    res = evaluate_snr(
        signal_freqs_hz=freqs.tolist(),
        signal_spl_db=sig_mag.tolist(),
        ambient_freqs_hz=freqs.tolist(),
        ambient_spl_db=amb_mag.tolist(),
        band_hz=(80.0, 14000.0),
        highpass_hz=1500.0,
    )
    assert res.passed is True
    assert res.eval_band_hz[0] >= 1500.0
    assert res.snr_margin_db is not None and res.snr_margin_db >= 24.0
    assert res.warning is None

    # 2. Verified RTA baseline pass (+25 dB) is NOT overridden to False by a stale post-stop peak < -45 dBFS.
    store = SessionStore(db_path=tmp_path / "sessions.db", projects_dir=tmp_path / "projects")
    ch = ChannelConfig(
        id="FL_Tweeter",
        label="Front Left Tweeter",
        driver_type=DriverType.TWEETER,
        side=SpeakerSide.LEFT,
        pair_key="tweeters",
        min_safe_hz=1500.0,
        dsp_state=DspChannelState(),
    )
    sess = store.create_session(name="t", vehicle="v")
    sess.channels = [ch]
    sess = store.save_session(sess)
    amb_bundle = MeasurementBundle(
        summary=MeasurementSummary(id="amb", title="Ambient"),
        frequency_response=FrequencyResponseData(
            frequencies_hz=freqs.tolist(),
            magnitude_db=amb_mag.tolist(),
            phase_deg=[],
            start_freq_hz=float(freqs[0]),
            ppo=48,
        ),
    )
    amb_trace = store.save_trace(sess.session_id, "cabin_ambient", TraceStage.AMBIENT_BASELINE, amb_bundle, "pro_api", 1)
    sess.ambient_baseline_trace_id = amb_trace.trace_id
    store.save_session(sess)

    sig_bundle = MeasurementBundle(
        summary=MeasurementSummary(id="tw", title="FL_Tweeter_Raw_Pass1"),
        frequency_response=FrequencyResponseData(
            frequencies_hz=freqs.tolist(),
            magnitude_db=sig_mag.tolist(),
            phase_deg=[],
            start_freq_hz=float(freqs[0]),
            ppo=48,
        ),
    )
    snr_out, _, sweep_warn, vol_action = _finalize_sweep_snr_and_warnings(
        store,
        sess,
        sig_bundle,
        ch,
        [],
        sweep_result=SweepResult(
            measurement_id="tw",
            title="FL_Tweeter_Raw_Pass1",
            trigger_method="pro_api",
            elapsed_seconds=1.2,
            input_peak_dbfs=-52.0,
        ),
        highpass_hz=1500.0,
    )
    assert snr_out is not None
    assert snr_out.passed is True
    assert snr_out.snr_margin_db is not None and snr_out.snr_margin_db >= 24.0
    assert sweep_warn is None
    assert vol_action is None

    # 3. MmmCoordinator captures live input peak WHILE pink noise is active instead of reading silent post-stop levels.
    mags = np.full(419, 49.0, dtype=np.float32)
    b64_mag = base64.b64encode(np.asarray(mags, dtype=">f4").tobytes()).decode("ascii")
    rta_data = {"startFreq": 8.7890625, "ppo": 48, "magnitude": b64_mag, "phase": "", "smoothing": "None", "unit": "SPL"}

    class _StatePlayer:
        def __init__(self):
            self.playing = False

        def start(self, **_kwargs):
            self.playing = True

        def stop(self):
            self.playing = False

    player = _StatePlayer()

    def handler(request: httpx.Request) -> httpx.Response:
        p = request.url.path
        if p == "/rta/configuration":
            return httpx.Response(200, json={"message": "ok"})
        if p == "/rta/command":
            return httpx.Response(202, json={"message": "ok"})
        if p == "/rta/status":
            return httpx.Response(200, json={"enabled": True, "running": True})
        if p == "/rta/captured-data":
            return httpx.Response(200, json=rta_data)
        if p.startswith("/input-levels"):
            return httpx.Response(200, json={"inputPeakDbfs": -14.2 if player.playing else -54.0, "clipped": False})
        if p.startswith("/application/"):
            return httpx.Response(200, json={})
        return httpx.Response(404)

    class _DummyUia:
        last_dismissed_warnings = []

        def dismiss_blocking_dialogs(self):
            return 0

        def trigger_rew_rta(self, _action="toggle"):
            return None

    async def run_cap():
        async with RewApiClient("http://rew.mock", transport=httpx.MockTransport(handler)) as c:
            coord = MmmCoordinator(client=c, config=AppConfig(trigger_mode=TriggerMode.AUTO), signal_player=player, uia_trigger=_DummyUia())
            return await coord.capture_mmm(
                label="FL_Tweeter_Raw",
                duration_s=0.06,
                averages=12,
                level_dbfs=-20.0,
                signal_type=SignalType.PINK_LEFT,
                play_pink_noise=True,
                highpass_hz=1500.0,
            )

    cap_res, _ = asyncio.run(run_cap())
    assert cap_res.input_peak_dbfs == -14.2


def test_window_management_minimizes_rew_and_never_steals_third_party_focus():
    from backend.rew_bridge.automation import WindowsUiaSweepTrigger, minimize_rew_window

    min_calls: list[int] = []
    iconic_after = [False, True]

    ok = minimize_rew_window(
        retries=3,
        delay_s=0.0,
        discover_fn=lambda: (2001, {555}, [(2001, 555, "REW V5.40 Beta 152")]),
        minimize_fn=lambda h: min_calls.append(h),
        is_iconic_fn=lambda _h: iconic_after.pop(0) if iconic_after else True,
        sleep_fn=lambda _s: None,
    )
    assert ok is True
    assert min_calls == [2001, 2001]

    # Do NOT steal focus if user Alt-Tabbed to a third-party app (e.g. Helix DSP tool hwnd 9001 != REW)
    focused: list[int] = []
    restored_other = WindowsUiaSweepTrigger._restore_foreground_hwnd(
        1001,
        foreground_hwnd_fn=lambda: 9001,
        discover_fn=lambda: (2001, {555}, [(2001, 555, "REW V5.40 Beta 152")]),
        focus_fn=lambda h: focused.append(h) or True,
    )
    assert restored_other is False
    assert focused == []

    # DO restore UTT if REW (2001) currently holds foreground
    restored_rew = WindowsUiaSweepTrigger._restore_foreground_hwnd(
        1001,
        foreground_hwnd_fn=lambda: 2001,
        discover_fn=lambda: (2001, {555}, [(2001, 555, "REW V5.40 Beta 152")]),
        focus_fn=lambda h: focused.append(h) or True,
    )
    assert restored_rew is True
    assert focused == [1001]


def test_nearfield_crossover_only_thd_hard_floor_and_forgotten_dsp_change_detection():
    import numpy as np
    from backend.acoustic.distortion import (
        analyze_nearfield_distortion,
        compute_nearfield_sweep_start_hz,
        detect_forgotten_dsp_hpf_change,
    )
    from backend.session.models import DriverType

    # Tweeter safe sweep start never drops down to full-range 20 Hz
    assert compute_nearfield_sweep_start_hz(DriverType.TWEETER, 1500.0, 2500.0) >= 1500.0

    # High upper-band THD (> 3.5 kHz) must NOT force raising tweeter HPF above 2500 Hz
    freqs = np.geomspace(800.0, 16000.0, 60).tolist()
    thd = [0.6 if f <= 3600.0 else 6.5 for f in freqs]
    res = analyze_nearfield_distortion(
        frequencies_hz=freqs,
        thd_percent=thd,
        driver_type=DriverType.TWEETER,
        min_safe_hz=1500.0,
        current_hpf_hz=2500.0,
    )
    assert res.action == "lower"
    assert res.recommended_hpf_hz < 2500.0
    assert res.recommended_hpf_hz >= 1500.0
    assert "Lower HPF:" in res.action_summary

    # At tweeter hard safety floor (1500 Hz) with clean crossover THD -> hold at 1500 Hz
    hold_res = analyze_nearfield_distortion(
        frequencies_hz=freqs,
        thd_percent=thd,
        driver_type=DriverType.TWEETER,
        min_safe_hz=800.0,
        current_hpf_hz=1200.0,
    )
    assert hold_res.recommended_hpf_hz >= 1500.0
    assert hold_res.action == "hold"

    # Forgotten DSP HPF change detector flags unchanged acoustic skirt after HPF changed 2500 -> 1800 Hz
    fr_freqs = np.geomspace(400.0, 16000.0, 80)
    lr4_2500 = 80.0 + 20.0 * np.log10(np.maximum(((fr_freqs / 2500.0) ** 4) / (1.0 + (fr_freqs / 2500.0) ** 4), 1e-4))
    warn = detect_forgotten_dsp_hpf_change(
        2500.0,
        1800.0,
        fr_freqs.tolist(),
        lr4_2500.tolist(),
        fr_freqs.tolist(),
        lr4_2500.tolist(),
    )
    assert warn is not None and "forgot to update the HPF" in warn


def test_persisted_snr_warnings_step2_completion_copy_and_etc_impulse_payload(tmp_path):
    from fastapi.testclient import TestClient
    import numpy as np
    import pytest
    from backend.acoustic.safety import evaluate_sweep_snr_and_headroom
    from backend.acoustic.snr import LOW_SNR_WARNING
    from backend.app import create_app
    from backend.config import AppConfig
    from backend.rew_bridge.models import ImpulseResponseData, MeasurementBundle, MeasurementSummary
    from backend.session.models import TraceStage
    from backend.session.store import SessionStore

    assert "repeat all sweeps" in LOW_SNR_WARNING.lower()
    low_rep = evaluate_sweep_snr_and_headroom(channel_label="Tweeter", peak_dbfs=-50.0)
    assert low_rep.warnings and "repeat all sweeps" in low_rep.warnings[0].lower()

    store = SessionStore(db_path=tmp_path / "sessions.db", projects_dir=tmp_path / "projects")
    sess = store.create_session(name="PersistTest", vehicle="Car", topology_preset="front_2way")
    # Save synthetic impulse trace with direct arrival at 2.0 ms + reflection at +3.0 ms (-8 dB)
    sr = 48000.0
    n_samples = 1200
    ir = np.zeros(n_samples, dtype=np.float32)
    p0 = int(round(0.002 * sr))
    p1 = int(round(0.005 * sr))
    ir[p0] = 1.0
    ir[p1] = 0.40  # ~ -8.0 dB reflection at +3.0 ms
    bundle = MeasurementBundle(
        summary=MeasurementSummary(id="m1", title="FL_Tweeter_Raw_Pass1"),
        impulse_response=ImpulseResponseData(
            samples=ir.tolist(),
            sample_interval_s=1.0 / sr,
            start_time_s=0.0,
            peak_time_ms=2.0,
        ),
    )
    tr = store.save_trace(
        sess.session_id,
        sess.channels[0].id,
        TraceStage.RAW,
        bundle,
        snr_passed=False,
        snr_margin_db=6.2,
        snr_warning=LOW_SNR_WARNING,
    )
    listed = store.list_traces(sess.session_id)
    assert len(listed) == 1
    assert listed[0].snr_passed is False
    assert listed[0].snr_margin_db == 6.2
    assert listed[0].snr_warning == LOW_SNR_WARNING

    app = create_app(AppConfig())
    app.state.store = store
    with TestClient(app) as client:
        plot_resp = client.get(f"/api/sessions/{sess.session_id}/traces/{tr.trace_id}/plot")
        assert plot_resp.status_code == 200
        imp = plot_resp.json()["impulse"]
        assert imp["polarity"] == "+"
        assert imp["distance_cm"] == pytest.approx(68.6, abs=0.2)
        assert len(imp["etc_times_ms"]) > 10 and len(imp["etc_times_ms"]) == len(imp["etc_db"])
        assert any(abs(rf["time_ms"] - 3.0) <= 0.25 and rf["level_db"] >= -10.0 for rf in imp["early_reflections"])

        # Step 2 mock captures mark step 2 completed once ambient + all channels exist
        amb = client.post(f"/api/sessions/{sess.session_id}/measure/ambient", json={"duration_s": 0.1, "use_mock": True})
        assert amb.status_code == 200
        for ch in sess.channels:
            raw_r = client.post(
                f"/api/sessions/{sess.session_id}/measure/raw",
                json={"channel_id": ch.id, "use_mock": True},
            )
            assert raw_r.status_code == 200
        sess_after = client.get(f"/api/sessions/{sess.session_id}").json()
        assert 2 in sess_after["completed_steps"]


def test_rew_offline_guard_returns_structured_launch_prompt(tmp_path):
    from fastapi.testclient import TestClient
    import httpx
    from backend.app import create_app
    from backend.config import AppConfig
    from backend.session.store import SessionStore

    class _OfflineTransport(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("Connection refused", request=request)

    app = create_app(AppConfig())
    app.state.store = SessionStore(db_path=tmp_path / "sessions.db", projects_dir=tmp_path / "projects")
    app.state.rew_transport = _OfflineTransport()

    with TestClient(app) as client:
        sess = client.post("/api/sessions", json={"name": "OfflineTest", "vehicle": "Car"}).json()
        sid = sess["session_id"]
        ch_id = sess["channels"][0]["id"]

        for method, path, body in (
            ("POST", "/api/rew/sweep", {"label": "test"}),
            ("POST", f"/api/sessions/{sid}/measure/ambient", {"duration_s": 0.5, "use_mock": False}),
            ("POST", f"/api/sessions/{sid}/measure/raw", {"channel_id": ch_id, "use_mock": False}),
            (
                "POST",
                f"/api/sessions/{sid}/measure/nearfield",
                {"channel_id": ch_id, "start_freq_hz": 1200, "end_freq_hz": 20000, "use_mock": False},
            ),
            (
                "POST",
                f"/api/sessions/{sid}/measure/listening-position",
                {"channel_id": ch_id, "start_freq_hz": 1200, "end_freq_hz": 20000, "use_mock": False},
            ),
        ):
            resp = client.request(method, path, json=body)
            assert resp.status_code == 503, f"Expected 503 on {path}, got {resp.status_code}: {resp.text}"
            data = resp.json()
            assert data["rew_not_running"] is True
            assert "Please launch REW first in the Setup tab." in data["detail"]


def test_post_sweep_snr_popup_dismiss_and_silent_background_measure(monkeypatch):
    from backend.rew_bridge import automation

    assert not automation._is_blocking_dialog_title("REW V5.40 Beta 152")
    assert not automation._is_blocking_dialog_title("Make a measurement")
    assert not automation._is_blocking_dialog_title("Measure")
    assert not automation._is_blocking_dialog_title("Measurement")
    assert not automation._is_blocking_dialog_title("Measuring...")
    assert automation._is_blocking_dialog_title("Low SNR on measurement")
    assert automation._is_blocking_dialog_title("Measurement warning")

    seen_buttons: list[tuple[int, str, tuple[str, ...]]] = []

    def _fake_click(pid: int, title: str, buttons: tuple[str, ...]) -> bool:
        seen_buttons.append((pid, title, buttons))
        return True

    trig = automation.WindowsUiaSweepTrigger()
    monkeypatch.setattr(automation.os, "name", "nt")
    closed = trig.dismiss_blocking_dialogs(
        enum_fn=lambda: [
            (2001, 555, "REW V5.40 Beta 152"),
            (2002, 555, "Make a measurement"),
            (2005, 555, "Measure"),
            (2006, 555, "Measurement"),
            (2007, 555, "Measuring..."),
            (2003, 555, "Low SNR warning"),
            (2004, 555, "Headroom alert"),
        ],
        click_fn=_fake_click,
    )
    assert closed == 2
    assert len(seen_buttons) == 2
    assert all("Yes" in btns and "OK" in btns and "Continue" in btns for _, _, btns in seen_buttons)
    assert len(trig.last_dismissed_warnings) == 2

    # When Measure dialog is already open and UIA InvokePattern succeeds, REW is never forced to foreground
    fg_calls: list[int] = []
    min_calls: list[int] = []
    monkeypatch.setattr(automation, "_discover_rew_windows", lambda: (2001, {555}, [(2001, 555, "REW V5.40 Beta 152")]))
    monkeypatch.setattr(automation, "_check_uipi_elevation_mismatch", lambda _pid: None)
    monkeypatch.setattr(automation, "_enum_visible_windows", lambda: [(2001, 555, "REW V5.40 Beta 152"), (2002, 555, "Make a measurement")])
    monkeypatch.setattr(automation, "_ensure_foreground", lambda hwnd: fg_calls.append(hwnd) or True)
    monkeypatch.setattr(automation, "_safe_minimize_rew", lambda hwnd: min_calls.append(hwnd) or True)
    monkeypatch.setattr(automation.ctypes.windll.user32, "IsIconic", lambda _h: False, raising=False)
    monkeypatch.setattr(trig, "dismiss_blocking_dialogs", lambda: 0)
    monkeypatch.setattr(trig, "_try_pywinauto_invoke", lambda _pid, _re, _btns: True)
    monkeypatch.setattr(trig, "_get_foreground_hwnd", lambda: 9001)
    monkeypatch.setattr(automation.time, "sleep", lambda _s: None)

    trig.trigger_rew_measure()
    assert fg_calls == []
    assert min_calls == [2001]


def test_hpf_thd_nonlinear_curve_fit_and_early_reflection_inches(tmp_path):
    from fastapi.testclient import TestClient
    import numpy as np
    import pytest
    from backend.acoustic.distortion import fit_hpf_thd_curve
    from backend.app import create_app
    from backend.config import AppConfig
    from backend.rew_bridge.models import ImpulseResponseData, MeasurementBundle, MeasurementSummary
    from backend.session.models import TraceStage
    from backend.session.store import SessionStore

    pts = [(1500.0, 5.2), (1800.0, 2.8), (2200.0, 1.4), (2800.0, 0.7)]
    fit = fit_hpf_thd_curve(pts, optimal_min_pct=0.3, optimal_max_pct=1.5)
    assert fit["fitted"] is True
    assert len(fit["curve_points"]) == 36
    assert fit["optimal_entry_hz"] is not None
    assert 1900.0 <= fit["optimal_entry_hz"] <= 2450.0

    store = SessionStore(db_path=tmp_path / "sessions.db", projects_dir=tmp_path / "projects")
    sess = store.create_session(name="ReflIn", vehicle="Car", topology_preset="2way_front_sub")
    sr = 48000.0
    ir = np.zeros(1200, dtype=np.float32)
    p0 = int(round(0.002 * sr))
    p1 = int(round(0.00225 * sr))  # +0.25 ms immediate boundary reflection (~8.6 cm / 3.4 in)
    p2 = int(round(0.0026 * sr))   # +0.60 ms boundary reflection (~20.6 cm / 8.1 in)
    ir[p0] = 1.0
    ir[p1] = 0.45
    ir[p2] = 0.42
    tr = store.save_trace(
        sess.session_id,
        sess.channels[0].id,
        TraceStage.LP_TA_PASS1,
        MeasurementBundle(
            summary=MeasurementSummary(id="m_ref", title="FL_Tweeter_LP_TA_Pass1"),
            impulse_response=ImpulseResponseData(samples=ir.tolist(), sample_interval_s=1.0 / sr, start_time_s=0.0, peak_time_ms=2.0),
        ),
    )
    app = create_app(AppConfig())
    app.state.store = store
    with TestClient(app) as client:
        resp = client.get(f"/api/sessions/{sess.session_id}/traces/{tr.trace_id}/plot")
        assert resp.status_code == 200
        refs = resp.json()["impulse"]["early_reflections"]
        assert any(0.15 <= rf["time_ms"] <= 0.35 and rf["distance_delta_in"] == pytest.approx(rf["distance_delta_cm"] / 2.54, abs=0.2) for rf in refs)


def test_iterate_mode_crossover_slopes_and_hpf_slope_recalc(tmp_path):
    from fastapi.testclient import TestClient
    import numpy as np
    from backend.app import create_app
    from backend.config import AppConfig
    from backend.rew_bridge.models import FrequencyResponseData, MeasurementBundle, MeasurementSummary
    from backend.session.models import TraceStage
    from backend.session.store import SessionStore

    store = SessionStore(db_path=tmp_path / "sessions.db", projects_dir=tmp_path / "projects")
    app = create_app(AppConfig())
    app.state.store = store

    with TestClient(app) as client:
        sess = client.post(
            "/api/sessions",
            json={"name": "IterXO", "vehicle": "Car", "topology_preset": "2way_front_sub", "tuning_mode": "iterate"},
        ).json()
        sid = sess["session_id"]
        fl_tw = next(c["id"] for c in sess["channels"] if c["id"] == "FL_Tweeter")
        fl_mb = next(c["id"] for c in sess["channels"] if c["id"] == "FL_Midbass")

        # Save Iterate Mode crossovers with 12 dB/oct BW and Bypass (0) LPF
        baseline_resp = client.post(
            f"/api/sessions/{sid}/baseline-dsp",
            json={
                "channels": [
                    {
                        "channel_id": fl_tw,
                        "hpf_hz": 2500.0,
                        "hpf_slope_db": 12,
                        "hpf_type": "Butterworth",
                        "lpf_slope_db": 0,
                    },
                    {
                        "channel_id": fl_mb,
                        "hpf_hz": 80.0,
                        "hpf_slope_db": 36,
                        "hpf_type": "Linkwitz-Riley",
                        "lpf_hz": 2500.0,
                        "lpf_slope_db": 48,
                        "lpf_type": "Linkwitz-Riley",
                    },
                ],
                "set_iterate_mode": True,
            },
        )
        assert baseline_resp.status_code == 200
        updated_sess = baseline_resp.json()
        tw_state = next(c["dsp_state"] for c in updated_sess["channels"] if c["id"] == fl_tw)
        mb_state = next(c["dsp_state"] for c in updated_sess["channels"] if c["id"] == fl_mb)
        assert tw_state["hpf_hz"] == 2500.0
        assert tw_state["hpf_slope_db"] == 12
        assert tw_state["hpf_type"] == "Butterworth"
        assert tw_state["lpf_hz"] is None and tw_state["lpf_slope_db"] == 0
        assert mb_state["hpf_slope_db"] == 36 and mb_state["lpf_slope_db"] == 48

        # Store a raw trace exhibiting ~12 dB/oct natural rolloff below 2000 Hz so recalculate_hpf_slope recommends 12 dB/oct BW
        freqs = np.geomspace(200.0, 18000.0, 120)
        mags = np.where(freqs < 2000.0, 80.0 - 12.0 * np.log2(2000.0 / freqs), 80.0)
        store.save_trace(
            sid,
            fl_tw,
            TraceStage.RAW,
            MeasurementBundle(
                summary=MeasurementSummary(id="raw1", title="FL_Tweeter_Raw_Pass1"),
                frequency_response=FrequencyResponseData(frequencies_hz=freqs.tolist(), magnitude_db=mags.tolist(), phase_deg=[0.0] * len(freqs), start_freq_hz=200.0),
            ),
        )
        recalc = client.post(
            f"/api/sessions/{sid}/recalculate-hpf-slope",
            json={"channel_id": fl_tw, "hpf_hz": 1800.0},
        )
        assert recalc.status_code == 200
        rdata = recalc.json()
        assert rdata["hpf_hz"] == 1800.0
        assert rdata["electrical_slope_db"] == 12
        assert rdata["electrical_type"] == "Butterworth"
        assert rdata["natural_rolloff_db_per_oct"] >= 9.0


def test_strictly_non_activating_measure_and_rta_triggers(monkeypatch):
    from backend.rew_bridge import automation

    trig = automation.WindowsUiaSweepTrigger()
    monkeypatch.setattr(automation.os, "name", "nt")
    monkeypatch.setattr(automation, "_discover_rew_windows", lambda: (2001, {555}, [(2001, 555, "REW V5.40 Beta 152")]))
    monkeypatch.setattr(automation, "_check_uipi_elevation_mismatch", lambda _pid: None)
    monkeypatch.setattr(
        automation,
        "_enum_visible_windows",
        lambda: [(2001, 555, "REW V5.40 Beta 152"), (2002, 555, "Make a measurement"), (2003, 555, "RTA 1/48")],
    )
    fg_calls: list[str] = []
    monkeypatch.setattr(automation, "_ensure_foreground", lambda *_a, **_kw: fg_calls.append("ensure") or True)
    monkeypatch.setattr(automation, "_focus_hwnd", lambda *_a, **_kw: fg_calls.append("focus") or True)
    monkeypatch.setattr(automation, "_safe_minimize_rew", lambda *_a, **_kw: True)
    monkeypatch.setattr(automation.ctypes.windll.user32, "IsIconic", lambda _h: True, raising=False)
    monkeypatch.setattr(trig, "dismiss_blocking_dialogs", lambda: 0)
    monkeypatch.setattr(trig, "_try_pywinauto_invoke", lambda _pid, _re, _btns: True)
    monkeypatch.setattr(automation.time, "sleep", lambda _s: None)

    trig.trigger_rew_measure()
    trig.trigger_rew_rta("start")
    assert fg_calls == []


def test_auto_delete_rew_measurement_after_save_and_close_owned_rew_only(tmp_path, monkeypatch):
    import asyncio
    from fastapi.testclient import TestClient
    import httpx
    import pytest
    from backend.app import create_app
    from backend.config import AppConfig
    from backend.rew_bridge import launcher
    from backend.rew_bridge.automation import SweepTriggerBackend
    from backend.rew_bridge.mock_rew import create_mock_rew_app
    from backend.session.store import SessionStore

    mock_rew = create_mock_rew_app(pro_licensed=False)
    transport = httpx.ASGITransport(app=mock_rew)
    store = SessionStore(db_path=tmp_path / "sessions.db", projects_dir=tmp_path / "projects")
    app = create_app(AppConfig())
    app.state.store = store
    app.state.rew_transport = transport

    class _SimTrigger(SweepTriggerBackend):
        def dismiss_blocking_dialogs(self) -> int:
            return 0

        def trigger_rew_measure(self) -> None:
            mock_rew.state.add_synthetic_measurement(title="Temp_REW_Slot")

        def trigger_rew_rta(self, action: str = "toggle") -> None:
            pass

    app.state.rew_uia_trigger = _SimTrigger()

    with TestClient(app) as client:
        sess = client.post("/api/sessions", json={"name": "CleanupTest", "topology_preset": "stereo_2_0"}).json()
        sid = sess["session_id"]
        ch_id = sess["channels"][0]["id"]

        # Capture in non-mock sim mode -> must persist locally AND delete REW sidebar measurement
        resp = client.post(
            f"/api/sessions/{sid}/measure/listening-position",
            json={"channel_id": ch_id, "start_freq_hz": 120, "end_freq_hz": 20000, "use_mock": False},
        )
        assert resp.status_code == 200
        assert len(store.list_traces(sid)) == 1

        async def _remaining():
            async with httpx.AsyncClient(base_url="http://rew.sim", transport=transport) as c:
                return (await c.get("/measurements")).json()

        assert asyncio.run(_remaining()) == {}

        # If local store.save_trace raises, measurement must NOT be deleted from REW
        def _boom(*_a, **_kw):
            raise RuntimeError("disk full")

        monkeypatch.setattr(store, "save_trace", _boom)
        with pytest.raises(RuntimeError, match="disk full"):
            client.post(
                f"/api/sessions/{sid}/measure/listening-position",
                json={"channel_id": ch_id, "start_freq_hz": 120, "end_freq_hz": 20000, "use_mock": False},
            )
        assert len(asyncio.run(_remaining())) == 1

    # Owned REW shutdown leaves external REW untouched and closes only owned PID/Popen
    launcher._owned_rew_process = None
    launcher._owned_rew_pid = None
    assert launcher.close_owned_rew() is False

    class _FakeProc:
        pid = 4321
        terminated = False

        def poll(self):
            return 0 if self.terminated else None

        def terminate(self):
            self.terminated = True

        def wait(self, timeout=None):
            return 0

    closed_hwnds: list[int] = []
    terminate_calls = 0
    fake_proc = _FakeProc()
    orig_term = fake_proc.terminate

    def _count_term():
        nonlocal terminate_calls
        terminate_calls += 1
        orig_term()

    fake_proc.terminate = _count_term
    launcher._owned_rew_process = fake_proc
    launcher._owned_rew_pid = 4321
    monkeypatch.setattr(launcher.os, "name", "nt")
    ok = launcher.close_owned_rew(
        timeout_s=0.1,
        enum_fn=lambda: [(100, 4321, "REW UTT"), (200, 9999, "REW External")],
        post_close_fn=lambda h: closed_hwnds.append(h),
    )
    assert ok is True
    assert closed_hwnds == [100]
    assert launcher._owned_rew_process is None
    assert launcher._owned_rew_pid is None
    assert terminate_calls <= 1
    # Strict idempotency across lifespan, atexit, and desktop/main teardown calls
    assert launcher.close_owned_rew(timeout_s=0.1, enum_fn=lambda: [(100, 4321, "REW UTT")], post_close_fn=lambda h: closed_hwnds.append(h)) is False
    assert launcher.close_owned_rew(timeout_s=0.1, enum_fn=lambda: [(100, 4321, "REW UTT")], post_close_fn=lambda h: closed_hwnds.append(h)) is False
    assert closed_hwnds == [100]
    assert terminate_calls <= 1


def test_minimized_java_swing_uia_show_no_activate_fallback(monkeypatch):
    from backend.rew_bridge import automation

    trig = automation.WindowsUiaSweepTrigger()
    monkeypatch.setattr(automation.os, "name", "nt")
    monkeypatch.setattr(automation, "_discover_rew_windows", lambda: (2001, {555}, [(2001, 555, "REW V5.40 Beta 152")]))
    monkeypatch.setattr(automation, "_check_uipi_elevation_mismatch", lambda _pid: None)
    monkeypatch.setattr(
        automation,
        "_enum_visible_windows",
        lambda: [(2001, 555, "REW V5.40 Beta 152"), (2002, 555, "Make a measurement"), (2003, 555, "RTA 1/48")],
    )
    fg_calls: list[str] = []
    monkeypatch.setattr(automation, "_ensure_foreground", lambda *_a, **_kw: fg_calls.append("ensure") or True)
    monkeypatch.setattr(automation, "_focus_hwnd", lambda *_a, **_kw: fg_calls.append("focus") or True)
    minimized_calls: list[int] = []
    monkeypatch.setattr(automation, "_safe_minimize_rew", lambda hwnd, **_kw: minimized_calls.append(hwnd) or True)
    show_calls: list[tuple[int, int]] = []
    monkeypatch.setattr(automation.ctypes.windll.user32, "IsIconic", lambda _h: True, raising=False)
    monkeypatch.setattr(
        automation.ctypes.windll.user32,
        "ShowWindow",
        lambda hwnd, flag: show_calls.append((hwnd, flag)) or True,
        raising=False,
    )
    monkeypatch.setattr(trig, "dismiss_blocking_dialogs", lambda: 0)
    monkeypatch.setattr(automation.time, "sleep", lambda _s: None)

    attempts: dict[tuple[str, tuple[str, ...]], int] = {}

    def _flaky_when_minimized(_pid, title_re, btns):
        key = (title_re, tuple(btns))
        attempts[key] = attempts.get(key, 0) + 1
        return attempts[key] >= 2

    monkeypatch.setattr(trig, "_try_pywinauto_invoke", _flaky_when_minimized)

    trig.trigger_rew_measure()
    trig.trigger_rew_rta("start")
    assert fg_calls == []
    assert (2002, automation._SW_SHOWNOACTIVATE) in show_calls
    assert (2003, automation._SW_SHOWNOACTIVATE) in show_calls
    assert all(flag == automation._SW_SHOWNOACTIVATE for _h, flag in show_calls)
    assert minimized_calls == [2001, 2001]


def test_eq_only_mode_2_0_2_1_crossovers_and_equalizer_apo_export(tmp_path):
    from fastapi.testclient import TestClient
    import numpy as np
    from backend.app import create_app
    from backend.config import AppConfig
    from backend.rew_bridge.models import FrequencyResponseData, MeasurementBundle, MeasurementSummary
    from backend.session.models import TraceStage
    from backend.session.store import SessionStore

    store = SessionStore(db_path=tmp_path / "sessions.db", projects_dir=tmp_path / "projects")
    app = create_app(AppConfig())
    app.state.store = store

    with TestClient(app) as client:
        # 2.0 Full-Range + flat_studio target in eq_only Iterate submode
        s20 = client.post(
            "/api/sessions",
            json={
                "name": "Desk 2.0",
                "topology_preset": "stereo_2_0",
                "tuning_mode": "eq_only",
                "eq_only_submode": "iterate",
            },
        ).json()
        assert s20["tuning_mode"] == "eq_only"
        assert s20["eq_only_submode"] == "iterate"
        assert [c["id"] for c in s20["channels"]] == ["FL_Main", "FR_Main"]

        # Switch to 2.1 + flat_studio target + manual crossover handoff (Main HPF 80 Hz / Sub LPF 80 Hz)
        s21 = client.patch(
            f"/api/sessions/{s20['session_id']}/topology",
            json={"topology_preset": "stereo_2_1", "dsp_mode": "manual"},
        ).json()
        assert [c["id"] for c in s21["channels"]] == ["FL_Main", "FR_Main", "Subwoofer"]

        s21_tgt = client.patch(
            f"/api/sessions/{s20['session_id']}/target-curve",
            json={"target_curve_id": "flat_studio", "max_boost_db": 3.0},
        ).json()
        assert s21_tgt["selected_target_curve_id"] == "flat_studio"

        # Save manual crossovers keeping tuning_mode="eq_only"
        xo_resp = client.post(
            f"/api/sessions/{s20['session_id']}/baseline-dsp",
            json={
                "channels": [
                    {"channel_id": "FL_Main", "hpf_hz": 80.0, "hpf_slope_db": 24},
                    {"channel_id": "FR_Main", "hpf_hz": 80.0, "hpf_slope_db": 24},
                    {"channel_id": "Subwoofer", "lpf_hz": 80.0, "lpf_slope_db": 24},
                ],
                "set_iterate_mode": False,
            },
        )
        assert xo_resp.status_code == 200
        assert xo_resp.json()["tuning_mode"] == "eq_only"

        # Save synthetic MMM trace for FL_Main with a +6 dB resonance @ 250 Hz and deep drop < 60 Hz
        freqs = np.geomspace(20.0, 20000.0, 240)
        mags = 78.0 + 6.0 * np.exp(-0.5 * ((freqs - 250.0) / 18.0) ** 2) - np.where(freqs < 70.0, 18.0, 0.0)
        store.save_trace(
            s20["session_id"],
            "FL_Main",
            TraceStage.MMM_EQ,
            MeasurementBundle(
                summary=MeasurementSummary(id="mmm_fl", title="FL_Main_MMM_Pass1"),
                frequency_response=FrequencyResponseData(frequencies_hz=freqs.tolist(), magnitude_db=mags.tolist(), phase_deg=[0.0] * len(freqs), start_freq_hz=20.0),
            ),
        )
        eq_resp = client.post(
            f"/api/sessions/{s20['session_id']}/solve/eq",
            json={"channel_id": "FL_Main", "target_curve_id": "flat_studio"},
        )
        assert eq_resp.status_code == 200
        bands = eq_resp.json()["bands"]
        assert all(b["freq_hz"] >= 70.0 or b["gain_db"] <= 0.0 for b in bands)

        apo_resp = client.get(f"/api/sessions/{s20['session_id']}/export/equalizer-apo")
        assert apo_resp.status_code == 200
        text = apo_resp.text
        assert "Channel: L\n" in text and "Channel: R\n" in text and "Channel: LFE\n" in text
        assert "Channel: SUB" not in text
        assert "Channel: FL_Main" not in text and "Channel: FR_Main" not in text
        assert "Filter: ON PK" in text

        # Verify iterative refinement keeps Pass 1 EQ and appends a Pass 2 Additive Refinement block
        mags_r = 78.0 + 5.5 * np.exp(-0.5 * ((freqs - 320.0) / 22.0) ** 2) - np.where(freqs < 70.0, 18.0, 0.0)
        store.save_trace(
            s20["session_id"],
            "FR_Main",
            TraceStage.MMM_EQ,
            MeasurementBundle(
                summary=MeasurementSummary(id="mmm_fr", title="FR_Main_MMM_Pass1"),
                frequency_response=FrequencyResponseData(frequencies_hz=freqs.tolist(), magnitude_db=mags_r.tolist(), phase_deg=[0.0] * len(freqs), start_freq_hz=20.0),
            ),
        )
        p1_all = client.post(
            f"/api/sessions/{s20['session_id']}/solve/eq-all",
            json={"target_curve_id": "flat_studio", "append_refinement": False},
        )
        assert p1_all.status_code == 200
        p1_fl_bands = [
            f"Filter: ON PK Fc {b['freq_hz']:.1f} Hz Gain {b['gain_db']:+.2f} dB Q {b['q']:.2f}"
            for b in p1_all.json()["session"]["peq_bands_by_channel"]["FL_Main"]
        ]
        assert len(p1_fl_bands) >= 1

        # Simulate Re-measure & Refine: clear MMM_EQ while preserving Pass 1 PEQ, measure Pass 2 residual, solve with append_refinement=True
        del_resp = client.delete(
            f"/api/sessions/{s20['session_id']}/channels/FL_Main/mmm-traces?preserve_peq=true"
        )
        assert del_resp.status_code == 200
        assert len(del_resp.json()["session"]["peq_bands_by_channel"]["FL_Main"]) == len(p1_fl_bands)
        mags_p2 = 78.0 + 5.5 * np.exp(-0.5 * ((freqs - 820.0) / 160.0) ** 2) - np.where(freqs < 70.0, 18.0, 0.0)
        store.save_trace(
            s20["session_id"],
            "FL_Main",
            TraceStage.MMM_EQ,
            MeasurementBundle(
                summary=MeasurementSummary(id="mmm_fl_p2", title="FL_Main_MMM_Pass2"),
                frequency_response=FrequencyResponseData(frequencies_hz=freqs.tolist(), magnitude_db=mags_p2.tolist(), phase_deg=[0.0] * len(freqs), start_freq_hz=20.0),
            ),
        )
        p2_all = client.post(
            f"/api/sessions/{s20['session_id']}/solve/eq-all",
            json={"target_curve_id": "flat_studio", "append_refinement": True},
        )
        assert p2_all.status_code == 200
        stacked_fl = p2_all.json()["session"]["peq_bands_by_channel"]["FL_Main"]
        assert len(stacked_fl) > len(p1_fl_bands)
        assert any(b["pass_number"] == 1 for b in stacked_fl)
        assert any(b["pass_number"] == 2 for b in stacked_fl)

        apo_refined = client.get(f"/api/sessions/{s20['session_id']}/export/equalizer-apo").text
        assert "# --- Pass 1 ---" in apo_refined
        assert "# --- Pass 2 (Additive Refinement) ---" in apo_refined
        for line in p1_fl_bands:
            assert line in apo_refined


def test_mode_switch_isolates_5ch_normal_topology_from_2ch_eq_only(tmp_path):
    from fastapi.testclient import TestClient
    from backend.app import create_app
    from backend.config import AppConfig
    from backend.session.store import SessionStore

    store = SessionStore(db_path=tmp_path / "sessions.db", projects_dir=tmp_path / "projects")
    app = create_app(AppConfig())
    app.state.store = store

    with TestClient(app) as client:
        # 1) Create 5-speaker normal session (2way_front_sub) and customize DSP / step progress
        s_norm = client.post(
            "/api/sessions",
            json={"name": "5Ch Car", "topology_preset": "2way_front_sub", "tuning_mode": "fresh"},
        ).json()
        sid = s_norm["session_id"]
        assert len(s_norm["channels"]) == 5
        normal_ids = [c["id"] for c in s_norm["channels"]]

        client.patch(
            f"/api/sessions/{sid}/channels/FL_Tweeter/dsp",
            json={"hpf_hz": 2800.0, "hpf_slope_db": 24, "delay_ms": 0.42},
        )
        client.patch(f"/api/sessions/{sid}", json={"current_step": 7, "completed_steps": [0, 1, 2, 3, 4, 5, 6]})

        # 2) Switch to EQ Only -> must start at Step 0 Setup with isolated 2-speaker stereo_2_0 topology
        s_eq = client.patch(
            f"/api/sessions/{sid}",
            json={"tuning_mode": "eq_only", "eq_only_submode": "fresh", "current_step": 0},
        ).json()
        assert s_eq["tuning_mode"] == "eq_only"
        assert s_eq["current_step"] == 0
        assert s_eq["topology_preset"] == "stereo_2_0"
        assert [c["id"] for c in s_eq["channels"]] == ["FL_Main", "FR_Main"]

        # 3) Simulate Step 0 Setup save passing eq_only channels (should mark Step 0 done and preserve channels)
        s_step0 = client.patch(
            f"/api/sessions/{sid}/topology",
            json={
                "topology_preset": s_eq["topology_preset"],
                "dsp_mode": "manual",
                "input_device": None,
                "output_device": None,
                "channels": s_eq["channels"],
            },
        ).json()
        assert 0 in s_step0["completed_steps"]
        assert s_step0["current_step"] >= 1
        assert [c["id"] for c in s_step0["channels"]] == ["FL_Main", "FR_Main"]

        # 4) Switch back to Fresh/Iterate Normal -> all 5 speakers, DSP, and Step 7 state must restore cleanly
        s_back = client.patch(f"/api/sessions/{sid}", json={"tuning_mode": "iterate"}).json()
        assert s_back["tuning_mode"] == "iterate"
        assert s_back["topology_preset"] == "2way_front_sub"
        assert [c["id"] for c in s_back["channels"]] == normal_ids
        assert s_back["current_step"] == 7
        tw = next(c for c in s_back["channels"] if c["id"] == "FL_Tweeter")
        assert tw["dsp_state"]["hpf_hz"] == 2800.0
        assert tw["dsp_state"]["delay_ms"] == 0.42


def test_eq_chart_passband_y_axis_ignores_sub_passband_rolloff():
    import json
    import shutil
    import subprocess
    from pathlib import Path

    import re

    node_exe = shutil.which("node")
    assert node_exe is not None, "node is required to verify eqChartUtils.ts"
    ver_out = subprocess.check_output([node_exe, "--version"], text=True).strip()
    ver_match = re.match(r"v?(\d+)\.(\d+)", ver_out)
    node_ver = (int(ver_match.group(1)), int(ver_match.group(2))) if ver_match else (22, 14)
    node_flags = ["--experimental-strip-types"] if node_ver < (22, 18) else []
    util_uri = Path("frontend/src/components/eqChartUtils.ts").resolve().as_uri()
    js_script = (
        f"import {{ computePassbandEqYAxis }} from {json.dumps(util_uri)};\n"
        "const freqs = [20, 30, 45, 65, 100, 250, 500, 1000, 4000, 10000, 16000];\n"
        "const raw = [-18, -12, 12, 46, 51, 53, 50, 52, 49, 48, 45];\n"
        "const tgt = [50, 50, 50, 50, 50, 49, 49, 49, 48, 47, 46];\n"
        "const pred = [-18, -12, 12, 48, 50, 50, 49, 49, 48, 47, 46];\n"
        "const outNoHpf = computePassbandEqYAxis({ freqs, rawDb: raw, targetDb: tgt, predictedDb: pred });\n"
        "const outHpf65 = computePassbandEqYAxis({ freqs, rawDb: raw, targetDb: tgt, predictedDb: pred, hpfHz: 65 });\n"
        "console.log(JSON.stringify({ outNoHpf, outHpf65 }));\n"
    )
    proc = subprocess.run(
        [node_exe, *node_flags, "--input-type=module", "-e", js_script],
        capture_output=True,
        text=True,
        check=True,
    )
    res = json.loads(proc.stdout.strip())
    assert res["outNoHpf"]["minDb"] >= 25
    assert res["outNoHpf"]["maxDb"] <= 65
    assert res["outNoHpf"]["spanDb"] <= 40
    assert res["outHpf65"]["minDb"] >= 35
    assert res["outHpf65"]["spanDb"] <= 35


def test_save_equalizer_apo_endpoint_writes_file_to_disk(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    import numpy as np
    from backend.app import create_app
    from backend.config import AppConfig
    from backend.rew_bridge.models import FrequencyResponseData, MeasurementBundle, MeasurementSummary
    from backend.session.models import TraceStage
    from backend.session.store import SessionStore

    monkeypatch.setenv("UTT_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("REW_CAR_TUNER_DATA_DIR", str(tmp_path))
    store = SessionStore(db_path=tmp_path / "sessions.db", projects_dir=tmp_path / "projects")
    app = create_app(AppConfig())
    app.state.store = store

    with TestClient(app) as client:
        sess = client.post(
            "/api/sessions",
            json={"name": "SaveEqAPO", "topology_preset": "stereo_2_1", "tuning_mode": "eq_only"},
        ).json()
        sid = sess["session_id"]
        freqs = np.geomspace(20.0, 20000.0, 120)
        mags = 78.0 + 5.0 * np.exp(-0.5 * ((freqs - 250.0) / 30.0) ** 2)
        store.save_trace(
            sid,
            "FL_Main",
            TraceStage.MMM_EQ,
            MeasurementBundle(
                summary=MeasurementSummary(id="m1", title="FL_MMM"),
                frequency_response=FrequencyResponseData(frequencies_hz=freqs.tolist(), magnitude_db=mags.tolist(), phase_deg=[0.0] * len(freqs), start_freq_hz=20.0),
            ),
        )
        client.post(f"/api/sessions/{sid}/solve/eq", json={"channel_id": "FL_Main", "target_curve_id": "flat_studio"})

        out_file = tmp_path / "exports" / "EqualizerAPO_UTT.txt"
        save_resp = client.post(
            f"/api/sessions/{sid}/export/equalizer-apo/save",
            json={"target_path": str(out_file)},
        )
        assert save_resp.status_code == 200
        body = save_resp.json()
        assert body["saved_path"] == str(out_file.resolve())
        assert body["bytes_written"] > 50
        written = out_file.read_text(encoding="utf-8")
        assert "Channel: L\n" in written and "Channel: R\n" in written and "Channel: LFE\n" in written
        assert "Filter: ON PK" in written

        outside_resp = client.post(
            f"/api/sessions/{sid}/export/equalizer-apo/save",
            json={"target_path": str(tmp_path / "outside" / "EqualizerAPO_UTT.txt")},
        )
        assert outside_resp.status_code == 403

        traversal_resp = client.post(
            f"/api/sessions/{sid}/export/equalizer-apo/save",
            json={"target_path": str(tmp_path / "exports") + "/../evil.txt"},
        )
        assert traversal_resp.status_code == 400


def test_desktop_js_api_exposes_only_safe_methods_without_window_attr(tmp_path, monkeypatch):
    from pathlib import Path
    from desktop.main import DesktopJsApi

    api = DesktopJsApi()
    api._window = object()  # type: ignore[assignment]
    public_attrs = [name for name in dir(api) if not name.startswith("_")]
    assert public_attrs == ["save_text_file"]
    assert not hasattr(api, "window")

    # Verify tuple, str, None (cancel), and PermissionError handling
    out_tuple = tmp_path / "tuple_out.txt"
    out_str = tmp_path / "str_out.txt"

    class _FakeWin:
        def __init__(self, ret):
            self.ret = ret

        def create_file_dialog(self, *_a, **_kw):
            return self.ret

    api._window = _FakeWin((str(out_tuple),))  # type: ignore[assignment]
    res_t = api.save_text_file("x.txt", "Channel: L\nFilter: ON PK\n", default_dir=str(tmp_path))
    assert res_t["saved"] is True and res_t["path"] == str(out_tuple)
    assert "Channel: L" in out_tuple.read_text(encoding="utf-8")

    api._window = _FakeWin(str(out_str))  # type: ignore[assignment]
    res_s = api.save_text_file("y.txt", "Preamp: -1.0 dB\n", default_dir=str(tmp_path))
    assert res_s["saved"] is True and res_s["path"] == str(out_str)

    api._window = _FakeWin(None)  # type: ignore[assignment]
    res_c = api.save_text_file("z.txt", "hello", default_dir=str(tmp_path))
    assert res_c["saved"] is False and res_c["cancelled"] is True

    orig_write_text = Path.write_text

    def _raise_perm(self, *args, **kwargs):
        if "protected_eqapo" in str(self):
            raise PermissionError("uac blocked")
        return orig_write_text(self, *args, **kwargs)

    protected_file = tmp_path / "protected_eqapo" / "EqualizerAPO_UTT.txt"
    api._window = _FakeWin(str(protected_file))  # type: ignore[assignment]
    monkeypatch.setattr(Path, "write_text", _raise_perm)
    res_perm = api.save_text_file("EqualizerAPO_UTT.txt", "hello", default_dir=str(tmp_path))
    assert res_perm["saved"] is False
    assert res_perm.get("permission_denied") is True
    assert "Administrator" in str(res_perm["error"])


def test_corrupted_normal_session_auto_heals_car_topology_and_hides_stray_eq_only_traces(tmp_path):
    from fastapi.testclient import TestClient
    import numpy as np
    from backend.app import create_app
    from backend.config import AppConfig
    from backend.rew_bridge.models import FrequencyResponseData, MeasurementBundle, MeasurementSummary
    from backend.session.models import TraceStage, TuningMode, build_topology_channels
    from backend.session.store import SessionStore

    store = SessionStore(db_path=tmp_path / "sessions.db", projects_dir=tmp_path / "projects")
    # Intentional stereo_2_0 / stereo_2_1 Normal session MUST remain read-only on GET (Contract 3.3)
    sess = store.create_session("Desktop 2.1 Normal", "Desk", topology_preset="stereo_2_1", tuning_mode=TuningMode.ITERATE)
    freqs = np.geomspace(20.0, 20000.0, 60).tolist()
    mags = [75.0] * len(freqs)
    for cid, stage, tmode in (
        ("FL_Main", TraceStage.RAW, "iterate"),
        ("FR_Main", TraceStage.RAW, "iterate"),
        ("Subwoofer", TraceStage.RAW, "iterate"),
        ("FL_Main", TraceStage.MMM_EQ, "eq_only"),
    ):
        store.save_trace(
            sess.session_id,
            cid,
            stage,
            MeasurementBundle(
                summary=MeasurementSummary(id=f"m_{cid}_{tmode}", title=f"{cid}_{tmode}"),
                frequency_response=FrequencyResponseData(frequencies_hz=freqs, magnitude_db=mags, phase_deg=[0.0] * len(freqs), start_freq_hz=20.0),
            ),
            tuning_mode=tmode,
        )

    # Also create a 3-way Normal car session with a stray eq_only FL_Main trace
    car_sess = store.create_session("Daily Driver Tune", "Car", topology_preset="3way_front_sub", tuning_mode=TuningMode.ITERATE)
    for cid, stage, tmode in (
        ("FL_Midrange", TraceStage.RAW, "iterate"),
        ("FL_Tweeter", TraceStage.RAW, "iterate"),
        ("Subwoofer", TraceStage.RAW, "iterate"),
        ("FL_Main", TraceStage.MMM_EQ, "eq_only"),
    ):
        store.save_trace(
            car_sess.session_id,
            cid,
            stage,
            MeasurementBundle(
                summary=MeasurementSummary(id=f"mc_{cid}", title=f"{cid}_test"),
                frequency_response=FrequencyResponseData(frequencies_hz=freqs, magnitude_db=mags, phase_deg=[0.0] * len(freqs), start_freq_hz=20.0),
            ),
            tuning_mode=tmode,
        )

    app = create_app(AppConfig())
    app.state.store = store
    with TestClient(app) as client:
        # GET preserves intentional stereo_2_1 Normal session without mutating it to 2way_front_sub
        fetched = client.get(f"/api/sessions/{sess.session_id}").json()
        assert fetched["tuning_mode"] == "iterate"
        assert fetched["topology_preset"] == "stereo_2_1"
        assert [c["id"] for c in fetched["channels"]] == ["FL_Main", "FR_Main", "Subwoofer"]
        listed_all = client.get("/api/sessions").json()
        assert next(s for s in listed_all if s["session_id"] == sess.session_id)["topology_preset"] == "stereo_2_1"

        # Stray eq_only traces remain hidden in Normal mode for both sessions
        stereo_traces = client.get(f"/api/sessions/{sess.session_id}/traces").json()
        assert all(t["tuning_mode"] != "eq_only" for t in stereo_traces)
        assert {t["channel_id"] for t in stereo_traces} == {"FL_Main", "FR_Main", "Subwoofer"}

        car_traces = client.get(f"/api/sessions/{car_sess.session_id}/traces").json()
        car_chs = {t["channel_id"] for t in car_traces}
        assert "FL_Main" not in car_chs
        assert {"FL_Midrange", "FL_Tweeter", "Subwoofer"}.issubset(car_chs)


def test_list_audio_devices_deduplicates_prefers_wasapi_and_refreshes_portaudio(monkeypatch):
    from backend.audio import devices as dev_mod

    calls: list[str] = []

    class _FakeDefault:
        device = (0, 2)  # MME entries marked as default

    class _FakeSd:
        default = _FakeDefault()

        @staticmethod
        def _terminate():
            calls.append("terminate")

        @staticmethod
        def _initialize():
            calls.append("initialize")

        @staticmethod
        def query_hostapis():
            return [{"name": "MME"}, {"name": "Windows WASAPI"}]

        @staticmethod
        def query_devices():
            return [
                {"name": "Microphone (UMIK-1)", "max_input_channels": 1, "max_output_channels": 0, "default_samplerate": 48000, "hostapi": 0},
                {"name": "Microphone (UMIK-1)", "max_input_channels": 1, "max_output_channels": 0, "default_samplerate": 48000, "hostapi": 1},
                {"name": "Speaker (Realtek(R) Audio)", "max_input_channels": 0, "max_output_channels": 2, "default_samplerate": 48000, "hostapi": 0},
                {"name": "Speaker (Realtek(R) Audio)", "max_input_channels": 0, "max_output_channels": 2, "default_samplerate": 48000, "hostapi": 1},
            ]

    res = dev_mod.list_audio_devices(refresh=True, sd_module=_FakeSd)
    assert calls == ["terminate", "initialize"]
    assert len(res["inputs"]) == 1
    assert res["inputs"][0].hostapi == "Windows WASAPI"
    assert res["inputs"][0].driver_tier == 0
    assert res["inputs"][0].is_default_input is True
    assert len(res["outputs"]) == 1
    assert res["outputs"][0].hostapi == "Windows WASAPI"
    assert res["outputs"][0].driver_tier == 0
    assert res["outputs"][0].is_default_output is True

    monkeypatch.setattr(dev_mod, "_LAST_WINMM_FINGERPRINT", (("Mic A",), ("Spk A",)))
    monkeypatch.setattr(dev_mod, "_get_windows_audio_fingerprint", lambda: (("Mic A", "UMIK-1"), ("Spk A",)))
    assert dev_mod.audio_devices_changed() is True


def test_rew_client_audio_status_and_sync_fail_fast_when_offline():
    import asyncio
    from backend.rew_bridge.client import RewApiClient

    hit_paths: list[str] = []

    def _offline_handler(request: httpx.Request) -> httpx.Response:
        hit_paths.append(request.url.path)
        raise httpx.ConnectError("connection refused", request=request)

    async def _run():
        transport = httpx.MockTransport(_offline_handler)
        async with RewApiClient(base_url="http://127.0.0.1:4735", timeout=1.0, transport=transport) as client:
            status = await client.get_active_audio_devices()
            assert status.reachable is False
            assert hit_paths == ["/audio/driver"]

            hit_paths.clear()
            synced = await client.sync_audio_devices(input_device="Mic", output_device="Spk")
            assert synced.reachable is False
            assert hit_paths == ["/audio/driver"]

    asyncio.run(_run())


def test_dismiss_blocking_dialogs_handles_device_change_errors_and_unknown_modals(monkeypatch):
    from backend.rew_bridge import automation

    monkeypatch.setattr(automation.os, "name", "nt")
    monkeypatch.setattr(
        automation,
        "_discover_rew_windows",
        lambda enum_fn=None: (
            100,
            {55},
            [
                (100, 55, "REW V5.40 Beta 152"),
                (101, 55, "Make a measurement"),
                (102, 55, "Measuring..."),
                (103, 55, "RTA 1/48"),
                (201, 55, "Audio device list has changed"),
                (202, 55, "No timing reference detected"),
                (203, 55, "Audio Error: Line Unavailable"),
                (204, 55, "Unexpected Modal Prompt"),
            ],
        ),
    )

    class _User32:
        @staticmethod
        def PostMessageW(*_args):
            raise AssertionError("WM_CLOSE should not be called directly before Enter/UIA succeeds")

    class _Win:
        user32 = _User32()

    monkeypatch.setattr(automation.ctypes, "windll", _Win(), raising=False)

    clicked: list[tuple[str, tuple[str, ...]]] = []
    trig = automation.WindowsUiaSweepTrigger()
    closed = trig.dismiss_blocking_dialogs(
        click_fn=lambda _pid, title, btns: (clicked.append((title, btns)) or True),
        class_name_fn=lambda hwnd: "SunAwtDialog" if hwnd == 204 else "",
    )
    assert closed == 4
    assert [t for t, _ in clicked] == [
        "Audio device list has changed",
        "No timing reference detected",
        "Audio Error: Line Unavailable",
        "Unexpected Modal Prompt",
    ]
    assert clicked[0][1] == ("Yes", "OK", "Reload", "Continue")
    assert "No timing reference detected" in trig.last_dismissed_warnings
    assert "Audio Error: Line Unavailable" in trig.last_dismissed_warnings
    assert "Unexpected Modal Prompt" in trig.last_dismissed_warnings


def test_trigger_rew_measure_falls_back_to_hotkeys_when_uia_fails_and_minimizes(monkeypatch):
    from backend.rew_bridge import automation

    trig = automation.WindowsUiaSweepTrigger(post_open_delay_s=0.05)
    monkeypatch.setattr(automation.os, "name", "nt")
    monkeypatch.setattr(trig, "_try_pywinauto_invoke", lambda *_a, **_kw: False)
    monkeypatch.setattr(trig, "dismiss_blocking_dialogs", lambda: 0)
    monkeypatch.setattr(trig, "_get_foreground_hwnd", lambda: 9001)
    monkeypatch.setattr(automation, "_check_uipi_elevation_mismatch", lambda _pid: None)
    monkeypatch.setattr(automation, "_discover_rew_windows", lambda: (2001, {555}, [(2001, 555, "REW V5.40 Beta 152")]))
    monkeypatch.setattr(automation, "_enum_visible_windows", lambda: [(2001, 555, "REW V5.40 Beta 152")])
    monkeypatch.setattr(automation.ctypes.windll.user32, "IsIconic", lambda _h: False, raising=False)
    monkeypatch.setattr(automation.time, "sleep", lambda _s: None)

    measure_open = {"open": False}
    fg_focused: list[int] = []
    combos: list[tuple[int, int]] = []
    minimized: list[int] = []
    restored: list[int | None] = []

    monkeypatch.setattr(automation, "_ensure_foreground", lambda hwnd: (fg_focused.append(hwnd) or True))

    def _fake_combo(mod_vk: int, vk: int) -> None:
        combos.append((mod_vk, vk))
        if (mod_vk, vk) == (automation._VK_CONTROL, automation._VK_M):
            measure_open["open"] = True
        elif (mod_vk, vk) == (automation._VK_MENU, automation._VK_S):
            measure_open["open"] = False

    monkeypatch.setattr(automation, "_press_combo", _fake_combo)
    monkeypatch.setattr(automation, "_press_key", lambda _vk: None)
    monkeypatch.setattr(
        automation,
        "_find_measure_window",
        lambda *_a, **_kw: 2002 if measure_open["open"] else None,
    )
    monkeypatch.setattr(automation, "_safe_minimize_rew", lambda hwnd: (minimized.append(hwnd) or True))
    monkeypatch.setattr(trig, "_restore_foreground_hwnd", lambda hwnd: (restored.append(hwnd) or True))

    trig.trigger_rew_measure()
    assert fg_focused == [2001, 2002]
    assert combos == [
        (automation._VK_CONTROL, automation._VK_M),
        (automation._VK_MENU, automation._VK_S),
    ]
    assert minimized == [2001]
    assert restored == [9001]


def test_concurrent_rew_captures_are_rejected_and_hung_uia_is_bounded():
    import asyncio
    import time as _time

    import pytest
    from fastapi import HTTPException

    from backend.rew_bridge import automation
    from backend.routes_phase2 import raise_rew_http_error

    async def _run():
        async with automation._capture_guard():
            with pytest.raises(automation.RewBusyError):
                async with automation._capture_guard():
                    pass
        # Lock is released afterwards so the next sweep starts normally.
        async with automation._capture_guard():
            pass

    asyncio.run(_run())

    with pytest.raises(HTTPException) as exc_info:
        raise_rew_http_error(automation.RewBusyError("busy"), "REW phase capture failed")
    assert exc_info.value.status_code == 409

    t0 = _time.monotonic()
    out = automation._run_bounded(lambda: _time.sleep(5) or True, timeout_s=0.2, default=False)
    assert out is False
    assert _time.monotonic() - t0 < 2.0
    assert automation._run_bounded(lambda: True, timeout_s=1.0, default=False) is True


def test_in_place_engine_direct_diff_statuses_adjusted_unchanged_added_removed():
    import numpy as np
    from backend.acoustic.eq_engine import PeqBand, apply_peq_cascade, run_unsmoothed_eq_engine

    freqs = np.geomspace(40.0, 16000.0, 288)
    # Effective pre-EQ curve has a +6 dB peak @ 500 Hz, a broad -3.5 dB dip @ 2000 Hz,
    # and a new +4.5 dB peak @ 3800 Hz not addressed in Pass 1.
    pre_eq = (
        75.0
        + 6.0 * np.exp(-0.5 * ((np.log2(freqs / 500.0)) / 0.28) ** 2)
        - 3.5 * np.exp(-0.5 * ((np.log2(freqs / 2000.0)) / 0.45) ** 2)
        + 4.5 * np.exp(-0.5 * ((np.log2(freqs / 3800.0)) / 0.25) ** 2)
    )
    prev_bands = [
        {"band_index": 1, "freq_hz": 500.0, "gain_db": -3.0, "q": 1.6, "role": "tonal_shape"},  # under-cut -> adjusted
        {"band_index": 2, "freq_hz": 1200.0, "gain_db": 0.4, "q": 2.0, "role": "tonal_shape"},  # unneeded -> removed
        {"band_index": 3, "freq_hz": 2000.0, "gain_db": 3.2, "q": 1.4, "role": "tonal_shape"},  # good match
    ]
    prev_objs = [PeqBand(freq_hz=b["freq_hz"], gain_db=b["gain_db"], q=b["q"], role=b["role"]) for b in prev_bands]
    post_eq_measured = apply_peq_cascade(freqs, pre_eq, prev_objs)

    res = run_unsmoothed_eq_engine(
        frequencies_hz=freqs.tolist(),
        magnitude_db=post_eq_measured.tolist(),
        target_curve_id="flat_studio",
        hpf_hz=80.0,
        lpf_hz=12000.0,
        max_boost_db=4.5,
        max_bands=10,
        previous_peq_bands=prev_bands,
        refine_in_place=True,
    )
    assert res.refined_in_place is True
    assert len(res.bands) <= 10
    assert any(b.band_index == 1 and b.change_status in ("adjusted", "unchanged") for b in res.bands)
    assert any(rb.band_index == 2 and rb.change_status == "removed" for rb in res.removed_bands) or any(
        b.change_status == "added" for b in res.bands
    )


def test_saved_audio_device_preference_persists_across_new_sessions(tmp_path: Path, monkeypatch):
    from fastapi.testclient import TestClient
    from backend.app import create_app
    from backend.config import AppConfig
    from backend.session.store import SessionStore

    monkeypatch.setenv("REW_CAR_TUNER_DATA_DIR", str(tmp_path / "RewCarTuner"))
    db_path = tmp_path / "RewCarTuner" / "sessions.db"
    proj_dir = tmp_path / "RewCarTuner" / "projects"

    store1 = SessionStore(db_path=db_path, projects_dir=proj_dir)
    app1 = create_app(AppConfig())
    app1.state.store = store1

    with TestClient(app1) as c1:
        pref_resp = c1.post(
            "/api/audio/device-preferences",
            json={"input_device": "EXCL: UMIK-1 (WASAPI)", "output_device": "Focusrite USB (WASAPI)"},
        )
        assert pref_resp.status_code == 200
        assert pref_resp.json()["saved_input_device"] == "EXCL: UMIK-1 (WASAPI)"
        assert pref_resp.json()["saved_output_device"] == "Focusrite USB (WASAPI)"

        devs_resp = c1.get("/api/audio/devices")
        assert devs_resp.status_code == 200
        assert devs_resp.json()["saved_input_device"] == "EXCL: UMIK-1 (WASAPI)"
        assert devs_resp.json()["saved_output_device"] == "Focusrite USB (WASAPI)"

    # Simulate app restart with a fresh SessionStore pointing at the same SQLite DB
    store2 = SessionStore(db_path=db_path, projects_dir=proj_dir)
    app2 = create_app(AppConfig())
    app2.state.store = store2
    with TestClient(app2) as c2:
        new_sess = c2.post(
            "/api/sessions",
            json={"name": "Restart Session", "topology_preset": "stereo_2_0", "tuning_mode": "eq_only"},
        )
        assert new_sess.status_code == 200
        body = new_sess.json()
        assert body["input_device"] == "EXCL: UMIK-1 (WASAPI)"
        assert body["output_device"] == "Focusrite USB (WASAPI)"

