"""Session-state callback of the summarizer: accumulates its summaries in the session.

The agent's final response is saved to ``summarizer_last_response`` (``output_key``);
after each turn this callback appends it to ``summaries`` (and ``last_summary``) – but
only if the user's turn contained something to summarize (a file, a URL or a longer
text), so answers to small talk or follow-up questions are not recorded as summaries.

Inside the Wiki Report workflow the orchestrator records the final (possibly revised)
summary itself, together with the article it belongs to, so the callback skips it there.
"""

import re

from google.adk.agents.callback_context import CallbackContext

from app.context.state import add_summary

# State key the agent writes its final response to (output_key).
LAST_RESPONSE = "summarizer_last_response"

_URL_RE = re.compile(r"https?://[^\s)>\]]+")
_FILE_RE = re.compile(r'\[File: ([^\]\n]+)\]|\[Uploaded Artifact: "([^"]+)"\]')
MIN_TEXT_CHARS = 400  # shorter messages without a file or URL are treated as chat


def _source_of(callback_context: CallbackContext) -> str | None:
    """Describe what the user asked to summarize, or ``None`` if nothing was provided."""
    content = callback_context.user_content
    parts = (content.parts if content else None) or []
    text = "\n".join(p.text for p in parts if p.text)

    files = [p.inline_data.display_name for p in parts if p.inline_data and p.inline_data.display_name]
    files += [m.group(1) or m.group(2) for m in _FILE_RE.finditer(text)]
    urls = _URL_RE.findall(text)

    if files or urls:
        return ", ".join(dict.fromkeys([*files, *urls]))
    if len(text) >= MIN_TEXT_CHARS:
        return "pasted text"
    return None


async def record_summary(callback_context: CallbackContext) -> None:
    """``after_agent_callback``: append the turn's summary to the session state."""
    if "wiki_report_orchestrator" in (callback_context.node_path or ""):
        return  # recorded by the Wiki Report workflow
    source = _source_of(callback_context)
    summary = callback_context.state.get(LAST_RESPONSE)
    if source and summary:
        add_summary(callback_context.state, summary, source=source, agent="summarizer_agent")
