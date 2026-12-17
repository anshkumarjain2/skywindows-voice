# windows-wind

> **Wind** — an open-source, hands-free voice-and-screen AI desktop agent for Windows with a 4-tier Apple-style **Dynamic Island** HUD, powered by the [Gemini Live API](https://ai.google.dev/gemini-api/docs/live).

Talk to your Windows PC naturally. **Wind** sees your screen, understands UI elements via Windows UI Automation, listens hands-free with echo-gating, and executes mouse, keyboard, and app actions in real time over a single persistent WebSocket connection.

> **Status: alpha.** Protocol handling, safety policies, screen capture, and tool validation are covered by automated tests using fakes. Please [open an issue](CONTRIBUTING.md#reporting-bugs) with anything you find on real Windows setups.

## Features

- **4-tier Dynamic Island HUD:** Pure-black top-center floating overlay (`WS_EX_LAYERED` + per-pixel alpha, excluded from screenshots via `WDA_EXCLUDEFROMCAPTURE`) that morphs between an idle capsule, live voice waveform + timer pill, medium action/confirmation pill with red/green action buttons, and an expanded control card.
- **Hands-free voice with laptop echo-gating:** Speak naturally without holding keys—local speech gating with a 400 ms pre-roll buffer filters out fan noise and pauses mic streaming while Wind speaks (`--headphones` enables full-duplex barge-in).
- **Windows UI Automation + Start Apps:** `click_element` and `get_ui_elements` locate real on-screen buttons, links, inputs, and tabs by name and role; `open_app` launches Win32 Start Menu shortcuts, Store/MSIX apps, and URLs directly.
- **Loop & safety guards:** Built-in repeat circuit breaker stops duplicate tool loops, `SendInput` types Unicode text without touching your clipboard, and risky hotkeys/system apps require explicit confirmation via the Dynamic Island or terminal.

## Quick start

Requirements: Windows 10 or 11, Python 3.11+, a microphone, and an API key from [Google AI Studio](https://aistudio.google.com/apikey).

```powershell
# in PowerShell, inside the repository
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -e .

# Either set in PowerShell or copy .env.example to .env
$env:GEMINI_API_KEY = "your-key"
windows-wind --dry-run     # first run: logs actions without clicking
windows-wind               # live desktop control (or: wind)
```

| Control | What it does |
| --- | --- |
| **Speak naturally** | Hands-free (`AUTO`) mode with local speech detection and echo-gating. |
| **Click Dynamic Island** | Expand into the full control card (mode, pause, stop, headphones toggle). |
| **F9** (tap) or **Mode button** | Toggle mute/listen or switch between `AUTO`, `F9` (push-to-talk), and `MUTE`. |
| **F12** or **`×`** button | Stop immediately. |
| Mouse into a screen corner | Emergency fail-safe stop. |

Options: `--dry-run`, `--push-to-talk` / `--ptt`, `--headphones`, `--no-ui`, `--mute`, `--model NAME`. See [Configuration](#configuration).

## How it works

```
 you (mic 16 kHz) ──────┐                            ┌── speech 24 kHz ── speakers
                        ▼                            │
 screen ── JPEG ──────► Gemini Live (one WebSocket) ─┼── tool calls ─► Hands ─► mouse / keyboard / UIA
   ▲  (ChangeGate)                                   │                  │
   └──────────────── fresh frame after every action ─┴──────────────────┘
```

More detail in [docs/architecture.md](docs/architecture.md).

## What Wind can do

`click` · `click_element` · `get_ui_elements` · `drag` · `type_text` · `hotkey` · `scroll` · `open_app` · `focus_window` · `maximize_window` · `close_window` · `list_windows` · `wait`

Coordinates use a `0–1000` normalized grid over the primary monitor, independent of resolution or display scaling.

## Safety

- **Dynamic Island & terminal confirmations:** Risky hotkeys (`Alt+F4`, `Delete`, `Shift+Delete`, `Ctrl+Shift+Delete`, `Win+L`, `Win+R`, `Ctrl+Alt+Delete`) and system shells/tools (`cmd`, `powershell`, `regedit`, `taskmgr`, etc.) require explicit approval within 30 seconds (`Allow` / `Deny` buttons on the Dynamic Island or `y/N` in the terminal).
- **Reserved keys & validation:** `F9` and `F12` cannot be triggered by the model; `open_app` accepts only app names or `http(s)` URLs (no paths or shell commands).
- **Prompt injection defense:** On-screen text is treated as untrusted data; irreversible actions require spoken confirmation.

Read [docs/safety.md](docs/safety.md) before running on screens with sensitive data.

## Configuration

| Setting | How | Default |
| --- | --- | --- |
| API key | `GEMINI_API_KEY` (or `GOOGLE_API_KEY`, or `.env`) | required |
| Model | `--model NAME` or `GEMINI_LIVE_MODEL` | `gemini-4-live` |
| Talk mode | `--push-to-talk` for hold-F9 | hands-free (`AUTO`) |
| Dynamic Island HUD | `--no-ui` to disable | on |
| Full-duplex | `--headphones` for barge-in | echo-guarded |
| Voice replies | `--mute` to turn off speaker output | on |
| Dry run | `--dry-run` | off |

If the connection is refused, check the model name first. See [docs/troubleshooting.md](docs/troubleshooting.md).

## Project layout

```
src/windows_wind/
  cli.py        command line parsing and .env loading
  app.py        startup, Dynamic Island wiring, key polling, reconnect loop
  island.py     4-tier Apple-style native layered Dynamic Island HUD
  live.py       Gemini Live session: setup, VAD mic/frame streaming, circuit breaker
  hands.py      validated OS actions and UI Automation targeting
  safety.py     policy lists (blocked keys, risky apps, regex validators)
  tools.py      Gemini function declarations
  prompt.py     Wind system prompt
  screen.py     primary monitor capture, JPEG compression, ChangeGate
  audio.py      16 kHz mic input, 24 kHz speaker output, PCM RMS level
  winapi.py     Windows UI Automation, SendInput, Start Apps launcher, window control
  console.py    terminal logging and Dynamic Island/console confirmation racing
tests/          fakes for screen, mic, mouse, and WebSocket (runs on any OS)
docs/           architecture, safety, troubleshooting
```

## Development

```powershell
pip install -e ".[dev]"
pytest
ruff check .
```

See [CONTRIBUTING.md](CONTRIBUTING.md) for guidelines on adding tools and reviewing safety-sensitive changes.

## Acknowledgments

Originally seeded from the early `deskhand` prototype and inspired by [Freefall](https://github.com/walidboulanouar/freefall) (MIT) for Gemini Live wire-format conventions. `windows-wind` is a Windows-first open-source project featuring a native Dynamic Island HUD, Windows UI Automation, and hands-free echo-guarded voice control.

## License

[MIT](LICENSE)
