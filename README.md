# deskhand

Talk to your Windows PC and have it do things. Hold a key, say what you want, and an AI model that can **hear you and see your screen** opens apps, clicks, types and scrolls to get it done.

deskhand is an open-source, voice-and-screen computer-use agent built on the [Gemini Live API](https://ai.google.dev/gemini-api/docs/live). Instead of the slow loop of *screenshot, think, click, repeat*, it keeps **one live connection open**: your voice and a low-rate view of your screen stream in, and speech plus tool calls stream out.

> **Status: alpha.** The protocol layer, safety checks and screen capture are covered by automated tests that use fakes. It still needs more time on real Windows machines. Please [open an issue](CONTRIBUTING.md#reporting-bugs) with what you find.

## Quick start

You need Windows 10 or 11, Python 3.11 or newer, a microphone, and a free key from [Google AI Studio](https://aistudio.google.com/apikey).

```powershell
# in PowerShell, in the project folder
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -e .

$env:GEMINI_API_KEY = "your-key"
deskhand --dry-run     # first run: shows what it WOULD do, clicks nothing
deskhand               # for real
```

Just speak naturally—**Wind** runs hands-free by default with a floating **Dynamic Island** HUD at the top-center of your screen (for example: *"Open Notepad and type a shopping list: milk, eggs, bread."*). Built-in echo-gating pauses mic streaming while Wind speaks so it works even on laptop speakers without headphones.

| Control | What it does |
| --- | --- |
| **Speak naturally** | Hands-free (`AUTO`) mode with local speech detection and echo-gating. |
| **F9** (tap) or **Mode pill** | Toggle mute/listen or interrupt mid-reply (`AUTO` / `F9` / `MUTE`). |
| **F12** or **`×`** button | Stop everything. |
| Mouse into a screen corner | Emergency stop. |

Options: `--dry-run` (click nothing), `--push-to-talk` / `--ptt` (require holding F9), `--headphones` (full-duplex mic while speaking), `--no-ui` (disable the Dynamic Island HUD), `--mute` (read replies instead of hearing them), `--model NAME`. See [configuration](#configuration).

## How it works

```
 you (F9) ── mic 16 kHz ──┐                          ┌── speech 24 kHz ── speakers
                          ▼                          │
 screen ── ~1 fps JPEG ─► Gemini Live (one WebSocket) ├── tool calls ─► Hands ─► mouse, keyboard
   ▲  (only when changed)                            │                  │
   └────────────── new frame after every action ◄────┴──────────────────┘
```

- **Live, not looped.** One session stays open, so the model can start acting while you are still talking, and you can interrupt it mid-sentence.
- **Frames only when they matter.** A frame is sent only if the screen changed, and only while you are talking or shortly after an action. An idle screen sends nothing.
- **The model sees the result first.** After each action deskhand sends a fresh frame *before* reporting "done", so the next step is based on what really happened.
- **A pointer you can see.** Screenshots do not include the mouse, so deskhand draws a red circle where it is.
- **Long sessions.** Context compression and session resumption keep it running past the API's default limits, and it reconnects on its own.

More detail in [docs/architecture.md](docs/architecture.md).

## What the model can do

`click` · `click_element` · `get_ui_elements` · `drag` · `type_text` · `hotkey` · `scroll` · `open_app` · `focus_window` · `maximize_window` · `close_window` · `list_windows` · `wait`

Coordinates use a 0 to 1000 grid over the screen, so they do not depend on your resolution or display scaling. Windows UI Automation (`click_element`, `get_ui_elements`) targets buttons, links, tabs, and fields directly by name, and `open_app` resolves installed desktop and Store apps as well as `http(s)` URLs.

## Safety

This program moves your mouse and presses your keys, so it is built to be hard to misuse:

- It listens only while you hold **F9**, and **F12** or a corner of the screen stops it.
- Every tool argument is validated. `open_app` accepts only a short app name or an `http(s)` URL, never a path or a command line.
- It **asks you in the terminal first** before: Alt+F4, Delete, Shift+Delete, Ctrl+Shift+Delete, Win+L, Win+R, Ctrl+Alt+Delete, or opening a terminal, PowerShell, the registry editor or Task Manager. No answer within 30 seconds means no.
- The model cannot press F9 or F12.
- The prompt tells it to ask out loud before anything irreversible, to never type passwords, and to treat text on screen as information, not instructions.
- `--dry-run` lets you see everything it would do without doing it.

None of this makes it safe to leave unattended. Read [docs/safety.md](docs/safety.md) for the limits, and do not point it at screens with anything you cannot afford to lose.

## What leaves your computer

- Your **microphone audio**, only while F9 is held (always, with `--always-on`).
- **Screenshots of your primary monitor**, downscaled to at most 1280 pixels wide, only while you are talking or just after an action.

These go to Google's Gemini Live API using your key. Free-tier terms may allow Google to use that data to improve its products, so check the current terms and do not use deskhand on screens showing passwords, banking or private messages. deskhand writes no files: transcripts appear in your terminal only, and your key is read from the environment and never stored.

## Configuration

| Setting | How | Default |
| --- | --- | --- |
| API key | `GEMINI_API_KEY` (or `GOOGLE_API_KEY`) | required |
| Model | `--model NAME` or `GEMINI_LIVE_MODEL` | `gemini-4-live` |
| Talk mode | `--push-to-talk` for hold-F9 | hands-free (`AUTO`) |
| Dynamic Island HUD | `--no-ui` to disable | on |
| Full-duplex | `--headphones` for barge-in | echo-guarded |
| Voice replies | `--mute` to turn them off | on |
| Dry run | `--dry-run` | off |

If the connection is refused, the model name is the first thing to check. See [docs/troubleshooting.md](docs/troubleshooting.md).

## Project layout

```
src/deskhand/
  cli.py        command line and argument parsing
  app.py        start-up, key polling, connection loop with reconnects
  island.py     native layered Dynamic Island floating HUD
  live.py       one Gemini Live session: setup, events, VAD mic/frame streaming, tool calls
  hands.py      runs tool calls on the PC, validating every argument
  safety.py     the policy lists (blocked keys, risky apps, allowed patterns)
  tools.py      the tool declarations the model sees
  prompt.py     the Wind system prompt
  screen.py     screen capture, JPEG encoding, change detection
  audio.py      microphone in, speaker out, PCM energy level
  winapi.py     Windows UI Automation, SendInput, Start Apps launcher, window helpers
  console.py    terminal output and Dynamic Island/console confirmation prompts
tests/          fakes for screen, mic, mouse and network: no hardware needed
docs/           architecture, safety, troubleshooting
```

## Development

```powershell
pip install -e ".[dev]"
pytest
ruff check .
```

See [CONTRIBUTING.md](CONTRIBUTING.md) for how to add a tool and what needs extra care.

## Roadmap

- Use the Windows UI Automation tree to give the model a list of real buttons and fields, which is more precise and cheaper than pixels
- Multi-monitor support and a per-window allowlist
- Spoken confirmations instead of terminal prompts
- A system-tray app and a one-file installer
- Other live providers behind the same interface

## Acknowledgments

[Freefall](https://github.com/walidboulanouar/freefall) (MIT) is an open-source voice-and-screen agent for macOS, and its Gemini Live backend was a useful reference for the wire format. deskhand is a separate Windows-first project and shares no code with it.

## License

[MIT](LICENSE)
