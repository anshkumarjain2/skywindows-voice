# Troubleshooting

**"No API key"**
Set `GEMINI_API_KEY` in the same terminal you run deskhand from. PowerShell: `$env:GEMINI_API_KEY="your-key"`. cmd: `set GEMINI_API_KEY=your-key`. Setting it in one window does not affect another.

**"connection closed" or "giving up" right after start**
The most common cause is the model name. Names for Live models change; open Google AI Studio, find the current Live model, and run `deskhand --model THE-NAME` (or set `GEMINI_LIVE_MODEL`). Also check your key, your internet connection, and that your account or region can use the Live API. The reason Google sends when it closes the socket is printed on the line before "giving up".

**Nothing happens when I hold F9**
Make sure the terminal is running and you see "connected". F9 is read system-wide, so the terminal does not need focus, but some laptops need **Fn** held to make F9 a function key. Use `--always-on` to test without the key.

**It does not hear me, or the audio is wrong**
Check Settings > System > Sound for the default input and output devices. Close other apps that hold the microphone exclusively. Use headphones: with speakers, the mic hears the assistant.

**Clicks land in the wrong place**
- deskhand uses the **primary monitor** only. Move the app you want onto it.
- Odd display scaling can confuse things. Try 100% or 125% scaling, and tell us your setup in an issue.
- Remote desktop sessions can report different screen sizes.

**It cannot control some windows (Task Manager, installers, "Run as administrator" apps)**
Windows stops normal programs from sending input to elevated windows. This is by design. Please do not run deskhand as administrator to get around it.

**"open_app" fails for an app**
`open_app` works for names Windows can start directly (notepad, calc, chrome, msedge, winword, excel, explorer). For others the model should press the Windows key and type the app name. If it keeps failing, say "press the Windows key, type the name, and press Enter".

**It keeps asking for confirmation in the terminal**
That is on purpose for risky actions. Type `y` and Enter in the terminal that is running deskhand. No answer within 30 seconds counts as no.

**Garbled characters in the terminal**
deskhand switches its output to UTF-8. If your console font cannot show a character it is replaced, which is harmless.

**Still stuck?**
Open an issue with the bug template and paste your console output (remove your key).
