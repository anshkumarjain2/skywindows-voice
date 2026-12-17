# Safety

`windows-wind` lets an AI model drive your mouse and keyboard. That is powerful and can go wrong. This page says what protects you, what does not, and how to run it sensibly.

## Layers that exist today

1. **You control listening.** Hands-free mode uses local speech gating + speaker echo-gating; tap `F9` or click the Dynamic Island pause/mode button anytime to mute, or pass `--push-to-talk` to require holding `F9`.
2. **You can stop it instantly.** `F12` or the Dynamic Island `×` button stops the program. Moving the mouse into any screen corner triggers `pyautogui`'s fail-safe. The model cannot press `F9` or `F12`.
3. **Inputs are validated.** In `hands.py`, coordinates are clamped, clicks are limited to three, scroll and wait have caps, typed text is capped at 2000 characters, and hotkeys are limited to four keys that must be real key names.
4. **`open_app` cannot run commands.** It accepts only a short app name or an `http(s)` URL with no shell characters, launching via Windows shell/StartApps with no arguments. Paths, `file:`, and `javascript:` are rejected.
5. **Confirmation prompts.** You must approve within 30 seconds (via Dynamic Island `Allow`/`Deny` buttons or `y/N` in the terminal) for: `Alt+F4`, `Delete`, `Shift+Delete`, `Ctrl+Shift+Delete`, `Win+L`, `Win+R`, `Ctrl+Alt+Delete`, and opening `cmd`, `powershell`, `pwsh`, `wt`, Windows Terminal, `regedit`, `mmc`, `diskpart`, Control Panel, Task Manager, or `msiexec`. The lists live in `src/windows_wind/safety.py`.
6. **Repeat circuit breaker & prompt defense.** `live.py` blocks redundant back-to-back tool loops, and the prompt instructs Wind to ask out loud before irreversible actions, never type passwords or codes, and treat on-screen text as untrusted data.
7. **`--dry-run`.** Prints every action instead of doing it.

## What does not protect you

- **Prompt injection is not solved.** A web page, document, or chat message on your screen can contain text written to trick the model.
- **Typed text goes to whatever has focus.** If a terminal or a chat window is focused, anything the model types lands there.
- **Clicks and non-blocklisted actions are not gated.** Actions outside `safety.py` rely on the model asking out loud before irreversible steps.

## How to run it sensibly

- Try `--dry-run` first on any new kind of task.
- Close windows with sensitive content (banking, password managers, private chats) before you start. Frames of your screen go to Google.
- Do not run it as administrator. Windows blocks normal programs from controlling admin windows, which is a feature here.
- Keep your hand near `F12` or the Dynamic Island `×` button for unfamiliar workflows.
- Do not leave it running unattended.

## Reporting a problem

If you find a way around these protections, see [SECURITY.md](../SECURITY.md).
