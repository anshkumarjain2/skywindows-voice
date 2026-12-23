"""Tell speech from noise with a small CPU model (Silero) instead of loudness alone."""

from __future__ import annotations

END_SILENCE = 1.3  # seconds of quiet before a turn ends, so a short pause does not cut you off
SPEECH = 0.5
CONTINUES = 0.35  # quieter syllables still count once you are talking
INTERRUPTS = 0.7  # stricter while Wind is acting, so a cough does not cancel it


class SpeechDetector:
    def __init__(self) -> None:
        try:
            from pysilero_vad import SileroVoiceActivityDetector

            self.model = SileroVoiceActivityDetector()
            self.size = self.model.chunk_bytes()
        except ImportError:
            self.model, self.size = None, 0
        self.buffer = bytearray()
        self.last = 0.0

    def score(self, pcm: bytes) -> float | None:
        """Likelihood of speech in the latest audio, or None without the model."""
        if self.model is None:
            return None
        self.buffer += pcm
        scores = []
        while len(self.buffer) >= self.size:
            scores.append(float(self.model.process_chunk(bytes(self.buffer[: self.size]))))
            del self.buffer[: self.size]
        if scores:
            self.last = max(scores)
        return self.last
