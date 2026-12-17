# Security

`windows-wind` moves a real mouse and presses real keys on behalf of an AI model, so security reports are taken seriously.

## Reporting a vulnerability

Please **do not open a public issue** for a security problem. Use GitHub's private reporting: on the repository, open the **Security** tab and choose **Report a vulnerability**. Include what you found, how to reproduce it, and what an attacker could do.

We aim to reply within a few days. Please give us reasonable time to fix the problem before you share details publicly.

## What counts

- A way to make the model run a command, open an arbitrary file or path, or press the reserved talk and stop keys
- A way around the confirmation prompts in `src/windows_wind/safety.py`
- Prompt-injection routes where text on a web page or document makes the agent act against the user
- Anything that leaks the API key, writes secrets to disk or the log, or sends data other than the microphone audio and screen frames described in the README

## What does not count

- The agent misclicking, or doing what you asked when you asked it badly
- Running it with administrator rights, or on screens full of sensitive data, against the advice in [docs/safety.md](docs/safety.md)
- Problems in the Gemini API itself (report those to Google)

## Supported versions

Only the latest release is supported while the project is in alpha.
