"""One Gemini Live connection: setup message, incoming events, mic and screen streaming, tool calls."""

from __future__ import annotations

import asyncio
import base64
from datetime import datetime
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
from .constants import ACTION_FRAME_GAP, ACTIVE_WINDOW, MIC_RATE, MIN_FRAME_GAP
from .island import NoopIsland
from .prompt import render_system_prompt
from .safety import HOTKEY_ALIASES
from .screen import ChangeGate
from .speech import CONTINUES, END_SILENCE, INTERRUPTS, SPEECH, SpeechDetector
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
    recent_turns: deque[str] = field(default_factory=lambda: deque(maxlen=5))
    approval: object | None = None

    def touch(self, seconds: float = ACTIVE_WINDOW) -> None:
        self.active_until = max(self.active_until, time.monotonic() + seconds)


def local_date_line(now: datetime | None = None) -> str:
    """Return machine-local current date, time, day-of-week, and timezone string."""
    dt = now if now is not None else datetime.now().astimezone()
    return f"Current Local Date: {dt.strftime('%A, %B %d, %Y %I:%M %p (%Z)')}"


def build_setup(
    model: str,
    handle: str | None,
    memory_text: str = "",
    now: datetime | None = None,
    working_memory_text: str = "",
) -> dict:
    gen_cfg: dict = {"responseModalities": ["AUDIO"]}
    lower_model = model.lower()
    if ("gemini-4" in lower_model or "gemini-3" in lower_model) and "gemini-3.8" not in lower_model:
        thinking = os.getenv("GEMINI_THINKING_LEVEL", "MINIMAL").strip().upper() or "MINIMAL"
        gen_cfg["thinkingConfig"] = {"thinkingLevel": thinking}
    dt = now if now is not None else datetime.now().astimezone()
    dt_str = dt.strftime("%A, %B %d, %Y %I:%M %p (%Z)")
    sys_prompt = render_system_prompt(
        local_datetime=dt_str,
        user_memory=memory_text,
        working_memory=working_memory_text,
    )
    return {
        "setup": {
            "model": model if model.startswith("models/") else f"models/{model}",
            "generationConfig": gen_cfg,
            "systemInstruction": {"parts": [{"text": sys_prompt}]},
            "tools": [{"functionDeclarations": [
                # make the model wait for each result instead of talking on and clicking again
                {**t, "behavior": "BLOCKING"} if "gemini-4" in lower_model else t for t in TOOLS
            ]}],
            "inputAudioTranscription": {},
            "outputAudioTranscription": {},
            "realtimeInputConfig": {
                "activityHandling": "START_OF_ACTIVITY_INTERRUPTS",
                # Turns are marked here (activityStart / activityEnd), so only one side decides
                # when you have stopped speaking.
                "automaticActivityDetection": {"disabled": True},
            },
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
        elif name == "click_id":
            parts.append(f"Click #{args.get('id', '')}")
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
        elif name == "create_folder":
            parts.append("Create folder")
        elif name == "rename_path":
            parts.append("Rename")
        elif name == "list_directory":
            parts.append("List folder")
        elif name == "get_system_status":
            parts.append("System status")
        elif name == "zoom_region":
            parts.append("Zoom")
        elif name == "fetch_and_copy_image":
            parts.append("Copy image")
        elif name == "download_image":
            parts.append("Download image")
        elif name == "set_clipboard_text":
            parts.append("Set clipboard")
        elif name == "get_clipboard_info":
            parts.append("Check clipboard")
        elif name == "create_powerpoint":
            parts.append("Create PPT")
        elif name == "create_word_doc":
            parts.append("Create Doc")
        elif name == "write_note":
            parts.append("Write note")
        elif name == "read_text_file":
            parts.append("Read file")
        elif name == "write_text_file":
            parts.append("Write file")
        elif name == "memory_update":
            parts.append("Update memory")
        elif name == "memory_get":
            parts.append("Read memory")
        elif name == "remember_preference":
            parts.append("Save preference")
        elif name == "recall_memory":
            parts.append("Recall memory")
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
        self.cancel_event = asyncio.Event()
        self.calls_q: asyncio.Queue = asyncio.Queue()
        self.cancelled: set[str] = set()
        self.gate = ChangeGate(threshold=0.8)
        self._screen_epoch: int = 0
        self._batch_step: int = 0
        self._send_lock = asyncio.Lock()
        self._frame_lock = asyncio.Lock()
        self._last_frame = 0.0
        self._last_date = datetime.now().astimezone().date()
        self._plan_continue_count = 0
        self._plan_continue_task: asyncio.Task | None = None
        self._tools_ran_in_turn: int = 0
        self._promise_nudge_count: int = 0
        self._acting = False
        self._model_responding = False
        self._user_speaking = False
        self._turn_open = False  # between activityStart and activityEnd
        self._turn_action_counts: dict[tuple[str, str], int] = {}
        self._turn_history: list[tuple[tuple[str, str], object]] = []
        self._last_4_calls: deque[dict] = deque(maxlen=4)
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
        mem_store = getattr(self.hands, "memory", None)
        mem = mem_store.facts_prompt() if mem_store is not None and hasattr(mem_store, "facts_prompt") else ""
        wm = getattr(self.hands, "working_memory", None)
        if wm is None and mem_store is not None:
            wm = getattr(mem_store, "working_memory", None)
        working_mem = wm.snapshot_prompt() if wm is not None and hasattr(wm, "snapshot_prompt") else ""
        if not self.shared.handle and self.shared.recent_turns:
            summary = "Recent Conversation Summary:\n" + "\n".join(self.shared.recent_turns)
            mem = f"{mem}\n\n{summary}".strip() if mem else summary
        await self._send(
            build_setup(
                self.model,
                self.shared.handle,
                memory_text=mem,
                working_memory_text=working_mem,
            )
        )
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
            norm_in = self._norm_tts(self._said_in)
            approval = getattr(self.shared, "approval", None)
            if approval is not None and getattr(approval, "is_pending", False):
                words = set(norm_in.split())
                if words & {"yes", "confirm", "allow", "proceed", "approve", "ok", "okay"}:
                    approval.resolve(True)
                    self._said_in = ""
                    return
                if words & {"no", "cancel", "deny", "stop", "abort", "dont"}:
                    approval.resolve(False)
                    self.cancel_current()
                    self._said_in = ""
                    return
            elif self._is_stop_or_correction_intent(norm_in):
                self.cancel_current()
                return
            mem = getattr(self.hands, "memory", None)
            plan_active = bool(mem is not None and getattr(getattr(mem, "plan", None), "is_active", False))
            if plan_active and "wind" not in set(norm_in.split()):
                # Ignore casual/unrelated room chatter while a plan is actively executing.
                return
            if self.cancel_event.is_set() and len(norm_in.split()) >= 2:
                self._reset_turn_state()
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
            if not self._acting:
                self.cancel_event.clear()
            if self._said_in.strip() and not self._turn_reset_done:
                mem = getattr(self.hands, "memory", None)
                plan_active = bool(mem is not None and getattr(getattr(mem, "plan", None), "is_active", False))
                norm_in = self._norm_tts(self._said_in)
                if not plan_active or "wind" in norm_in.split() or self._is_stop_or_correction_intent(norm_in):
                    self._reset_turn_state()
            out_snapshot = self._said_out.strip()
            self._flush_transcripts()
            self._turn_reset_done = False
            self.island.set_state(self._idle_state())
            if not self._maybe_nudge_promise(out_snapshot):
                self._schedule_plan_continuation()

    @staticmethod
    def _is_stop_or_correction_intent(norm_text: str) -> bool:
        """Only trigger cancellation on explicit stop/correction intent, never unrelated chatter."""
        if not norm_text:
            return False
        explicit = {
            "stop", "cancel", "abort", "wait", "wrong", "pause", "pause yourself",
            "please pause yourself", "stop working", "dont do anything", "wind stop",
            "wind cancel", "wind pause", "never mind",
        }
        return norm_text in explicit or norm_text.startswith((
            "no do ", "wait no ", "wind stop", "wind pause", "stop ", "pause ",
            "please pause", "please stop", "please cancel",
        ))

    @staticmethod
    def _build_continuation_message(
        done_n: int, total_n: int, next_step: str, working_memory: str = ""
    ) -> dict:
        step_num = done_n + 1
        parts = [
            f"Plan active: step {step_num}/{total_n} still pending ({next_step}). "
            f"Continue executing Step {step_num} of {total_n} now without pausing."
        ]
        if working_memory.strip():
            parts.append(working_memory.strip())
        text = "\n\n".join(parts)
        return {"clientContent": {"turns": [{"role": "user", "parts": [{"text": text}]}], "turnComplete": True}}

    def _maybe_nudge_promise(self, out_text: str) -> bool:
        """If the model promised to act without calling any tool, nudge it once to execute."""
        if (
            self._tools_ran_in_turn > 0
            or self._promise_nudge_count >= 1
            or self._acting
            or not self.calls_q.empty()
            or self.cancel_event.is_set()
            or self._loop is None
            or not self._loop.is_running()
        ):
            return False
        low = self._norm_tts(out_text)
        promise_starts = (
            "i will ", "i ll ", "let me ", "opening ", "creating ", "drawing ",
            "searching ", "clicking ", "typing ", "starting ", "i am going to ",
        )
        if not low.startswith(promise_starts):
            return False
        self._promise_nudge_count += 1
        self._loop.create_task(self._send({
            "clientContent": {
                "turns": [{"role": "user", "parts": [{"text": "Execute the tool call now."}]}],
                "turnComplete": True,
            }
        }))
        return True

    def _schedule_plan_continuation(self) -> None:
        if (
            self._cancel_requested
            or self.cancel_event.is_set()
            or self._acting
            or self._model_responding
            or not self.calls_q.empty()
            or self._plan_continue_count >= 20
        ):
            return
        mem = getattr(self.hands, "memory", None)
        if mem is None or not hasattr(mem, "active_plan_progress"):
            return
        progress = mem.active_plan_progress()
        if progress is None or self._loop is None or not self._loop.is_running():
            return
        if self._plan_continue_task is not None and not self._plan_continue_task.done():
            return
        done_n, total_n, next_step = progress
        wm = getattr(self.hands, "working_memory", None)
        if wm is None:
            wm = getattr(mem, "working_memory", None)
        wm_snapshot = wm.snapshot_prompt() if wm is not None and hasattr(wm, "snapshot_prompt") else ""
        self._plan_continue_count += 1
        self._plan_continue_task = self._loop.create_task(
            self._send_plan_continuation(done_n, total_n, next_step, wm_snapshot)
        )

    async def _send_plan_continuation(
        self, done_n: int, total_n: int, next_step: str, working_memory: str = ""
    ) -> None:
        if self._cancel_requested or self.cancel_event.is_set():
            return
        today = datetime.now().astimezone().date()
        if today != self._last_date:
            self._last_date = today
            await self._send({"clientContent": {
                "turns": [{"role": "user", "parts": [{"text": local_date_line()}]}],
                "turnComplete": False,
            }})
        await self._send_frame(force=True)
        if self._cancel_requested or self.cancel_event.is_set():
            return
        await self._send(self._build_continuation_message(done_n, total_n, next_step, working_memory))

    def _forget_press(self) -> None:
        if getattr(self.hands, "pressed_at", None):
            self.hands.pressed_at = None

    def _reset_turn_state(self) -> None:
        self.cancel_event.clear()
        self._plan_continue_count = 0
        self._tools_ran_in_turn = 0
        self._promise_nudge_count = 0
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
        in_clean = self._said_in.strip()
        if in_clean:
            say(f"you:    {in_clean}")
            self.shared.recent_turns.append(f"- User: {in_clean[:140]}")
        out = self._said_out.strip()
        if out:
            if not self._is_duplicate_tts(out) and self._tts_replies_in_turn == 0:
                say(f"gemini: {out}")
                self.shared.recent_turns.append(f"- Wind: {out[:140]}")
                self._tts_replies_in_turn += 1
        self._said_in = self._said_out = ""
        self._turn_reset_done = False

    def cancel_current(self) -> None:
        """Immediately stop speaker output, signal cancel_event, and flush queued tool calls."""
        self.speaker.clear()
        self.cancel_event.set()
        if self._plan_continue_task is not None and not self._plan_continue_task.done():
            self._plan_continue_task.cancel()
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

    async def _begin_turn(self) -> None:
        if not self._turn_open:
            self._turn_open = True
            await self._send({"realtimeInput": {"activityStart": {}}})

    async def _end_turn(self) -> None:
        if self._turn_open:
            self._turn_open = False
            await self._send({"realtimeInput": {"activityEnd": {}}})

    async def _flush_speech_onset(
        self, preroll: deque[bytes], chunk: bytes, lvl: float, subtitle: str = ""
    ) -> None:
        self._user_speaking = True
        self._forget_press()
        self._reset_turn_state()
        self.shared.touch()
        self.frame_now.set()
        self.island.set_state("listening", subtitle, level=lvl)
        await self._begin_turn()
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
        detector = SpeechDetector()
        speech_hits = 0
        hangover_until = 0.0
        barge_grace_until = 0.0

        while True:
            chunk = await self.mic_q.get()
            talking = self.shared.talking
            if not talking:
                if was_talking:
                    await self._end_turn()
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
            voice = detector.score(chunk)
            # Suppress speaker echo and mid-action noise, but allow deliberate voice barge-in ("stop"/"cancel").
            speaker_busy = not self.shared.full_duplex and getattr(self.speaker, "is_playing", False)
            guarded = (speaker_busy or (self.shared.vad_gate and self._acting)) and now >= barge_grace_until
            if guarded:
                barge_thresh = max(0.032, noise_floor * 3.8)
                strong_barge = max(0.08, barge_thresh * 2.0)
                if voice is not None and not speaker_busy:
                    # Acting, not talking: your normal voice is enough to cut in (about 120 ms of it).
                    speech_hits = speech_hits + 1 if voice >= INTERRUPTS else 0
                    preroll.append(chunk)
                    interrupt = speech_hits >= 6
                else:
                    if voice is not None and voice < SPEECH:
                        speech_hits = 0  # loud noise from the speakers, not speech
                        preroll.clear()
                    elif lvl >= strong_barge:
                        speech_hits = max(speech_hits + 1, 2)
                    elif lvl >= barge_thresh:
                        speech_hits += 1
                        preroll.append(chunk)
                    else:
                        speech_hits = 0
                        if speaker_busy:
                            preroll.clear()
                        else:
                            noise_floor = min(0.030, max(0.004, noise_floor * 0.96 + lvl * 0.04))
                            preroll.append(chunk)
                    interrupt = speech_hits >= 2

                if interrupt:
                    self.cancel_current()
                    await self._flush_speech_onset(preroll, chunk, lvl, "Interrupted — listening")
                    was_talking = True
                    speech_hits = 0
                    hangover_until = now + 0.65
                    barge_grace_until = now + 0.45
                else:
                    if was_talking:
                        await self._end_turn()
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
                    self._forget_press()
                    self._reset_turn_state()
                    self.shared.touch()
                    self.frame_now.set()
                    await self._begin_turn()
                await self._send_audio(chunk)
                was_talking = True
                continue

            if voice is not None:
                if voice >= (CONTINUES if was_talking else SPEECH):
                    speech_hits += 1
                    hangover_until = now + END_SILENCE
                else:
                    speech_hits = 0
            thresh = max(0.014, noise_floor * 2.1)
            strong = max(0.024, noise_floor * 3.0)
            if voice is not None:
                pass
            elif lvl >= strong:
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
                    await self._end_turn()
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
    async def _pace_frame(self) -> None:
        """Wait until another picture may be sent (zooms and post-action frames count too)."""
        await asyncio.sleep(max(0.0, MIN_FRAME_GAP - (time.monotonic() - self._last_frame)))
        self._last_frame = time.monotonic()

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
                self._on_screen_changed()
            await self._pace_frame()
            await self._send({"realtimeInput": {
                "video": {"data": base64.b64encode(jpeg).decode(), "mimeType": "image/jpeg"}
            }})
            self._last_frame = time.monotonic()
            return True

    async def _video(self) -> None:
        """Send the screen when it is needed (you start speaking), not as a continuous stream.

        Streaming it made Google fall 5-30 seconds behind and drop the connection. Screenshots after
        each action are sent by the tool loop.
        """
        await self.ready.wait()
        while True:
            await self.frame_now.wait()
            self.frame_now.clear()
            await self._send_frame(force=False, bypass_gate=True)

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
            "click_element", "click_id", "hotkey", "type_text", "click", "scroll", "drag",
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
        if name == "click_id":
            return (name, f"{str(args.get('id', '')).strip()}:{str(args.get('button', 'left')).lower()}")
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

    def _on_screen_changed(self) -> None:
        self._screen_epoch += 1
        self._coord_attempts.clear()
        for k in [
            k for k in self._turn_action_counts
            if k[0] in {"click_element", "click_id", "click", "type_text", "drag", "scroll", "hotkey"}
        ]:
            del self._turn_action_counts[k]

    def _call_matches_target(self, prev: dict, name: str, args: dict) -> bool:
        if prev.get("name") != name:
            return False
        pargs = prev.get("args") or {}
        if name == "click":
            try:
                w = max(getattr(self.hands, "width", 1920), 1)
                h = max(getattr(self.hands, "height", 1080), 1)
                px1 = float(pargs.get("x", 0)) / 1000 * w
                py1 = float(pargs.get("y", 0)) / 1000 * h
                px2 = float(args.get("x", 0)) / 1000 * w
                py2 = float(args.get("y", 0)) / 1000 * h
                return ((px1 - px2) ** 2 + (py1 - py2) ** 2) ** 0.5 <= 25.0
            except (TypeError, ValueError):
                return pargs == args
        return self._action_signature(name, pargs) == self._action_signature(name, args)

    def _is_stuck_loop(self, name: str, args: dict) -> bool:
        if name not in {"click", "click_element", "click_id", "drag", "type_text", "hotkey"}:
            return False
        noop_hits = sum(
            1
            for entry in self._last_4_calls
            if not entry.get("screen_changed", True) and self._call_matches_target(entry, name, args)
        )
        return noop_hits >= 2

    def _record_call(self, name: str, args: dict, screen_changed: bool) -> None:
        self._last_4_calls.append({
            "name": name,
            "args": dict(args) if isinstance(args, dict) else {},
            "screen_changed": bool(screen_changed),
        })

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

    def _foreground_window_title(self) -> str:
        """Return foreground window title safely without raising in headless/test runs."""
        fn = getattr(self.hands, "_foreground_title", None)
        if callable(fn):
            try:
                return str(fn() or "")
            except Exception:
                return ""
        try:
            from .winapi import get_foreground_window_info
            info = get_foreground_window_info()
            return str((info or {}).get("title") or "")
        except Exception:
            return ""

    async def _run_tool_batch(
        self, calls: list[dict], responses: list[dict], handled_indices: set[int]
    ) -> None:
        read_only_tools = {
            "get_ui_elements", "list_windows", "stop_action", "plan_task", "step_done", "remember",
            "create_folder", "rename_path", "list_directory", "read_text_file", "write_text_file",
            "get_system_status", "zoom_region", "fetch_and_copy_image", "download_image",
            "set_clipboard_text", "get_clipboard_info", "create_powerpoint", "create_word_doc",
            "write_note", "memory_update", "memory_get", "remember_preference", "recall_memory",
        }
        nav_keys = {"tab", "enter", "backspace", "up", "down", "left", "right", "pageup", "pagedown", "space"}
        advance_hotkeys = nav_keys | {"ctrl+m", "ctrl+v", "escape"}
        state_change_tools = {
            "open_app", "focus_window", "close_window", "maximize_window",
            "click_element", "click_id", "click", "drag",
        }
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
            if cid in self.cancelled or self._cancel_requested or self.cancel_event.is_set():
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
                elif name in {"scroll", "click_element", "click_id"}:
                    limit = 2
                else:
                    limit = 1
                domain_hit = domain_sig is not None and self._turn_action_counts.get(domain_sig, 0) >= 1
                recent = self._recent_actions.get(sig)
                cooldown_hit = (
                    name in {"click", "drag", "type_text", "click_element", "click_id"}
                    and recent is not None
                    and (time.monotonic() - recent[0]) < 2.0
                    and recent[1] is self.gate.last
                    and self.gate.last is not None
                )
                coord_hit = (
                    name in {"click", "click_element", "click_id"}
                    and self._coord_attempts.get(sig, 0) >= 2
                )
                cycle_hit = self._detect_cycle(sig)
                if self._is_stuck_loop(name, args):
                    responses.append({
                        "id": cid,
                        "name": name,
                        "response": {
                            "ok": False,
                            "error": "stuck_loop_detected",
                            "hint": (
                                "Previous attempts had no effect. Change strategy "
                                "(e.g., type without Enter and click the dropdown suggestion, or use UIA/OS tool)."
                            ),
                        },
                    })
                    handled_indices.add(idx)
                    idx += 1
                    continue
                if count >= limit or domain_hit or cooldown_hit or coord_hit or cycle_hit:
                    err_msg = (
                        "retry cap (2) or cycle reached for this target: switch strategy (use hotkey, get_ui_elements, or ask user)"
                        if (name in {"click", "click_element", "click_id"} and (coord_hit or cycle_hit or count >= limit))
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
            self._tools_ran_in_turn += 1
            if isinstance(result, dict) and "_zoom_jpeg" in result:
                zoom_bytes = result.pop("_zoom_jpeg")
                if zoom_bytes:
                    await self._pace_frame()
                    await self._send({"realtimeInput": {
                        "video": {"data": base64.b64encode(zoom_bytes).decode(), "mimeType": "image/jpeg"}
                    }})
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
                    "drag", "step_done", "plan_task", "click_element", "click_id", "click", "open_app", "focus_window",
                }
                is_input_advance = (name == "type_text") or (
                    name == "hotkey" and sig is not None and sig[1] in advance_hotkeys
                )
                if is_ui_transition or is_input_advance:
                    # UI transitions and input advances move to a new cell/slide/shape; allow subsequent actions.
                    for k in [
                        k for k in self._turn_action_counts
                        if k[0] in {"click_element", "click_id", "click", "type_text"}
                        or (k[0] == "hotkey" and k[1] in advance_hotkeys)
                    ]:
                        if k != sig:
                            del self._turn_action_counts[k]
                            self._recent_actions.pop(k, None)
                    for k in [
                        k for k in seen_batch
                        if k[0] in {"click_element", "click_id", "click", "type_text"}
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
                if name in {"click", "click_element", "click_id"}:
                    self._coord_attempts[sig] = self._coord_attempts.get(sig, 0) + 1
                if domain_sig is not None:
                    self._turn_action_counts[domain_sig] = self._turn_action_counts.get(domain_sig, 0) + 1
            responses.append({"id": cid, "name": name, "response": result})
            handled_indices.add(idx)
            idx += 1

        self.shared.touch()
        if not all_read_only and not self._cancel_requested and not self.cancel_event.is_set():
            pre_thumb = self.gate.last
            diff_val = 0.0
            changed = False
            if needs_visual_poll:
                # Dynamic UI settle poll: poll screen diff every 80ms up to 400ms, exit early once settled.
                for step in range(5):
                    if self._cancel_requested or self.cancel_event.is_set():
                        break
                    await asyncio.sleep(0.08)
                    jpeg, thumb = await asyncio.to_thread(self.screen.frame, self.hands.cursor)
                    if jpeg is None or thumb is None:
                        continue
                    diff_val = ChangeGate.diff_score(pre_thumb, thumb)
                    if diff_val >= self.gate.threshold or step == 4:
                        changed = pre_thumb is not None and diff_val >= self.gate.threshold
                        self.gate.last = thumb
                        await self._pace_frame()
                        await self._send({"realtimeInput": {
                            "video": {"data": base64.b64encode(jpeg).decode(), "mimeType": "image/jpeg"}
                        }})
                        self._last_frame = time.monotonic()
                        if changed:
                            self._on_screen_changed()
                        break
                if responses:
                    last_resp = responses[-1].get("response")
                    if isinstance(last_resp, dict) and getattr(self.hands, "dry_run", True) is False:
                        ok_val = bool(last_resp.get("ok", "error" not in last_resp))
                        last_resp.setdefault("ok", ok_val)
                        last_resp.setdefault("found", ok_val)
                        last_resp["screen_changed"] = changed
                        last_resp["diff_score"] = round(diff_val, 2)
                        fg_title = str(last_resp.get("foreground_window") or self._foreground_window_title())
                        last_resp.setdefault("foreground_window", fg_title)
                        last_resp["verified_state"] = {
                            "foreground_window": fg_title,
                            "screen_changed": changed,
                        }
                        if not changed and "error" not in last_resp and last_resp.get("result") not in ("pressed", "already_pressed"):
                            last_resp["warning"] = (
                                "screen did not change; do NOT claim success — try another control or strategy"
                            )
                for fc_i, fc_item in enumerate(calls):
                    if fc_i in handled_indices and fc_item.get("name") not in read_only_tools:
                        self._record_call(fc_item.get("name", ""), fc_item.get("args") or {}, changed)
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
