"""Numbers and endpoints shared across the package."""

DEFAULT_MODEL = "gemini-4-live"  # override with --model or GEMINI_LIVE_MODEL
WS_URL = (
    "wss://generativelanguage.googleapis.com/ws/"
    "google.ai.generativelanguage.v1beta.GenerativeService.BidiGenerateContent"
)
MIC_RATE = 16_000  # Gemini Live takes 16 kHz mono PCM16 in
SPEAKER_RATE = 24_000  # and sends 24 kHz mono PCM16 back
MIC_CHUNK_MS = 20  # 20 ms chunks keep capture latency low
MAX_FRAME_WIDTH = 960  # ~20 KB JPEGs upload 2-4x faster while UI Automation handles precision
JPEG_QUALITY = 52
MIN_FRAME_GAP = 0.70  # pacing between background frames
ACTION_FRAME_GAP = 0.25  # minimum gap before a forced post-action frame
ACTIVE_WINDOW = 15.0  # seconds after talking or acting during which changed frames are sent
SPEAKER_TAIL_SECONDS = 0.20  # echo-guard tail after speaker playback finishes
VK_TALK = 0x78  # F9
VK_STOP = 0x7B  # F12
