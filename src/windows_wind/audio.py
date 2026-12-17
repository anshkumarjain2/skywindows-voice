"""Microphone in (16 kHz) and speaker out (24 kHz), both via sounddevice."""

from __future__ import annotations

import array
import asyncio
import math
import queue
import threading
import time

from .constants import MIC_CHUNK_MS, MIC_RATE, SPEAKER_RATE, SPEAKER_TAIL_SECONDS


def pcm_level(pcm: bytes) -> float:
    """Return normalized RMS energy in [0.0, 1.0] for 16-bit mono PCM."""
    if len(pcm) < 2:
        return 0.0
    samples = array.array("h")
    samples.frombytes(pcm[: len(pcm) - (len(pcm) % 2)])
    if not samples:
        return 0.0
    # Stride by 4 samples for speed (~80 samples per 20ms chunk -> < 0.02 ms).
    sub = samples[::4]
    mean_sq = sum(s * s for s in sub) / len(sub)
    rms = math.sqrt(mean_sq)
    return min(1.0, rms / 6500.0)


class Mic:
    def __init__(self) -> None:
        self.stream = None

    def start(self, loop, q: asyncio.Queue) -> None:
        import sounddevice as sd

        def put(data: bytes) -> None:
            if q.full():
                q.get_nowait()
            q.put_nowait(data)

        def callback(indata, frames, time_info, status) -> None:
            loop.call_soon_threadsafe(put, bytes(indata))

        self.stream = sd.RawInputStream(
            samplerate=MIC_RATE,
            channels=1,
            dtype="int16",
            blocksize=MIC_RATE * MIC_CHUNK_MS // 1000,
            latency="low",
            callback=callback,
        )
        self.stream.start()

    def stop(self) -> None:
        if self.stream:
            self.stream.stop()
            self.stream.close()


class Speaker:
    def __init__(self, enabled: bool) -> None:
        self.enabled = enabled
        self.q: queue.Queue = queue.Queue()
        self.stream = None
        self.thread = None
        self._busy_until = 0.0
        self._writing = False

    @property
    def is_playing(self) -> bool:
        if not self.enabled:
            return False
        return self._writing or not self.q.empty() or time.monotonic() < self._busy_until

    def start(self) -> None:
        if not self.enabled:
            return
        import sounddevice as sd

        self.stream = sd.RawOutputStream(
            samplerate=SPEAKER_RATE,
            channels=1,
            dtype="int16",
            latency="low",
        )
        self.stream.start()
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def _run(self) -> None:
        bytes_per_sec = SPEAKER_RATE * 2
        while True:
            data = self.q.get()
            if data is None:
                return
            self._writing = True
            try:
                now = time.monotonic()
                dur = len(data) / bytes_per_sec
                self._busy_until = max(self._busy_until, now) + dur
                self.stream.write(data)
            finally:
                self._writing = False
                self._busy_until = max(self._busy_until, time.monotonic() + SPEAKER_TAIL_SECONDS)

    def play(self, pcm: bytes) -> None:
        if self.enabled:
            self.q.put(pcm)

    def clear(self) -> None:
        """The user talked over the model: drop whatever has not played yet."""
        try:
            while True:
                self.q.get_nowait()
        except queue.Empty:
            pass
        self._busy_until = 0.0

    def stop(self) -> None:
        if self.enabled and self.thread:
            self.q.put(None)
            self.thread.join(timeout=1)
            self.stream.stop()
            self.stream.close()
