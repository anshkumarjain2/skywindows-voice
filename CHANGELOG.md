# Changelog

All notable changes are listed here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the project uses [Semantic Versioning](https://semver.org/) once it reaches 1.0.

## [Unreleased]

## [0.2.0] - 2026-12-17

Renamed project from `deskhand` to **windows-wind** (`wind` / `windows-wind` CLI) with the **Wind** assistant persona and major UX, speed, and UI upgrades.

### Added
- 4-tier Apple-style native layered Dynamic Island HUD (`WS_EX_LAYERED`, `WDA_EXCLUDEFROMCAPTURE`, hover/click expanded card, inline `Allow`/`Deny` confirmation buttons)
- Windows UI Automation tools (`get_ui_elements`, `click_element` with role filtering, visual reading-order indexing, and fuzzy token matching)
- Windows Start Menu `.lnk` and Store/MSIX `StartApps` launcher in `open_app`
- Window management tools (`focus_window`, `maximize_window`, `close_window`, `list_windows`, `drag`)
- Hands-free default mode with adaptive local VAD pre-roll, laptop speaker echo-gating, and `--push-to-talk` / `--headphones` / `--no-ui` CLI flags
- Cross-turn repeat circuit breaker and same-batch deduplication/scroll merging
- Automatic `.env` loading from the working directory on CLI launch

### Changed
- Fast Win32 `SendInput` Unicode typing and `hotkey(repeat=...)` support
- Tuned JPEG quality (`60`) and `ChangeGate` handling on speech start to cut round-trip latency
- Improved WebSocket reconnect handling for keepalive timeouts and stale session-resumption handles

## [0.1.0] - 2026-12-16

First public version (originally under `deskhand`).

### Added
- Push-to-talk voice agent for Windows on the Gemini Live API (one WebSocket for voice, screen and tool calls)
- Tools: click, type_text, hotkey, scroll, open_app, wait, on a 0 to 1000 coordinate grid
- Screen streaming at up to 1 frame per second, only when the screen changed and only while active, with a drawn mouse pointer
- Session resumption and context compression, with automatic reconnects
- Safety: reserved talk and stop keys, argument validation, terminal confirmation for destructive hotkeys and system apps, corner fail-safe, `--dry-run`
- Tests with fakes for screen, microphone, mouse and network; CI on Linux and Windows
