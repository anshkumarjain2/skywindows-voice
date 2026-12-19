"""Persistent memory, working memory, and active task-plan store for Wind."""

from __future__ import annotations

from dataclasses import dataclass, field
import json
from pathlib import Path
import threading

DEFAULT_MEMORY_PATH = Path.home() / ".windows_wind_memory.json"
DEFAULT_WORKING_MEMORY_PATH = Path.home() / ".windows_wind_working_memory.json"
MAX_FACTS = 30
MAX_STEPS = 15
MAX_COMPLETED_TASKS = 10
MAX_RECENT_ACTIONS = 8
VALID_STEP_STATUSES = {"pending", "in_progress", "done", "failed"}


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


class WorkingMemory:
    """Thread-safe working memory in RAM, serialized to disk on every update."""

    def __init__(self, path: Path | None = None) -> None:
        self.path = path or DEFAULT_WORKING_MEMORY_PATH
        self._lock = threading.Lock()
        self.active_goal: str = ""
        self.verbatim_constraints: list[str] | dict[str, str] = []
        self.plan_steps: list[dict] = []
        self.verified_facts: dict[str, str] = {}
        self.recent_actions: list[dict] = []
        self._load()

    def _load(self) -> None:
        try:
            if not self.path.exists():
                return
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                return
            if isinstance(data.get("active_goal"), str):
                self.active_goal = " ".join(data["active_goal"].split())[:160]
            vc = data.get("verbatim_constraints")
            if isinstance(vc, list):
                self.verbatim_constraints = [str(x).strip() for x in vc if str(x).strip()][:20]
            elif isinstance(vc, dict):
                self.verbatim_constraints = {
                    str(k).strip(): str(v).strip()
                    for k, v in vc.items()
                    if str(k).strip() and str(v).strip()
                }
            ps = data.get("plan_steps")
            if isinstance(ps, list):
                cleaned_steps: list[dict] = []
                for idx, item in enumerate(ps[:MAX_STEPS], start=1):
                    if not isinstance(item, dict):
                        continue
                    status = str(item.get("status", "pending")).strip().lower()
                    if status not in VALID_STEP_STATUSES:
                        status = "pending"
                    cleaned_steps.append(
                        {
                            "step": int(item.get("step", idx)),
                            "task": " ".join(str(item.get("task", "")).split())[:140],
                            "status": status,
                        }
                    )
                self.plan_steps = cleaned_steps
            vf = data.get("verified_facts")
            if isinstance(vf, dict):
                self.verified_facts = {
                    str(k).strip()[:80]: str(v).strip()[:200]
                    for k, v in vf.items()
                    if str(k).strip()
                }
            ra = data.get("recent_actions")
            if isinstance(ra, list):
                self.recent_actions = [
                    {
                        "action": str(item.get("action", "")).strip()[:80],
                        "outcome": str(item.get("outcome", "")).strip()[:100],
                    }
                    for item in ra[-MAX_RECENT_ACTIONS:]
                    if isinstance(item, dict) and str(item.get("action", "")).strip()
                ]
        except Exception:
            self.active_goal = ""
            self.verbatim_constraints = []
            self.plan_steps = []
            self.verified_facts = {}
            self.recent_actions = []

    def _save_locked(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            payload = {
                "active_goal": self.active_goal,
                "verbatim_constraints": self.verbatim_constraints,
                "plan_steps": self.plan_steps,
                "verified_facts": self.verified_facts,
                "recent_actions": self.recent_actions[-MAX_RECENT_ACTIONS:],
            }
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
            tmp.replace(self.path)
        except Exception:
            pass

    def set_goal(
        self,
        goal: str,
        steps: list[str] | None = None,
        constraints: list[str] | dict[str, str] | None = None,
    ) -> None:
        with self._lock:
            self.active_goal = " ".join(goal.strip().split())[:160]
            if steps is not None:
                self.plan_steps = [
                    {
                        "step": i,
                        "task": " ".join(str(s).strip().split())[:140],
                        "status": "in_progress" if i == 1 else "pending",
                    }
                    for i, s in enumerate(steps[:MAX_STEPS], start=1)
                    if str(s).strip()
                ]
            if constraints is not None:
                if isinstance(constraints, dict):
                    self.verbatim_constraints = {
                        str(k).strip(): str(v).strip()
                        for k, v in constraints.items()
                        if str(k).strip() and str(v).strip()
                    }
                else:
                    self.verbatim_constraints = [
                        " ".join(str(c).strip().split())[:120]
                        for c in constraints
                        if str(c).strip()
                    ][:20]
            self._save_locked()

    def add_constraint(self, constraint: str) -> None:
        clean = " ".join(constraint.strip().split())[:120]
        if not clean:
            return
        with self._lock:
            if isinstance(self.verbatim_constraints, dict):
                self.verbatim_constraints[clean] = clean
            else:
                if clean not in self.verbatim_constraints:
                    self.verbatim_constraints.append(clean)
                    self.verbatim_constraints = self.verbatim_constraints[-20:]
            self._save_locked()

    def update_step(self, step_index: int, status: str, note: str = "") -> bool:
        clean_status = status.strip().lower()
        if clean_status not in VALID_STEP_STATUSES:
            return False
        with self._lock:
            updated = False
            for item in self.plan_steps:
                if item.get("step") == step_index:
                    item["status"] = clean_status
                    updated = True
                    break
            if updated and clean_status == "done":
                for item in self.plan_steps:
                    if item.get("status") == "pending":
                        item["status"] = "in_progress"
                        break
            if note and updated:
                self.verified_facts[f"step_{step_index}"] = note.strip()[:160]
            if updated:
                self._save_locked()
            return updated

    def set_fact(self, key: str, value: str) -> dict:
        clean_k = " ".join(key.strip().split())[:80]
        clean_v = " ".join(value.strip().split())[:200]
        if not clean_k:
            return {"ok": False, "error": "key is required"}
        with self._lock:
            self.verified_facts[clean_k] = clean_v
            if len(self.verified_facts) > 30:
                oldest = next(iter(self.verified_facts))
                del self.verified_facts[oldest]
            self._save_locked()
        return {"ok": True, "key": clean_k, "value": clean_v}

    def record_action(self, action: str, outcome: str = "ok") -> None:
        clean_action = " ".join(action.strip().split())[:80]
        if not clean_action:
            return
        clean_outcome = " ".join(outcome.strip().split())[:100] or "ok"
        with self._lock:
            self.recent_actions.append({"action": clean_action, "outcome": clean_outcome})
            if len(self.recent_actions) > MAX_RECENT_ACTIONS:
                self.recent_actions = self.recent_actions[-MAX_RECENT_ACTIONS:]
            self._save_locked()

    def clear_plan(self) -> None:
        with self._lock:
            self.active_goal = ""
            self.plan_steps = []
            self._save_locked()

    def to_dict(self) -> dict:
        with self._lock:
            return {
                "active_goal": self.active_goal,
                "verbatim_constraints": (
                    dict(self.verbatim_constraints)
                    if isinstance(self.verbatim_constraints, dict)
                    else list(self.verbatim_constraints)
                ),
                "plan_steps": [dict(s) for s in self.plan_steps],
                "verified_facts": dict(self.verified_facts),
                "recent_actions": [dict(a) for a in self.recent_actions],
            }

    def snapshot_prompt(self) -> str:
        """Return a concise working-memory snapshot (<250 tokens)."""
        with self._lock:
            if (
                not self.active_goal
                and not self.verbatim_constraints
                and not self.plan_steps
                and not self.verified_facts
                and not self.recent_actions
            ):
                return ""
            lines: list[str] = []
            if self.active_goal:
                lines.append(f"Goal: {self.active_goal[:120]}")
            if self.verbatim_constraints:
                if isinstance(self.verbatim_constraints, dict):
                    c_str = "; ".join(f"{k}={v}" for k, v in list(self.verbatim_constraints.items())[:6])
                else:
                    c_str = "; ".join(self.verbatim_constraints[:6])
                lines.append(f"Constraints: {c_str[:180]}")
            if self.plan_steps:
                step_parts = []
                for s in self.plan_steps[:8]:
                    mark = {"done": "x", "in_progress": ">", "failed": "!"}.get(s["status"], " ")
                    step_parts.append(f"[{mark}]{s['step']}.{s['task'][:45]}")
                lines.append("Steps: " + " | ".join(step_parts))
            if self.verified_facts:
                f_str = "; ".join(f"{k}={v[:40]}" for k, v in list(self.verified_facts.items())[-5:])
                lines.append(f"Facts: {f_str[:180]}")
            if self.recent_actions:
                a_str = "; ".join(f"{a['action']}->{a['outcome'][:30]}" for a in self.recent_actions[-4:])
                lines.append(f"Recent: {a_str[:180]}")
            text = "\n".join(lines)
            if len(text) > 880:
                text = text[:877] + "..."
            return text


class MemoryStore:
    """Thread-safe persistent facts, user preferences, completed tasks, and active task plan."""

    def __init__(
        self,
        path: Path | None = None,
        working_memory: WorkingMemory | None = None,
    ) -> None:
        self.path = path or DEFAULT_MEMORY_PATH
        if working_memory is not None:
            self.working_memory = working_memory
        elif path is not None and path != DEFAULT_MEMORY_PATH:
            self.working_memory = WorkingMemory(path=path.with_name(f"{path.stem}_working.json"))
        else:
            self.working_memory = WorkingMemory()
        self._lock = threading.Lock()
        self._facts: list[str] = []
        self.preferences: dict[str, str] = {}
        self.completed_tasks: list[str] = []
        self._plan = TaskPlan()
        self._active_app: str = ""
        self._cached_prompt: str = ""
        self._load()
        self._rebuild_cache_locked()

    @property
    def plan(self) -> TaskPlan:
        return self._plan

    def _load(self) -> None:
        try:
            if not self.path.exists():
                return
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                return
            if isinstance(data.get("facts"), list):
                self._facts = [str(f).strip() for f in data["facts"] if str(f).strip()][:MAX_FACTS]
            if isinstance(data.get("preferences"), dict):
                self.preferences = {
                    str(k).strip()[:80]: str(v).strip()[:160]
                    for k, v in data["preferences"].items()
                    if str(k).strip() and str(v).strip()
                }
            if isinstance(data.get("completed_tasks"), list):
                self.completed_tasks = [
                    " ".join(str(t).split())[:160]
                    for t in data["completed_tasks"]
                    if str(t).strip()
                ][-MAX_COMPLETED_TASKS:]
            if isinstance(data.get("active_app"), str):
                self._active_app = " ".join(data["active_app"].split())[:100]
            self._plan = TaskPlan.from_dict(data.get("active_plan"))
        except Exception:
            self._facts = []
            self.preferences = {}
            self.completed_tasks = []
            self._active_app = ""
            self._plan = TaskPlan()

    def _save_locked(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            payload: dict = {"facts": self._facts}
            if self.preferences:
                payload["preferences"] = self.preferences
            if self.completed_tasks:
                payload["completed_tasks"] = self.completed_tasks[-MAX_COMPLETED_TASKS:]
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
        if (
            not self._facts
            and not self.preferences
            and not self.completed_tasks
            and not self._plan.is_active
            and not self._active_app
        ):
            self._cached_prompt = ""
            return
        lines: list[str] = []
        if self._facts:
            lines.append("Saved User Memory & Learned Rules (apply immediately):")
            lines.extend(f"- {f}" for f in self._facts)
        if self.preferences:
            lines.append("User Preferences:")
            lines.extend(f"- {k}: {v}" for k, v in list(self.preferences.items())[:12])
        if self.completed_tasks:
            lines.append("Recent Completed Tasks:")
            lines.extend(f"- {t}" for t in self.completed_tasks[-5:])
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

    def remember_preference(self, key: str, value: str) -> dict:
        clean_k = " ".join(key.strip().split())[:80]
        clean_v = " ".join(value.strip().split())[:160]
        if not clean_k or not clean_v:
            return {"ok": False, "error": "key and value are required"}
        with self._lock:
            self.preferences[clean_k] = clean_v
            self._save_locked()
            self._rebuild_cache_locked()
        return {"ok": True, "result": "ok", "key": clean_k, "value": clean_v}

    def record_completed_task(self, summary: str) -> dict:
        clean = " ".join(summary.strip().split())[:160]
        if not clean:
            return {"ok": False, "error": "summary is required"}
        with self._lock:
            self.completed_tasks.append(clean)
            if len(self.completed_tasks) > MAX_COMPLETED_TASKS:
                self.completed_tasks = self.completed_tasks[-MAX_COMPLETED_TASKS:]
            self._save_locked()
            self._rebuild_cache_locked()
        return {"ok": True, "result": "ok", "completed_tasks": list(self.completed_tasks)}

    def recall_memory(self, query: str = "") -> dict:
        q = " ".join(query.strip().lower().split())
        tokens = [t for t in q.split() if t]
        with self._lock:
            if not tokens:
                return {
                    "ok": True,
                    "facts": list(self._facts),
                    "preferences": dict(self.preferences),
                    "completed_tasks": list(self.completed_tasks),
                }
            facts = [f for f in self._facts if any(tok in f.lower() for tok in tokens)]
            prefs = {
                k: v
                for k, v in self.preferences.items()
                if any(tok in k.lower() or tok in v.lower() for tok in tokens)
            }
            tasks = [t for t in self.completed_tasks if any(tok in t.lower() for tok in tokens)]
            return {
                "ok": True,
                "query": query,
                "facts": facts,
                "preferences": prefs,
                "completed_tasks": tasks,
            }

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
            snap = self._plan.snapshot()
        self.working_memory.set_goal(clean_goal, clean_steps)
        return snap

    def step_done(self, step_index: int, note: str = "") -> dict:
        clean_note = note.strip()
        with self._lock:
            if not self._plan.steps:
                return {"error": "no active task plan; call plan_task first"}
            if step_index < 1 or step_index > len(self._plan.steps):
                return {"error": f"step_index must be between 1 and {len(self._plan.steps)}"}
            if step_index in self._plan.done:
                snap = self._plan.snapshot(note=f"step {step_index} already done (ignored)")
                snap["already_done"] = True
                snap["warning"] = f"step {step_index} was already marked done"
                return snap
            self._plan.done.add(step_index)
            snap = self._plan.snapshot(note=clean_note)
            finished_goal = self._plan.goal if snap["all_done"] else ""
            if snap["all_done"]:
                self.completed_tasks.append(finished_goal)
                if len(self.completed_tasks) > MAX_COMPLETED_TASKS:
                    self.completed_tasks = self.completed_tasks[-MAX_COMPLETED_TASKS:]
                self._plan = TaskPlan()
            self._save_locked()
            self._rebuild_cache_locked()
        self.working_memory.update_step(step_index, "done", note=clean_note)
        if snap["all_done"]:
            self.working_memory.clear_plan()
        return snap
