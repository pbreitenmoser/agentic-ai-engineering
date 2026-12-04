"""A2A AgentExecutor: turns an A2A message into a critique task.

Input (in the A2A message):
- a DataPart ``{"summary": ..., "source": ..., "question": ..., "guidelines": ...}``
  (used by programs, e.g. the Wiki Report workflow), or
- plain text containing the source and the summary (used from chats).

Output: a completed task with one artifact ``critique`` that holds a DataPart
(the structured critique) and a TextPart (the same as markdown).
"""

from __future__ import annotations

import logging

from a2a.server.agent_execution import AgentExecutor, RequestContext
from a2a.server.events import EventQueue
from a2a.server.tasks import TaskUpdater
from a2a.types import DataPart, Part, TextPart, UnsupportedOperationError
from a2a.utils import get_data_parts, get_text_parts, new_task
from a2a.utils.errors import ServerError
from pydantic import ValidationError

from .critic import CritiqueRequest, critique_summary, critique_to_markdown

logger = logging.getLogger(__name__)

# Shorter text inputs (e.g. a greeting) are answered with HELP_TEXT, without a model call.
MIN_WORDS = 15

HELP_TEXT = """\
Hi! 🧐 I'm the **Summary Critic**, an external agent connected via the A2A protocol.

Send me a summary together with the text it summarizes, for example:

> **Source:** <original text>
>
> **Summary:** <summary to evaluate>

I score **faithfulness, coverage, conciseness and clarity** (1–5), list concrete issues
with quotes and suggest improvements. My verdict is *approve* or *revise*."""


def parse_request(parts: list[Part]) -> CritiqueRequest:
    """Build the critique request from the message parts."""
    for data in get_data_parts(parts):
        if isinstance(data, dict) and data.get("summary"):
            return CritiqueRequest.model_validate(data)
    text = "\n\n".join(t for t in get_text_parts(parts) if t.strip()).strip()
    if not text:
        raise ValueError(
            "Send the summary to evaluate, ideally together with its source text "
            "(as text, or as a data part with 'summary' and 'source')."
        )
    return CritiqueRequest(summary=text)


class SummaryCriticExecutor(AgentExecutor):
    async def execute(self, context: RequestContext, event_queue: EventQueue) -> None:
        task = context.current_task
        if task is None:
            task = new_task(context.message)
            await event_queue.enqueue_event(task)
        updater = TaskUpdater(event_queue, task.id, task.context_id)

        def agent_text(text: str):
            return updater.new_agent_message([Part(root=TextPart(text=text))])

        try:
            request = parse_request(context.message.parts if context.message else [])
        except (ValueError, ValidationError) as exc:
            await updater.failed(agent_text(f"Invalid request: {exc}"))
            return

        if request.source is None and len(request.summary.split()) < MIN_WORDS:
            await updater.add_artifact([Part(root=TextPart(text=HELP_TEXT))], name="help")
            await updater.complete()
            return

        await updater.start_work(agent_text("Evaluating the summary …"))
        try:
            critique = await critique_summary(request)
        except Exception as exc:  # model or network error → failed task, not a 500
            logger.exception("Critique failed")
            await updater.failed(agent_text(f"The critique failed: {exc}"))
            return

        logger.info(
            "Critique done: verdict=%s overall=%s source=%s",
            critique.verdict,
            critique.overall_score,
            critique.source_available,
        )
        await updater.add_artifact(
            [
                Part(root=DataPart(data=critique.model_dump(mode="json"))),
                Part(root=TextPart(text=critique_to_markdown(critique))),
            ],
            name="critique",
        )
        await updater.complete()

    async def cancel(self, context: RequestContext, event_queue: EventQueue) -> None:
        raise ServerError(error=UnsupportedOperationError())
