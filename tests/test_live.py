import asyncio
import base64

import pytest

from windows_wind import live
from windows_wind.audio import pcm_level
from windows_wind.hands import OK, Hands
from windows_wind.live import Rotate, Session, Shared, build_setup
from windows_wind.speech import SpeechDetector as RealDetector
from windows_wind.tools import TOOLS
from helpers import Confirm, FakeScreen, FakeSpeaker, FakeWS, run, sent_kinds


class LoudIsSpeech:
    """Stands in for the speech model: the tests' loud tone counts as a voice."""

    def score(self, pcm):
        return 1.0 if pcm_level(pcm) > 0.3 else 0.0


@pytest.fixture(autouse=True)
def fake_detector(monkeypatch):
    monkeypatch.setattr(live, "SpeechDetector", LoudIsSpeech)
    for gap in ("MIN_FRAME_GAP", "ACTION_FRAME_GAP"):  # tests need not wait out the screenshot rate limit
        monkeypatch.setattr(live, gap, 0.0)


def make_session(script):
    ws = FakeWS(script)
    shared = Shared()
    speaker = FakeSpeaker()
    mic_q: asyncio.Queue = asyncio.Queue()
    hands = Hands((0, 0, 1920, 1080), True, Confirm(False))
    return Session(ws, shared, FakeScreen(), hands, speaker, mic_q, "gemini-4-live"), ws, shared, speaker, mic_q


def test_setup_message_shape():
    setup = build_setup("gemini-4-live", None)["setup"]
    assert setup["model"] == "models/gemini-4-live"
    assert setup["generationConfig"]["responseModalities"] == ["AUDIO"]
    assert len(setup["tools"][0]["functionDeclarations"]) == len(TOOLS)
    assert "slidingWindow" in setup["contextWindowCompression"]  # else sessions end after ~2 minutes
    assert setup["sessionResumption"] == {}


def test_setup_carries_the_resumption_handle_and_does_not_double_prefix():
    setup = build_setup("models/custom-live", "HANDLE-1")["setup"]
    assert setup["model"] == "models/custom-live"
    assert setup["sessionResumption"] == {"handle": "HANDLE-1"}


def test_goaway_makes_the_session_ask_for_a_reconnect():
    session, *_ = make_session([(0, {"setupComplete": {}}), (0.1, {"goAway": {"timeLeft": "30s"}})])
    try:
        run(session.run(), timeout=10)
    except Rotate as exc:
        assert "reconnect" in str(exc)
    else:
        raise AssertionError("expected Rotate")


def test_a_full_turn():
    pcm = base64.b64encode(b"\x01\x02" * 10).decode()
    script = [
        (0.0, {"setupComplete": {}}),
        (0.1, {"serverContent": {"modelTurn": {"parts": [{"inlineData": {"mimeType": "audio/pcm;rate=24000", "data": pcm}}]}}}),
        (0.1, {"sessionResumptionUpdate": {"newHandle": "HANDLE-1", "resumable": True}}),
        (0.1, {"toolCall": {"functionCalls": [
            {"id": "c1", "name": "open_app", "args": {"name": "notepad"}},
            {"id": "c2", "name": "click", "args": {"x": 10, "y": 20}},
        ]}}),
        (0.1, {"serverContent": {"interrupted": True}}),
        (2.5, {"goAway": {"timeLeft": "30s"}}),
    ]
    session, ws, shared, speaker, mic_q = make_session(script)

    async def talker():  # hold F9 for three mic chunks, then let go
        await asyncio.sleep(0.5)
        shared.talking = True
        for _ in range(3):
            mic_q.put_nowait(b"\x00\x01" * 480)
            await asyncio.sleep(0.03)
        shared.talking = False
        mic_q.put_nowait(b"\x00\x00" * 480)

    async def scenario():
        t = asyncio.create_task(talker())
        try:
            await session.run()
        except Rotate:
            pass
        await t

    run(scenario(), timeout=20)
    kinds = sent_kinds(ws)

    assert kinds[0] == "setup"
    assert kinds.count("audio") == 3  # only while talking
    assert kinds.index("audioEnd") > kinds.index("audio")  # sent when F9 was released
    assert kinds.count("video") >= 2  # one when talking started, one after the actions
    i = kinds.index("toolResponse")
    assert kinds[i - 1] == "video"  # the model sees the result BEFORE it is told "done"

    responses = [m for m in ws.sent if "toolResponse" in m][0]["toolResponse"]["functionResponses"]
    assert [(r["id"], r["name"]) for r in responses] == [("c1", "open_app"), ("c2", "click")]
    assert all(r["response"] == OK for r in responses)

    assert speaker.played == [b"\x01\x02" * 10]
    assert speaker.cleared == 1  # barge-in drops queued speech
    assert shared.handle == "HANDLE-1"  # kept for the next connection


def test_media_formats():
    session, ws, shared, _, mic_q = make_session([(0, {"setupComplete": {}})])

    async def scenario():
        shared.talking = True
        mic_q.put_nowait(b"\x00\x01" * 480)
        try:
            await asyncio.wait_for(session.run(), 1.5)
        except asyncio.TimeoutError:
            pass

    run(scenario())
    inputs = [m["realtimeInput"] for m in ws.sent if "realtimeInput" in m]
    audio = next(i["audio"] for i in inputs if "audio" in i)
    video = next(i["video"] for i in inputs if "video" in i)
    assert audio["mimeType"] == "audio/pcm;rate=16000"
    assert base64.b64decode(audio["data"]) == b"\x00\x01" * 480
    assert video["mimeType"] == "image/jpeg"
    assert base64.b64decode(video["data"]).startswith(b"\xff\xd8")


def test_a_cancelled_tool_call_is_not_executed():
    script = [
        (0, {"setupComplete": {}}),
        (0.1, {"toolCallCancellation": {"ids": ["z9"]}}),
        (0.1, {"toolCall": {"functionCalls": [{"id": "z9", "name": "click", "args": {"x": 1, "y": 1}}]}}),
    ]
    session, ws, *_ = make_session(script)
    try:
        run(asyncio.wait_for(session.run(), 3))
    except asyncio.TimeoutError:
        pass
    responses = [m for m in ws.sent if "toolResponse" in m][0]["toolResponse"]["functionResponses"]
    assert responses[0]["response"] == {"error": "cancelled"}


def test_an_idle_screen_sends_no_frames():
    session, ws, *_ = make_session([(0, {"setupComplete": {}})])
    try:
        run(asyncio.wait_for(session.run(), 3.5))
    except asyncio.TimeoutError:
        pass
    assert [m for m in ws.sent if "realtimeInput" in m] == []


def test_speaker_echo_guard_skips_mic_when_playing():
    session, ws, shared, speaker, mic_q = make_session([(0, {"setupComplete": {}})])
    speaker.is_playing = True
    shared.talking = True
    shared.full_duplex = False

    async def scenario():
        runner = asyncio.create_task(session.run())
        await asyncio.sleep(0.1)
        mic_q.put_nowait(b"\x00\x01" * 320)
        await asyncio.sleep(0.1)
        speaker.is_playing = False
        mic_q.put_nowait(b"\x00\x02" * 320)
        await asyncio.sleep(0.15)
        runner.cancel()
        try:
            await runner
        except asyncio.CancelledError:
            pass

    run(scenario())
    audios = [m["realtimeInput"]["audio"] for m in ws.sent if "realtimeInput" in m and "audio" in m["realtimeInput"]]
    assert len(audios) == 1
    assert base64.b64decode(audios[0]["data"]) == b"\x00\x02" * 320


def test_vad_gate_ignores_silence_and_flushes_preroll_on_speech():
    session, ws, shared, _, mic_q = make_session([(0, {"setupComplete": {}})])
    shared.talking = True
    shared.vad_gate = True

    quiet = b"\x00\x00" * 320
    loud = b"\x00\x10" * 320

    async def scenario():
        runner = asyncio.create_task(session.run())
        await asyncio.sleep(0.1)
        # Quiet ambient chunks should not trigger audio sending
        for _ in range(4):
            mic_q.put_nowait(quiet)
        await asyncio.sleep(0.1)
        assert not [m for m in ws.sent if "realtimeInput" in m and "audio" in m["realtimeInput"]]
        # Two loud chunks trigger speech and flush preroll
        mic_q.put_nowait(loud)
        mic_q.put_nowait(loud)
        await asyncio.sleep(0.1)
        runner.cancel()
        try:
            await runner
        except asyncio.CancelledError:
            pass

    run(scenario())
    audios = [m["realtimeInput"]["audio"] for m in ws.sent if "realtimeInput" in m and "audio" in m["realtimeInput"]]
    assert len(audios) == 6  # 4 preroll quiet chunks + 2 loud speech chunks


def test_batch_dedup_and_scroll_merging():
    script = [
        (0.0, {"setupComplete": {}}),
        (0.1, {"toolCall": {"functionCalls": [
            {"id": "1", "name": "open_app", "args": {"name": "https://www.youtube.com"}},
            {"id": "2", "name": "open_app", "args": {"name": "https://www.youtube.com"}},
            {"id": "3", "name": "scroll", "args": {"direction": "down", "amount": 5}},
            {"id": "4", "name": "scroll", "args": {"direction": "down", "amount": 5}},
        ]}}),
    ]
    session, ws, *_ = make_session(script)
    try:
        run(asyncio.wait_for(session.run(), 1.0))
    except asyncio.TimeoutError:
        pass
    responses = [m for m in ws.sent if "toolResponse" in m][0]["toolResponse"]["functionResponses"]
    assert [r["id"] for r in responses] == ["1", "2", "3", "4"]
    assert responses[0]["response"] == OK
    assert responses[1]["response"] == {"result": "ok", "note": "deduplicated"}
    assert responses[2]["response"] == OK
    assert responses[3]["response"] == OK


def test_cross_turn_circuit_breaker_blocks_excess_repeats():
    script = [
        (0.0, {"setupComplete": {}}),
        (0.05, {"toolCall": {"functionCalls": [{"id": "1", "name": "maximize_window", "args": {}}]}}),
        (0.05, {"toolCall": {"functionCalls": [{"id": "2", "name": "maximize_window", "args": {}}]}}),
        (0.05, {"toolCall": {"functionCalls": [{"id": "3", "name": "hotkey", "args": {"keys": "win+up"}}]}}),
        (0.05, {"toolCall": {"functionCalls": [{"id": "4", "name": "hotkey", "args": {"keys": "win+up"}}]}}),
        (0.05, {"toolCall": {"functionCalls": [{"id": "5", "name": "hotkey", "args": {"keys": "tab"}}]}}),
        (0.05, {"toolCall": {"functionCalls": [{"id": "6", "name": "hotkey", "args": {"keys": "tab"}}]}}),
    ]
    session, ws, *_ = make_session(script)
    try:
        run(asyncio.wait_for(session.run(), 4.5))
    except asyncio.TimeoutError:
        pass
    resps = [m["toolResponse"]["functionResponses"][0] for m in ws.sent if "toolResponse" in m]
    by_id = {r["id"]: r["response"] for r in resps}
    assert by_id["1"] == OK
    assert "error" in by_id["2"]  # maximize_window capped at 1 per user turn
    assert by_id["3"] == OK
    assert "error" in by_id["4"]  # non-navigation hotkey capped at 1 per user turn
    assert by_id["5"] == OK
    assert by_id["6"] == OK  # navigation hotkey allowed up to 3 steps


def test_near_duplicate_click_and_type_text_are_blocked():
    script = [
        (0.0, {"setupComplete": {}}),
        (0.05, {"toolCall": {"functionCalls": [{"id": "1", "name": "type_text", "args": {"text": "Hello world!", "press_enter": True}}]}}),
        (0.25, {"toolCall": {"functionCalls": [{"id": "2", "name": "type_text", "args": {"text": "hello world", "press_enter": True}}]}}),
        (0.35, {"toolCall": {"functionCalls": [{"id": "3", "name": "click", "args": {"x": 500, "y": 500}}]}}),
        (0.55, {"toolCall": {"functionCalls": [{"id": "4", "name": "click", "args": {"x": 504, "y": 497}}]}}),
    ]
    session, ws, *_ = make_session(script)
    try:
        run(asyncio.wait_for(session.run(), 3.0))
    except asyncio.TimeoutError:
        pass
    resps = [m["toolResponse"]["functionResponses"][0] for m in ws.sent if "toolResponse" in m]
    by_id = {r["id"]: r["response"] for r in resps}
    assert by_id["1"] == OK
    assert "error" in by_id["2"]
    assert by_id["3"] == OK
    assert "error" in by_id["4"]


def test_scroll_is_capped_at_two_turns_per_direction():
    script = [
        (0.0, {"setupComplete": {}}),
        (0.05, {"toolCall": {"functionCalls": [{"id": "1", "name": "scroll", "args": {"direction": "up", "amount": 10}}]}}),
        (0.20, {"toolCall": {"functionCalls": [{"id": "2", "name": "scroll", "args": {"direction": "up", "amount": 10}}]}}),
        (0.35, {"toolCall": {"functionCalls": [{"id": "3", "name": "scroll", "args": {"direction": "up", "amount": 10}}]}}),
    ]
    session, ws, *_ = make_session(script)
    try:
        run(asyncio.wait_for(session.run(), 2.5))
    except asyncio.TimeoutError:
        pass
    resps = [m["toolResponse"]["functionResponses"][0] for m in ws.sent if "toolResponse" in m]
    by_id = {r["id"]: r["response"] for r in resps}
    assert by_id["1"] == OK
    assert by_id["2"] == OK
    assert "error" in by_id["3"]


async def _wait_for(pred, timeout: float = 2.5) -> None:
    deadline = asyncio.get_running_loop().time() + timeout
    while not pred():
        if asyncio.get_running_loop().time() >= deadline:
            raise AssertionError("timed out waiting for condition")
        await asyncio.sleep(0.02)


def test_ctrl_t_repeat_and_arg_variants_are_blocked():
    assert Session._action_signature("hotkey", {"keys": "Ctrl+T", "repeat": 4}) == ("hotkey", "ctrl+t")
    assert Session._action_signature("hotkey", {"keys": "t + Control", "repeat": 1}) == ("hotkey", "ctrl+t")

    script = [
        (0.0, {"setupComplete": {}}),
        (0.03, {"toolCall": {"functionCalls": [{"id": "1", "name": "hotkey", "args": {"keys": "Ctrl+T", "repeat": 4}}]}}),
        (0.05, {"toolCall": {"functionCalls": [{"id": "2", "name": "hotkey", "args": {"keys": "ctrl+t"}}]}}),
        (0.05, {"toolCall": {"functionCalls": [{"id": "3", "name": "hotkey", "args": {"keys": "t + Control", "repeat": 1}}]}}),
    ]
    session, ws, *_ = make_session(script)

    async def scenario():
        runner = asyncio.create_task(session.run())
        try:
            await _wait_for(lambda: sum(1 for m in ws.sent if "toolResponse" in m) >= 3, timeout=3.0)
        finally:
            runner.cancel()
            await asyncio.gather(runner, return_exceptions=True)

    run(scenario(), timeout=5)
    resps = [m["toolResponse"]["functionResponses"][0] for m in ws.sent if "toolResponse" in m]
    by_id = {r["id"]: r["response"] for r in resps}
    assert by_id["1"] == OK
    assert "error" in by_id["2"]
    assert "error" in by_id["3"]


def test_open_app_normalization_and_domain_dedup():
    assert Session._normalize_open_target("https://www.YouTube.com/") == ("https://www.youtube.com", "youtube.com")
    assert Session._normalize_open_target("Notepad.exe") == ("notepad", None)

    script = [
        (0.0, {"setupComplete": {}}),
        (0.03, {"toolCall": {"functionCalls": [{"id": "1", "name": "open_app", "args": {"name": "https://www.YouTube.com/"}}]}}),
        (0.05, {"toolCall": {"functionCalls": [{"id": "2", "name": "open_app", "args": {"name": "https://youtube.com/results?search_query=wind"}}]}}),
        (0.05, {"toolCall": {"functionCalls": [{"id": "3", "name": "open_app", "args": {"name": "Notepad.exe"}}]}}),
        (0.05, {"toolCall": {"functionCalls": [{"id": "4", "name": "open_app", "args": {"name": "notepad"}}]}}),
    ]
    session, ws, *_ = make_session(script)

    async def scenario():
        runner = asyncio.create_task(session.run())
        try:
            await _wait_for(lambda: sum(1 for m in ws.sent if "toolResponse" in m) >= 4, timeout=3.5)
        finally:
            runner.cancel()
            await asyncio.gather(runner, return_exceptions=True)

    run(scenario(), timeout=5)
    resps = [m["toolResponse"]["functionResponses"][0] for m in ws.sent if "toolResponse" in m]
    by_id = {r["id"]: r["response"] for r in resps}
    assert by_id["1"] == OK
    assert "error" in by_id["2"]
    assert by_id["3"] == OK
    assert "error" in by_id["4"]

    # An errored open_app must not poison subsequent calls to the same domain.
    attempts = []

    class FlakyOpenHands:
        def cursor(self):
            return None

        async def execute(self, name, args):
            attempts.append(args["name"])
            if len(attempts) == 1:
                return {"error": "launch failed"}
            return OK

    script2 = [
        (0.0, {"setupComplete": {}}),
        (0.03, {"toolCall": {"functionCalls": [{"id": "e1", "name": "open_app", "args": {"name": "https://example.com/1"}}]}}),
        (0.05, {"toolCall": {"functionCalls": [{"id": "e2", "name": "open_app", "args": {"name": "https://example.com/2"}}]}}),
    ]
    ws2 = FakeWS(script2)
    s2 = Session(ws2, Shared(), FakeScreen(), FlakyOpenHands(), FakeSpeaker(), asyncio.Queue(), "gemini-4-live")

    async def scenario2():
        runner = asyncio.create_task(s2.run())
        try:
            await _wait_for(lambda: sum(1 for m in ws2.sent if "toolResponse" in m) >= 2, timeout=3.0)
        finally:
            runner.cancel()
            await asyncio.gather(runner, return_exceptions=True)

    run(scenario2(), timeout=5)
    resps2 = [m["toolResponse"]["functionResponses"][0] for m in ws2.sent if "toolResponse" in m]
    assert resps2[0]["response"] == {"error": "launch failed"}
    assert resps2[1]["response"] == OK


def test_voice_barge_in_cancels_active_tool_batch_and_clears_speaker():
    events: list[tuple[str, str]] = []

    class SlowHands:
        def cursor(self):
            return None

        async def execute(self, name, args):
            events.append(("start", name))
            if name == "wait":
                try:
                    await asyncio.sleep(1.5)
                    events.append(("done", name))
                except asyncio.CancelledError:
                    events.append(("cancelled", name))
                    raise
            return OK

    script = [
        (0.0, {"setupComplete": {}}),
        (0.03, {"toolCall": {"functionCalls": [
            {"id": "w1", "name": "wait", "args": {"seconds": 1.5}},
            {"id": "c2", "name": "click", "args": {"x": 100, "y": 200}},
        ]}}),
    ]
    ws = FakeWS(script)
    shared = Shared(talking=True, vad_gate=True, full_duplex=False)
    speaker = FakeSpeaker()
    speaker.is_playing = True
    mic_q: asyncio.Queue = asyncio.Queue()
    session = Session(ws, shared, FakeScreen(), SlowHands(), speaker, mic_q, "gemini-4-live")

    quiet = b"\x10\x00" * 320
    loud = b"\x00\x10" * 320

    async def scenario():
        runner = asyncio.create_task(session.run())
        try:
            await _wait_for(lambda: ("start", "wait") in events and session._acting)
            # Quiet ambient sound must not trigger barge-in while speaker/acting are busy.
            mic_q.put_nowait(quiet)
            mic_q.put_nowait(quiet)
            await asyncio.sleep(0.06)
            assert speaker.cleared == 0
            assert not [m for m in ws.sent if "realtimeInput" in m and "audio" in m["realtimeInput"]]

            # Loud deliberate voice interrupts speaker + active tool batch and streams upstream.
            mic_q.put_nowait(loud)
            await _wait_for(
                lambda: any("toolResponse" in m for m in ws.sent) and "audio" in sent_kinds(ws),
                timeout=2.5,
            )
        finally:
            runner.cancel()
            await asyncio.gather(runner, return_exceptions=True)

    run(scenario(), timeout=5)
    assert speaker.cleared >= 1
    assert ("cancelled", "wait") in events
    assert ("start", "click") not in events
    responses = next(m["toolResponse"]["functionResponses"] for m in ws.sent if "toolResponse" in m)
    assert [(r["id"], r["response"]) for r in responses] == [
        ("w1", {"error": "cancelled"}),
        ("c2", {"error": "cancelled"}),
    ]


def test_session_cancel_current_and_mid_batch_tool_cancellation():
    events: list[tuple[str, str]] = []

    class SlowHands:
        def cursor(self):
            return None

        async def execute(self, name, args):
            events.append(("start", name))
            if name == "wait":
                try:
                    await asyncio.sleep(1.5)
                except asyncio.CancelledError:
                    events.append(("cancelled", name))
                    raise
            return OK

    # Direct cancel_current() aborts active tool batch and clears speaker.
    script1 = [
        (0.0, {"setupComplete": {}}),
        (0.03, {"toolCall": {"functionCalls": [
            {"id": "w1", "name": "wait", "args": {"seconds": 1.5}},
            {"id": "c2", "name": "click", "args": {"x": 5, "y": 5}},
        ]}}),
    ]
    ws1 = FakeWS(script1)
    sp1 = FakeSpeaker()
    sp1.is_playing = True
    s1 = Session(ws1, Shared(), FakeScreen(), SlowHands(), sp1, asyncio.Queue(), "gemini-4-live")

    async def scenario1():
        runner = asyncio.create_task(s1.run())
        try:
            await _wait_for(lambda: ("start", "wait") in events and s1._active_tool_task is not None)
            s1.cancel_current()
            await _wait_for(lambda: any("toolResponse" in m for m in ws1.sent))
        finally:
            runner.cancel()
            await asyncio.gather(runner, return_exceptions=True)

    run(scenario1(), timeout=5)
    assert sp1.cleared >= 1
    assert ("cancelled", "wait") in events
    assert ("start", "click") not in events
    r1 = next(m["toolResponse"]["functionResponses"] for m in ws1.sent if "toolResponse" in m)
    assert [(r["id"], r["response"]) for r in r1] == [
        ("w1", {"error": "cancelled"}),
        ("c2", {"error": "cancelled"}),
    ]

    # Mid-batch toolCallCancellation cancels only the targeted running call and lets subsequent calls run.
    events.clear()
    script2 = [
        (0.0, {"setupComplete": {}}),
        (0.03, {"toolCall": {"functionCalls": [
            {"id": "w2", "name": "wait", "args": {"seconds": 1.5}},
            {"id": "c3", "name": "click", "args": {"x": 5, "y": 5}},
        ]}}),
        (0.10, {"toolCallCancellation": {"ids": ["w2"]}}),
    ]
    ws2 = FakeWS(script2)
    s2 = Session(ws2, Shared(), FakeScreen(), SlowHands(), FakeSpeaker(), asyncio.Queue(), "gemini-4-live")

    async def scenario2():
        runner = asyncio.create_task(s2.run())
        try:
            await _wait_for(lambda: any("toolResponse" in m for m in ws2.sent))
        finally:
            runner.cancel()
            await asyncio.gather(runner, return_exceptions=True)

    run(scenario2(), timeout=5)
    assert ("cancelled", "wait") in events
    assert ("start", "click") in events
    r2 = next(m["toolResponse"]["functionResponses"] for m in ws2.sent if "toolResponse" in m)
    assert [(r["id"], r["response"]) for r in r2] == [
        ("w2", {"error": "cancelled"}),
        ("c3", OK),
    ]


def test_tts_deduplication_and_incomplete_fragment_check():
    session, *_ = make_session([])
    assert session._is_duplicate_tts("I've written the story for you.", now=10.0) is False
    assert session._is_duplicate_tts("I've written the story for you!", now=12.0) is True
    assert session._is_duplicate_tts("I've written the story for you.", now=15.0) is False  # expired >4s

    assert Session._is_incomplete_fragment("Open.") is True
    assert Session._is_incomplete_fragment("So, I'm") is True
    assert Session._is_incomplete_fragment("Can you open") is True
    assert Session._is_incomplete_fragment("Open Notepad and type hello") is False


def test_click_element_retry_cap_and_cancel_drains_queue():
    script = [
        (0.0, {"setupComplete": {}}),
        (0.03, {"toolCall": {"functionCalls": [{"id": "1", "name": "click_element", "args": {"name": "Star"}}]}}),
        (0.05, {"toolCall": {"functionCalls": [{"id": "2", "name": "click_element", "args": {"name": "Star"}}]}}),
        (0.05, {"toolCall": {"functionCalls": [{"id": "3", "name": "click_element", "args": {"name": "Star"}}]}}),
    ]
    session, ws, *_ = make_session(script)

    async def scenario():
        runner = asyncio.create_task(session.run())
        try:
            await _wait_for(lambda: sum(1 for m in ws.sent if "toolResponse" in m) >= 3, timeout=3.0)
        finally:
            runner.cancel()
            await asyncio.gather(runner, return_exceptions=True)

    run(scenario(), timeout=5)
    resps = [m["toolResponse"]["functionResponses"][0] for m in ws.sent if "toolResponse" in m]
    assert resps[0]["response"] == OK
    assert resps[1]["response"] == OK
    assert resps[2]["response"]["error"] == "stuck_loop_detected"
    assert resps[2]["response"]["ok"] is False

    # cancel_current drains queued tool batches immediately.
    session.calls_q.put_nowait([{"id": "q1", "name": "click", "args": {"x": 10, "y": 10}}])
    session.cancel_current()
    assert session.calls_q.empty()


def test_cycle_detector_and_declined_action_aborts_batch():
    session, *_ = make_session([])
    # Simulate a 3-step cycle with unchanged screen state.
    cyc = [
        ("click_element", "fill::1:left:1"),
        ("click_element", "blue::1:left:1"),
        ("click", "43:35:left:1"),
    ]
    for sig in cyc * 2:
        session._turn_history.append((sig, session.gate.last))
    assert session._detect_cycle(cyc[0]) is True

    # Declined action aborts remaining batch calls and blocks retry in the same turn.
    declined_script = [
        (0.0, {"setupComplete": {}}),
        (0.03, {"toolCall": {"functionCalls": [
            {"id": "1", "name": "hotkey", "args": {"keys": "win+r"}},
            {"id": "2", "name": "type_text", "args": {"text": "cmd", "press_enter": True}},
        ]}}),
        (0.06, {"toolCall": {"functionCalls": [
            {"id": "3", "name": "hotkey", "args": {"keys": "win+r"}},
        ]}}),
    ]
    ws = FakeWS(declined_script)
    hands = Hands((0, 0, 1920, 1080), True, Confirm(False))
    s = Session(ws, Shared(), FakeScreen(), hands, FakeSpeaker(), asyncio.Queue(), "gemini-4-live")

    async def scenario():
        runner = asyncio.create_task(s.run())
        try:
            await _wait_for(lambda: sum(1 for m in ws.sent if "toolResponse" in m) >= 2, timeout=3.0)
        finally:
            runner.cancel()
            await asyncio.gather(runner, return_exceptions=True)

    run(scenario(), timeout=5)
    resps = [m["toolResponse"]["functionResponses"] for m in ws.sent if "toolResponse" in m]
    assert resps[0][0]["response"] == {"error": "the user declined"}
    assert "aborted: user declined" in resps[0][1]["response"]["error"]
    assert "aborted: user previously declined" in resps[1][0]["response"]["error"]


def test_idle_reconnect_preserves_memory_rules_app_and_plan():
    import tempfile
    from pathlib import Path
    from windows_wind.memory import MemoryStore

    with tempfile.TemporaryDirectory() as tmp:
        mem_path = Path(tmp) / "memory.json"
        mem = MemoryStore(path=mem_path)
        mem.remember("Always save files to wind_done")
        mem.set_active_app("Book1 - Microsoft Excel")
        mem.set_plan("Flight Comparison", ["Search flights", "Enter 6 columns"])

        # Reload from disk to verify persistence across sessions/reconnects.
        reloaded = MemoryStore(path=mem_path)
        prompt_text = reloaded.facts_prompt()
        assert "Always save files to wind_done" in prompt_text
        assert "Book1 - Microsoft Excel" in prompt_text
        assert "Flight Comparison" in prompt_text

        # Simulate GoAway -> Rotate -> new Session using the same memory & handle.
        ws1 = FakeWS([
            (0.0, {"setupComplete": {}}),
            (0.05, {"sessionResumptionUpdate": {"newHandle": "HANDLE-MEM", "resumable": True}}),
            (0.05, {"goAway": {"timeLeft": "20s"}}),
        ])
        shared = Shared()
        hands = Hands((0, 0, 1920, 1080), True, Confirm(False), memory=reloaded)
        s1 = Session(ws1, shared, FakeScreen(), hands, FakeSpeaker(), asyncio.Queue(), "gemini-4-live")
        try:
            run(s1.run(), timeout=5)
        except Rotate:
            pass
        assert shared.handle == "HANDLE-MEM"

        ws2 = FakeWS([(0.0, {"setupComplete": {}})])
        s2 = Session(ws2, shared, FakeScreen(), hands, FakeSpeaker(), asyncio.Queue(), "gemini-4-live")
        try:
            run(asyncio.wait_for(s2.run(), 0.2))
        except asyncio.TimeoutError:
            pass
        setup2 = ws2.sent[0]["setup"]
        assert setup2["sessionResumption"] == {"handle": "HANDLE-MEM"}
        sys_text = setup2["systemInstruction"]["parts"][0]["text"]
        assert "Always save files to wind_done" in sys_text
        assert "Book1 - Microsoft Excel" in sys_text
        assert "Flight Comparison" in sys_text


def test_cycle_detector_with_pil_image_and_multistep_workflows():
    from PIL import Image

    session, *_ = make_session([])
    session.gate.last = Image.new("L", (64, 36), 50)
    # Must not raise TypeError: unhashable type: 'Image'
    assert session._detect_cycle(("click", "10:10:left:1")) is False

    # Multi-row Excel typing (type_text + tab) and multi-slide PPT (ctrl+m + type_text)
    # must not be falsely blocked by cycle detector or circuit breaker.
    script = [
        (0.0, {"setupComplete": {}}),
        (0.03, {"toolCall": {"functionCalls": [
            {"id": "e1", "name": "type_text", "args": {"text": "Row1", "press_enter": False}},
            {"id": "e2", "name": "hotkey", "args": {"keys": "tab"}},
            {"id": "e3", "name": "type_text", "args": {"text": "100", "press_enter": True}},
            {"id": "e4", "name": "type_text", "args": {"text": "Row2", "press_enter": False}},
            {"id": "e5", "name": "hotkey", "args": {"keys": "tab"}},
            {"id": "e6", "name": "type_text", "args": {"text": "200", "press_enter": True}},
        ]}}),
        (0.05, {"toolCall": {"functionCalls": [
            {"id": "p1", "name": "hotkey", "args": {"keys": "ctrl+m"}},
            {"id": "p2", "name": "type_text", "args": {"text": "Slide 2", "press_enter": True}},
            {"id": "p3", "name": "hotkey", "args": {"keys": "ctrl+m"}},
            {"id": "p4", "name": "type_text", "args": {"text": "Slide 3", "press_enter": True}},
        ]}}),
    ]
    ws = FakeWS(script)
    s = Session(ws, Shared(), FakeScreen(), Hands((0, 0, 1920, 1080), True, Confirm(False)), FakeSpeaker(), asyncio.Queue(), "gemini-4-live")

    async def scenario():
        runner = asyncio.create_task(s.run())
        try:
            await _wait_for(lambda: sum(1 for m in ws.sent if "toolResponse" in m) >= 2, timeout=3.0)
        finally:
            runner.cancel()
            await asyncio.gather(runner, return_exceptions=True)

    run(scenario(), timeout=5)
    resps = [m["toolResponse"]["functionResponses"] for m in ws.sent if "toolResponse" in m]
    assert all(r["response"] == OK for batch in resps for r in batch)


def test_stuck_loop_detection_and_barge_in_queue_flush():
    session, ws, shared, speaker, _ = make_session([])
    # Record 2 no-op clicks within 25px of (500, 500) on 1920x1080 -> 3rd attempt must be blocked.
    session._record_call("click", {"x": 500, "y": 500}, screen_changed=False)
    session._record_call("click", {"x": 505, "y": 502}, screen_changed=False)
    assert session._is_stuck_loop("click", {"x": 503, "y": 498}) is True
    assert session._is_stuck_loop("click", {"x": 800, "y": 800}) is False

    # Barge-in / cancel_current sets cancel_event and flushes queued actions immediately.
    session.calls_q.put_nowait([{"id": "q1", "name": "type_text", "args": {"text": "stale"}}])
    session.calls_q.put_nowait([{"id": "q2", "name": "drag", "args": {"from_x": 1, "from_y": 1, "to_x": 2, "to_y": 2}}])
    session.cancel_current()
    assert session.cancel_event.is_set()
    assert session.calls_q.empty()


def test_session_resumption_handle_reset_on_expired_error():
    import argparse
    import types
    import websockets.asyncio.client as ws_client
    from websockets.exceptions import ConnectionClosedError
    from websockets.frames import Close
    import windows_wind.app as app_mod

    shared = Shared(handle="stale-handle-123")
    shared.recent_turns.append("- User: open notepad")
    attempts = {"n": 0}

    class _FakeCM:
        async def __aenter__(self):
            attempts["n"] += 1
            if attempts["n"] == 1:
                raise ConnectionClosedError(
                    Close(1008, "BidiGenerateContent session not found or expired"),
                    None,
                )
            return FakeWS([(0.0, {"setupComplete": {}}), (0.05, {"goAway": {"timeLeft": "1s"}})])

        async def __aexit__(self, *exc):
            return False

    def _on_session(sess):
        if sess is not None and attempts["n"] >= 2:
            shared.stop.set()

    orig_connect = ws_client.connect
    ws_client.connect = lambda *a, **kw: _FakeCM()
    try:
        args = argparse.Namespace(model="gemini-4-live", dry_run=True)
        rc = run(
            app_mod.connect_loop(
                args, "fake-key", shared, FakeScreen(),
                Hands((0, 0, 1920, 1080), True, Confirm(False)),
                FakeSpeaker(), asyncio.Queue(),
                types.SimpleNamespace(set_state=lambda *a, **kw: None),
                "ready",
                on_session=_on_session,
            ),
            timeout=15,
        )
        assert rc == 0
        assert shared.handle is None
        assert attempts["n"] >= 2
    finally:
        ws_client.connect = orig_connect


def test_non_blocking_voice_approval_state():
    from windows_wind.console import ApprovalState, make_confirmer

    class _NoopIsland:
        async def confirm(self, what, timeout=30.0):
            return None

    async def scenario():
        approval = ApprovalState()
        confirmer = make_confirmer(_NoopIsland(), approval=approval, timeout=5.0)
        task = asyncio.create_task(confirmer("delete note.txt"))
        await asyncio.sleep(0.05)
        assert approval.is_pending is True
        assert approval.resolve(True) is True
        return await task

    assert run(scenario(), timeout=5) is True


def test_local_date_grounding_and_autonomous_plan_continuation():
    from datetime import datetime
    from windows_wind.live import local_date_line
    from windows_wind.memory import MemoryStore
    import tempfile
    from pathlib import Path

    fixed_now = datetime.now().astimezone()
    expected_dt = fixed_now.strftime("%A, %B %d, %Y %I:%M %p (%Z)")
    assert local_date_line(fixed_now) == f"Current Local Date: {expected_dt}"
    setup_txt = build_setup("gemini-4-live", None, now=fixed_now)["setup"]["systemInstruction"]["parts"][0]["text"]
    assert f"Local Date & Time: {expected_dt}" in setup_txt

    with tempfile.TemporaryDirectory() as td:
        mem = MemoryStore(path=Path(td) / "mem.json")
        mem.set_plan("Book flight December 20", ["Open Chrome", "Search flights", "Compare prices"])
        ws = FakeWS([(0.0, {"setupComplete": {}})])
        hands = Hands((0, 0, 1920, 1080), True, Confirm(False), memory=mem)
        s = Session(ws, Shared(), FakeScreen(), hands, FakeSpeaker(), asyncio.Queue(), "gemini-4-live")

        async def scenario():
            s._loop = asyncio.get_running_loop()
            s.ready.set()
            s._schedule_plan_continuation()
            assert s._plan_continue_task is not None
            await s._plan_continue_task
            cont_msgs = [m for m in ws.sent if "clientContent" in m]
            assert len(cont_msgs) == 1
            assert "step 1/3 still pending" in cont_msgs[0]["clientContent"]["turns"][0]["parts"][0]["text"]

            # Barge-in / cancel stops further autonomous continuations.
            s.cancel_current()
            s._schedule_plan_continuation()
            assert s._plan_continue_count == 1

        run(scenario(), timeout=5)

    # Smart barge-in filter ignores unrelated chatter and catches explicit stop intent.
    assert Session._is_stop_or_correction_intent("some random youtube tv chatter") is False
    assert Session._is_stop_or_correction_intent("stop") is True
    assert Session._is_stop_or_correction_intent("wind stop") is True
    assert Session._is_stop_or_correction_intent("no do that instead") is True


def test_the_real_speech_model_rejects_silence_and_a_loud_click():
    detector = RealDetector()
    for chunk in [b"\x00\x00" * 320] * 10 + [b"\x00\x60" * 320] * 2 + [b"\x00\x00" * 320] * 10:
        assert detector.score(chunk) < 0.5
