# Troubleshooting

**"No API key"**
Set `GEMINI_API_KEY` in the same terminal you run `windows-wind` from (or copy `.env.example` to `.env` and add your key). PowerShell: `$env:GEMINI_API_KEY="your-key"`. cmd: `set GEMINI_API_KEY=your-key`.

**"connection closed" or "giving up" right after start**
The most common cause is the model name. Run `windows-wind --model THE-NAME` (or set `GEMINI_LIVE_MODEL`). Also check your key, your internet connection, and that your account or region supports the Gemini Live API.

**Nothing happens when I speak or tap F9**
Make sure you see `connected` in the terminal or the Dynamic Island pill at top-center. On some laptops **Fn** locks function keys; click the Dynamic Island directly to expand its control card and switch between `AUTO`, `F9` (push-to-talk), and `MUTE`, or pass `--push-to-talk`.

**It does not hear me, or interrupts itself**
Check Settings > System > Sound for default input and output devices. By default, `windows-wind` pauses mic streaming while Wind is speaking so laptop speakers don't echo back; if you use headphones and want full-duplex barge-in, pass `--headphones` or toggle the headphones icon in the expanded Dynamic Island card.

**Clicks land in the wrong place**
- `windows-wind` uses the **primary monitor** only. Move the app you want onto it.
- Remote desktop sessions can report different screen sizes.

**It cannot control some windows (Task Manager, installers, "Run as administrator" apps)**
Windows stops normal programs from sending input to elevated windows. This is by design. Please do not run `windows-wind` as administrator to get around it.

**"open_app" fails for an app**
`open_app` searches Windows App Paths, Start Menu `.lnk` shortcuts, and Store/MSIX `StartApps`. If an uncommon portable app isn't indexed, say *"press the Windows key, type the app name, and press Enter"*.

**Still stuck?**
Open an issue with the bug template and paste your console output (remove your API key first).
