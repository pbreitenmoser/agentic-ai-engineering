"""ADK proxy for the external Summary Critic A2A agent.

``RemoteA2aAgent`` fetches the agent card and forwards the chat message over
A2A, so the critic can be used from the chat UI like a local agent. The Wiki
Report workflow uses the lower-level client in ``client.py`` instead, to send
source and summary as structured data.
"""

from __future__ import annotations

import httpx
from a2a.client import ClientConfig, ClientFactory
from a2a.utils.constants import AGENT_CARD_WELL_KNOWN_PATH
from google.adk.agents.remote_a2a_agent import RemoteA2aAgent

from app import config
from app.agent_repo.summary_critic_agent.client import TIMEOUT, auth_headers, critic_is_configured


def create_summary_critic_agent() -> RemoteA2aAgent | None:
    """Return the remote critic agent, or None if SUMMARY_CRITIC_A2A_URL is not set."""
    if not critic_is_configured():
        return None
    http = httpx.AsyncClient(timeout=TIMEOUT, headers=auth_headers())
    return RemoteA2aAgent(
        name="summary_critic_agent",
        description="External A2A agent that evaluates a summary against its source text.",
        agent_card=f"{config.SUMMARY_CRITIC_A2A_URL}{AGENT_CARD_WELL_KNOWN_PATH}",
        a2a_client_factory=ClientFactory(ClientConfig(httpx_client=http, streaming=False)),
        timeout=TIMEOUT.read or 180.0,
    )


summary_critic_agent = create_summary_critic_agent()
