"""Numbers and endpoints shared across the package."""

DEFAULT_MODEL = "gemini-4-live"  # override with --model or GEMINI_LIVE_MODEL
WS_URL = (
    "wss://generativelanguage.googleapis.com/ws/"
    "google.ai.generativelanguage.v1beta.GenerativeService.BidiGenerateContent"
)
MIC_RATE = 16_000  # Gemini Live takes 16 kHz mono PCM16 in
SPEAKER_RATE = 24_000  # and sends 24 kHz mono PCM16 back
MIC_CHUNK_MS = 20  # 20 ms chunks keep capture latency low
MAX_FRAME_WIDTH = 800  # smaller JPEGs upload faster while UI Automation handles precision
JPEG_QUALITY = 58
# Google accepts at most 1 frame a second; more than that and replies fell far behind.
MIN_FRAME_GAP = 1.0  # pacing between background frames
ACTION_FRAME_GAP = 1.0  # minimum gap before a forced post-action frame
LIVE_FRAME_GAP = 1.0  # continuous live-stream interval while active (paused mid-response)
LIVE_HEARTBEAT_GAP = 3.00  # periodic refresh while hands-free talking is on so model never loses visual context
IDLE_FRAME_GAP = 2.00  # slower live-stream interval when idle
ACTIVE_WINDOW = 15.0  # seconds after talking or acting during which changed frames are sent
SPEAKER_TAIL_SECONDS = 0.20  # echo-guard tail after speaker playback finishes
VK_TALK = 0x78  # F9
VK_STOP = 0x7B  # F12
VK_CONTROL = 0x11  # Ctrl (used with Ctrl+Alt+Q fallback stop)
VK_MENU = 0x12  # Alt (used with Ctrl+Alt+Q fallback stop)
VK_Q = 0x51  # Q (used with Ctrl+Alt+Q fallback stop)
