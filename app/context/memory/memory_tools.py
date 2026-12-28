"""Memory tools for agents: memorize the session, load memories into the chat.

* ``preload_memory``   (ADK built-in) – adds memories matching the user's message to
                       every LLM request; runs automatically, the model never calls it.
* ``load_memory``      (ADK built-in) – the model searches the memory with its own query.
* ``memorize_session`` (custom) – ADK has no built-in tool for saving a session.
"""

import structlog
from google.adk.events import Event
from google.adk.tools import ToolContext, load_memory, preload_memory
from google.genai import types

from app.context.memory.memory_bank_handler import memory_bank_handler

logger = structlog.get_logger(__name__)


def conversation_events(events: list[Event], agent_name: str) -> list[Event]:
    """Return only what the user and the agent *agent_name* said to each other.

    A workflow session also contains the work of its inner agents: structured results,
    tool calls and results, and the same summary in several languages. That is not part
    of the conversation and would only add noise to the memories.
    """
    result = []
    for event in events:
        if event.partial or event.author not in ("user", agent_name):
            continue
        texts = [
            types.Part(text=part.text)
            for part in (event.content.parts if event.content else None) or []
            if part.text and not part.thought
        ]
        if texts:
            role = "user" if event.author == "user" else "model"
            content = types.Content(role=role, parts=texts)
            result.append(event.model_copy(update={"content": content}))
    return result


async def memorize_session(tool_context: ToolContext) -> dict:
    """Save the current chat session to the long-term memory of the user.

    Call this only if the user asks to remember or memorize something, or to save the
    conversation. It does not save documents. The session includes the user's current message.

    Returns:
        A dict with "status" ("saved", "empty" or "error") and a "message".
    """
    session = tool_context.session
    events = conversation_events(session.events, session.app_name.removesuffix("_app"))
    if not events:
        return {"status": "empty", "message": "The session has no messages to memorize."}
    try:
        # wait_for_completion: report success only after the memories are really stored.
        await tool_context.add_events_to_memory(
            events=events, custom_metadata={"wait_for_completion": True}
        )
    except Exception as exc:
        logger.warning("Memorizing the session failed", session_id=session.id, exc_info=True)
        return {"status": "error", "message": f"The session could not be memorized: {exc}"}
    logger.info("Session memorized", session_id=session.id, event_count=len(events))
    return {"status": "saved", "message": "The session was saved to the long-term memory."}


# Empty if Memory Bank is unavailable (e.g. GOOGLE_GENAI_USE_ENTERPRISE=FALSE), so agents
# still work without memory: `tools=[my_tool, *MEMORY_TOOLS]`.
MEMORY_TOOLS: list = (
    [preload_memory, load_memory, memorize_session] if memory_bank_handler.service else []
)
