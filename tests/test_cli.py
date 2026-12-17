import argparse
import os
import subprocess
import sys

import windows_wind
from windows_wind.app import amain
from windows_wind.cli import _load_dotenv
from helpers import run


def _env():
    src = os.path.dirname(os.path.dirname(windows_wind.__file__))
    env = dict(os.environ)
    env["PYTHONPATH"] = src + os.pathsep + env.get("PYTHONPATH", "")
    return env


def _run_cli(*args):
    return subprocess.run(
        [sys.executable, "-m", "windows_wind", *args], capture_output=True, text=True, env=_env(), timeout=60
    )


def test_version_flag():
    out = _run_cli("--version")
    assert out.returncode == 0
    assert out.stdout.strip() == f"windows-wind {windows_wind.__version__}"


def test_real_control_is_refused_off_windows():
    if sys.platform == "win32":
        return
    out = _run_cli()
    assert out.returncode == 2
    assert "Windows" in out.stdout


def test_missing_api_key_prints_help_and_touches_no_hardware():
    saved = {k: os.environ.pop(k, None) for k in ("GEMINI_API_KEY", "GOOGLE_API_KEY")}
    try:
        args = argparse.Namespace(model="m", dry_run=True, always_on=False, mute=True)
        assert run(amain(args)) == 2
    finally:
        for k, v in saved.items():
            if v is not None:
                os.environ[k] = v


def test_load_dotenv_sets_missing_keys_without_overwriting(tmp_path=None):
    import tempfile
    from pathlib import Path

    with tempfile.TemporaryDirectory() as d:
        env_file = Path(d) / ".env"
        env_file.write_text("# comment\nTEST_WIND_A=val1\nTEST_WIND_B='val2'\n", encoding="utf-8")
        os.environ["TEST_WIND_A"] = "existing"
        os.environ.pop("TEST_WIND_B", None)
        try:
            _load_dotenv(env_file)
            assert os.environ["TEST_WIND_A"] == "existing"
            assert os.environ["TEST_WIND_B"] == "val2"
        finally:
            os.environ.pop("TEST_WIND_A", None)
            os.environ.pop("TEST_WIND_B", None)


def test_poll_keys_stops_on_f12_and_ctrl_alt_q():
    import asyncio
    import windows_wind.app as app_mod
    from windows_wind.constants import VK_CONTROL, VK_MENU, VK_Q, VK_STOP
    from windows_wind.island import NoopIsland
    from windows_wind.live import Shared
    from helpers import FakeSpeaker

    orig_key_down = app_mod.key_down
    pressed: set[int] = set()
    app_mod.key_down = lambda vk: vk in pressed
    try:
        # Pressing Q alone or Ctrl+Q without Alt must NOT stop.
        async def check_no_stop():
            shared = Shared(mode="auto", talking=True, vad_gate=True)
            speaker = FakeSpeaker()
            cancelled: list[bool] = []
            task = asyncio.create_task(app_mod.poll_keys(shared, speaker, NoopIsland(), on_cancel=lambda: cancelled.append(True)))
            try:
                pressed.update({VK_Q})
                await asyncio.sleep(0.05)
                assert not shared.stop.is_set()
                pressed.clear()
                pressed.update({VK_CONTROL, VK_Q})
                await asyncio.sleep(0.05)
                assert not shared.stop.is_set()
                # Adding Alt completes Ctrl+Alt+Q and stops cleanly.
                pressed.add(VK_MENU)
                await asyncio.wait_for(task, timeout=1.0)
                assert shared.stop.is_set()
                assert speaker.cleared == 1
                assert cancelled == [True]
            finally:
                if not task.done():
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)

        run(check_no_stop())

        # F12 also triggers immediate stop.
        pressed.clear()
        pressed.add(VK_STOP)

        async def check_f12():
            shared = Shared(mode="auto", talking=True, vad_gate=True)
            speaker = FakeSpeaker()
            cancelled: list[bool] = []
            await asyncio.wait_for(
                app_mod.poll_keys(shared, speaker, NoopIsland(), on_cancel=lambda: cancelled.append(True)),
                timeout=1.0,
            )
            assert shared.stop.is_set()
            assert speaker.cleared == 1
            assert cancelled == [True]

        run(check_f12())
    finally:
        app_mod.key_down = orig_key_down


def test_dynamic_island_cancel_and_60fps_smoke():
    import time
    from windows_wind.island import STATE_META, DynamicIsland, NoopIsland

    for required in ("cancelled", "interrupted", "stopped"):
        assert required in STATE_META

    noop = NoopIsland((0, 0, 1920, 1080), on_cancel=lambda: None)
    noop.set_state("cancelled", "Stopped")

    events: list[str] = []
    isl = DynamicIsland(
        (0, 0, 1920, 1080),
        on_toggle_mode=lambda: events.append("mode"),
        on_interrupt=lambda: events.append("interrupt"),
        on_stop=lambda: events.append("stop"),
        on_toggle_pause=lambda: events.append("pause"),
        on_cancel=lambda: events.append("cancel"),
    )

    # During speaking/acting, pause/cancel square and orb both invoke on_cancel + on_interrupt.
    isl.set_state("speaking", "Speaking")
    isl._handle_click("pause")
    assert events == ["cancel", "interrupt"]

    events.clear()
    isl.set_state("acting", "Working")
    isl._handle_click("orb")
    assert events == ["cancel", "interrupt"]

    # When ready, pause button toggles pause and red stop X invokes on_stop.
    events.clear()
    isl.set_state("ready")
    isl._handle_click("pause")
    isl._handle_click("stop")
    assert events == ["pause", "stop"]

    # Smoke test real Win32 60fps window lifecycle on Windows (no-op off Windows).
    isl.start()
    try:
        if sys.platform == "win32":
            assert isl._hwnd != 0
        isl.set_state("acting", "Opening Chrome")
        time.sleep(0.05)
        isl.set_state("cancelled", "Stopped")
        time.sleep(0.05)
        if sys.platform == "win32":
            assert isl._tick >= 1
    finally:
        isl.stop()
    assert isl._hwnd == 0


def test_winapi_get_ui_elements_guards():
    import sys
    import types
    import windows_wind.winapi as winapi_mod

    orig_apis = winapi_mod._win32_apis
    orig_ctx = winapi_mod._uia_ctx
    orig_platform = sys.platform
    ctx_calls: list[str] = []
    api_calls: list[str] = []

    def fake_apis():
        api_calls.append("win32")
        return {"user32": types.SimpleNamespace(GetForegroundWindow=lambda: 0)}

    def fake_ctx():
        ctx_calls.append("uia")
        raise AssertionError("UIA COM must not initialize without a foreground window")

    winapi_mod._win32_apis = fake_apis
    winapi_mod._uia_ctx = fake_ctx
    try:
        assert winapi_mod._MAX_UIA_SCAN == 450
        # Early exit when no foreground window exists (before touching COM).
        sys.platform = "win32"
        assert winapi_mod.get_ui_elements((0, 0, 1920, 1080)) == []
        assert api_calls == ["win32"]
        assert ctx_calls == []

        # Early exit off Windows before touching Win32 or COM.
        api_calls.clear()
        sys.platform = "linux"
        assert winapi_mod.get_ui_elements((0, 0, 1920, 1080)) == []
        assert api_calls == []
        assert ctx_calls == []
    finally:
        sys.platform = orig_platform
        winapi_mod._win32_apis = orig_apis
        winapi_mod._uia_ctx = orig_ctx
