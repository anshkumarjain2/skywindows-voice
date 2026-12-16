"""One Gemini Live connection: setup message, incoming events, mic and screen streaming, tool calls."""

from __future__ import annotations

import asyncio
import base64
import json
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from .console import say
from .constants import ACTIVE_WINDOW, MIC_RATE, MIN_FRAME_GAP
from .prompt import SYSTEM_PROMPT
from .screen import ChangeGate
from .tools import TOOLS

if TYPE_CHECKING:
    from .audio import Speaker
    from .hands import Hands


class Rotate(Exception):
    """The server asked us to reconnect (goAway) or closed the socket."""


@dataclass
class Shared:
    """State that outlives one WebSocket connection."""

    talking: bool = False
    active_until: float = 0.0
    handle: str | None = None  # session-resumption handle
    stop: asyncio.Event = field(default_factory=asyncio.Event)

    def touch(self, seconds: float = ACTIVE_WINDOW) -> None:
        self.active_until = max(self.active_until, time.monotonic() + seconds)


def build_setup(model: str, handle: str | None) -> dict:
    return {
        "setup": {
            "model": model if model.startswith("models/") else f"models/{model}",
            "generationConfig": {"responseModalities": ["AUDIO"]},
            "systemInstruction": {"parts": [{"text": SYSTEM_PROMPT}]},
            "tools": [{"functionDeclarations": TOOLS}],
            "inputAudioTranscription": {},
            "outputAudioTranscription": {},
            "realtimeInputConfig": {"activityHandling": "START_OF_ACTIVITY_INTERRUPTS"},
            # Without these, audio + video sessions end after about 2 minutes.
            "contextWindowCompression": {"slidingWindow": {}},
            "sessionResumption": {"handle": handle} if handle else {},
        }
    }


class Session:
    """One WebSocket connection to Gemini Live."""

    def __init__(self, ws, shared: Shared, screen, hands: Hands, speaker: Speaker,
                 mic_q: asyncio.Queue, model: str) -> None:
        self.ws, self.shared, self.screen, self.hands = ws, shared, screen, hands
        self.speaker, self.mic_q, self.model = speaker, mic_q, model
        self.ready = asyncio.Event()
        self.frame_now = asyncio.Event()
        self.calls_q: asyncio.Queue = asyncio.Queue()
        self.cancelled: set[str] = set()
        self.gate = ChangeGate()
        self._frame_lock = asyncio.Lock()
        self._last_frame = 0.0
        self._said_in = ""
        self._said_out = ""

    async def _send(self, obj: dict) -> None:
        await self.ws.send(json.dumps(obj))

    async def run(self) -> None:
        await self._send(build_setup(self.model, self.shared.handle))
        tasks = [asyncio.create_task(c) for c in (self._recv(), self._mic(), self._video(), self._tools())]
        try:
            done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for t in tasks:
                t.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
        for t in done:
            if not t.cancelled() and t.exception():
                raise t.exception()
        raise Rotate("the server closed the connection")

    # -- incoming messages
    async def _recv(self) -> None:
        async for raw in self.ws:
            msg = json.loads(raw.decode("utf-8") if isinstance(raw, (bytes, bytearray)) else raw)
            self._handle(msg)

    def _handle(self, msg: dict) -> None:
        if "setupComplete" in msg:
            self.ready.set()
            say("connected. Hold F9 to talk, F12 to stop.")
        update = msg.get("sessionResumptionUpdate")
        if isinstance(update, dict) and update.get("newHandle"):
            self.shared.handle = update["newHandle"]
        if msg.get("goAway"):
            raise Rotate("the server asked us to reconnect")
        if isinstance(msg.get("error"), dict):
            say(f"  server error: {msg['error'].get('message') or msg['error']}")
        call = msg.get("toolCall")
        if isinstance(call, dict):
            self._flush_transcripts()
            self.shared.touch()
            self.calls_q.put_nowait(call.get("functionCalls") or [])
        cancel = msg.get("toolCallCancellation")
        if isinstance(cancel, dict):
            self.cancelled.update(str(i) for i in cancel.get("ids") or [])
        content = msg.get("serverContent")
        if isinstance(content, dict):
            self._server_content(content)

    def _server_content(self, sc: dict) -> None:
        for part in (sc.get("modelTurn") or {}).get("parts") or []:
            inline = part.get("inlineData")
            if isinstance(inline, dict) and inline.get("data"):
                self.speaker.play(base64.b64decode(inline["data"]))
        if sc.get("interrupted"):
            self.speaker.clear()
            self._flush_transcripts()
        self._said_in += (sc.get("inputTranscription") or {}).get("text", "")
        self._said_out += (sc.get("outputTranscription") or {}).get("text", "")
        if sc.get("turnComplete"):
            self._flush_transcripts()

    def _flush_transcripts(self) -> None:
        if self._said_in.strip():
            say(f"you:    {self._said_in.strip()}")
        if self._said_out.strip():
            say(f"gemini: {self._said_out.strip()}")
        self._said_in = self._said_out = ""

    # -- outgoing: microphone (push to talk)
    async def _mic(self) -> None:
        await self.ready.wait()
        was_talking = False
        while True:
            chunk = await self.mic_q.get()
            talking = self.shared.talking
            if talking:
                if not was_talking:
                    self.shared.touch()
                    self.frame_now.set()  # show the model the screen as you start talking
                await self._send({"realtimeInput": {
                    "audio": {"data": base64.b64encode(chunk).decode(), "mimeType": f"audio/pcm;rate={MIC_RATE}"}
                }})
            elif was_talking:
                await self._send({"realtimeInput": {"audioStreamEnd": True}})
                self.shared.touch()
            was_talking = talking

    # -- outgoing: screen frames
    async def _send_frame(self, force: bool) -> bool:
        async with self._frame_lock:
            gap = MIN_FRAME_GAP - (time.monotonic() - self._last_frame)
            if gap > 0:
                await asyncio.sleep(gap)
            jpeg, thumb = await asyncio.to_thread(self.screen.frame, self.hands.cursor)
            if force:
                self.gate.last = thumb
            elif not self.gate.changed(thumb):
                return False
            await self._send({"realtimeInput": {
                "video": {"data": base64.b64encode(jpeg).decode(), "mimeType": "image/jpeg"}
            }})
            self._last_frame = time.monotonic()
            return True

    async def _video(self) -> None:
        await self.ready.wait()
        while True:
            try:
                await asyncio.wait_for(self.frame_now.wait(), timeout=1.0)
                self.frame_now.clear()
                forced = True
            except asyncio.TimeoutError:
                forced = False
            # Idle screen = no frames, so it costs nothing while you are not using it.
            if forced or time.monotonic() < self.shared.active_until:
                await self._send_frame(force=forced)

    # -- tool calls
    async def _tools(self) -> None:
        await self.ready.wait()
        while True:
            calls = await self.calls_q.get()
            responses = []
            for fc in calls:
                cid, name = str(fc.get("id", "")), fc.get("name", "")
                if cid in self.cancelled:
                    result = {"error": "cancelled"}
                else:
                    result = await self.hands.execute(name, fc.get("args") or {})
                responses.append({"id": cid, "name": name, "response": result})
            self.shared.touch()
            await asyncio.sleep(0.4)  # let the UI settle, then show the model the result
            await self._send_frame(force=True)
            await self._send({"toolResponse": {"functionResponses": responses}})
