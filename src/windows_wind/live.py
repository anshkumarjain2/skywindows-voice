"""One Gemini Live connection: setup message, incoming events, mic and screen streaming, tool calls."""

from __future__ import annotations

import asyncio
import base64
import json
import os
import re
import time
from collections import deque
from dataclasses import dataclass, field
from typing import TYPE_CHECKING
from urllib.parse import urlsplit, urlunsplit

from .audio import pcm_level
from .console import say
from .constants import ACTION_FRAME_GAP, ACTIVE_WINDOW, LIVE_FRAME_GAP, LIVE_HEARTBEAT_GAP, MIC_RATE, MIN_FRAME_GAP
from .island import NoopIsland
from .prompt import SYSTEM_PROMPT
from .safety import HOTKEY_ALIASES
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


def build_setup(model: str, handle: str | None, memory_text: str = "") -> dict:
    gen_cfg: dict = {"responseModalities": ["AUDIO"]}
    lower_model = model.lower()
    if "gemini-4" in lower_model or "gemini-3" in lower_model:
        thinking = os.getenv("GEMINI_THINKING_LEVEL", "MINIMAL").strip().upper() or "MINIMAL"
        gen_cfg["thinkingConfig"] = {"thinkingLevel": thinking}
    sys_prompt = SYSTEM_PROMPT if not memory_text else f"{SYSTEM_PROMPT}\n\n{memory_text}"
    return {
        "setup": {
            "model": model if model.startswith("models/") else f"models/{model}",
            "generationConfig": gen_cfg,
            "systemInstruction": {"parts": [{"text": sys_prompt}]},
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
        elif name == "move_mouse":
            parts.append("Move mouse")
        elif name == "scroll":
            parts.append(f"Scroll {args.get('direction', '')}")
        elif name == "drag":
            parts.append("Drag")
        elif name == "list_windows":
            parts.append("Checking windows")
        elif name == "stop_action":
            parts.append("Stopping")
        elif name == "plan_task":
            parts.append("Planning")
        elif name == "step_done":
            parts.append("Step done")
        elif name == "remember":
            parts.append("Remembering")
        else:
            parts.append(name.replace("_", " ").title())
    return " · ".join(parts)


_MOD_ORDER = {"ctrl": 0, "alt": 1, "shift": 2, "win": 3}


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
        self.gate = ChangeGate(threshold=0.8)
        self._screen_epoch: int = 0
        self._batch_step: int = 0
        self._send_lock = asyncio.Lock()
        self._frame_lock = asyncio.Lock()
        self._last_frame = 0.0
        self._acting = False
        self._model_responding = False
        self._user_speaking = False
        self._turn_action_counts: dict[tuple[str, str], int] = {}
        self._turn_history: list[tuple[tuple[str, str], object]] = []
        self._coord_attempts: dict[tuple[str, str], int] = {}
        self._denied_this_turn: set[tuple[str, str]] = set()
        self._tts_replies_in_turn: int = 0
        self._turn_reset_done = False
        self._said_in = ""
        self._said_out = ""
        self._recent_tts: dict[str, float] = {}
        self._recent_actions: dict[tuple[str, str], tuple[float, object]] = {}
        self._loop: asyncio.AbstractEventLoop | None = None
        self._active_tool_task: asyncio.Task | None = None
        self._active_exec_task: asyncio.Task | None = None
        self._active_call_id: str | None = None
        self._cancel_requested: bool = False

    async def _send(self, obj: dict) -> None:
        async with self._send_lock:
            try:
                await asyncio.wait_for(self.ws.send(json.dumps(obj)), timeout=25.0)
            except asyncio.TimeoutError as exc:
                raise Rotate("send timed out") from exc

    async def run(self) -> None:
        self._loop = asyncio.get_running_loop()
        self.island.set_state("connecting")
        mem = self.hands.memory.facts_prompt() if hasattr(self.hands, "memory") else ""
        await self._send(build_setup(self.model, self.shared.handle, memory_text=mem))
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
            if (
                self._active_call_id is not None
                and self._active_call_id in self.cancelled
                and self._active_exec_task is not None
                and not self._active_exec_task.done()
            ):
                self._active_exec_task.cancel()
        content = msg.get("serverContent")
        if isinstance(content, dict):
            self._server_content(content)

    def _server_content(self, sc: dict) -> None:
        parts = (sc.get("modelTurn") or {}).get("parts") or []
        if parts:
            self._model_responding = True
        for part in parts:
            inline = part.get("inlineData")
            if isinstance(inline, dict) and inline.get("data"):
                pcm = base64.b64decode(inline["data"])
                self.speaker.play(pcm)
                self.island.set_state("speaking", self._said_out.strip(), level=pcm_level(pcm))
        if sc.get("interrupted"):
            self._model_responding = False
            self.speaker.clear()
            self._flush_transcripts()
            self.island.set_state(self._idle_state())
        in_txt = (sc.get("inputTranscription") or {}).get("text", "")
        if in_txt:
            self._said_in += in_txt
            if not self._turn_reset_done and len(self._said_in.strip()) >= 3:
                self._reset_turn_state()
                self._turn_reset_done = True
            self.shared.touch()
            self.island.set_state("listening", f"You: {self._said_in.strip()}")
        out_txt = (sc.get("outputTranscription") or {}).get("text", "")
        if out_txt:
            self._model_responding = True
            self._said_out += out_txt
            norm_so_far = self._norm_tts(self._said_out)
            now = time.monotonic()
            mid_batch = self._acting or not self.calls_q.empty()
            if mid_batch or self._tts_replies_in_turn >= 1 or (
                len(norm_so_far) >= 16 and (now - self._recent_tts.get(norm_so_far, 0.0)) <= 4.0
            ):
                self.speaker.clear()
            self.island.set_state("speaking", self._said_out.strip())
        if sc.get("turnComplete"):
            self._model_responding = False
            if self._said_in.strip() and not self._turn_reset_done:
                self._reset_turn_state()
            self._flush_transcripts()
            self._turn_reset_done = False
            self.island.set_state(self._idle_state())

    def _reset_turn_state(self) -> None:
        self._turn_action_counts.clear()
        self._turn_history.clear()
        self._coord_attempts.clear()
        self._denied_this_turn.clear()
        self._batch_step = 0
        self._tts_replies_in_turn = 0

    @staticmethod
    def _norm_tts(text: str) -> str:
        return re.sub(r"[^a-z0-9]+", " ", text.lower()).strip()

    def _is_duplicate_tts(self, text: str, now: float | None = None) -> bool:
        """Return True if an identical/near-identical confirmation was spoken within 4 seconds."""
        key = self._norm_tts(text)
        if len(key) < 8:
            return False
        ts = time.monotonic() if now is None else now
        expired = [k for k, t in self._recent_tts.items() if ts - t > 4.0]
        for k in expired:
            del self._recent_tts[k]
        if key in self._recent_tts:
            return True
        self._recent_tts[key] = ts
        return False

    @staticmethod
    def _is_incomplete_fragment(text: str) -> bool:
        """Fast O(1) check for 1-2 word incomplete trailing fragments."""
        clean = re.sub(r"[^a-z0-9' ]+", "", text.lower()).strip()
        if not clean:
            return False
        words = clean.split()
        if len(words) <= 2 and clean in {
            "open", "so i'm", "can you", "please", "uh", "um", "hey", "wind", "and", "the",
        }:
            return True
        return len(words) <= 3 and clean in {"can you open", "please open", "i want to"}

    def _flush_transcripts(self) -> None:
        if self._said_in.strip():
            say(f"you:    {self._said_in.strip()}")
        out = self._said_out.strip()
        if out:
            if not self._is_duplicate_tts(out) and self._tts_replies_in_turn == 0:
                say(f"gemini: {out}")
                self._tts_replies_in_turn += 1
        self._said_in = self._said_out = ""
        self._turn_reset_done = False

    def cancel_current(self) -> None:
        """Immediately stop speaker output and cancel any in-flight or queued tool calls."""
        self.speaker.clear()
        task = self._active_tool_task
        if task is not None and not task.done():
            self._cancel_requested = True
        while not self.calls_q.empty():
            try:
                self.calls_q.get_nowait()
            except asyncio.QueueEmpty:
                break
        if task is not None and not task.done():
            if self._loop is not None and self._loop.is_running():
                try:
                    running = asyncio.get_running_loop()
                except RuntimeError:
                    running = None
                if running is self._loop:
                    task.cancel()
                else:
                    self._loop.call_soon_threadsafe(task.cancel)
            else:
                task.cancel()
        self.island.set_state("listening", "Interrupted — listening")

    async def _send_audio(self, chunk: bytes) -> None:
        await self._send({"realtimeInput": {
            "audio": {"data": base64.b64encode(chunk).decode(), "mimeType": f"audio/pcm;rate={MIC_RATE}"}
        }})

    async def _flush_speech_onset(
        self, preroll: deque[bytes], chunk: bytes, lvl: float, subtitle: str = ""
    ) -> None:
        self._user_speaking = True
        self._reset_turn_state()
        self.shared.touch()
        self.frame_now.set()
        self.island.set_state("listening", subtitle, level=lvl)
        for pre in preroll:
            await self._send_audio(pre)
        preroll.clear()
        await self._send_audio(chunk)

    # -- outgoing: microphone
    async def _mic(self) -> None:
        await self.ready.wait()
        was_talking = False
        preroll: deque[bytes] = deque(maxlen=18)  # ~360 ms pre-speech buffer
        noise_floor = 0.007
        speech_hits = 0
        hangover_until = 0.0
        barge_grace_until = 0.0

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
                barge_grace_until = 0.0
                preroll.clear()
                continue

            now = time.monotonic()
            lvl = pcm_level(chunk)
            # Suppress speaker echo and mid-action noise, but allow deliberate voice barge-in ("stop"/"cancel").
            speaker_busy = not self.shared.full_duplex and getattr(self.speaker, "is_playing", False)
            guarded = (speaker_busy or (self.shared.vad_gate and self._acting)) and now >= barge_grace_until
            if guarded:
                barge_thresh = max(0.032, noise_floor * 3.8)
                strong_barge = max(0.08, barge_thresh * 2.0)
                if lvl >= strong_barge:
                    speech_hits = max(speech_hits + 1, 2)
                elif lvl >= barge_thresh:
                    speech_hits += 1
                else:
                    speech_hits = 0
                    if speaker_busy:
                        preroll.clear()
                    else:
                        noise_floor = min(0.030, max(0.004, noise_floor * 0.96 + lvl * 0.04))
                        preroll.append(chunk)

                if speech_hits >= 2:
                    self.cancel_current()
                    await self._flush_speech_onset(preroll, chunk, lvl, "Interrupted — listening")
                    was_talking = True
                    speech_hits = 0
                    hangover_until = now + 0.65
                    barge_grace_until = now + 0.45
                else:
                    if lvl >= barge_thresh:
                        preroll.append(chunk)
                    if was_talking:
                        await self._send({"realtimeInput": {"audioStreamEnd": True}})
                        self.island.set_level(0.0)
                    was_talking = False
                    self._user_speaking = False
                continue

            if not self.shared.vad_gate and self._acting and not was_talking:
                if lvl >= max(0.032, noise_floor * 3.8):
                    self.cancel_current()
                    self.island.set_state("listening", "Interrupted — listening", level=lvl)
                    barge_grace_until = now + 0.45

            if not self.shared.vad_gate:
                preroll.clear()
                self.island.set_level(lvl)
                if not was_talking:
                    self._user_speaking = True
                    self._reset_turn_state()
                    self.shared.touch()
                    self.frame_now.set()
                await self._send_audio(chunk)
                was_talking = True
                continue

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
                await self._flush_speech_onset(preroll, chunk, lvl)
                was_talking = True
            else:
                self.island.set_level(lvl * 0.18)
                preroll.append(chunk)

    # -- outgoing: screen frames
    async def _send_frame(self, force: bool, *, bypass_gate: bool = False) -> bool:
        async with self._frame_lock:
            min_gap = ACTION_FRAME_GAP if force else MIN_FRAME_GAP
            gap = min_gap - (time.monotonic() - self._last_frame)
            if gap > 0:
                await asyncio.sleep(gap)
            jpeg, thumb = await asyncio.to_thread(self.screen.frame, self.hands.cursor)
            if jpeg is None or thumb is None:
                return False
            prev_last = self.gate.last
            changed = self.gate.changed(thumb)
            if force or bypass_gate:
                if not changed:
                    self.gate.last = thumb
            elif not changed:
                return False
            if prev_last is not None and changed:
                self._screen_epoch += 1
                self._coord_attempts.clear()
                for k in [
                    k for k in self._turn_action_counts
                    if k[0] in {"click_element", "click", "type_text", "drag", "scroll", "hotkey"}
                ]:
                    del self._turn_action_counts[k]
            await self._send({"realtimeInput": {
                "video": {"data": base64.b64encode(jpeg).decode(), "mimeType": "image/jpeg"}
            }})
            self._last_frame = time.monotonic()
            return True

    async def _video(self) -> None:
        await self.ready.wait()
        last_heartbeat = time.monotonic()
        while True:
            is_active = self._acting or self.shared.talking or time.monotonic() < self.shared.active_until
            if not is_active:
                await self.frame_now.wait()
                self.frame_now.clear()
                await self._send_frame(force=False, bypass_gate=True)
                last_heartbeat = time.monotonic()
                continue
            try:
                await asyncio.wait_for(self.frame_now.wait(), timeout=LIVE_FRAME_GAP)
                self.frame_now.clear()
                # Speech onset: send one paced frame so Gemini sees current focus/UI immediately.
                await self._send_frame(force=False, bypass_gate=True)
                last_heartbeat = time.monotonic()
            except asyncio.TimeoutError:
                # Continuous live stream (change-gated, with periodic heartbeat, paused while Wind is speaking/responding).
                if not self._model_responding and not getattr(self.speaker, "is_playing", False):
                    now = time.monotonic()
                    heartbeat_due = (now - last_heartbeat) >= LIVE_HEARTBEAT_GAP
                    if await self._send_frame(force=False, bypass_gate=heartbeat_due):
                        last_heartbeat = now

    # -- tool calls
    @staticmethod
    def _normalize_open_target(raw_name: str) -> tuple[str, str | None]:
        """Return (canonical_target, domain_or_none) for open_app deduplication."""
        target = raw_name.strip().lower()
        if target.startswith(("http://", "https://")):
            parsed = urlsplit(target)
            path = parsed.path.rstrip("/")
            norm_url = urlunsplit((parsed.scheme, parsed.netloc, path, parsed.query, parsed.fragment))
            domain = parsed.netloc.removeprefix("www.") or None
            return norm_url, domain
        return target.removesuffix(".exe").strip(), None

    @staticmethod
    def _action_signature(name: str, args: dict) -> tuple[str, str] | None:
        if name not in {
            "open_app", "focus_window", "close_window", "maximize_window",
            "click_element", "hotkey", "type_text", "click", "scroll", "drag",
        }:
            return None
        if not isinstance(args, dict):
            return (name, "{}")
        if name == "click":
            try:
                bx = round(float(args.get("x", 0)) / 20.0)
                by = round(float(args.get("y", 0)) / 20.0)
                clicks = int(args.get("clicks", 1))
            except (TypeError, ValueError):
                return (name, json.dumps(args, sort_keys=True, default=str))
            return (name, f"{bx}:{by}:{str(args.get('button', 'left')).lower()}:{clicks}")
        if name == "drag":
            try:
                fx = round(float(args.get("from_x", 0)) / 20.0)
                fy = round(float(args.get("from_y", 0)) / 20.0)
                tx = round(float(args.get("to_x", 0)) / 20.0)
                ty = round(float(args.get("to_y", 0)) / 20.0)
            except (TypeError, ValueError):
                return (name, json.dumps(args, sort_keys=True, default=str))
            return (name, f"{fx}:{fy}:{tx}:{ty}:{str(args.get('button', 'left')).lower()}")
        if name == "scroll":
            return (name, str(args.get("direction", "down")).lower())
        if name == "type_text":
            norm_txt = re.sub(r"[^a-z0-9]+", " ", str(args.get("text", "")).lower()).strip()
            return (name, f"{norm_txt}:{bool(args.get('press_enter', False))}")
        if name == "hotkey":
            raw_keys = [
                HOTKEY_ALIASES.get(k, k)
                for k in re.split(r"\s*\+\s*", str(args.get("keys", "")).strip().lower())
                if k
            ]
            norm_keys = sorted(
                raw_keys,
                key=lambda k: (0, _MOD_ORDER[k]) if k in _MOD_ORDER else (1, k),
            )
            return (name, "+".join(norm_keys))
        if name == "open_app":
            norm_target, _ = Session._normalize_open_target(str(args.get("name", "")))
            return (name, norm_target)
        if name in {"focus_window", "close_window", "maximize_window"}:
            return (name, str(args.get("title", "")).strip().lower())
        if name == "click_element":
            try:
                index = int(args.get("index", 1))
                clicks = int(args.get("clicks", 1))
            except (TypeError, ValueError):
                return (name, json.dumps(args, sort_keys=True, default=str))
            return (
                name,
                f"{str(args.get('name', '')).strip().lower()}:{str(args.get('kind', '')).strip().lower()}"
                f":{index}:{str(args.get('button', 'left')).lower()}:{clicks}",
            )
        return (name, json.dumps(args, sort_keys=True, default=str))

    async def _exec_tool(self, cid: str, name: str, args: dict) -> dict:
        """Execute a single tool call inside a cancellable child task."""
        self._active_call_id = cid
        task = asyncio.create_task(self.hands.execute(name, args))
        self._active_exec_task = task
        try:
            return await task
        except asyncio.CancelledError:
            if cid in self.cancelled and not self._cancel_requested:
                return {"error": "cancelled"}
            raise
        finally:
            if self._active_exec_task is task:
                self._active_exec_task = None
            if self._active_call_id == cid:
                self._active_call_id = None

    def _screen_token(self) -> object:
        """Return a hashable token representing current screen/batch progress."""
        if self.gate.last is None:
            return None
        return (self._screen_epoch, self._batch_step)

    def _detect_cycle(self, sig: tuple[str, str]) -> bool:
        """Detect repeating 2-4 action cycles with unchanged screen state."""
        probe = self._turn_history + [(sig, self._screen_token())]
        for k in (2, 3, 4):
            if len(probe) >= 2 * k:
                a = probe[-2 * k:-k]
                b = probe[-k:]
                if [s for s, _ in a] == [s for s, _ in b]:
                    tokens = {
                        t if isinstance(t, (int, str, bytes, tuple, type(None))) else id(t)
                        for _, t in a + b
                    }
                    if len(tokens) <= 1:
                        return True
        return False

    async def _run_tool_batch(
        self, calls: list[dict], responses: list[dict], handled_indices: set[int]
    ) -> None:
        read_only_tools = {"get_ui_elements", "list_windows", "stop_action", "plan_task", "step_done", "remember"}
        nav_keys = {"tab", "enter", "backspace", "up", "down", "left", "right", "pageup", "pagedown", "space"}
        advance_hotkeys = nav_keys | {"ctrl+m", "ctrl+v", "escape"}
        state_change_tools = {"open_app", "focus_window", "close_window", "maximize_window", "click_element", "click", "drag"}
        needs_visual_poll = False
        all_read_only = bool(calls)
        seen_batch: set[tuple[str, str]] = set()
        if self._said_in.strip() and self._is_incomplete_fragment(self._said_in):
            for idx, fc in enumerate(calls):
                if fc.get("name") != "stop_action":
                    responses.append({
                        "id": str(fc.get("id", "")),
                        "name": fc.get("name", ""),
                        "response": {"error": "user speech fragment incomplete; ask briefly what to open or do"},
                    })
                    handled_indices.add(idx)
            if len(handled_indices) == len(calls):
                return
        idx = 0
        while idx < len(calls):
            fc = calls[idx]
            cid, name = str(fc.get("id", "")), fc.get("name", "")
            args = fc.get("args") or {}
            sig = self._action_signature(name, args)
            if name not in read_only_tools:
                all_read_only = False
            if name in state_change_tools or (
                name == "type_text" and isinstance(args, dict) and args.get("press_enter")
            ) or (
                name == "hotkey" and sig is not None
                and any(k in sig[1] for k in ("enter", "ctrl+t", "ctrl+w", "win", "alt+tab"))
            ):
                needs_visual_poll = True
            if cid in self.cancelled or self._cancel_requested:
                responses.append({"id": cid, "name": name, "response": {"error": "cancelled"}})
                handled_indices.add(idx)
                idx += 1
                continue
            # Collapse consecutive identical scroll calls into one smooth scroll.
            if name == "scroll" and isinstance(args, dict):
                direction = str(args.get("direction", "down")).lower()
                total_amt = int(args.get("amount", 5))
                extra: list[tuple[int, str]] = []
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
                        extra.append((j, ncid))
                        j += 1
                    else:
                        break
                merged_args = dict(args)
                merged_args["amount"] = min(max(total_amt, 1), 40)
                scroll_sig = ("scroll", direction)
                if self._turn_action_counts.get(scroll_sig, 0) >= 2:
                    result = {
                        "error": "duplicate action blocked: already scrolled this direction twice; verify screen or try click_element"
                    }
                else:
                    result = await self._exec_tool(cid, name, merged_args)
                    if isinstance(result, dict) and "error" not in result:
                        self._turn_action_counts[scroll_sig] = self._turn_action_counts.get(scroll_sig, 0) + 1
                responses.append({"id": cid, "name": name, "response": result})
                handled_indices.add(idx)
                for eidx, ecid in extra:
                    responses.append({"id": ecid, "name": name, "response": result})
                    handled_indices.add(eidx)
                idx = j
                continue

            domain_sig: tuple[str, str] | None = None
            if name == "open_app" and isinstance(args, dict):
                _, domain = self._normalize_open_target(str(args.get("name", "")))
                if domain:
                    domain_sig = ("open_app_domain", domain)

            if sig and sig in seen_batch:
                responses.append({"id": cid, "name": name, "response": {"result": "ok", "note": "deduplicated"}})
                handled_indices.add(idx)
                idx += 1
                continue
            if sig and sig in self._denied_this_turn:
                responses.append({
                    "id": cid,
                    "name": name,
                    "response": {"error": "aborted: user previously declined this action"},
                })
                handled_indices.add(idx)
                idx += 1
                continue
            if sig:
                count = self._turn_action_counts.get(sig, 0)
                is_nav = name == "hotkey" and sig[1] in nav_keys
                if is_nav:
                    limit = 3
                elif name in {"scroll", "click_element"}:
                    limit = 2
                else:
                    limit = 1
                domain_hit = domain_sig is not None and self._turn_action_counts.get(domain_sig, 0) >= 1
                recent = self._recent_actions.get(sig)
                cooldown_hit = (
                    name in {"click", "drag", "type_text", "click_element"}
                    and recent is not None
                    and (time.monotonic() - recent[0]) < 2.0
                    and recent[1] is self.gate.last
                    and self.gate.last is not None
                )
                coord_hit = (
                    name in {"click", "click_element"}
                    and self._coord_attempts.get(sig, 0) >= 2
                )
                cycle_hit = self._detect_cycle(sig)
                if count >= limit or domain_hit or cooldown_hit or coord_hit or cycle_hit:
                    err_msg = (
                        "retry cap (2) or cycle reached for this target: switch strategy (use hotkey, get_ui_elements, or ask user)"
                        if (name in {"click", "click_element"} and (coord_hit or cycle_hit or count >= limit))
                        else "duplicate action blocked: already ran for this command; verify screen or try another method"
                    )
                    responses.append({
                        "id": cid,
                        "name": name,
                        "response": {"error": err_msg},
                    })
                    handled_indices.add(idx)
                    idx += 1
                    continue
            result = await self._exec_tool(cid, name, args)
            if isinstance(result, dict) and result.get("error") == "the user declined":
                if sig:
                    self._denied_this_turn.add(sig)
                self.speaker.clear()
                while not self.calls_q.empty():
                    try:
                        self.calls_q.get_nowait()
                    except asyncio.QueueEmpty:
                        break
                responses.append({"id": cid, "name": name, "response": result})
                handled_indices.add(idx)
                for rem_idx in range(idx + 1, len(calls)):
                    rfc = calls[rem_idx]
                    responses.append({
                        "id": str(rfc.get("id", "")),
                        "name": rfc.get("name", ""),
                        "response": {"error": "aborted: user declined previous step"},
                    })
                    handled_indices.add(rem_idx)
                return
            if isinstance(result, dict) and "error" not in result:
                is_ui_transition = name in {
                    "drag", "step_done", "plan_task", "click_element", "click", "open_app", "focus_window",
                }
                is_input_advance = (name == "type_text") or (
                    name == "hotkey" and sig is not None and sig[1] in advance_hotkeys
                )
                if is_ui_transition or is_input_advance:
                    # UI transitions and input advances move to a new cell/slide/shape; allow subsequent actions.
                    for k in [
                        k for k in self._turn_action_counts
                        if k[0] in {"click_element", "click", "type_text"}
                        or (k[0] == "hotkey" and k[1] in advance_hotkeys)
                    ]:
                        if k != sig:
                            del self._turn_action_counts[k]
                            self._recent_actions.pop(k, None)
                    for k in [
                        k for k in seen_batch
                        if k[0] in {"click_element", "click", "type_text"}
                        or (k[0] == "hotkey" and k[1] in advance_hotkeys)
                    ]:
                        if k != sig:
                            seen_batch.discard(k)
                if name in {"drag", "step_done", "plan_task", "open_app", "focus_window"}:
                    for k in [k for k in self._coord_attempts if k != sig]:
                        del self._coord_attempts[k]
                if name in {"type_text", "drag", "step_done", "plan_task"}:
                    self._batch_step += 1
            if sig and isinstance(result, dict) and "error" not in result:
                seen_batch.add(sig)
                self._turn_action_counts[sig] = self._turn_action_counts.get(sig, 0) + 1
                self._recent_actions[sig] = (time.monotonic(), self.gate.last)
                self._turn_history.append((sig, self._screen_token()))
                if len(self._turn_history) > 20:
                    self._turn_history = self._turn_history[-20:]
                if name in {"click", "click_element"}:
                    self._coord_attempts[sig] = self._coord_attempts.get(sig, 0) + 1
                if domain_sig is not None:
                    self._turn_action_counts[domain_sig] = self._turn_action_counts.get(domain_sig, 0) + 1
            responses.append({"id": cid, "name": name, "response": result})
            handled_indices.add(idx)
            idx += 1

        self.shared.touch()
        if not all_read_only and not self._cancel_requested:
            if needs_visual_poll:
                # Adaptive poll: return immediately when the screen diffs, capped at 250ms.
                changed = False
                for _ in range(5):
                    if self._cancel_requested:
                        break
                    if await self._send_frame(force=False, bypass_gate=False):
                        changed = True
                        break
                    await asyncio.sleep(0.05)
                if not changed and not self._cancel_requested:
                    await self._send_frame(force=True)
                    if not getattr(self.hands, "dry_run", False) and responses:
                        last_resp = responses[-1].get("response")
                        if isinstance(last_resp, dict) and "error" not in last_resp:
                            last_resp["screen_changed"] = False
                            last_resp["warning"] = "screen did not change; do NOT claim success — try another control or strategy"
            else:
                await self._send_frame(force=True)

    async def _tools(self) -> None:
        await self.ready.wait()
        while True:
            calls = await self.calls_q.get()
            self._acting = True
            responses: list[dict] = []
            handled_indices: set[int] = set()
            batch_task: asyncio.Task | None = None
            try:
                if self._cancel_requested:
                    for fc in calls:
                        responses.append({
                            "id": str(fc.get("id", "")),
                            "name": fc.get("name", ""),
                            "response": {"error": "cancelled"},
                        })
                else:
                    batch_task = asyncio.create_task(
                        self._run_tool_batch(calls, responses, handled_indices)
                    )
                    self._active_tool_task = batch_task
                    try:
                        await batch_task
                    except asyncio.CancelledError:
                        if not self._cancel_requested:
                            raise
                        for idx, fc in enumerate(calls):
                            if idx not in handled_indices:
                                responses.append({
                                    "id": str(fc.get("id", "")),
                                    "name": fc.get("name", ""),
                                    "response": {"error": "cancelled"},
                                })
                self.shared.touch()
                if not self._cancel_requested:
                    self.island.set_state("thinking")
                if responses:
                    await self._send({"toolResponse": {"functionResponses": responses}})
            except asyncio.CancelledError:
                if batch_task is not None and not batch_task.done():
                    batch_task.cancel()
                    await asyncio.gather(batch_task, return_exceptions=True)
                raise
            finally:
                if self._active_tool_task is batch_task:
                    self._active_tool_task = None
                self._acting = False
                if self.calls_q.empty():
                    self._cancel_requested = False
