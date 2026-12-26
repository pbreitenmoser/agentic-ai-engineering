"""Readable session log – prints a session as a chronological list of interactions.

After every turn the agent handler calls :func:`print_session_log`, which writes all
events of the session to stdout, oldest first:

  👤 user messages (incl. attached files)
  🤖 agent responses (with the author, e.g. the members of an agent team)
  🔧 tool calls  /  📦 tool results  (function tools, MCP tools, A2A, agent tools)
  🔍 built-in tool use (Google Search / URL context grounding)
  ⚙️ workflow node outputs, 📎 saved artifacts, 💾 state changes, ↪ agent transfers

followed by the current session state. Example::

    ══ Session 4f1c… · app wiki_report_agent_app · user user-12345 · 31 events ══
    10:02:11  👤 user               Tell me about the Matterhorn
    10:02:12  🔧 wikipedia_agent    → search_wikipedia(query='Matterhorn', language='en')
    10:02:13  📦 wikipedia_agent    ← search_wikipedia: {"language": "en", "results": [...]}
    10:02:15  🤖 wiki_report_agent  🔎 Step 1/4 – Found the Wikipedia article …
    10:02:15  💾 wiki_report_agent  state: task_progress
    ...

Locally the log is plain text with line breaks. On Cloud Run (LOG_ENV="gcp") the whole
log is written as one JSON line, so Cloud Logging keeps it together as one entry.
Long texts are shortened to SESSION_LOG_MAX_CHARS characters (see app/config.py).
"""

import json
import sys
from datetime import datetime
from typing import Any

from google.adk.events import Event
from google.adk.sessions import Session

from app import config

_RULE = "═" * 100
_THIN_RULE = "─" * 100
_AUTHOR_WIDTH = 22
_INDENT = " " * (8 + 2 + 2 + 1 + _AUTHOR_WIDTH + 1)  # aligns with the text column


def _shorten(text: str, limit: int | None = None, *, keep_lines: bool = False) -> str:
    """Shorten *text* to *limit* chars; collapse whitespace unless *keep_lines*."""
    limit = config.SESSION_LOG_MAX_CHARS if limit is None else limit
    if keep_lines:
        text = "\n".join(line.rstrip() for line in str(text).strip().splitlines() if line.strip())
    else:
        text = " ".join(str(text).split())
    if limit and len(text) > limit:
        return f"{text[:limit]}… [+{len(text) - limit} chars]"
    return text


def _to_json(value: Any) -> str:
    try:
        return json.dumps(value, ensure_ascii=False, default=str)
    except (TypeError, ValueError):
        return str(value)


def _format_args(args: dict | None) -> str:
    return ", ".join(f"{k}={v!r}" for k, v in (args or {}).items())


def _time(event: Event) -> str:
    return datetime.fromtimestamp(event.timestamp).strftime("%H:%M:%S") if event.timestamp else "--:--:--"


def _event_lines(event: Event) -> list[tuple[str, str]]:
    """Return (icon, text) pairs for everything that happened in *event*."""
    lines: list[tuple[str, str]] = []
    is_user = event.author == "user"
    parts = (event.content.parts if event.content else None) or []
    tool_limit = config.SESSION_LOG_TOOL_MAX_CHARS

    texts: list[str] = []
    for part in parts:
        if part.function_call:
            fc = part.function_call
            lines.append(("🔧", f"→ {fc.name}({_shorten(_format_args(fc.args), tool_limit)})"))
        elif part.function_response:
            fr = part.function_response
            lines.append(("📦", f"← {fr.name}: {_shorten(_to_json(fr.response), tool_limit)}"))
        elif part.inline_data:
            name = part.inline_data.display_name or "file"
            lines.append(("📎", f"attached {name} ({part.inline_data.mime_type})"))
        elif part.file_data:
            lines.append(("📎", f"file {part.file_data.file_uri} ({part.file_data.mime_type})"))
        elif part.executable_code:
            lines.append(("🔧", f"→ code_execution: {_shorten(part.executable_code.code, tool_limit)}"))
        elif part.code_execution_result:
            lines.append(("📦", f"← code_execution: {_shorten(part.code_execution_result.output or '', tool_limit)}"))
        elif part.text and not part.thought:
            texts.append(part.text)

    if texts:
        text = "\n".join(texts).strip()
        if text:
            lines.insert(0, ("👤" if is_user else "🤖", _shorten(text, keep_lines=True)))

    # Built-in tools (google_search, url_context) run inside Gemini and only
    # surface as grounding metadata on the response.
    gm = event.grounding_metadata
    if gm and (gm.web_search_queries or gm.grounding_chunks):
        sources = [c.web.uri for c in (gm.grounding_chunks or []) if c.web and c.web.uri]
        detail = []
        if gm.web_search_queries:
            detail.append(f"queries={gm.web_search_queries}")
        if sources:
            detail.append(f"{len(sources)} source(s)")
        lines.append(("🔍", "grounding: " + ", ".join(detail)))

    # Output of a workflow node that is not also sent as a chat message.
    output = getattr(event, "output", None)
    if output is not None and not texts:
        lines.append(("⚙️", f"output: {_shorten(_to_json(output), tool_limit)}"))

    actions = event.actions
    if actions:
        if actions.transfer_to_agent:
            lines.append(("↪", f"transfer to {actions.transfer_to_agent}"))
        for filename, version in (actions.artifact_delta or {}).items():
            lines.append(("📎", f"artifact saved: {filename} (v{version})"))
        if actions.state_delta:
            lines.append(("💾", "state: " + ", ".join(actions.state_delta)))
        if actions.escalate:
            lines.append(("⏹", "escalate"))

    if event.error_code or event.error_message:
        lines.append(("❌", f"error {event.error_code or ''}: {event.error_message or ''}".strip()))
    return lines


def format_session_log(session: Session) -> str:
    """Render *session* as a readable, chronological log (one line per interaction)."""
    header = (
        f"Session {session.id} · app {session.app_name} · user {session.user_id}"
        f" · {len(session.events)} events"
    )
    out = [_RULE, header, _RULE]
    turn = 0
    for event in session.events:
        if event.author == "user":
            turn += 1
            out.append(f"{_THIN_RULE[:20]} Turn {turn} {_THIN_RULE[:20]}")
        author = (event.author or "agent")[:_AUTHOR_WIDTH]
        for icon, text in _event_lines(event):
            first, *rest = text.splitlines() or [""]
            out.append(f"{_time(event)}  {icon} {author:<{_AUTHOR_WIDTH}} {first}")
            out.extend(f"{_INDENT}{line}" for line in rest)

    out.append(_THIN_RULE)
    out.append("Session state:")
    if session.state:
        for key, value in session.state.items():
            out.append(f"  {key} = {_shorten(_to_json(value), config.SESSION_LOG_STATE_MAX_CHARS)}")
    else:
        out.append("  (empty)")
    out.append(_RULE)
    return "\n".join(out)


def print_session_log(session: Session) -> None:
    """Write the session log to stdout (one JSON entry on Cloud Run)."""
    text = format_session_log(session)
    if config.LOG_ENV == "gcp":
        text = json.dumps(
            {"severity": "INFO", "message": text, "session_id": session.id, "app_name": session.app_name},
            ensure_ascii=False,
        )
    print(text, file=sys.stdout, flush=True)
