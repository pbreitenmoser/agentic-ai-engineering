"""Session state helpers – serializable key-value pairs stored in the ADK session.

ADK persists ``session.state`` with every event (``EventActions.state_delta``), both
in ``InMemorySessionService`` (local) and ``VertexAiSessionService`` (Cloud Run).
Values must therefore be JSON-serializable: str, int, float, bool, None, and
lists/dicts of those. Every helper here checks that before writing.

The helpers accept any ADK ``State`` (``ctx.state`` of a workflow node, a callback
or a tool context) and always *assign* a new value, so the change is recorded in
the state delta and saved with the next event.

State keys
----------
``task_progress``  – Track task progress: the steps of the current (or last)
                     multi-step task, e.g. one Wiki Report run::

    {
      "task": "wiki_report",
      "status": "in_progress" | "completed" | "stopped" | "failed",
      "input": "Tell me about the Matterhorn",
      "current_step": "summarize",
      "steps_done": 2,
      "total_steps": 6,
      "steps": [{"name": "find_article", "status": "done", "detail": "...",
                 "updated_at": "2026-12-26T10:00:00+00:00"}, ...],
      "started_at": "...", "updated_at": "..."
    }

``task_history``   – Short records of finished tasks (last ``MAX_TASK_HISTORY``),
                     so progress across turns stays visible.
``summaries``      – Accumulated information: every summary produced in the session
                     (last ``MAX_SUMMARIES``), each ``{"source", "summary", ...}``.
``summary_count``  – Total number of summaries produced in the session.
``last_summary``   – The most recent summary text (also usable in instructions
                     as ``{last_summary?}``).
"""

import json
from datetime import UTC, datetime
from typing import Any

from google.adk.sessions.state import State

TASK_PROGRESS = "task_progress"
TASK_HISTORY = "task_history"
SUMMARIES = "summaries"
SUMMARY_COUNT = "summary_count"
LAST_SUMMARY = "last_summary"

MAX_SUMMARIES = 20
MAX_TASK_HISTORY = 20

STEP_PENDING = "pending"
STEP_IN_PROGRESS = "in_progress"
STEP_DONE = "done"
STEP_SKIPPED = "skipped"


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def ensure_serializable(key: str, value: Any) -> Any:
    """Return *value* unchanged if it is JSON-serializable, else raise ``TypeError``."""
    try:
        json.dumps(value)
    except (TypeError, ValueError) as exc:
        raise TypeError(f"State value for {key!r} is not JSON-serializable: {exc}") from exc
    return value


def set_value(state: State, key: str, value: Any) -> None:
    """Store a serializable key-value pair in the session state."""
    state[key] = ensure_serializable(key, value)


# ── Track task progress ───────────────────────────────────────────────────


def start_task(state: State, task: str, steps: list[str], *, task_input: str = "") -> None:
    """Start tracking *task* with the given ordered *steps* (all ``pending``)."""
    now = _now()
    set_value(state, TASK_PROGRESS, {
        "task": task,
        "status": "in_progress",
        "input": task_input,
        "current_step": steps[0] if steps else None,
        "steps_done": 0,
        "total_steps": len(steps),
        "steps": [
            {"name": s, "status": STEP_PENDING, "detail": "", "updated_at": now} for s in steps
        ],
        "started_at": now,
        "updated_at": now,
    })


def update_step(state: State, step: str, status: str = STEP_DONE, detail: str = "") -> None:
    """Set the status (and an optional short detail) of one step of the current task."""
    progress = state.get(TASK_PROGRESS)
    if not progress:
        return
    progress = json.loads(json.dumps(progress))  # copy, so the assignment is a new value
    now = _now()
    for entry in progress["steps"]:
        if entry["name"] == step:
            entry.update(status=status, detail=detail, updated_at=now)
            break
    else:
        progress["steps"].append({"name": step, "status": status, "detail": detail, "updated_at": now})
        progress["total_steps"] = len(progress["steps"])

    progress["steps_done"] = sum(s["status"] in (STEP_DONE, STEP_SKIPPED) for s in progress["steps"])
    progress["current_step"] = next(
        (s["name"] for s in progress["steps"] if s["status"] in (STEP_PENDING, STEP_IN_PROGRESS)),
        None,
    )
    progress["updated_at"] = now
    set_value(state, TASK_PROGRESS, progress)


def finish_task(state: State, status: str = "completed", detail: str = "") -> None:
    """Mark the current task as finished and append it to ``task_history``."""
    progress = state.get(TASK_PROGRESS)
    if not progress:
        return
    progress = {**progress, "status": status, "current_step": None, "updated_at": _now()}
    if detail:
        progress["detail"] = detail
    set_value(state, TASK_PROGRESS, progress)

    record = {
        k: progress.get(k)
        for k in ("task", "status", "input", "steps_done", "total_steps", "started_at", "updated_at")
    }
    if detail:
        record["detail"] = detail
    history = [*(state.get(TASK_HISTORY) or []), record][-MAX_TASK_HISTORY:]
    set_value(state, TASK_HISTORY, history)


# ── Accumulate information ────────────────────────────────────────────────


def add_summary(state: State, summary: str, *, source: str, **metadata: Any) -> None:
    """Append *summary* to the session's ``summaries`` (extra fields via *metadata*)."""
    summary = (summary or "").strip()
    if not summary:
        return
    count = int(state.get(SUMMARY_COUNT) or 0) + 1
    entry = {"number": count, "source": source, "summary": summary, **metadata, "created_at": _now()}
    ensure_serializable(SUMMARIES, entry)
    set_value(state, SUMMARIES, [*(state.get(SUMMARIES) or []), entry][-MAX_SUMMARIES:])
    set_value(state, SUMMARY_COUNT, count)
    set_value(state, LAST_SUMMARY, summary)
