import asyncio
import types

from windows_wind.hands import OK, Hands
from helpers import Confirm, run

RECT = (0, 0, 1920, 1080)


def dry(answer: bool = False, rect=RECT):
    confirm = Confirm(answer)
    return Hands(rect, True, confirm), confirm


def test_grid_maps_to_pixels():
    h, _ = dry()
    assert h._px({"x": 0, "y": 0}) == (0, 0)
    assert h._px({"x": 1000, "y": 1000}) == (1919, 1079)
    assert h._px({"x": 500, "y": 500}) == (960, 540)


def test_grid_clamps_out_of_range():
    h, _ = dry()
    assert h._px({"x": -50, "y": 5000}) == (0, 1079)


def test_grid_respects_monitor_offset():
    h, _ = dry(rect=(1920, 0, 1280, 720))
    x, y = h._px({"x": 0, "y": 0})
    assert (x, y) == (1920, 0)


def test_basic_actions_succeed_in_dry_run():
    h, _ = dry()
    assert run(h.execute("click", {"x": 500, "y": 500})) == OK
    assert run(h.execute("click_element", {"name": "Submit", "index": 2})) == OK
    assert "elements" in run(h.execute("get_ui_elements", {}))
    assert run(h.execute("drag", {"from_x": 100, "from_y": 100, "to_x": 400, "to_y": 400})) == OK
    assert run(h.execute("type_text", {"text": "héllo", "press_enter": True})) == OK
    assert run(h.execute("hotkey", {"keys": "ctrl+s", "repeat": 2})) == OK
    assert run(h.execute("scroll", {"direction": "down", "amount": 3, "x": 500, "y": 500})) == OK
    assert run(h.execute("focus_window", {"title": "Notepad"})) == OK
    assert run(h.execute("maximize_window", {})) == OK
    assert run(h.execute("close_window", {"title": "Notepad"})) == OK
    assert "windows" in run(h.execute("list_windows", {}))
    assert run(h.execute("wait", {"seconds": 0})) == OK


def test_bad_arguments_return_errors_instead_of_raising():
    h, _ = dry()
    assert "error" in run(h.execute("click", {"x": 1}))  # y missing
    assert "error" in run(h.execute("click", {"x": 1, "y": 1, "button": "foo"}))
    assert "error" in run(h.execute("scroll", {"direction": "sideways"}))
    assert "error" in run(h.execute("format_disk", {}))
    assert "error" in run(h.execute("click", "not a dict"))


def test_key_names_are_normalised():
    assert Hands.parse_keys("Control + S") == ["ctrl", "s"]
    assert Hands.parse_keys("Windows") == ["win"]
    assert Hands.parse_keys("ESCAPE") == ["esc"]
    assert Hands.parse_keys("ctrl+plus") == ["ctrl", "add"]
    assert Hands.parse_keys("ctrl+minus") == ["ctrl", "subtract"]


def test_fuzzy_ui_element_matching():
    els = [
        {"name": "Settings", "type": "Button", "x": 900, "y": 50},
        {"name": "Search", "type": "Button", "x": 850, "y": 80},
        {"name": "Search", "type": "ComboBox", "x": 500, "y": 80},
        {"name": "Untitled", "type": "ListItem", "x": 200, "y": 300},
        {"name": "Untitled", "type": "ListItem", "x": 500, "y": 300},
        {"name": "Lec-2: Introduction to DBMS (Database Management System) With Real life examples", "type": "Hyperlink", "x": 300, "y": 400},
    ]
    matched = Hands.match_ui_element(els, "Lec- 2: Introduction to DBMS With real life examples", kind="button")
    assert matched is not None and matched["x"] == 300
    second = Hands.match_ui_element(els, "Untitled", index=2)
    assert second is not None and second["x"] == 500
    search_box = Hands.match_ui_element(els, "Search")
    assert search_box is not None and search_box["type"] == "ComboBox" and search_box["x"] == 500
    search_btn = Hands.match_ui_element(els, "Search", kind="button")
    assert search_btn is not None and search_btn["type"] == "Button" and search_btn["x"] == 850


def test_talk_and_stop_keys_are_reserved():
    h, _ = dry()
    assert "error" in run(h.execute("hotkey", {"keys": "f9"}))
    assert "error" in run(h.execute("hotkey", {"keys": "ctrl+f12"}))
    assert "error" in run(h.execute("hotkey", {"keys": "Alt+Control+Q"}))


def test_stop_action_executes_cleanly_without_os_calls():
    for dry_mode in (True, False):
        h = Hands(RECT, dry_mode, Confirm(False))
        assert run(h.execute("stop_action", {})) == {"result": "ok", "stopped": True}
        assert run(h.execute("stop_action", {"reason": None})) == {"result": "ok", "stopped": True}


def test_hotkey_repeat_is_cancellable_mid_loop():
    h, _ = dry()
    pressed: list[tuple[str, ...]] = []

    def fake_hotkey(*keys):
        pressed.append(keys)

    h.dry_run = False
    h.pg = types.SimpleNamespace(KEYBOARD_KEYS={"ctrl", "t"}, hotkey=fake_hotkey, FailSafeException=RuntimeError)

    async def scenario():
        task = asyncio.create_task(h.execute("hotkey", {"keys": "ctrl+t", "repeat": 10}))
        while len(pressed) < 2:
            await asyncio.sleep(0.002)
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            return True
        return False

    assert run(scenario()) is True
    assert 2 <= len(pressed) < 10


def test_hotkey_none_repeat_defaults_to_one():
    h, _ = dry()
    assert run(h.execute("hotkey", {"keys": "ctrl+t", "repeat": None})) == OK


def test_hotkey_length_limits():
    h, _ = dry()
    assert "error" in run(h.execute("hotkey", {"keys": ""}))
    assert "error" in run(h.execute("hotkey", {"keys": "a+b+c+d+e"}))


def test_dangerous_hotkeys_ask_first():
    for combo in ("alt+f4", "delete", "shift+delete", "win+l", "ctrl+alt+delete"):
        h, confirm = dry(answer=False)
        result = run(h.execute("hotkey", {"keys": combo}))
        assert result == {"error": "the user declined"}, combo
        assert confirm.asked == [f"press {combo}"]
    h, _ = dry(answer=True)
    assert run(h.execute("hotkey", {"keys": "alt+f4"})) == OK


def test_open_app_accepts_names_and_urls_without_asking():
    h, confirm = dry()
    assert run(h.execute("open_app", {"name": "notepad"})) == OK
    assert run(h.execute("open_app", {"name": "https://example.com/a?b=1"})) == OK
    assert confirm.asked == []


def test_open_app_asks_before_shells_and_system_tools():
    for name in ("cmd.exe", "PowerShell", "regedit", "taskmgr"):
        h, confirm = dry(answer=False)
        assert run(h.execute("open_app", {"name": name})) == {"error": "the user declined"}, name
        assert confirm.asked, name


def test_open_app_rejects_anything_that_could_smuggle_a_command():
    h, _ = dry()
    for bad in (
        "notepad & calc", "javascript:alert(1)", "file:///c:/x.exe", "..\\evil", "C:\\Windows\\x.exe",
        "a;b", "", "http://x y", 'x"y', "-flag", "a|b", "calc\nnotepad",
    ):
        assert "error" in run(h.execute("open_app", {"name": bad})), repr(bad)


def test_unescape_text_converts_double_escaped_tabs_and_newlines():
    assert Hands.unescape_text("1300\\t450\\t160\\n200\\t300") == "1300\t450\t160\n200\t300"
    assert Hands.unescape_text("a\\r\\nb\\rc") == "a\nb\nc"
    # Preserve Windows file paths intact.
    assert Hands.unescape_text("C:\\new\\test.txt") == "C:\\new\\test.txt"


def test_destructive_confirmation_gates_and_normal_bypass():
    # Normal actions bypass confirmation with zero prompts.
    h, confirm = dry(answer=False)
    assert run(h.execute("hotkey", {"keys": "ctrl+s"})) == OK
    assert run(h.execute("click_element", {"name": "Save"})) == OK
    assert run(h.execute("open_app", {"name": "https://example.com/docs"})) == OK
    assert confirm.asked == []

    # ctrl+a followed by backspace asks confirmation.
    assert run(h.execute("hotkey", {"keys": "ctrl+a"})) == OK
    assert run(h.execute("hotkey", {"keys": "backspace"})) == {"error": "the user declined"}
    assert confirm.asked == ["clear all selected content (backspace)"]

    # Destructive click_element and installer/archive downloads ask confirmation.
    h2, confirm2 = dry(answer=False)
    assert run(h2.execute("click_element", {"name": "Delete this repository"})) == {"error": "the user declined"}
    assert run(h2.execute("open_app", {"name": "https://example.com/app-setup.exe"})) == {"error": "the user declined"}
    assert len(confirm2.asked) == 2

    # Harmless "Downloads" folder click must NOT trigger download confirmation even with memory rule.
    h2.memory.remember("Ask before downloading anything")
    assert run(h2.execute("click_element", {"name": "Downloads"})) == OK
    assert len(confirm2.asked) == 2


def test_excel_formula_tab_unescaping_and_unc_preservation():
    import sys
    import windows_wind.hands as hands_mod

    raw = "Item\\tQty\\tTotal\\nApple\\t2\\t=B2*C2\\n=SUM(C2:C2)\\t=MIN(F2:F6)"
    expected = "Item\tQty\tTotal\nApple\t2\t=B2*C2\n=SUM(C2:C2)\t=MIN(F2:F6)"
    assert Hands.unescape_text(raw) == expected
    assert Hands.unescape_text("\\\\server\\share\\new_tab.xlsx") == "\\\\server\\share\\new_tab.xlsx"

    sent: list[str] = []
    orig_platform = sys.platform
    orig_send = hands_mod.send_unicode_text
    orig_fg = hands_mod.get_foreground_window_title
    orig_info = hands_mod.get_foreground_window_info
    orig_pv = Hands._check_protected_view_sync
    hands_mod.send_unicode_text = lambda text: sent.append(text) or True
    hands_mod.get_foreground_window_title = lambda: "Book1 - Excel"
    hands_mod.get_foreground_window_info = lambda: {
        "hwnd": 10, "pid": 4242, "title": "Book1 - Excel",
        "process_name": "EXCEL.EXE", "class_name": "XLMAIN", "focus_class": "EXCEL7",
    }
    Hands._check_protected_view_sync = lambda self: None
    try:
        h = Hands(RECT, True, Confirm(False))
        h.dry_run = False
        h._own_pids = {9999}
        h.pg = types.SimpleNamespace(press=lambda k: None)
        h._expected_window = "excel"
        sys.platform = "win32"
        res = run(h.execute("type_text", {"text": raw, "press_enter": True}))
        assert res["ok"] is True and res["action"] == "type_text"
        assert res["foreground_window"] == "Book1 - Excel"
        assert sent == [expected]
    finally:
        sys.platform = orig_platform
        hands_mod.send_unicode_text = orig_send
        hands_mod.get_foreground_window_title = orig_fg
        hands_mod.get_foreground_window_info = orig_info
        Hands._check_protected_view_sync = orig_pv


def test_split_button_dropdown_arrow_and_matching():
    from windows_wind.winapi import _UIA_CONTROL_TYPES

    assert _UIA_CONTROL_TYPES[50031] == "SplitButton"
    els = [
        {"name": "Font Color", "type": "SplitButton", "x": 410, "y": 92, "w": 30, "h": 22, "dropdown_arrow": [421, 92]},
        {"name": "Bold", "type": "Button", "x": 300, "y": 92, "w": 20, "h": 22},
    ]
    matched = Hands.match_ui_element(els, "Font Color", kind="button")
    assert matched is not None
    assert matched["type"] == "SplitButton"
    assert matched["dropdown_arrow"] == [421, 92]


def test_word_excel_focus_switching_and_aliases():
    import sys
    import windows_wind.hands as hands_mod

    assert hands_mod._WINDOW_TITLE_ALIASES["winword"] == "word"
    assert hands_mod._WINDOW_TITLE_ALIASES["powerpnt"] == "powerpoint"

    focused: list[str] = []
    fg_title = {"value": "Google Chrome"}
    orig_platform = sys.platform
    orig_fg = hands_mod.get_foreground_window_title
    orig_focus = hands_mod.focus_window
    hands_mod.get_foreground_window_title = lambda: fg_title["value"]
    hands_mod.focus_window = lambda title: focused.append(title) or title
    try:
        sys.platform = "win32"
        h, _ = dry()
        h._expected_window = "excel"
        h._ensure_expected_window_sync()
        assert focused == ["excel"]

        fg_title["value"] = ""
        h._expected_window = "word"
        h._ensure_expected_window_sync()
        assert focused == ["excel", "word"]

        fg_title["value"] = "Document1 - Microsoft Word"
        h._ensure_expected_window_sync()
        assert focused == ["excel", "word"]
    finally:
        sys.platform = orig_platform
        hands_mod.get_foreground_window_title = orig_fg
        hands_mod.focus_window = orig_focus


def test_self_terminal_and_desktop_focus_blocking():
    import sys
    import tempfile
    from pathlib import Path
    import windows_wind.hands as hands_mod

    orig_platform = sys.platform
    orig_info = hands_mod.get_foreground_window_info
    with tempfile.TemporaryDirectory() as td:
        tmp_path = Path(td)
        h = Hands(RECT, True, Confirm(False))
        h.dry_run = False
        h._own_pids = {9999}
        h_os = Hands(RECT, True, Confirm(False))
        h_os.dry_run = False
        try:
            sys.platform = "win32"

            # Self-terminal focused: must block typing/hotkeys.
            hands_mod.get_foreground_window_info = lambda: {
                "hwnd": 1, "pid": 9999, "title": "Windows PowerShell",
                "process_name": "powershell.exe", "class_name": "ConsoleWindowClass", "focus_class": "",
            }
            res = run(h.execute("type_text", {"text": "hello"}))
            assert res["ok"] is False and res["error"] == "self_terminal_focused"

            # Desktop focused without Edit control: must block F2/typing.
            hands_mod.get_foreground_window_info = lambda: {
                "hwnd": 2, "pid": 1234, "title": "Program Manager",
                "process_name": "explorer.exe", "class_name": "Progman", "focus_class": "SysListView32",
            }
            res2 = run(h.execute("hotkey", {"keys": "f2"}))
            assert res2["ok"] is False and res2["error"] == "desktop_focused_use_rename_path"

            # Native OS tools work deterministically (create -> list -> rename).
            folder = tmp_path / "wind_a"
            assert run(h_os.execute("create_folder", {"path": str(folder)}))["ok"] is True
            assert folder.is_dir()
            listed = run(h_os.execute("list_directory", {"path": str(tmp_path)}))
            assert any(e["name"] == "wind_a" and e["is_dir"] for e in listed["entries"])
            renamed = run(h_os.execute("rename_path", {"src": str(folder), "dst": "wind_b"}))
            assert renamed["ok"] is True and (tmp_path / "wind_b").is_dir()
        finally:
            sys.platform = orig_platform
            hands_mod.get_foreground_window_info = orig_info


def test_long_type_text_no_truncation_and_window_close_guard():
    import sys
    import tempfile
    from pathlib import Path
    import windows_wind.hands as hands_mod

    long_text = "A" * 120
    captured: list[str] = []
    orig_platform = sys.platform
    orig_send = hands_mod.send_unicode_text
    orig_set_cb = hands_mod.set_clipboard_text
    orig_get_cb = hands_mod.get_clipboard_info
    orig_fg = hands_mod.get_foreground_window_title
    orig_info = hands_mod.get_foreground_window_info
    orig_els = hands_mod.get_ui_elements
    orig_pv = Hands._check_protected_view_sync

    hands_mod.send_unicode_text = lambda text: captured.append(text) or True
    hands_mod.set_clipboard_text = lambda text: captured.append(text) or True
    hands_mod.get_clipboard_info = lambda: {"format": "empty", "preview": ""}
    hands_mod.get_foreground_window_title = lambda: "Document - Word"
    hands_mod.get_foreground_window_info = lambda: {
        "hwnd": 10, "pid": 4242, "title": "Document - Word",
        "process_name": "WINWORD.EXE", "class_name": "OpusApp", "focus_class": "_WwG",
    }
    Hands._check_protected_view_sync = lambda self: None
    try:
        h = Hands(RECT, True, Confirm(False))
        h.dry_run = False
        h._own_pids = {9999}
        h.pg = types.SimpleNamespace(hotkey=lambda *k: None, press=lambda k: None)
        sys.platform = "win32"
        res = run(h.execute("type_text", {"text": long_text}))
        assert res["ok"] is True and res["length"] == 120
        assert captured[0] == long_text and len(captured[0]) == 120

        # Window Close Protection blocks click_element("Close") from hitting title-bar [X].
        hands_mod.get_ui_elements = lambda *a, **kw: [
            {"name": "Close", "type": "Button", "x": 985, "y": 20, "w": 30, "h": 24},
        ]
        res_close = run(h.execute("click_element", {"name": "Close"}))
        assert res_close["ok"] is False and res_close["error"] == "window_close_blocked"

        # Clipboard info reporting + native document/note creation work cleanly.
        assert run(h.execute("get_clipboard_info", {}))["format"] == "empty"
        hands_mod.get_clipboard_info = lambda: {"format": "image", "preview": "<bitmap image on clipboard>"}
        assert run(h.execute("get_clipboard_info", {}))["format"] == "image"
        hands_mod.get_clipboard_info = lambda: {"format": "text", "preview": "hello"}
        assert run(h.execute("get_clipboard_info", {}))["format"] == "text"

        # Native pptx / docx builders produce valid zip archives.
        from windows_wind.docs_tools import build_docx, build_pptx
        import zipfile

        with tempfile.TemporaryDirectory() as td:
            tmp_path = Path(td)
            docx_p = build_docx(tmp_path / "test.docx", "Hello World")
            pptx_p = build_pptx(tmp_path / "test.pptx", [{"title": "Intro", "bullets": ["One", "Two"]}])
            assert zipfile.is_zipfile(docx_p) and zipfile.is_zipfile(pptx_p)
    finally:
        sys.platform = orig_platform
        hands_mod.send_unicode_text = orig_send
        hands_mod.set_clipboard_text = orig_set_cb
        hands_mod.get_clipboard_info = orig_get_cb
        hands_mod.get_foreground_window_title = orig_fg
        hands_mod.get_foreground_window_info = orig_info
        hands_mod.get_ui_elements = orig_els
        Hands._check_protected_view_sync = orig_pv
