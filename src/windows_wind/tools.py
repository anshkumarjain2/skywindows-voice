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
        "name": "move_mouse",
        "description": (
            "Move the mouse cursor to (x, y) on the 0-1000 grid without clicking. "
            "Use to hover over menus/tooltips or verify aim with the red crosshair before clicking."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "x": {"type": "number", "description": "0-1000, left to right"},
                "y": {"type": "number", "description": "0-1000, top to bottom"},
            },
            "required": ["x", "y"],
        },
    },
    {
        "name": "click_element",
        "description": (
            "Find an interactive UI element (button, link, tab, file card, profile, menu item, input field) in the "
            "active window by its visible name/label and click its exact center. Use kind='input' for text/search "
            "boxes, kind='button' for buttons/links, and index (1, 2, 3...) when multiple items share a name."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "name": {"type": "string", "description": "visible label or partial text of the element"},
                "kind": {"type": "string", "description": "optional filter: 'input', 'button', 'link', or ''"},
                "index": {"type": "integer", "description": "1-based match index in visual order (default 1)"},
                "button": {"type": "string", "description": "left (default) or right"},
                "clicks": {"type": "integer", "description": "1 (default) or 2"},
            },
            "required": ["name"],
        },
    },
    {
        "name": "get_ui_elements",
        "description": (
            "List interactive UI elements (buttons, inputs, links, tabs, list items) in the active window "
            "with their exact 0-1000 coordinates. Pass an optional query filter to find specific items fast."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "optional substring filter (e.g. 'video', 'save')"},
            },
        },
    },
    {
        "name": "drag",
        "description": "Drag the mouse from (from_x, from_y) to (to_x, to_y) on the 0-1000 grid.",
        "parameters": {
            "type": "object",
            "properties": {
                "from_x": {"type": "number", "description": "0-1000 start x"},
                "from_y": {"type": "number", "description": "0-1000 start y"},
                "to_x": {"type": "number", "description": "0-1000 end x"},
                "to_y": {"type": "number", "description": "0-1000 end y"},
                "button": {"type": "string", "description": "left (default) or right"},
            },
            "required": ["from_x", "from_y", "to_x", "to_y"],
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
            "Press a key or key combination, joined with +. Examples: 'enter', 'tab', 'backspace', "
            "'ctrl+s', 'ctrl+l', 'ctrl+f', 'alt+tab', 'win', 'ctrl+shift+t', 'esc', 'pagedown'. "
            "Use repeat (1-10) to press the same shortcut multiple times in ONE call (e.g. ctrl+t with repeat=4 "
            "for 4 new tabs—do not call ctrl+t again afterward). Windows uses ctrl, not cmd."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "keys": {"type": "string"},
                "repeat": {"type": "integer", "description": "times to press (1-10, default 1)"},
            },
            "required": ["keys"],
        },
    },
    {
        "name": "scroll",
        "description": (
            "Scroll the mouse wheel, optionally after moving the pointer to x,y (0-1000 grid). "
            "Use a larger amount (e.g. 12-25) in one call instead of calling scroll multiple times."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "direction": {"type": "string", "description": "up or down"},
                "amount": {"type": "integer", "description": "wheel notches, 1-40 (default 5)"},
                "x": {"type": "number"},
                "y": {"type": "number"},
            },
            "required": ["direction"],
        },
    },
    {
        "name": "open_app",
        "description": (
            "Open any installed Windows app by name (notepad, calc, chrome, msedge, claude, phone link, "
            "spotify, explorer) or open a website directly by its full http(s) URL (e.g. https://www.youtube.com). "
            "Call once per app/URL; to open multiple blank browser tabs, focus/open the browser once "
            "then use hotkey('ctrl+t', repeat=N)."
        ),
        "parameters": {
            "type": "object",
            "properties": {"name": {"type": "string"}},
            "required": ["name"],
        },
    },
    {
        "name": "focus_window",
        "description": (
            "Bring an already-open window to the front by partial title (e.g. 'Chrome', 'Notepad', "
            "'Visual Studio Code', 'Claude'). Much faster and more reliable than clicking the taskbar."
        ),
        "parameters": {
            "type": "object",
            "properties": {"title": {"type": "string", "description": "partial window title to match"}},
            "required": ["title"],
        },
    },
    {
        "name": "close_window",
        "description": (
            "Close an open app window cleanly by partial title (e.g. 'Chrome', 'Excel', 'Notepad'). "
            "Prefer this over alt+f4 when the user asks to close an app."
        ),
        "parameters": {
            "type": "object",
            "properties": {"title": {"type": "string", "description": "partial window title to close"}},
            "required": ["title"],
        },
    },
    {
        "name": "maximize_window",
        "description": (
            "Maximize the active window (or a specific window matching partial title) cleanly via Windows API. "
            "Always use this instead of pressing win+up."
        ),
        "parameters": {
            "type": "object",
            "properties": {"title": {"type": "string", "description": "optional partial window title"}},
        },
    },
    {
        "name": "list_windows",
        "description": "List open visible windows and which one currently has focus.",
        "parameters": {
            "type": "object",
            "properties": {},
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
    {
        "name": "stop_action",
        "description": (
            "Immediately stop and acknowledge when the user says stop, cancel, abort, or never mind. "
            "Performs no mouse or keyboard actions."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "reason": {
                    "type": "string",
                    "description": "optional short reason for stopping (e.g. 'user said stop')",
                },
            },
        },
    },
    {
        "name": "plan_task",
        "description": (
            "Save a multi-step checklist for a complex task (3+ steps) before starting so you never forget "
            "what you are doing. Returns the plan and next_step."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "goal": {"type": "string", "description": "short summary of the overall goal"},
                "steps": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "ordered list of concrete steps to complete",
                },
            },
            "required": ["goal", "steps"],
        },
    },
    {
        "name": "step_done",
        "description": (
            "Mark a step from the active plan as completed and see the remaining steps."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "step_index": {"type": "integer", "description": "1-based step number completed"},
                "note": {"type": "string", "description": "optional short note on what was done"},
            },
            "required": ["step_index"],
        },
    },
    {
        "name": "remember",
        "description": (
            "Save an important user preference or fact to persistent memory (e.g. Chrome profile name, "
            "preferred folder, or ongoing project detail) so you remember it across turns and sessions."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "fact": {"type": "string", "description": "concise fact to remember"},
            },
            "required": ["fact"],
        },
    },
]
TOOL_NAMES = {t["name"] for t in TOOLS}
