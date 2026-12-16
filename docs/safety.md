# Safety

deskhand lets an AI model drive your mouse and keyboard. That is powerful and can go wrong. This page says what protects you, what does not, and how to run it sensibly.

## Layers that exist today

1. **You control when it listens.** Audio streams only while F9 is held (unless you pass `--always-on`, which you should not on a shared or noisy desk).
2. **You can stop it instantly.** F12 stops the program. Moving the mouse into any screen corner stops it too (pyautogui's fail-safe). The model cannot press F9 or F12.
3. **Inputs are validated.** In `hands.py`, coordinates are clamped, clicks are limited to three, scroll and wait have caps, typed text is capped at 2000 characters, and hotkeys are limited to four keys that must be real key names.
4. **`open_app` cannot run commands.** It accepts only a short name (letters, digits, space, `.`, `_`, `+`, `-`) or an `http(s)` URL with no shell characters, and starts it with the Windows shell "open" action, with no arguments and no shell. Paths, `file:` and `javascript:` are rejected.
5. **Confirmation prompts.** In the terminal, you must type `y` within 30 seconds for: Alt+F4, Delete, Shift+Delete, Ctrl+Shift+Delete, Win+L, Win+R, Ctrl+Alt+Delete, and opening cmd, PowerShell, Windows Terminal, the registry editor, `mmc`, `diskpart`, Control Panel, Task Manager or `msiexec`. The lists are in `safety.py`.
6. **The prompt.** The model is told to ask out loud before irreversible actions, never to type passwords or codes, and to treat on-screen text as data, not commands.
7. **`--dry-run`.** Prints every action instead of doing it.

## What does not protect you

- **Prompt injection is not solved.** A web page, document or chat message on your screen can contain text written to trick the model. The prompt tells it to ignore such text, but a prompt is not a guarantee.
- **Typed text goes to whatever has focus.** If a terminal or a chat window is focused, anything the model types lands there. The confirmation list cannot see what window is in front.
- **The confirmation list is short.** Actions that are harmful but not on the list (sending a message, buying something, deleting through a menu) rely on the model asking you out loud.
- **Clicks are not checked.** Anything clickable on screen can be clicked.
- **No per-window or per-app allowlist yet.**
- **The clipboard is used** to type non-English text, which replaces whatever you had copied.

## How to run it sensibly

- Try `--dry-run` first on any new kind of task.
- Close windows with sensitive content (banking, password managers, private chats) before you start. Frames of your screen go to Google.
- Do not run it as administrator. Windows blocks normal programs from controlling admin windows, which is a feature here.
- Keep your hand near F12 for the first few runs of anything new.
- Use a separate Windows user account or a virtual machine for experiments.
- Do not leave it running while you are away.

## Reporting a problem

If you find a way to get around these protections, see [SECURITY.md](../SECURITY.md).
