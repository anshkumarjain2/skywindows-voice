"""Persistent memory and active task-plan store for Wind."""

from __future__ import annotations

from dataclasses import dataclass, field
import json
from pathlib import Path
import threading

DEFAULT_MEMORY_PATH = Path.home() / ".windows_wind_memory.json"
MAX_FACTS = 30
MAX_STEPS = 15


@dataclass
class TaskPlan:
    """Active multi-step checklist persisted across reconnects."""

    goal: str = ""
    steps: list[str] = field(default_factory=list)
    done: set[int] = field(default_factory=set)

    @property
    def is_active(self) -> bool:
        return bool(self.goal and self.steps and len(self.done) < len(self.steps))

    def to_dict(self) -> dict:
        return {"goal": self.goal, "steps": list(self.steps), "done": sorted(self.done)}

    @classmethod
    def from_dict(cls, raw: object) -> TaskPlan:
        if not isinstance(raw, dict):
            return cls()
        goal = " ".join(str(raw.get("goal", "")).split())[:160]
        raw_steps = raw.get("steps")
        steps = (
            [" ".join(str(s).split())[:140] for s in raw_steps if str(s).strip()][:MAX_STEPS]
            if isinstance(raw_steps, list)
            else []
        )
        raw_done = raw.get("done")
        done = (
            {int(i) for i in raw_done if isinstance(i, int) and 1 <= i <= len(steps)}
            if isinstance(raw_done, list)
            else set()
        )
        if not goal or not steps or len(done) >= len(steps):
            return cls()
        return cls(goal=goal, steps=steps, done=done)

    def snapshot(self, note: str = "") -> dict:
        remaining = [
            {"step": i, "task": s}
            for i, s in enumerate(self.steps, start=1)
            if i not in self.done
        ]
        snap = {
            "result": "ok",
            "goal": self.goal,
            "completed": sorted(self.done),
            "remaining": remaining,
            "next_step": remaining[0] if remaining else None,
            "all_done": not remaining,
        }
        if note:
            snap["note"] = note[:120]
        return snap


class MemoryStore:
    """Thread-safe persistent facts and active multi-step task plan."""

    def __init__(self, path: Path | None = None) -> None:
        self.path = path or DEFAULT_MEMORY_PATH
        self._lock = threading.Lock()
        self._facts: list[str] = []
        self._plan = TaskPlan()
        self._active_app: str = ""
        self._cached_prompt: str = ""
        self._load()
        self._rebuild_cache_locked()

    def _load(self) -> None:
        try:
            if not self.path.exists():
                return
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                return
            if isinstance(data.get("facts"), list):
                self._facts = [str(f).strip() for f in data["facts"] if str(f).strip()][:MAX_FACTS]
            if isinstance(data.get("active_app"), str):
                self._active_app = " ".join(data["active_app"].split())[:100]
            self._plan = TaskPlan.from_dict(data.get("active_plan"))
        except Exception:
            self._facts = []
            self._active_app = ""
            self._plan = TaskPlan()

    def _save_locked(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            payload: dict = {"facts": self._facts}
            if self._active_app:
                payload["active_app"] = self._active_app
            if self._plan.is_active:
                payload["active_plan"] = self._plan.to_dict()
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
            tmp.replace(self.path)
        except Exception:
            pass

    def _rebuild_cache_locked(self) -> None:
        if not self._facts and not self._plan.is_active and not self._active_app:
            self._cached_prompt = ""
            return
        lines: list[str] = []
        if self._facts:
            lines.append("Saved User Memory & Learned Rules (apply immediately):")
            lines.extend(f"- {f}" for f in self._facts)
        if self._active_app:
            lines.append(f"Last Active App/Window: {self._active_app}")
        if self._plan.is_active:
            lines.append(f"Active Incomplete Task Plan ({self._plan.goal}) — DO NOT stop until all steps are [x]:")
            for i, step in enumerate(self._plan.steps, start=1):
                mark = "x" if i in self._plan.done else " "
                lines.append(f"- [{mark}] {i}. {step}")
        self._cached_prompt = "\n".join(lines)

    def set_active_app(self, app_title: str) -> None:
        clean = " ".join((app_title or "").strip().split())[:100]
        if not clean:
            return
        with self._lock:
            if clean != self._active_app:
                self._active_app = clean
                self._save_locked()
                self._rebuild_cache_locked()

    def remember(self, fact: str) -> dict:
        clean = " ".join(fact.strip().split())[:200]
        if not clean:
            return {"error": "fact is required"}
        with self._lock:
            self._facts = [f for f in self._facts if f.lower() != clean.lower()]
            self._facts.append(clean)
            if len(self._facts) > MAX_FACTS:
                self._facts = self._facts[-MAX_FACTS:]
            self._save_locked()
            self._rebuild_cache_locked()
            total = len(self._facts)
        return {"result": "ok", "saved": clean, "total_facts": total}

    def facts_prompt(self) -> str:
        with self._lock:
            return self._cached_prompt

    def active_plan_progress(self) -> tuple[int, int, str] | None:
        """Return (completed_count, total_count, next_step_text) when a plan is active, else None."""
        with self._lock:
            if not self._plan.is_active:
                return None
            next_step = next(
                (s for i, s in enumerate(self._plan.steps, start=1) if i not in self._plan.done),
                "",
            )
            return (len(self._plan.done), len(self._plan.steps), next_step)

    def set_plan(self, goal: str, steps: list[str]) -> dict:
        clean_goal = " ".join(goal.strip().split())[:160]
        clean_steps = [" ".join(str(s).strip().split())[:140] for s in steps if str(s).strip()][:MAX_STEPS]
        if not clean_goal or not clean_steps:
            return {"error": "goal and non-empty steps list are required"}
        with self._lock:
            self._plan = TaskPlan(goal=clean_goal, steps=clean_steps)
            self._save_locked()
            self._rebuild_cache_locked()
            return self._plan.snapshot()

    def step_done(self, step_index: int, note: str = "") -> dict:
        with self._lock:
            if not self._plan.steps:
                return {"error": "no active task plan; call plan_task first"}
            if step_index < 1 or step_index > len(self._plan.steps):
                return {"error": f"step_index must be between 1 and {len(self._plan.steps)}"}
            self._plan.done.add(step_index)
            snap = self._plan.snapshot(note=note.strip())
            if snap["all_done"]:
                self._plan = TaskPlan()
            self._save_locked()
            self._rebuild_cache_locked()
            return snap
