"""The policy lists for what the model may do. Small on purpose, so every change is easy to review."""

from __future__ import annotations

import re


HOTKEY_ALIASES = {
    "windows": "win", "super": "win", "escape": "esc", "return": "enter", "del": "delete",
    "control": "ctrl", "option": "alt", "pgup": "pageup", "pgdn": "pagedown", "spacebar": "space",
    "plus": "add", "minus": "subtract", "equal": "=", "equals": "=",
}
BLOCKED_KEYS = {"f9", "f12"}  # reserved for talk / stop so the model cannot press them
BLOCKED_COMBOS = {frozenset({"ctrl", "alt", "q"})}  # reserved hard-stop shortcut
DANGEROUS_COMBOS = {
    frozenset(c)
    for c in (
        ("alt", "f4"), ("delete",), ("shift", "delete"), ("ctrl", "shift", "delete"),
        ("win", "l"), ("win", "r"), ("ctrl", "alt", "delete"),
    )
}
RISKY_APPS = {
    "cmd", "powershell", "pwsh", "wt", "terminal", "windows terminal", "regedit", "mmc",
    "diskpart", "control", "taskmgr", "msiexec",
}
APP_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 ._+\-]{0,59}$")
URL_RE = re.compile(r"^https?://[^\s\"<>|^&]{1,500}$")
DESTRUCTIVE_ELEMENT_RE = re.compile(
    r"\b(delete\s+this\s+repository|delete\s+repository|delete\s+file|permanently\s+delete|"
    r"move\s+to\s+recycle\s+bin|empty\s+recycle\s+bin)\b",
    re.IGNORECASE,
)
DOWNLOAD_URL_RE = re.compile(
    r"\.(exe|msi|zip|rar|7z|tar\.gz|iso|dmg|pkg|bat|ps1)(\?.*)?$",
    re.IGNORECASE,
)
DOWNLOAD_ELEMENT_RE = re.compile(r"\bdownload\b", re.IGNORECASE)
