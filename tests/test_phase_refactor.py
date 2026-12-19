import asyncio
import io

from PIL import Image

from helpers import Confirm, FakeScreen, FakeSpeaker, FakeWS, run
from windows_wind.docs_tools import build_docx
from windows_wind.hands import Hands
from windows_wind.live import Session, Shared
from windows_wind.memory import MemoryStore
from windows_wind.screen import Screen


def test_working_memory_and_step_done_idempotency(tmp_path):
    mem = MemoryStore(path=tmp_path / "mem.json")
    hands = Hands((0, 0, 1920, 1080), True, Confirm(False), memory=mem)

    res_plan = run(hands.execute("plan_task", {
        "goal": "Draft report",
        "steps": ["Gather data", "Write summary"],
    }))
    assert res_plan["goal"] == "Draft report"

    res_upd = run(hands.execute("memory_update", {"key": "date_constraint", "value": "December 20"}))
    assert res_upd["ok"] is True

    res_get = run(hands.execute("memory_get", {}))
    assert res_get["ok"] is True
    assert res_get["verified_facts"]["date_constraint"] == "December 20"

    s1 = run(hands.execute("step_done", {"step_index": 1, "note": "collected"}))
    assert s1["all_done"] is False
    s1_dup = run(hands.execute("step_done", {"step_index": 1}))
    assert s1_dup["already_done"] is True

    pref = run(hands.execute("remember_preference", {"key": "browser", "value": "Chrome"}))
    assert pref["ok"] is True
    recalled = run(hands.execute("recall_memory", {"query": "browser"}))
    assert recalled["ok"] is True
    assert recalled["preferences"]["browser"] == "Chrome"


def test_click_id_and_text_file_tools(tmp_path):
    mem = MemoryStore(path=tmp_path / "mem.json")
    hands = Hands((0, 0, 1920, 1080), True, Confirm(False), memory=mem)

    missing = run(hands.execute("click_id", {"id": 99}))
    assert missing["ok"] is False
    assert missing["error"] == "unknown_element_id"

    hands._last_ui_elements = [
        {"id": 1, "name": "Search", "control_type": "Edit", "center": [500, 120], "rect": [400, 100, 600, 140]}
    ]
    clicked = run(hands.execute("click_id", {"id": 1}))
    assert clicked["ok"] is True
    assert clicked["action"] == "click_id:1"
    assert clicked["clicked"]["name"] == "Search"

    f = tmp_path / "notes.txt"
    live_hands = Hands((0, 0, 1920, 1080), False, Confirm(False), memory=mem)
    w = run(live_hands.execute("write_text_file", {"path": str(f), "content": "hello wind"}))
    assert w["ok"] is True
    r = run(live_hands.execute("read_text_file", {"path": str(f)}))
    assert r["ok"] is True
    assert r["content"] == "hello wind"


def test_pause_intent_and_chatter_filtering_during_active_plan(tmp_path):
    assert Session._is_stop_or_correction_intent("pause") is True
    assert Session._is_stop_or_correction_intent("please pause yourself") is True

    mem = MemoryStore(path=tmp_path / "mem.json")
    mem.set_plan("Draw a house", ["Open Paint", "Draw roof"])
    ws = FakeWS([])
    hands = Hands((0, 0, 1920, 1080), True, Confirm(False), memory=mem)
    s = Session(ws, Shared(), FakeScreen(), hands, FakeSpeaker(), asyncio.Queue(), "gemini-4-live")

    # Unrelated room chatter is ignored while a plan is active.
    s._server_content({"inputTranscription": {"text": "what is for dinner tonight"}})
    assert s._said_in == "what is for dinner tonight"
    assert not s.cancel_event.is_set()

    # "pause" immediately triggers cancel_current().
    s._said_in = ""
    s._server_content({"inputTranscription": {"text": "pause"}})
    assert s.cancel_event.is_set()


def test_som_annotation_and_structured_docx(tmp_path):
    img = Image.new("RGB", (400, 300), (20, 20, 30))
    buf = io.BytesIO()
    img.save(buf, "JPEG")
    out = Screen.annotate_som(buf.getvalue(), [
        {"id": 1, "rect": [100, 100, 300, 200], "name": "Submit"},
    ])
    assert out.startswith(b"\xff\xd8")

    docx_path = tmp_path / "report.docx"
    saved = build_docx(
        docx_path,
        title="Q4 Report",
        sections=[{"heading": "Summary", "body": "All targets met."}],
    )
    assert saved.exists()
    assert saved.stat().st_size > 0

    mem = MemoryStore(path=tmp_path / "mem.json")
    live_hands = Hands((0, 0, 1920, 1080), False, Confirm(False), memory=mem)
    doc_read = run(live_hands.execute("read_text_file", {"path": str(docx_path)}))
    assert doc_read["ok"] is True
    assert "Q4 Report" in doc_read["content"]
    assert "All targets met." in doc_read["content"]
