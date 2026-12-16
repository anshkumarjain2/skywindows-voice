# Changelog

All notable changes are listed here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the project uses [Semantic Versioning](https://semver.org/) once it reaches 1.0.

## [Unreleased]

## [0.1.0] - 2026-12-16

First public version.

### Added
- Push-to-talk voice agent for Windows on the Gemini Live API (one WebSocket for voice, screen and tool calls)
- Tools: click, type_text, hotkey, scroll, open_app, wait, on a 0 to 1000 coordinate grid
- Screen streaming at up to 1 frame per second, only when the screen changed and only while active, with a drawn mouse pointer
- Session resumption and context compression, with automatic reconnects
- Safety: reserved talk and stop keys, argument validation, terminal confirmation for destructive hotkeys and system apps, corner fail-safe, `--dry-run`
- Tests with fakes for screen, microphone, mouse and network; CI on Linux and Windows
