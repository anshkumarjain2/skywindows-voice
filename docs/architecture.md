# Architecture

`windows-wind` is a thin local program around one long-lived Gemini Live connection. The model does the thinking; this program is the ears, eyes, hands, and Dynamic Island HUD.

```
                 ┌────────────────────────── windows-wind (your PC) ──────────────────────┐
 mic ──► Mic ────┤► Session._mic (VAD) ────┐                                              │
                 │                          ▼                                              │
 screen ► Screen ┤► Session._video ───► WebSocket ◄──────────────► Gemini Live API        │
                 │   (ChangeGate)           ▲   │                                          │
 speakers ◄ Speaker ◄── Session._recv ◄─────┘   │ toolCall                                 │
   │             │                               ▼                                          │
 DynamicIsland ◄─┴─────────── Session._tools ► Hands ► pyautogui / Win32 / UI Automation  │
                 └──────────────────────────────────────────────────────────────────────────┘
```

## Modules

| Module | Job |
| --- | --- |
| `cli.py` | Load `.env`, parse arguments, enable DPI awareness, run `app.amain` |
| `app.py` | Check the key, start Dynamic Island / mic / speaker, poll F9 and F12, run the reconnect loop |
| `island.py` | 4-tier Apple-style native layered Dynamic Island HUD (`UpdateLayeredWindow` + `WDA_EXCLUDEFROMCAPTURE`) |
| `live.py` | `Session`: one WebSocket connection with four concurrent tasks + repeat circuit breaker |
| `hands.py` | Execute tool calls, validating every argument and resolving UIA targets |
| `safety.py` | The lists `hands.py` checks against |
| `screen.py` | Capture, downscale, JPEG-encode, detect change |
| `audio.py` | `Mic` and `Speaker` wrappers over sounddevice, plus PCM RMS level |
| `winapi.py` | Windows UI Automation, `SendInput`, Start Apps launcher, window management |
| `tools.py`, `prompt.py` | What the model is told it can do, and the Wind persona |

## The four tasks in a `Session`

- **`_recv`** reads server messages: model audio goes to the speaker, transcripts update the Dynamic Island and console, tool calls are queued, resumption handles are saved, and `goAway` raises `Rotate`.
- **`_mic`** runs local VAD with a 400 ms pre-roll ring buffer and 1.25 s hangover in hands-free mode (`AUTO`), pauses outgoing audio while laptop speakers play (unless `--headphones` is enabled), and sends `audioStreamEnd` at speech end.
- **`_video`** sends frames when triggered on speech start (filtered through `ChangeGate`) or during active user speech so idle screens send no frames.
- **`_tools`** deduplicates batch/cross-turn repeats, merges consecutive scrolls, runs queued tool calls via `Hands`, waits briefly for the UI to settle, sends a fresh post-action frame, and sends `toolResponse`.

## Long sessions and reconnects

Audio plus video sessions are cut off after about two minutes without **context window compression**, and sockets rotate after about ten, so the setup asks for both compression and **session resumption**. If a dropped keepalive leaves a stale handle on the server (`already connected`), `app.connect_loop` clears `Shared.handle` and opens a fresh session cleanly.

## Threads

- The **asyncio loop** runs WebSocket I/O, VAD gating, and tool dispatch.
- The **Dynamic Island UI thread** runs a non-activating layered Win32 window at ~40 fps.
- The **sounddevice mic callback** hands chunks to the loop with `call_soon_threadsafe`.
- The **speaker** has its own worker thread; `interrupted` clears the queue.
- **`pyautogui`, `mss`, `SendInput`, and UI Automation** run in worker threads through `asyncio.to_thread`.

## Coordinates

The model works on a `0–1000` grid (x left to right, y top to bottom). `Hands._px` and `winapi.get_ui_elements` map between physical pixels of the primary monitor and normalized coordinates with Per-Monitor v2 DPI awareness enabled.
