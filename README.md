<div align="center">

<img src="docs/wind-icon.png" width="96" height="96" alt="Wind icon" />

<h1>Wind — Hands-Free Voice & Screen AI Desktop Agent</h1>

An open-source, hands-free voice-and-screen AI desktop agent for Windows powered by **Gemini Live**, **Windows UI Automation**, hardware-level **Win32 SendInput**, and a native **4-tier Dynamic Island HUD**.

[![CI](https://img.shields.io/github/actions/workflow/status/anshkumarjain2/skywindows-voice/ci.yml?branch=main&style=for-the-badge&logo=githubactions&logoColor=white&label=CI)](https://github.com/anshkumarjain2/skywindows-voice/actions/workflows/ci.yml)
[![Gemini Live](https://img.shields.io/badge/Gemini_Live-Real--Time_Multimodal-EA4335?style=for-the-badge&logo=googlegemini&logoColor=white)](https://ai.google.dev/gemini-api/docs/live)
[![License: MIT](https://img.shields.io/badge/License-MIT-00C853?style=for-the-badge)](LICENSE)
[![PRs Welcome](https://img.shields.io/badge/PRs-Welcome-38BDF8?style=for-the-badge)](CONTRIBUTING.md)
<br />
[![Python](https://img.shields.io/badge/Python-3.11%2B-3776AB?style=for-the-badge&logo=python&logoColor=white)](https://www.python.org/downloads/)
[![Windows](https://img.shields.io/badge/Windows-10_%2F_11-0078D6?style=for-the-badge&logo=windows&logoColor=white)](https://www.microsoft.com/windows)
[![Tests](https://img.shields.io/badge/Pytest-68_Passing-0A9EDC?style=for-the-badge&logo=pytest&logoColor=white)](#development--contributing)

<br />

[Quick start](#quick-start) · [Tech Stack](#tech-stack--tools-used) · [Features](#what-it-can-do) · [Dynamic Island](#the-dynamic-island--controls) · [Configuration](#configuration) · [Architecture](#how-it-works) · [Safety](#safety)

</div>

---

## Tech Stack & Tools Used

<div align="center">

[![Tech Stack Icons](https://skillicons.dev/icons?i=python,windows,vscode,github,githubactions)](https://github.com/anshkumarjain2/skywindows-voice)

</div>

| Layer | Technologies |
| --- | --- |
| **AI & Realtime** | ![Google Gemini](https://img.shields.io/badge/Google_Gemini-Live_API-4285F4?style=flat&logo=googlegemini&logoColor=white) ![WebSockets](https://img.shields.io/badge/WebSockets-14%2B-181717?style=flat&logo=socketdotio&logoColor=white) |
| **OS & UI Automation** | ![Windows](https://img.shields.io/badge/Windows-Win32_SendInput-0078D6?style=flat&logo=windows&logoColor=white) ![UI Automation](https://img.shields.io/badge/UI_Automation-COM_API-5C2D91?style=flat&logo=windows&logoColor=white) ![PyAutoGUI](https://img.shields.io/badge/PyAutoGUI-Fallback-4B8BBE?style=flat&logo=python&logoColor=white) |
| **Vision & Audio** | ![mss](https://img.shields.io/badge/mss-Screen_Capture-2B5B84?style=flat&logo=python&logoColor=white) ![Pillow](https://img.shields.io/badge/Pillow-JPEG_%26_HUD-3776AB?style=flat&logo=python&logoColor=white) ![sounddevice](https://img.shields.io/badge/sounddevice-16kHz%2F24kHz_Audio-1F4E78?style=flat&logo=python&logoColor=white) |
| **Core & Quality** | ![Python](https://img.shields.io/badge/Python-3.11%2B-3776AB?style=flat&logo=python&logoColor=white) ![pytest](https://img.shields.io/badge/pytest-Test_Suite-0A9EDC?style=flat&logo=pytest&logoColor=white) ![Ruff](https://img.shields.io/badge/Ruff-Linter-D7FF64?style=flat&logo=ruff&logoColor=black) ![GitHub Actions](https://img.shields.io/badge/GitHub_Actions-CI-2088FF?style=flat&logo=githubactions&logoColor=white) |

---

**Wind** sees your screen, understands on-screen controls through Windows UI Automation, listens hands-free with echo-gating, and executes mouse, keyboard, and app actions in real time over a single persistent WebSocket connection.

> **Status: alpha.** Protocol handling, safety policies, screen capture, and tool validation are covered by automated tests using fakes. Please [open an issue](CONTRIBUTING.md#reporting-bugs) with anything you find on real Windows setups.

---

## What it can do

### Free, open-source alternative to OpenAI's Skydive
While OpenAI's [Skydive](https://openai.com/index/meet-skydive/) is limited to the ChatGPT macOS app on paid plans, **Wind** brings real-time voice-and-screen desktop automation natively to **Windows 10/11**—100% free and open-source under the MIT license, powered by your own Gemini API key.

### Act in any app
Clicks, double-clicks, drags, scrolls, types, and presses shortcuts across any Windows desktop app—including WinUI3 apps, Electron/WebGL workspaces, browsers, and productivity suites—using hardware-level Win32 `SendInput` events and a `0–1000` resolution-independent coordinate grid.

### Just talk
Always-listening `AUTO` mode starts automatically with local voice activity detection (VAD), a pre-roll speech buffer, and speaker echo-gating—no wake word or key-holding required. Prefer push-to-talk? Pass `--push-to-talk` (`F9`). Using headphones? Pass `--headphones` for full-duplex barge-in.

### Knows the controls
`click_element` and `get_ui_elements` inspect live buttons, links, inputs, tabs, and menu items in the foreground window via **Windows UI Automation**, letting Wind target controls by name and visual index instead of guessing pixels.

### Task planning & persistent memory
For complex multi-step tasks, Wind uses `plan_task` and `step_done` to track a live checklist without losing its place, and `remember` to persist preferences and facts (such as Chrome profile names or project details) in `~/.windows_wind_memory.json` across sessions.

### Live screen streaming
Captures the primary monitor with `mss` as 800 px wide JPEG frames, streams updates every `0.80` s during active windows (filtered by `ChangeGate` so static screens send zero bytes), and pushes a fresh frame immediately after every tool batch.

### 4-tier Dynamic Island HUD
A pure-black, top-center floating overlay (`WS_EX_LAYERED` with per-pixel alpha, hidden from screenshots via `WDA_EXCLUDEFROMCAPTURE`) that morphs between:
1. **Idle capsule**
2. **Live voice waveform + timer pill**
3. **Medium action / confirmation pill** with `Allow` / `Deny` buttons
4. **Expanded control card** with Mode (`AUTO` / `F9` / `MUTE`), Pause/Resume, Stop, and Headphones toggles

### You stay in charge
Tap `F9` to mute/unmute, click the Dynamic Island **Stop** button, press `F12` or `Ctrl+Alt+Q`, or move the mouse into any screen corner to trigger an emergency fail-safe stop.

### Reviews risky steps
Risky hotkeys (`Alt+F4`, `Delete`, `Shift+Delete`, `Ctrl+Shift+Delete`, `Win+L`, `Win+R`, `Ctrl+Alt+Delete`) and system shells/tools (`cmd`, `powershell`, `regedit`, `taskmgr`, etc.) wait up to 30 seconds for your explicit approval (`Allow` / `Deny` on the Dynamic Island or `y/N` in the terminal).

---

## Quick start

Requirements: **Windows 10 or 11**, **Python 3.11+**, a working microphone (enable **Allow desktop apps to access your microphone** in Windows Settings → Privacy & security → Microphone), and an API key from [Google AI Studio](https://aistudio.google.com/apikey).

```powershell
git clone https://github.com/anshkumarjain2/skywindows-voice.git
cd skywindows-voice

# Verify Python 3.11+ (use `py -3` if `python` opens the Microsoft Store)
py -3 --version
py -3 -m venv .venv

# Install (works even if PowerShell blocks Activate.ps1)
.\.venv\Scripts\python.exe -m pip install -e .

# Set your API key (Option A: current PowerShell session)
$env:GEMINI_API_KEY = "your-key"
# Option B: persist in .env (run Wind from this repo folder)
# Copy-Item .env.example .env   # then paste your key inside .env

.\.venv\Scripts\windows-wind.exe --dry-run   # first run: logs actions without clicking
.\.venv\Scripts\windows-wind.exe             # live desktop control (add --show-in-capture to record the HUD)
```

> **Tip (if you prefer activating the venv):** If PowerShell says `Activate.ps1 cannot be loaded because running scripts is disabled`, run `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned` once, then `.\.venv\Scripts\Activate.ps1` and simply run `windows-wind` (or `wind`).
>
> **Note:** On **Command Prompt (`cmd.exe`)**, use `set GEMINI_API_KEY=your-key` instead of `$env:GEMINI_API_KEY`. On **macOS/Linux**, only `--dry-run` is supported because desktop input uses Win32 APIs.

Try saying:
- *"Open Chrome, select my profile, and navigate to GitHub."*
- *"Open VS Code and create a FastAPI endpoint."*
- *"Summarize the selected text and paste it into Notepad."*
- *"Open Excel and create a sample table of 10 expenses."*

---

## The Dynamic Island & controls

| Control | What it does |
| --- | --- |
| **Speak naturally** | Hands-free (`AUTO`) mode with local speech detection and echo-gating. |
| **Click Dynamic Island** | Expand into the full control card (mode, pause, stop, headphones toggle) or drag to reposition. |
| **F9** (tap) or **Mode button** | Toggle mute/listen or cycle between `AUTO`, `F9` (push-to-talk), and `MUTE`. |
| **F12**, **Ctrl+Alt+Q**, or **`×`** button | Stop immediately. |
| **Mouse into a screen corner** | Emergency fail-safe stop. |

Available tools:
`click` · `click_id` · `click_element` · `get_ui_elements` · `zoom_region` · `drag` · `type_text` · `hotkey` · `scroll` · `open_app` · `focus_window` · `maximize_window` · `close_window` · `list_windows` · `wait` · `stop_action` · `create_folder` · `rename_path` · `list_directory` · `read_text_file` · `write_text_file` · `write_note` · `create_powerpoint` · `create_word_doc` · `get_system_status` · `fetch_and_copy_image` · `download_image` · `set_clipboard_text` · `get_clipboard_info` · `plan_task` · `step_done` · `remember` · `remember_preference` · `recall_memory` · `memory_update` · `memory_get`

---

## Configuration

| Setting | How | Default |
| --- | --- | --- |
| API key | `GEMINI_API_KEY` (or `GOOGLE_API_KEY`, or `.env`) | required |
| Model | `--model NAME` or `GEMINI_LIVE_MODEL` | `gemini-4-live` |
| Thinking level | `GEMINI_THINKING_LEVEL` (`MINIMAL`, `LOW`, `MEDIUM`, `HIGH`) | `MINIMAL` |
| Talk mode | `--push-to-talk` / `--ptt` for hold-`F9` | hands-free (`AUTO`) |
| Dynamic Island HUD | `--no-ui` to disable | on |
| Screen recording | `--show-in-capture` (or `WIND_SHOW_IN_CAPTURE=1`) | hidden from capture |
| Full-duplex | `--headphones` for barge-in while speaking | echo-guarded |
| Voice replies | `--mute` to turn off speaker output | on |
| Dry run | `--dry-run` | off |

If the connection is refused, check the model name first. See [docs/troubleshooting.md](docs/troubleshooting.md).

---

## How it works

```text
 you (mic 16 kHz) ──────┐                            ┌── speech 24 kHz ── speakers
                        ▼                            │
 screen ── JPEG ──────► Gemini Live (one WebSocket) ─┼── tool calls ─► Hands ─► SendInput / UIA
   ▲  (ChangeGate)                                   │                  │
   └──────────────── fresh frame after every action ─┴──────────────────┘
```

More detail in [docs/architecture.md](docs/architecture.md).

### Project layout

```text
src/windows_wind/
  cli.py        command line parsing and .env loading
  app.py        startup, Dynamic Island wiring, key polling, reconnect loop
  island.py     4-tier Apple-style native layered Dynamic Island HUD
  live.py       Gemini Live session: setup, VAD mic/frame streaming, circuit breaker
  hands.py      validated OS actions and UI Automation targeting
  memory.py     persistent facts (~/.windows_wind_memory.json) and task-plan tracking
  safety.py     policy lists (blocked keys, risky apps, regex validators)
  tools.py      Gemini function declarations
  prompt.py     Wind system prompt
  screen.py     primary monitor capture, JPEG compression, ChangeGate
  audio.py      16 kHz mic input, 24 kHz speaker output, PCM RMS level
  winapi.py     Windows UI Automation, SendInput mouse/keyboard, Start Apps launcher, window control
  console.py    terminal logging and Dynamic Island/console confirmation racing
tests/          fakes for screen, mic, mouse, and WebSocket (runs on any OS)
docs/           architecture, safety, troubleshooting
```

---

## Safety

- **Dynamic Island & terminal confirmations:** Risky hotkeys and system shells/tools require explicit approval within 30 seconds.
- **Reserved keys & validation:** `F9`, `F12`, and `Ctrl+Alt+Q` cannot be triggered by the model; `open_app` accepts only app names or `http(s)` URLs (no paths or shell commands).
- **Prompt injection defense:** On-screen text is treated as untrusted data; irreversible actions require spoken confirmation.
- **Clipboard-safe typing:** `SendInput` injects Unicode text directly without overwriting your clipboard.

Read [docs/safety.md](docs/safety.md) before running on screens with sensitive data, and see [SECURITY.md](SECURITY.md) to report vulnerabilities.

---

## Development & Contributing

Contributions are welcome—see [CONTRIBUTING.md](CONTRIBUTING.md) and [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md).

```powershell
pip install -e ".[dev]"
pytest
ruff check .
```

## Acknowledgments

Originally seeded from the early `deskhand` prototype and inspired by [Freefall](https://github.com/walidboulanouar/freefall) (MIT) for Gemini Live wire-format conventions.

## License

[MIT](LICENSE)
