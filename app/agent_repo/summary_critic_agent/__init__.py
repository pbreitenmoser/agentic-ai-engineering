"""Summary Critic: external A2A agent (served by a2a_servers/summary_critic)."""

from app.agent_repo.summary_critic_agent.agent import summary_critic_agent
from app.agent_repo.summary_critic_agent.client import (
    SummaryCriticError,
    critic_is_configured,
    request_critique,
)

__all__ = ["SummaryCriticError", "critic_is_configured", "request_critique", "summary_critic_agent"]
