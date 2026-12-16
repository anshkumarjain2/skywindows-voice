"""The tools the model may call, as Gemini function declarations.

Keep this in step with the `_do_*` methods in hands.py (tests check that they match).
"""

TOOLS = [
    {
        "name": "click",
        "description": (
            "Click at a point on the screen. x and y are on a 0-1000 grid over the whole screen "
            "(x: 0 = left edge, 1000 = right edge; y: 0 = top, 1000 = bottom)."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "x": {"type": "number", "description": "0-1000, left to right"},
                "y": {"type": "number", "description": "0-1000, top to bottom"},
                "button": {"type": "string", "description": "left (default), right or middle"},
                "clicks": {"type": "integer", "description": "1 (default), 2 for double-click"},
            },
            "required": ["x", "y"],
        },
    },
    {
        "name": "type_text",
        "description": "Type text into whatever has keyboard focus. Click the field first if needed.",
        "parameters": {
            "type": "object",
            "properties": {
                "text": {"type": "string"},
                "press_enter": {"type": "boolean", "description": "press Enter after typing"},
            },
            "required": ["text"],
        },
    },
    {
        "name": "hotkey",
        "description": (
            "Press a key or key combination, joined with +. Examples: 'enter', 'ctrl+s', "
            "'alt+tab', 'win', 'ctrl+shift+t', 'esc', 'pagedown'. Windows uses ctrl, not cmd."
        ),
        "parameters": {
            "type": "object",
            "properties": {"keys": {"type": "string"}},
            "required": ["keys"],
        },
    },
    {
        "name": "scroll",
        "description": "Scroll the mouse wheel, optionally after moving the pointer to x,y (0-1000 grid).",
        "parameters": {
            "type": "object",
            "properties": {
                "direction": {"type": "string", "description": "up or down"},
                "amount": {"type": "integer", "description": "wheel notches, 1-20 (default 5)"},
                "x": {"type": "number"},
                "y": {"type": "number"},
            },
            "required": ["direction"],
        },
    },
    {
        "name": "open_app",
        "description": (
            "Open an app by its short name (notepad, calc, chrome, msedge, excel, winword, explorer) "
            "or open a website by its full http(s) URL. If a name fails, use hotkey 'win' then type_text."
        ),
        "parameters": {
            "type": "object",
            "properties": {"name": {"type": "string"}},
            "required": ["name"],
        },
    },
    {
        "name": "wait",
        "description": "Wait for the screen to finish changing (max 5 seconds).",
        "parameters": {
            "type": "object",
            "properties": {"seconds": {"type": "number"}},
            "required": ["seconds"],
        },
    },
]
TOOL_NAMES = {t["name"] for t in TOOLS}
