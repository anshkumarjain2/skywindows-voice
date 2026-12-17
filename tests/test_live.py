import asyncio
import base64

from windows_wind.hands import OK, Hands
from windows_wind.live import Rotate, Session, Shared, build_setup
from windows_wind.tools import TOOLS
from helpers import Confirm, FakeScreen, FakeSpeaker, FakeWS, run, sent_kinds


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
