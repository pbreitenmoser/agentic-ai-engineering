"""Wikipedia agent – finds the Wikipedia article that best matches a user's question."""

from google.adk.agents import LlmAgent
from pydantic import BaseModel, Field

from app import config
from app.agent_repo.wikipedia_agent.prompt import WIKIPEDIA_AGENT_INSTRUCTION
from app.agent_repo.wikipedia_agent.tools import search_wikipedia


class WikiPageSelection(BaseModel):
    """Structured result of the Wikipedia agent (its node output in a workflow)."""

    is_topic_request: bool = Field(
        description="False if the message is a greeting/small talk without a topic."
    )
    found: bool = Field(description="True if a fitting Wikipedia article was found.")
    title: str | None = Field(None, description="Exact article title as returned by search.")
    language: str = Field("en", description="Wikipedia language edition, e.g. 'en'.")
    url: str | None = Field(None, description="Article URL as returned by search.")
    reason: str = Field(description="One sentence: why this article (or why none) fits.")


wikipedia_agent = LlmAgent(
    name="wikipedia_agent",
    model=config.DEFAULT_LLM_MODEL,
    description="Finds the Wikipedia article that best matches a question or topic.",
    instruction=WIKIPEDIA_AGENT_INSTRUCTION,
    tools=[search_wikipedia],
    output_schema=WikiPageSelection,
)
