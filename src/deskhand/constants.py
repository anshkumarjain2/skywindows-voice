"""Numbers and endpoints shared across the package."""

DEFAULT_MODEL = "gemini-4-live"  # override with --model or GEMINI_LIVE_MODEL
WS_URL = (
    "wss://generativelanguage.googleapis.com/ws/"
    "google.ai.generativelanguage.v1beta.GenerativeService.BidiGenerateContent"
)
MIC_RATE = 16_000  # Gemini Live takes 16 kHz mono PCM16 in
SPEAKER_RATE = 24_000  # and sends 24 kHz mono PCM16 back
MAX_FRAME_WIDTH = 1280
JPEG_QUALITY = 70
MIN_FRAME_GAP = 1.0  # the Live API caps video at 1 frame per second
ACTIVE_WINDOW = 15.0  # seconds after talking or acting during which changed frames are sent
VK_TALK = 0x78  # F9
VK_STOP = 0x7B  # F12
