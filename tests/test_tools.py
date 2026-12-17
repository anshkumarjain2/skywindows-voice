import json

from windows_wind.hands import Hands
from windows_wind.tools import TOOL_NAMES, TOOLS


def test_declarations_are_well_formed():
    names = [t["name"] for t in TOOLS]
    assert len(names) == len(set(names))
    for t in TOOLS:
        assert t["description"].strip()
        schema = t["parameters"]
        assert schema["type"] == "object"
        assert set(schema.get("required", [])) <= set(schema["properties"]), t["name"]
    json.dumps(TOOLS)  # must be sendable as JSON


def test_every_declared_tool_has_an_implementation_and_vice_versa():
    implemented = {n[len("_do_"):] for n in dir(Hands) if n.startswith("_do_")}
    assert implemented == TOOL_NAMES


def test_stop_action_tool_is_declared_with_optional_reason():
    assert "stop_action" in TOOL_NAMES
    schema = next(t for t in TOOLS if t["name"] == "stop_action")["parameters"]
    assert "reason" in schema["properties"]
    assert schema.get("required", []) == []
