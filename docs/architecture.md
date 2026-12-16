# Architecture

deskhand is a thin local program around one long-lived Gemini Live connection. The model does the thinking; this program is the ears, eyes and hands.

```
                 ┌────────────────────────── deskhand (your PC) ──────────────────────────┐
 mic ──► Mic ────┤► Session._mic ──────────┐                                              │
                 │                          ▼                                              │
 screen ► Screen ┤► Session._video ───► WebSocket ◄──────────────► Gemini Live API        │
                 │   (ChangeGate)           ▲   │                                          │
 speakers ◄ Speaker ◄── Session._recv ◄─────┘   │ toolCall                                 │
                 │                               ▼                                          │
                 │            Session._tools ► Hands ► pyautogui ► mouse, keyboard        │
                 └──────────────────────────────────────────────────────────────────────────┘
```

## Modules

| Module | Job |
| --- | --- |
| `cli.py` | Parse arguments, enable DPI awareness, run `app.amain` |
| `app.py` | Check the key, start mic and speaker, poll F9 and F12, run the connection loop |
| `live.py` | `Session`: one WebSocket connection with four concurrent tasks |
| `hands.py` | Execute tool calls, validating every argument |
| `safety.py` | The lists `hands.py` checks against |
| `screen.py` | Capture, downscale, JPEG-encode, detect change |
| `audio.py` | `Mic` and `Speaker` wrappers over sounddevice |
| `tools.py`, `prompt.py` | What the model is told it can do, and how to behave |

## The four tasks in a `Session`

- **`_recv`** reads server messages: model audio goes to the speaker, transcripts are printed, tool calls are queued, resumption handles are saved, and `goAway` raises `Rotate`.
- **`_mic`** forwards microphone chunks while F9 is held. On release it sends `audioStreamEnd` so the model knows you finished. When F9 goes down it also asks for a fresh screen frame.
- **`_video`** wakes every second. It sends a frame only if the screen changed **and** the session is active (you talked or an action ran in the last 15 seconds), or if a frame was explicitly requested. Frames are never sent faster than one per second, the API's limit.
- **`_tools`** runs queued tool calls in order, waits 0.4 s for the UI to settle, sends a fresh frame, **then** sends the `toolResponse`. The model therefore sees the outcome before it is told the action finished.

## Wire format (what goes over the WebSocket)

Connect to `wss://generativelanguage.googleapis.com/ws/google.ai.generativelanguage.v1beta.GenerativeService.BidiGenerateContent` with the header `x-goog-api-key`.

| Direction | Message |
| --- | --- |
| client to server | `setup` (model, tools, system prompt, transcription, compression, resumption) |
| client to server | `realtimeInput.audio` with base64 PCM16 and `audio/pcm;rate=16000` |
| client to server | `realtimeInput.video` with a base64 JPEG |
| client to server | `realtimeInput.audioStreamEnd` when F9 is released |
| client to server | `toolResponse.functionResponses` |
| server to client | `setupComplete`, `serverContent` (audio parts, transcripts, `interrupted`, `turnComplete`) |
| server to client | `toolCall.functionCalls`, `toolCallCancellation` |
| server to client | `sessionResumptionUpdate` (new handle), `goAway` |

`build_setup` in `live.py` is the single place the setup message is made, and `tests/test_live.py` pins its shape.

## Long sessions and reconnects

Audio plus video sessions are cut off after about two minutes without **context window compression**, and sockets rotate after about ten, so the setup asks for both compression and **session resumption**. The server sends resumption handles as the session goes; the latest is kept in `Shared.handle`. On `goAway` or a dropped socket, `app.connect_loop` opens a new connection and passes the handle so the conversation continues. Three failed attempts in a row (never reaching `setupComplete`) stop the program with a message.

## Threads

- The **asyncio loop** runs everything above.
- The **sounddevice mic callback** runs on an audio thread and hands chunks to the loop with `call_soon_threadsafe`; the queue drops the oldest chunk if it fills up.
- The **speaker** has its own worker thread, fed by a queue. `interrupted` clears the queue.
- **pyautogui and mss** run in worker threads through `asyncio.to_thread` so a slow click never stalls audio. `mss` handles are tied to the thread that created them on Windows, so `Screen.frame` makes a fresh one per grab.

## Coordinates

The model works on a 0 to 1000 grid (x left to right, y top to bottom). `Hands._px` converts to physical pixels of the primary monitor. The process opts in to DPI awareness at start-up so screen capture and mouse movement use the same pixels at any display scaling.

## Adding another provider

`Session` is Gemini-specific today. A provider-neutral interface (frames and audio in; audio, text and tool calls out) is on the roadmap. If you want to try one, `hands.py`, `screen.py`, `audio.py` and `safety.py` do not depend on Gemini.
