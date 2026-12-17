"""One Gemini Live connection: setup message, incoming events, mic and screen streaming, tool calls."""

from __future__ import annotations

import asyncio
import base64
import json
import re
import time
from collections import deque
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from .audio import pcm_level
from .console import say
from .constants import ACTION_FRAME_GAP, ACTIVE_WINDOW, MIC_RATE, MIN_FRAME_GAP
from .island import NoopIsland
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
    mode: str = "auto"  # "auto" (hands-free), "ptt" (hold F9), or "paused"
    vad_gate: bool = False  # local speech gate for hands-free laptop mic
    full_duplex: bool = False
    active_until: float = 0.0
    handle: str | None = None  # session-resumption handle
    stop: asyncio.Event = field(default_factory=asyncio.Event)

    def touch(self, seconds: float = ACTIVE_WINDOW) -> None:
        self.active_until = max(self.active_until, time.monotonic() + seconds)


def build_setup(model: str, handle: str | None) -> dict:
    gen_cfg: dict = {"responseModalities": ["AUDIO"]}
    lower_model = model.lower()
    if "gemini-4" in lower_model or "gemini-3" in lower_model:
        gen_cfg["thinkingConfig"] = {"thinkingLevel": "MINIMAL"}
    return {
        "setup": {
            "model": model if model.startswith("models/") else f"models/{model}",
            "generationConfig": gen_cfg,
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


def _describe_calls(calls: list[dict]) -> str:
    if not calls:
        return "Working…"
    parts = []
    for fc in calls[:2]:
        name = fc.get("name", "")
        args = fc.get("args") or {}
        if name == "open_app":
            parts.append(f"Open {args.get('name', '')}")
        elif name == "focus_window":
            parts.append(f"Focus {args.get('title', '')}")
        elif name == "close_window":
            parts.append(f"Close {args.get('title', '')}")
        elif name == "maximize_window":
            parts.append("Maximize")
        elif name == "click_element":
            parts.append(f"Click {args.get('name', '')}")
        elif name == "get_ui_elements":
            parts.append("Reading UI")
        elif name == "type_text":
            parts.append(f"Type {str(args.get('text', ''))[:24]}")
        elif name == "hotkey":
            parts.append(f"Key {args.get('keys', '')}")
        elif name == "click":
            parts.append("Click")
        elif name == "scroll":
            parts.append(f"Scroll {args.get('direction', '')}")
        elif name == "drag":
            parts.append("Drag")
        elif name == "list_windows":
            parts.append("Checking windows")
        else:
            parts.append(name.replace("_", " ").title())
    return " · ".join(parts)


class Session:
    """One WebSocket connection to Gemini Live."""

    def __init__(
        self,
        ws,
        shared: Shared,
        screen,
        hands: Hands,
        speaker: Speaker,
        mic_q: asyncio.Queue,
        model: str,
        island=None,
        ready_hint: str = "connected. Hold F9 to talk, F12 to stop.",
    ) -> None:
        self.ws, self.shared, self.screen, self.hands = ws, shared, screen, hands
        self.speaker, self.mic_q, self.model = speaker, mic_q, model
        self.island = island if island is not None else NoopIsland()
        self.ready_hint = ready_hint
        self.ready = asyncio.Event()
        self.frame_now = asyncio.Event()
        self.calls_q: asyncio.Queue = asyncio.Queue()
        self.cancelled: set[str] = set()
        self.gate = ChangeGate()
        self._send_lock = asyncio.Lock()
        self._frame_lock = asyncio.Lock()
        self._last_frame = 0.0
        self._acting = False
        self._user_speaking = False
        self._turn_action_counts: dict[tuple[str, str], int] = {}
        self._turn_reset_done = False
        self._said_in = ""
        self._said_out = ""

    async def _send(self, obj: dict) -> None:
        async with self._send_lock:
            try:
                await asyncio.wait_for(self.ws.send(json.dumps(obj)), timeout=15.0)
            except asyncio.TimeoutError as exc:
                raise Rotate("send timed out") from exc

    async def run(self) -> None:
        self.island.set_state("connecting")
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

    def _idle_state(self) -> str:
        if self.shared.mode == "paused":
            return "paused"
        return "listening" if self._user_speaking else "ready"

    # -- incoming messages
    async def _recv(self) -> None:
        async for raw in self.ws:
            msg = json.loads(raw.decode("utf-8") if isinstance(raw, (bytes, bytearray)) else raw)
            self._handle(msg)

    def _handle(self, msg: dict) -> None:
        if "setupComplete" in msg:
            self.ready.set()
            say(self.ready_hint)
            self.island.set_state(self._idle_state())
        update = msg.get("sessionResumptionUpdate")
        if isinstance(update, dict) and update.get("newHandle"):
            self.shared.handle = update["newHandle"]
        if msg.get("goAway"):
            raise Rotate("the server asked us to reconnect")
        if isinstance(msg.get("error"), dict):
            err = msg["error"].get("message") or msg["error"]
            say(f"  server error: {err}")
            self.island.set_state("error", str(err))
        call = msg.get("toolCall")
        if isinstance(call, dict):
            self._flush_transcripts()
            self.shared.touch()
            calls = call.get("functionCalls") or []
            self.island.set_state("acting", _describe_calls(calls))
            self.calls_q.put_nowait(calls)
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
                pcm = base64.b64decode(inline["data"])
                self.speaker.play(pcm)
                self.island.set_state("speaking", self._said_out.strip(), level=pcm_level(pcm))
        if sc.get("interrupted"):
            self.speaker.clear()
            self._flush_transcripts()
            self.island.set_state(self._idle_state())
        in_txt = (sc.get("inputTranscription") or {}).get("text", "")
        if in_txt:
            self._said_in += in_txt
            if not self._turn_reset_done and len(self._said_in.strip()) >= 3:
                self._turn_action_counts.clear()
                self._turn_reset_done = True
            self.shared.touch()
            self.island.set_state("listening", f"You: {self._said_in.strip()}")
        out_txt = (sc.get("outputTranscription") or {}).get("text", "")
        if out_txt:
            self._said_out += out_txt
            self.island.set_state("speaking", self._said_out.strip())
        if sc.get("turnComplete"):
            self._flush_transcripts()
            self._turn_reset_done = False
            self.island.set_state(self._idle_state())

    def _flush_transcripts(self) -> None:
        if self._said_in.strip():
            say(f"you:    {self._said_in.strip()}")
        if self._said_out.strip():
            say(f"gemini: {self._said_out.strip()}")
        self._said_in = self._said_out = ""
        self._turn_reset_done = False

    async def _send_audio(self, chunk: bytes) -> None:
        await self._send({"realtimeInput": {
            "audio": {"data": base64.b64encode(chunk).decode(), "mimeType": f"audio/pcm;rate={MIC_RATE}"}
        }})

    # -- outgoing: microphone
    async def _mic(self) -> None:
        await self.ready.wait()
        was_talking = False
        preroll: deque[bytes] = deque(maxlen=18)  # ~360 ms pre-speech buffer
        noise_floor = 0.007
        speech_hits = 0
        hangover_until = 0.0

        while True:
            chunk = await self.mic_q.get()
            talking = self.shared.talking
            if not talking:
                if was_talking:
                    await self._send({"realtimeInput": {"audioStreamEnd": True}})
                    self.shared.touch()
                    self.island.set_level(0.0)
                was_talking = False
                self._user_speaking = False
                speech_hits = 0
                preroll.clear()
                continue

            # Prevent laptop speakers from echoing back, and don't interrupt hands-free mode mid-action with noise.
            speaker_busy = not self.shared.full_duplex and getattr(self.speaker, "is_playing", False)
            if speaker_busy or (self.shared.vad_gate and self._acting):
                if was_talking:
                    await self._send({"realtimeInput": {"audioStreamEnd": True}})
                    self.island.set_level(0.0)
                was_talking = False
                self._user_speaking = False
                speech_hits = 0
                preroll.clear()
                continue

            lvl = pcm_level(chunk)
            if not self.shared.vad_gate:
                self.island.set_level(lvl)
                if not was_talking:
                    self._user_speaking = True
                    self._turn_action_counts.clear()
                    self.shared.touch()
                    self.frame_now.set()
                await self._send_audio(chunk)
                was_talking = True
                continue

            now = time.monotonic()
            thresh = max(0.014, noise_floor * 2.1)
            strong = max(0.024, noise_floor * 3.0)
            if lvl >= strong:
                speech_hits = 2
                hangover_until = now + 0.65
            elif lvl >= thresh:
                speech_hits += 1
                hangover_until = now + 0.65
            else:
                speech_hits = 0
                noise_floor = min(0.030, max(0.004, noise_floor * 0.96 + lvl * 0.04))

            if was_talking:
                self.island.set_level(lvl)
                if now < hangover_until:
                    await self._send_audio(chunk)
                else:
                    await self._send({"realtimeInput": {"audioStreamEnd": True}})
                    self.shared.touch()
                    self.island.set_level(0.0)
                    was_talking = False
                    self._user_speaking = False
                    self.island.set_state(self._idle_state())
                    preroll.clear()
            elif speech_hits >= 2:
                self._user_speaking = True
                self._turn_action_counts.clear()
                self.shared.touch()
                self.frame_now.set()
                self.island.set_state("listening", level=lvl)
                for pre in preroll:
                    await self._send_audio(pre)
                preroll.clear()
                await self._send_audio(chunk)
                was_talking = True
            else:
                self.island.set_level(lvl * 0.18)
                preroll.append(chunk)

    # -- outgoing: screen frames
    async def _send_frame(self, force: bool) -> bool:
        async with self._frame_lock:
            min_gap = ACTION_FRAME_GAP if force else MIN_FRAME_GAP
            gap = min_gap - (time.monotonic() - self._last_frame)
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
                triggered = True
            except asyncio.TimeoutError:
                triggered = False
            if self._acting and not triggered:
                continue
            # Skip duplicate unchanged frames on speech onset so voice turns stay ~1s fast.
            if triggered or self._user_speaking:
                await self._send_frame(force=False)

    # -- tool calls
    @staticmethod
    def _action_signature(name: str, args: dict) -> tuple[str, str] | None:
        if name not in {
            "open_app", "focus_window", "close_window", "maximize_window",
            "click_element", "hotkey", "type_text", "click", "scroll",
        }:
            return None
        if not isinstance(args, dict):
            return (name, "{}")
        if name == "click":
            bx = round(float(args.get("x", 0)) / 20.0)
            by = round(float(args.get("y", 0)) / 20.0)
            return (name, f"{bx}:{by}:{args.get('button', 'left')}:{args.get('clicks', 1)}")
        if name == "scroll":
            return (name, str(args.get("direction", "down")).lower())
        if name == "type_text":
            norm_txt = re.sub(r"[^a-z0-9]+", " ", str(args.get("text", "")).lower()).strip()
            return (name, f"{norm_txt}:{bool(args.get('press_enter', False))}")
        return (name, json.dumps(args, sort_keys=True))

    async def _tools(self) -> None:
        await self.ready.wait()
        read_only_tools = {"get_ui_elements", "list_windows"}
        nav_keys = {"tab", "backspace", "up", "down", "left", "right", "pageup", "pagedown", "space"}
        ui_settle_tools = {"open_app", "focus_window", "close_window", "maximize_window", "click_element", "click"}
        while True:
            calls = await self.calls_q.get()
            self._acting = True
            try:
                responses = []
                needs_settle = False
                all_read_only = bool(calls)
                seen_batch: set[tuple[str, str]] = set()
                idx = 0
                while idx < len(calls):
                    fc = calls[idx]
                    cid, name = str(fc.get("id", "")), fc.get("name", "")
                    args = fc.get("args") or {}
                    if name not in read_only_tools:
                        all_read_only = False
                    if name in ui_settle_tools or (
                        name == "type_text" and isinstance(args, dict) and args.get("press_enter")
                    ) or (
                        name == "hotkey" and isinstance(args, dict)
                        and any(k in str(args.get("keys", "")).lower() for k in ("enter", "ctrl+t", "ctrl+w", "win"))
                    ):
                        needs_settle = True
                    if cid in self.cancelled:
                        responses.append({"id": cid, "name": name, "response": {"error": "cancelled"}})
                        idx += 1
                        continue
                    # Collapse consecutive identical scroll calls into one smooth scroll.
                    if name == "scroll" and isinstance(args, dict):
                        direction = str(args.get("direction", "down")).lower()
                        total_amt = int(args.get("amount", 5))
                        extra_ids = []
                        j = idx + 1
                        while j < len(calls):
                            nfc = calls[j]
                            nargs = nfc.get("args") or {}
                            ncid = str(nfc.get("id", ""))
                            if (
                                nfc.get("name") == "scroll"
                                and ncid not in self.cancelled
                                and isinstance(nargs, dict)
                                and str(nargs.get("direction", "down")).lower() == direction
                            ):
                                total_amt += int(nargs.get("amount", 5))
                                extra_ids.append(ncid)
                                j += 1
                            else:
                                break
                        merged_args = dict(args)
                        merged_args["amount"] = min(max(total_amt, 1), 40)
                        sig = ("scroll", direction)
                        if self._turn_action_counts.get(sig, 0) >= 2:
                            result = {
                                "error": "duplicate action blocked: already scrolled this direction twice; verify screen or try click_element"
                            }
                        else:
                            result = await self.hands.execute(name, merged_args)
                            if isinstance(result, dict) and "error" not in result:
                                self._turn_action_counts[sig] = self._turn_action_counts.get(sig, 0) + 1
                        responses.append({"id": cid, "name": name, "response": result})
                        for ecid in extra_ids:
                            responses.append({"id": ecid, "name": name, "response": result})
                        idx = j
                        continue
                    sig = self._action_signature(name, args)
                    if sig and sig in seen_batch:
                        responses.append({"id": cid, "name": name, "response": {"result": "ok", "note": "deduplicated"}})
                        idx += 1
                        continue
                    if sig:
                        count = self._turn_action_counts.get(sig, 0)
                        is_nav = (
                            name == "hotkey"
                            and isinstance(args, dict)
                            and str(args.get("keys", "")).strip().lower() in nav_keys
                        )
                        limit = 3 if is_nav else (2 if name == "scroll" else 1)
                        if count >= limit:
                            responses.append({
                                "id": cid,
                                "name": name,
                                "response": {
                                    "error": "duplicate action blocked: already ran for this command; verify screen or try another method"
                                },
                            })
                            idx += 1
                            continue
                        seen_batch.add(sig)
                    result = await self.hands.execute(name, args)
                    if sig and isinstance(result, dict) and "error" not in result:
                        self._turn_action_counts[sig] = self._turn_action_counts.get(sig, 0) + 1
                    responses.append({"id": cid, "name": name, "response": result})
                    idx += 1
                self.shared.touch()
                if not all_read_only:
                    await asyncio.sleep(0.22 if needs_settle else 0.06)
                    await self._send_frame(force=True)
                self.island.set_state("thinking")
                await self._send({"toolResponse": {"functionResponses": responses}})
            finally:
                self._acting = False
