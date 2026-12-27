"""Document Q&A agent – answers questions from the user's document collection (RAG).

Used on its own in the chat and as a member of the Wiki Report team.
"""

from google.adk.agents import LlmAgent

from app import config
from app.agent_repo.document_qa_agent.prompt import (
    DOCUMENT_QA_AGENT_INSTRUCTION,
    NO_RELEVANT_DOCUMENTS,
)
from app.context.rag.rag_tools import search_documents

__all__ = ["NO_RELEVANT_DOCUMENTS", "document_qa_agent", "research_prompt"]


def research_prompt(topic: str, question: str) -> str:
    """Ask for material on *topic*; the answer may be ``NO_RELEVANT_DOCUMENTS``."""
    return f'RESEARCH TASK\nTopic of the report: {topic}\nQuestion of the reader: "{question}"'


document_qa_agent = LlmAgent(
    name="document_qa_agent",
    model=config.DEFAULT_LLM_MODEL,
    description="Answers questions from the user's own documents and cites the sources.",
    instruction=DOCUMENT_QA_AGENT_INSTRUCTION,
    tools=[search_documents],
)
