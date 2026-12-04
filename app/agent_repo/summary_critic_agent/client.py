"""A2A client for the external Summary Critic agent (a2a_servers/summary_critic).

Used by the Wiki Report workflow: sends source + summary as a structured
DataPart and returns the structured critique (dict) from the task artifact.
"""

from __future__ import annotations

import uuid
from typing import Any

import httpx
from a2a.client import A2ACardResolver, ClientConfig, ClientFactory
from a2a.client.errors import A2AClientError, A2AClientHTTPError
from a2a.types import DataPart, Message, Part, Role, Task, TaskState, TextPart

from app import config

TIMEOUT = httpx.Timeout(180.0, connect=10.0)


class SummaryCriticError(RuntimeError):
    pass


def critic_is_configured() -> bool:
    return bool(config.SUMMARY_CRITIC_A2A_URL)


def auth_headers() -> dict[str, str]:
    key = config.SUMMARY_CRITIC_A2A_API_KEY
    return {"Authorization": f"Bearer {key}"} if key else {}


def _parts_of(task: Task) -> list[Part]:
    return [part for artifact in task.artifacts or [] for part in artifact.parts]


def _status_text(task: Task) -> str:
    message = task.status.message
    texts = [p.root.text for p in (message.parts if message else []) if isinstance(p.root, TextPart)]
    return " ".join(texts) or task.status.state.value


async def request_critique(
    summary: str,
    *,
    source: str | None = None,
    question: str | None = None,
    guidelines: str | None = None,
) -> dict[str, Any]:
    """Ask the remote critic for a critique. Returns the critique dict plus ``markdown``."""
    if not critic_is_configured():
        raise SummaryCriticError("SUMMARY_CRITIC_A2A_URL is not set.")

    payload = {"summary": summary, "source": source, "question": question, "guidelines": guidelines}
    message = Message(
        role=Role.user,
        message_id=uuid.uuid4().hex,
        parts=[Part(root=DataPart(data={k: v for k, v in payload.items() if v}))],
    )

    task: Task | None = None
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT, headers=auth_headers()) as http:
            card = await A2ACardResolver(http, config.SUMMARY_CRITIC_A2A_URL).get_agent_card()
            client = ClientFactory(ClientConfig(httpx_client=http, streaming=False)).create(card)
            async for event in client.send_message(message):
                if isinstance(event, Message):  # the critic always answers with a task
                    raise SummaryCriticError("Unexpected message response from the critic.")
                task = event[0]
    except A2AClientHTTPError as exc:
        if exc.status_code in (401, 403):
            detail = " – check SUMMARY_CRITIC_A2A_API_KEY"
        else:  # the SDK reports network errors as 503 too
            detail = f": {exc.message.split(chr(10))[0][:200]}"
        raise SummaryCriticError(f"HTTP {exc.status_code}{detail}") from exc
    except (A2AClientError, httpx.HTTPError) as exc:
        raise SummaryCriticError(str(exc) or type(exc).__name__) from exc

    if task is None:
        raise SummaryCriticError("No response from the critic.")
    if task.status.state != TaskState.completed:
        raise SummaryCriticError(f"Critique task {task.status.state.value}: {_status_text(task)}")

    critique: dict[str, Any] | None = None
    markdown = ""
    for part in _parts_of(task):
        if isinstance(part.root, DataPart):
            critique = dict(part.root.data)
        elif isinstance(part.root, TextPart):
            markdown = part.root.text
    if critique is None:
        raise SummaryCriticError("The critique task returned no data.")
    return {**critique, "markdown": markdown}
