"""Wikipedia agent – finds the Wikipedia article that best matches a user's question."""

from google.adk.agents import LlmAgent
from pydantic import BaseModel, Field

from app import config
from app.agent_repo.wikipedia_agent.prompt import WIKIPEDIA_AGENT_INSTRUCTION
from app.agent_repo.wikipedia_agent.tools import search_wikipedia
from app.context.artifacts.artifact_tools import ARTIFACT_TOOLS
from app.context.memory.memory_tools import MEMORY_TOOLS


class WikiPageSelection(BaseModel):
    """Structured result of the Wikipedia agent (its node output in a workflow)."""

    is_topic_request: bool = Field(
        description="False for greetings, small talk and messages only about "
        "the memory or documents."
    )
    found: bool = Field(description="True if a fitting Wikipedia article was found.")
    title: str | None = Field(None, description="Exact article title as returned by search.")
    language: str = Field("en", description="Wikipedia language edition, e.g. 'en'.")
    url: str | None = Field(None, description="Article URL as returned by search.")
    reason: str = Field(description="One sentence: why this article (or why none) fits.")
    is_storage_request: bool = Field(
        False,
        description="True only if the user asks to remember, save, load, list or read "
        "something, or asks what is remembered or was discussed before. False for greetings and introductions.",
    )
    storage_reply: str | None = Field(
        None,
        description="Answer to the user if is_storage_request is true, otherwise null.",
    )
    is_document_question: bool = Field(
        False,
        description="True only if the user asks about the content of their document collection "
        "(RAG Docs) and does not want a report.",
    )
    save_report: bool = Field(
        False,
        description="True if the PDF of the report requested in this message should be saved.",
    )
    user_context: str | None = Field(
        None,
        description="Remembered facts or preferences relevant for this report, otherwise null.",
    )


wikipedia_agent = LlmAgent(
    name="wikipedia_agent",
    model=config.DEFAULT_LLM_MODEL,
    description="Finds the Wikipedia article that best matches a question or topic.",
    instruction=WIKIPEDIA_AGENT_INSTRUCTION,
    tools=[search_wikipedia, *MEMORY_TOOLS, *ARTIFACT_TOOLS],
    output_schema=WikiPageSelection,
)
