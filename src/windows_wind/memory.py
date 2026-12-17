"""Lightweight persistent memory and active task-plan store for Wind."""

from __future__ import annotations

import json
import os
import threading
from pathlib import Path

DEFAULT_MEMORY_PATH = Path.home() / ".windows_wind_memory.json"
MAX_FACTS = 30
MAX_FACT_LEN = 200
MAX_GOAL_LEN = 160
MAX_STEPS = 15
MAX_STEP_LEN = 140
MAX_NOTE_LEN = 120


def _clean(value: object, limit: int) -> str:
    """Collapse whitespace and cap length; tolerates None / non-string input."""
    return " ".join(str(value or "").split())[:limit]


def _as_list(steps: object) -> list:
    """Models sometimes pass steps as a JSON string or newline text; accept both."""
    if isinstance(steps, (list, tuple)):
        return list(steps)
    if isinstance(steps, str):
        try:
            parsed = json.loads(steps)
            if isinstance(parsed, list):
                return parsed
        except ValueError:
            pass
        return steps.splitlines()
    return []


class MemoryStore:
    """Thread-safe persistent facts + current multi-step task plan."""

    def __init__(self, path: Path | None = None) -> None:
        self.path = path or DEFAULT_MEMORY_PATH
        self._lock = threading.Lock()
        self._facts: dict[str, str] = {}  # lowercase key -> fact, oldest first
        self._goal: str = ""
        self._steps: list[str] = []
        self._done: set[int] = set()
        self._prompt: str | None = None  # cached facts_prompt(); None = stale
        self._load()

    # ---- persistence -------------------------------------------------

    def _load(self) -> None:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        raw = data.get("facts") if isinstance(data, dict) else None
        if not isinstance(raw, list):
            return
        for item in raw:
            fact = _clean(item, MAX_FACT_LEN)
            if fact:
                key = fact.lower()
                self._facts.pop(key, None)
                self._facts[key] = fact
        self._trim()

    def _save(self) -> None:
        """Atomic write so a crash mid-save can't corrupt the memory file."""
        tmp = self.path.with_name(self.path.name + ".tmp")
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp.write_text(
                json.dumps({"facts": list(self._facts.values())}, indent=2),
                encoding="utf-8",
            )
            os.replace(tmp, self.path)
        except OSError:
            pass

    def _trim(self) -> None:
        while len(self._facts) > MAX_FACTS:
            del self._facts[next(iter(self._facts))]  # drop oldest

    # ---- facts -------------------------------------------------------

    def remember(self, fact: str) -> dict:
        clean = _clean(fact, MAX_FACT_LEN)
        if not clean:
            return {"error": "fact is required"}
        key = clean.lower()
        with self._lock:
            already_latest = (
                self._facts.get(key) == clean
                and next(reversed(self._facts), None) == key
            )
            if not already_latest:
                self._facts.pop(key, None)
                self._facts[key] = clean  # re-insert as most recent
                self._trim()
                self._prompt = None
                self._save()
            total = len(self._facts)
        return {"result": "ok", "saved": clean, "total_facts": total}

    # ---- prompt injection --------------------------------------------

    def facts_prompt(self) -> str:
        with self._lock:
            if self._prompt is None:
                self._prompt = self._render_locked()
            return self._prompt

    def _render_locked(self) -> str:
        lines: list[str] = []
        if self._facts:
            lines.append("Saved User Memory:")
            lines.extend(f"- {f}" for f in self._facts.values())
        remaining = self._remaining_locked()
        # A finished plan is dropped from the prompt: it only adds noise.
        if self._steps and remaining:
            lines.append(
                f"Active Task Plan ({self._goal}) - do step {remaining[0][0]} next:"
            )
            for i, step in enumerate(self._steps, start=1):
                mark = "x" if i in self._done else " "
                lines.append(f"- [{mark}] {i}. {step}")
        return "\n".join(lines)

    # ---- task plan ---------------------------------------------------

    def set_plan(self, goal: str, steps: list[str]) -> dict:
        clean_goal = _clean(goal, MAX_GOAL_LEN)
        cleaned = (_clean(s, MAX_STEP_LEN) for s in _as_list(steps))
        clean_steps = [s for s in cleaned if s][:MAX_STEPS]
        if not clean_goal or not clean_steps:
            return {"error": "goal and non-empty steps list are required"}
        with self._lock:
            self._goal = clean_goal
            self._steps = clean_steps
            self._done = set()
            self._prompt = None
            return self._plan_snapshot_locked()

    def step_done(self, step_index: int, note: str = "") -> dict:
        try:
            idx = int(step_index)  # models may send "2" instead of 2
        except (TypeError, ValueError):
            return {"error": "step_index must be an integer"}
        with self._lock:
            if not self._steps:
                return {"error": "no active task plan; call plan_task first"}
            if not 1 <= idx <= len(self._steps):
                return {"error": f"step_index must be between 1 and {len(self._steps)}"}
            if idx not in self._done:
                self._done.add(idx)
                self._prompt = None
            snap = self._plan_snapshot_locked()
            note = _clean(note, MAX_NOTE_LEN)
            if note:
                snap["note"] = note
            return snap

    def clear_plan(self) -> dict:
        """Drop the active plan (e.g. when the user says stop/cancel)."""
        with self._lock:
            self._goal = ""
            self._steps = []
            self._done = set()
            self._prompt = None
        return {"result": "ok"}

    def _remaining_locked(self) -> list[tuple[int, str]]:
        return [
            (i, s)
            for i, s in enumerate(self._steps, start=1)
            if i not in self._done
        ]

    def _plan_snapshot_locked(self) -> dict:
        remaining = [{"step": i, "task": s} for i, s in self._remaining_locked()]
        return {
            "result": "ok",
            "goal": self._goal,
            "completed": sorted(self._done),
            "remaining": remaining,
            "next_step": remaining[0] if remaining else None,
            "all_done": not remaining,
        }