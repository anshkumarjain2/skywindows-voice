# Contributing

Thanks for helping. `windows-wind` is small on purpose, so most changes are easy to review. Because it controls a real computer, a few files get extra scrutiny (see [Safety-sensitive files](#safety-sensitive-files)).

## Set up

```powershell
# Windows (PowerShell)
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -e ".[dev]"
```

```bash
# Linux or macOS (tests and --dry-run work; real control is Windows-only)
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
```

## Run the checks

```
pytest            # about 10 seconds, no microphone, screen or network needed
ruff check .
```

`make test` and `make lint` do the same where `make` is available. CI runs both on Linux and Windows for Python 3.11 to 3.13.

## How the tests work

Nothing in the test suite touches a real screen, microphone, mouse or network. `tests/helpers.py` has fakes for each (a fake WebSocket that replays server messages, a fake screen, a fake `mss`). Hardware libraries (`mss`, `pyautogui`, `sounddevice`) are imported lazily inside the functions that use them, so the package imports and tests run anywhere. Please keep it that way.

## Adding a tool

1. **Declare it** in `src/windows_wind/tools.py` (name, description, JSON-schema parameters).
2. **Implement it** as `async def _do_<name>(self, args)` in `src/windows_wind/hands.py`. Validate every argument, return `{"error": "..."}` for bad input, and support `--dry-run` by logging with `self._log(...)` instead of acting.
3. **Gate it** in `src/windows_wind/safety.py` if it can destroy data or leave the machine.
4. **Test it** in `tests/test_hands.py`. `tests/test_tools.py` fails if a declared tool has no implementation or the other way round.
5. **Document it** in the README and `docs/safety.md`.

## Safety-sensitive files

Changes to `safety.py`, `hands.py`, `tools.py` or `prompt.py` need a second look. In your pull request, say what the model can now do that it could not before. A change must not give the model a way to run a command line, open an arbitrary file path, press the talk or stop keys, or act without the confirmations in `safety.py`.

## Pull requests

- Keep them focused. One idea per pull request.
- Add or update tests, and run `pytest` and `ruff check .`.
- If you changed anything that touches the real mouse, keyboard or audio, say which Windows version you tried it on.
- Update `CHANGELOG.md` under "Unreleased".

## Reporting bugs

Open an issue using the bug template. Include your Windows version, Python version, `python -m windows_wind --version`, display scaling and the console output. **Remove your API key** if it appears anywhere. For security problems, see [SECURITY.md](SECURITY.md) instead.

## Good first contributions

- Try it on your Windows setup and report what breaks (this is the most useful thing right now)
- Multi-monitor support
- A UI Automation element list for the model
- More tests for edge cases in `hands.py`

By contributing you agree that your work is released under the [MIT License](LICENSE). Everyone taking part is expected to follow the [Code of Conduct](CODE_OF_CONDUCT.md).
