"""Full-duplex real-time audio-visual desktop controller over WebSockets."""

from __future__ import annotations

import argparse
import array
import asyncio
import base64
import io
import json
import math
import queue
import threading
import time
from collections import deque

from PIL import Image, ImageChops, ImageDraw, ImageStat

from config import (
    AUDIO_CHANNELS,
    FORCE_REFRESH_SEC,
    GEMINI_WS_URL,
    KILL_SWITCH_HOTKEY,
    MIC_BLOCKSIZE,
    MIC_SAMPLE_RATE,
    OPENAI_WS_URL,
    SPEAKER_SAMPLE_RATE,
    SYSTEM_INSTRUCTION,
    VAD_HANGOVER_SEC,
    VAD_SPEECH_THRESHOLD,
    Settings,
)
from os_controller import (
    OSController,
    gemini_tool_declarations,
    openai_tool_declarations,
)
from overlay_hud import OverlayHUD


def pcm16_rms(pcm: bytes) -> float:
    """Compute normalized RMS energy in [0.0, 1.0] for 16-bit mono PCM bytes."""
    if len(pcm) < 2:
        return 0.0
    samples = array.array("h")
    samples.frombytes(pcm[: len(pcm) - (len(pcm) % 2)])
    if not samples:
        return 0.0
    sub = samples[::4]
    mean_sq = sum(s * s for s in sub) / len(sub)
    return min(1.0, math.sqrt(mean_sq) / 8000.0)


class ScreenCapturer:
    """Thread-safe low-latency mss capturer resized to 1280x720 JPEG with delta detection."""

    def __init__(self, settings: Settings) -> None:
        self.left, self.top, self.width, self.height = settings.screen_rect
        self.target_w = settings.frame_width
        self.target_h = settings.frame_height
        self.quality = settings.jpeg_quality
        self.delta_threshold = settings.visual_delta_threshold
        self._tls = threading.local()
        self._last_thumb: Image.Image | None = None

    def _sct(self):
        sct = getattr(self._tls, "sct", None)
        if sct is None:
            import mss

            sct = mss.MSS() if hasattr(mss, "MSS") else mss.mss()
            self._tls.sct = sct
        return sct

    def capture_frame(self, force: bool = False, cursor_pos: tuple[int, int] | None = None) -> bytes | None:
        """Capture active monitor as 1280x720 JPEG bytes, or None if unchanged."""
        shot = self._sct().grab(
            {"left": self.left, "top": self.top, "width": self.width, "height": self.height}
        )
        img = Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")
        if img.size != (self.target_w, self.target_h):
            img = img.resize((self.target_w, self.target_h), Image.Resampling.BILINEAR)

        if cursor_pos is not None:
            cx = round((cursor_pos[0] - self.left) * (self.target_w / max(1, self.width)))
            cy = round((cursor_pos[1] - self.top) * (self.target_h / max(1, self.height)))
            draw = ImageDraw.Draw(img)
            draw.ellipse((cx - 8, cy - 8, cx + 8, cy + 8), outline=(255, 60, 60), width=2)
            draw.ellipse((cx - 2, cy - 2, cx + 2, cy + 2), fill=(255, 60, 60))

        thumb = img.convert("L").resize((64, 36), Image.Resampling.NEAREST)
        if not force and self._last_thumb is not None:
            mean_diff = ImageStat.Stat(ImageChops.difference(thumb, self._last_thumb)).mean[0]
            if mean_diff < self.delta_threshold:
                return None

        self._last_thumb = thumb
        buf = io.BytesIO()
        img.save(buf, "JPEG", quality=self.quality, optimize=False)
        return buf.getvalue()


class AudioIO:
    """Full-duplex sounddevice microphone input and interruptible speaker output."""

    def __init__(self, speaker_enabled: bool = True) -> None:
        self.speaker_enabled = speaker_enabled
        self._in_stream = None
        self._out_stream = None
        self._out_q: queue.Queue[bytes | None] = queue.Queue()
        self._out_thread: threading.Thread | None = None
        self._playing_until = 0.0
        self._writing = False

    @property
    def is_playing(self) -> bool:
        if not self.speaker_enabled:
            return False
        return self._writing or not self._out_q.empty() or time.monotonic() < self._playing_until

    def start(self, loop: asyncio.AbstractEventLoop, mic_queue: asyncio.Queue[bytes]) -> None:
        import sounddevice as sd

        def push_chunk(data: bytes) -> None:
            if mic_queue.full():
                try:
                    mic_queue.get_nowait()
                except asyncio.QueueEmpty:
                    pass
            mic_queue.put_nowait(data)

        def mic_callback(indata, frames, time_info, status) -> None:
            loop.call_soon_threadsafe(push_chunk, bytes(indata))

        self._in_stream = sd.RawInputStream(
            samplerate=MIC_SAMPLE_RATE,
            channels=AUDIO_CHANNELS,
            dtype="int16",
            blocksize=MIC_BLOCKSIZE,
            latency="low",
            callback=mic_callback,
        )
        self._in_stream.start()

        if self.speaker_enabled:
            self._out_stream = sd.RawOutputStream(
                samplerate=SPEAKER_SAMPLE_RATE,
                channels=AUDIO_CHANNELS,
                dtype="int16",
                latency="low",
            )
            self._out_stream.start()
            self._out_thread = threading.Thread(target=self._speaker_worker, name="skydive-speaker", daemon=True)
            self._out_thread.start()

    def _speaker_worker(self) -> None:
        bytes_per_sec = SPEAKER_SAMPLE_RATE * 2
        while True:
            pcm = self._out_q.get()
            if pcm is None:
                return
            self._writing = True
            try:
                now = time.monotonic()
                dur = len(pcm) / bytes_per_sec
                self._playing_until = max(self._playing_until, now) + dur
                self._out_stream.write(pcm)
            finally:
                self._writing = False
                self._playing_until = max(self._playing_until, time.monotonic() + 0.15)

    def play(self, pcm: bytes) -> None:
        if self.speaker_enabled and pcm:
            self._out_q.put(pcm)

    def clear(self) -> None:
        """Immediately flush queued audio playback on user barge-in."""
        while True:
            try:
                self._out_q.get_nowait()
            except queue.Empty:
                break
        self._playing_until = 0.0

    def stop(self) -> None:
        if self._in_stream is not None:
            self._in_stream.stop()
            self._in_stream.close()
            self._in_stream = None
        if self.speaker_enabled and self._out_thread is not None:
            self._out_q.put(None)
            self._out_thread.join(timeout=1.0)
            if self._out_stream is not None:
                self._out_stream.stop()
                self._out_stream.close()
                self._out_stream = None


class RealtimeDesktopAgent:
    """Orchestrates full-duplex audio, live screen frames, barge-in, and tool calls."""

    def __init__(
        self,
        settings: Settings,
        controller: OSController,
        hud: OverlayHUD,
        capturer: ScreenCapturer,
        audio: AudioIO,
    ) -> None:
        self.settings = settings
        self.controller = controller
        self.hud = hud
        self.capturer = capturer
        self.audio = audio
        self.mic_queue: asyncio.Queue[bytes] = asyncio.Queue(maxsize=250)
        self.stop_event = asyncio.Event()
        self.ready_event = asyncio.Event()
        self.force_frame_event = asyncio.Event()
        self._send_lock = asyncio.Lock()
        self._active_tool_task: asyncio.Task | None = None
        self._cancelled_call_ids: set[str] = set()
        self._session_handle: str | None = None

    def _ws_endpoint_and_headers(self) -> tuple[str, dict[str, str]]:
        if self.settings.provider == "openai":
            url = f"{OPENAI_WS_URL}?model={self.settings.model}"
            headers = {
                "Authorization": f"Bearer {self.settings.api_key}",
                "OpenAI-Beta": "realtime=v1",
            }
            return url, headers
        return GEMINI_WS_URL, {"x-goog-api-key": self.settings.api_key}

    def _build_setup_payload(self) -> dict:
        if self.settings.provider == "openai":
            return {
                "type": "session.update",
                "session": {
                    "modalities": ["audio", "text"],
                    "instructions": SYSTEM_INSTRUCTION,
                    "input_audio_format": "pcm16",
                    "output_audio_format": "pcm16",
                    "input_audio_transcription": {"model": "whisper-1"},
                    "turn_detection": {"type": "server_vad", "interrupt_response": True},
                    "tools": openai_tool_declarations(),
                    "tool_choice": "auto",
                },
            }

        model_path = (
            self.settings.model
            if self.settings.model.startswith("models/")
            else f"models/{self.settings.model}"
        )
        return {
            "setup": {
                "model": model_path,
                "generationConfig": {"responseModalities": ["AUDIO"]},
                "systemInstruction": {"parts": [{"text": SYSTEM_INSTRUCTION}]},
                "tools": gemini_tool_declarations(),
                "inputAudioTranscription": {},
                "outputAudioTranscription": {},
                "realtimeInputConfig": {"activityHandling": "START_OF_ACTIVITY_INTERRUPTS"},
                "contextWindowCompression": {"slidingWindow": {}},
                "sessionResumption": {"handle": self._session_handle} if self._session_handle else {},
            }
        }

    async def _send_json(self, ws, payload: dict) -> None:
        async with self._send_lock:
            await ws.send(json.dumps(payload))

    def _cursor_position(self) -> tuple[int, int] | None:
        if self.controller.pg is None:
            return None
        try:
            pos = self.controller.pg.position()
            return (int(pos.x), int(pos.y))
        except Exception:
            return None

    async def _trigger_barge_in(self) -> None:
        """Flush speaker buffer and cancel any in-flight GUI action when the user interrupts."""
        self.audio.clear()
        self.hud.clear_annotations()
        if self._active_tool_task is not None and not self._active_tool_task.done():
            self._active_tool_task.cancel()
        self.hud.set_status("Listening (barge-in)", color="#22D3EE", duration=1.5)

    # -- 1. Upstream microphone audio with VAD + barge-in support
    async def stream_mic_audio(self, ws) -> None:
        await self.ready_event.wait()
        preroll: deque[bytes] = deque(maxlen=18)
        in_speech = False
        speech_hits = 0
        hangover_until = 0.0
        noise_floor = 0.006

        while not self.stop_event.is_set():
            try:
                chunk = await asyncio.wait_for(self.mic_queue.get(), timeout=0.2)
            except asyncio.TimeoutError:
                continue

            rms = pcm16_rms(chunk)
            now = time.monotonic()
            barge_thresh = max(VAD_SPEECH_THRESHOLD * 2.2, noise_floor * 4.0)
            speech_thresh = max(VAD_SPEECH_THRESHOLD, noise_floor * 2.4)

            if self.audio.is_playing:
                # Allow full-duplex barge-in if the user speaks decisively over assistant output.
                if rms >= barge_thresh:
                    await self._trigger_barge_in()
                    in_speech = True
                    speech_hits = 2
                    hangover_until = now + VAD_HANGOVER_SEC
                    self.force_frame_event.set()
                    self.hud.set_island_state("listening")
                    self.hud.set_level(rms)
                else:
                    continue

            if rms >= speech_thresh:
                speech_hits += 1
                hangover_until = now + VAD_HANGOVER_SEC
            else:
                speech_hits = 0

            if in_speech:
                self.hud.set_level(rms)
                if now < hangover_until:
                    await self._send_audio_chunk(ws, chunk)
                else:
                    in_speech = False
                    self.hud.set_level(0.0)
                    self.hud.set_island_state("ready")
                    await self._send_audio_end(ws)
                    preroll.clear()
            elif speech_hits >= 2:
                in_speech = True
                self.force_frame_event.set()
                self.hud.set_island_state("listening")
                self.hud.set_level(rms)
                for pre in preroll:
                    await self._send_audio_chunk(ws, pre)
                preroll.clear()
                await self._send_audio_chunk(ws, chunk)
            else:
                self.hud.set_level(rms * 0.2)
                noise_floor = min(0.025, max(0.004, noise_floor * 0.96 + rms * 0.04))
                preroll.append(chunk)

    async def _send_audio_chunk(self, ws, pcm: bytes) -> None:
        b64 = base64.b64encode(pcm).decode("ascii")
        if self.settings.provider == "openai":
            await self._send_json(ws, {"type": "input_audio_buffer.append", "audio": b64})
        else:
            await self._send_json(
                ws,
                {
                    "realtimeInput": {
                        "audio": {"data": b64, "mimeType": f"audio/pcm;rate={MIC_SAMPLE_RATE}"}
                    }
                },
            )

    async def _send_audio_end(self, ws) -> None:
        if self.settings.provider == "openai":
            await self._send_json(ws, {"type": "input_audio_buffer.commit"})
        else:
            await self._send_json(ws, {"realtimeInput": {"audioStreamEnd": True}})

    # -- 2. Continuous screen capture (500ms / visual delta)
    async def stream_screen_frames(self, ws) -> None:
        await self.ready_event.wait()
        last_sent = 0.0
        first_frame = True
        while not self.stop_event.is_set():
            forced = first_frame
            first_frame = False
            if not forced:
                try:
                    await asyncio.wait_for(self.force_frame_event.wait(), timeout=self.settings.frame_interval)
                    self.force_frame_event.clear()
                    forced = True
                except asyncio.TimeoutError:
                    pass

            if self.stop_event.is_set():
                break

            elapsed = time.monotonic() - last_sent
            periodic_force = elapsed >= FORCE_REFRESH_SEC
            jpeg = await asyncio.to_thread(
                self.capturer.capture_frame,
                force=(forced or periodic_force),
                cursor_pos=self._cursor_position(),
            )
            if jpeg is None:
                continue

            await self._send_screen_jpeg(ws, jpeg)
            last_sent = time.monotonic()

    async def _send_screen_jpeg(self, ws, jpeg: bytes) -> None:
        b64 = base64.b64encode(jpeg).decode("ascii")
        if self.settings.provider == "openai":
            await self._send_json(
                ws,
                {
                    "type": "conversation.item.create",
                    "item": {
                        "type": "message",
                        "role": "user",
                        "content": [
                            {"type": "input_image", "image_url": f"data:image/jpeg;base64,{b64}"}
                        ],
                    },
                },
            )
        else:
            await self._send_json(
                ws,
                {"realtimeInput": {"video": {"data": b64, "mimeType": "image/jpeg"}}},
            )

    # -- 3. Downstream event handler, audio playback, barge-in, and tool dispatch
    async def receive_and_act(self, ws) -> None:
        if self.settings.provider == "gemini":
            await self._send_json(ws, self._build_setup_payload())
        else:
            await self._send_json(ws, self._build_setup_payload())
            self.ready_event.set()

        try:
            async for raw in ws:
                if self.stop_event.is_set():
                    break
                msg = json.loads(raw.decode("utf-8") if isinstance(raw, (bytes, bytearray)) else raw)
                await self._handle_server_message(ws, msg)
        finally:
            if self._active_tool_task is not None and not self._active_tool_task.done():
                self._active_tool_task.cancel()
                await asyncio.gather(self._active_tool_task, return_exceptions=True)

    async def _handle_server_message(self, ws, msg: dict) -> None:
        if self.settings.provider == "openai":
            await self._handle_openai_msg(ws, msg)
            return

        if "setupComplete" in msg:
            self.ready_event.set()
            self.hud.set_island_state("ready", "Connected — Ctrl+Alt+Q to stop", duration=2.5)
            print("connected: Gemini Live full-duplex ready (Ctrl+Alt+Q to kill)")

        resumption = msg.get("sessionResumptionUpdate")
        if isinstance(resumption, dict) and resumption.get("newHandle"):
            self._session_handle = resumption["newHandle"]

        if msg.get("goAway"):
            raise ConnectionResetError("server requested reconnect (goAway)")

        if isinstance(msg.get("error"), dict):
            print(f"[server error] {msg['error'].get('message') or msg['error']}")

        cancel = msg.get("toolCallCancellation")
        if isinstance(cancel, dict):
            ids = {str(cid) for cid in (cancel.get("ids") or [])}
            self._cancelled_call_ids.update(ids)
            await self._trigger_barge_in()

        server_content = msg.get("serverContent")
        if isinstance(server_content, dict):
            if server_content.get("interrupted"):
                await self._trigger_barge_in()

            for part in (server_content.get("modelTurn") or {}).get("parts") or []:
                inline = part.get("inlineData")
                if isinstance(inline, dict) and inline.get("data"):
                    pcm = base64.b64decode(inline["data"])
                    self.audio.play(pcm)
                    self.hud.set_island_state("speaking")
                    self.hud.set_level(pcm16_rms(pcm))

            in_t = (server_content.get("inputTranscription") or {}).get("text", "")
            if in_t:
                print(f"you: {in_t}", end="", flush=True)
                self.hud.set_island_state("listening", f"You: {in_t.strip()}", duration=3.0)
            out_t = (server_content.get("outputTranscription") or {}).get("text", "")
            if out_t:
                print(f"ai:  {out_t}", end="", flush=True)
                self.hud.set_island_state("speaking", out_t.strip(), duration=3.5)
            if server_content.get("turnComplete"):
                print("", flush=True)
                self.hud.set_island_state("ready")

        tool_call = msg.get("toolCall")
        if isinstance(tool_call, dict):
            calls = tool_call.get("functionCalls") or []
            if calls:
                await self._dispatch_tool_batch(ws, calls, provider="gemini")

    async def _handle_openai_msg(self, ws, msg: dict) -> None:
        mtype = msg.get("type", "")
        if mtype == "session.created":
            print("connected: OpenAI Realtime ready (Ctrl+Alt+Q to kill)")
        elif mtype == "input_audio_buffer.speech_started":
            await self._trigger_barge_in()
        elif mtype == "response.audio.delta" and msg.get("delta"):
            self.audio.play(base64.b64decode(msg["delta"]))
        elif mtype == "response.audio_transcript.delta" and msg.get("delta"):
            print(msg["delta"], end="", flush=True)
        elif mtype == "response.audio_transcript.done":
            print("", flush=True)
        elif mtype == "response.function_call_arguments.done":
            call = {
                "id": str(msg.get("call_id", "")),
                "name": msg.get("name", ""),
                "args": json.loads(msg.get("arguments") or "{}"),
            }
            await self._dispatch_tool_batch(ws, [call], provider="openai")
        elif mtype == "error":
            print(f"[openai error] {msg.get('error')}")

    async def _dispatch_tool_batch(self, ws, calls: list[dict], provider: str) -> None:
        if self._active_tool_task is not None and not self._active_tool_task.done():
            self._active_tool_task.cancel()
            await asyncio.gather(self._active_tool_task, return_exceptions=True)

        self._active_tool_task = asyncio.create_task(
            self._execute_and_reply(ws, calls, provider),
            name="tool_batch",
        )

    async def _execute_and_reply(self, ws, calls: list[dict], provider: str) -> None:
        responses: list[dict] = []
        try:
            for fc in calls:
                cid = str(fc.get("id", ""))
                name = str(fc.get("name", ""))
                args = fc.get("args") or {}
                if cid in self._cancelled_call_ids:
                    res = {"status": "cancelled", "error": "cancelled by user barge-in"}
                else:
                    res = await self.controller.execute(name, args)
                responses.append({"id": cid, "name": name, "response": res})
        except asyncio.CancelledError:
            done_ids = {r["id"] for r in responses}
            for fc in calls:
                cid = str(fc.get("id", ""))
                if cid not in done_ids:
                    responses.append({
                        "id": cid,
                        "name": str(fc.get("name", "")),
                        "response": {"status": "cancelled", "error": "interrupted by user speech"},
                    })
            await self._send_tool_responses(ws, responses, provider)
            return

        jpeg = await asyncio.to_thread(
            self.capturer.capture_frame, force=True, cursor_pos=self._cursor_position()
        )
        if jpeg is not None:
            await self._send_screen_jpeg(ws, jpeg)
        await self._send_tool_responses(ws, responses, provider)

    async def _send_tool_responses(self, ws, responses: list[dict], provider: str) -> None:
        if provider == "openai":
            for item in responses:
                await self._send_json(
                    ws,
                    {
                        "type": "conversation.item.create",
                        "item": {
                            "type": "function_call_output",
                            "call_id": item["id"],
                            "output": json.dumps(item["response"]),
                        },
                    },
                )
            await self._send_json(ws, {"type": "response.create"})
        else:
            await self._send_json(ws, {"toolResponse": {"functionResponses": responses}})

    # -- 4. Emergency kill switch listener (Ctrl+Alt+Q)
    async def emergency_kill_switch(self) -> None:
        loop = asyncio.get_running_loop()
        hook = None
        try:
            import keyboard

            def on_kill() -> None:
                print(f"\n[KILL SWITCH] {KILL_SWITCH_HOTKEY.upper()} pressed: aborting immediately.")
                loop.call_soon_threadsafe(self.stop_event.set)

            hook = keyboard.add_hotkey(KILL_SWITCH_HOTKEY, on_kill)
        except Exception as exc:
            print(f"[warning] keyboard global hotkey unavailable ({exc}); use Ctrl+C or mouse corner failsafe.")

        try:
            await self.stop_event.wait()
        finally:
            if hook is not None:
                try:
                    import keyboard

                    keyboard.remove_hotkey(hook)
                except Exception:
                    pass

    async def run(self) -> int:
        from websockets.asyncio.client import connect
        from websockets.exceptions import ConnectionClosed

        if not self.settings.api_key:
            env_name = "OPENAI_API_KEY" if self.settings.provider == "openai" else "GEMINI_API_KEY"
            print(f"Missing API key. Set {env_name} in your environment before running.")
            return 2

        loop = asyncio.get_running_loop()
        self.hud.start()
        self.audio.start(loop, self.mic_queue)

        kill_task = asyncio.create_task(self.emergency_kill_switch(), name="emergency_kill_switch")
        try:
            while not self.stop_event.is_set():
                url, headers = self._ws_endpoint_and_headers()
                self.ready_event.clear()
                try:
                    async with connect(url, additional_headers=headers, max_size=None, ping_interval=20) as ws:
                        tasks = [
                            asyncio.create_task(self.stream_mic_audio(ws), name="stream_mic_audio"),
                            asyncio.create_task(self.stream_screen_frames(ws), name="stream_screen_frames"),
                            asyncio.create_task(self.receive_and_act(ws), name="receive_and_act"),
                        ]
                        stopper = asyncio.create_task(self.stop_event.wait(), name="stop_wait")
                        done, pending = await asyncio.wait(
                            [*tasks, stopper], return_when=asyncio.FIRST_COMPLETED
                        )
                        for t in pending:
                            t.cancel()
                        await asyncio.gather(*pending, return_exceptions=True)
                        for t in done:
                            if t is not stopper and not t.cancelled() and t.exception():
                                raise t.exception()
                except (ConnectionClosed, ConnectionResetError, OSError, asyncio.TimeoutError) as exc:
                    if self.stop_event.is_set():
                        break
                    print(f"[reconnect] {exc}")
                    await asyncio.sleep(1.5)
        finally:
            self.stop_event.set()
            kill_task.cancel()
            await asyncio.gather(kill_task, return_exceptions=True)
            self.audio.stop()
            self.hud.stop()
        return 0


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Real-time full-duplex AI desktop controller (Skydive model)")
    p.add_argument("--provider", choices=["gemini", "openai"], default=None, help="Realtime backend")
    p.add_argument("--model", default=None, help="Model override")
    p.add_argument("--fps", type=float, default=2.0, help="Screen capture rate (default 2.0 FPS / 500ms)")
    p.add_argument("--dry-run", action="store_true", help="Log OS actions without clicking or typing")
    p.add_argument("--mute", action="store_true", help="Disable speaker audio output")
    p.add_argument("--no-overlay", action="store_true", help="Disable the transparent HUD overlay")
    return p.parse_args()


def main() -> int:
    args = parse_args()
    settings = Settings.from_env(
        provider=args.provider,
        model=args.model,
        dry_run=args.dry_run,
        mute_speaker=args.mute,
        enable_overlay=not args.no_overlay,
        fps=args.fps,
    )
    hud = OverlayHUD(settings.screen_rect, enabled=settings.enable_overlay)
    agent_stop_ref: list[RealtimeDesktopAgent] = []

    def on_failsafe() -> None:
        if agent_stop_ref:
            agent_stop_ref[0].stop_event.set()

    controller = OSController(settings, hud, on_failsafe=on_failsafe)
    capturer = ScreenCapturer(settings)
    audio = AudioIO(speaker_enabled=not settings.mute_speaker)
    agent = RealtimeDesktopAgent(settings, controller, hud, capturer, audio)
    agent_stop_ref.append(agent)

    print(
        f"Skydive Controller | provider={settings.provider} | model={settings.model} | "
        f"screen={settings.screen_rect[2]}x{settings.screen_rect[3]} | fps={settings.frame_fps} | "
        f"{'DRY-RUN' if settings.dry_run else 'LIVE'} | kill={KILL_SWITCH_HOTKEY.upper()}"
    )
    try:
        return asyncio.run(agent.run())
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
