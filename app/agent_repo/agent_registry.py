"""Agent registry – maps agent_id to agents (LlmAgent or Workflow) and display metadata.

To add a new agent:
  1. Create a new sub-package under agent_repo/
  2. Import the agent here
  3. Add an entry to AGENT_REGISTRY
"""

from google.adk.workflow import BaseNode

from app import config
from app.agent_repo.document_qa_agent import document_qa_agent
from app.agent_repo.greeting_agent import greeting_agent
from app.agent_repo.summarizer_agent import summarizer_agent
from app.agent_repo.summary_critic_agent import summary_critic_agent
from app.agent_repo.translator_agent import LANGUAGES
from app.agent_repo.wiki_report_team import wiki_report_workflow
from app.context.memory.memory_tools import MEMORY_TOOLS


AGENT_REGISTRY: dict[str, dict] = {
    "greeting_agent": {
        "agent": greeting_agent,
        "label": "Welcome",
        "description": "Welcomes students and helps them get started.",
        "icon": "👋",
    },
    "summarizer_agent": {
        "agent": summarizer_agent,
        "label": "Summarizer",
        "description": "Summarizes texts and uploaded documents.",
        "icon": "📝",
        "has_upload": True,
        "has_artifacts": True,
    },
    # RAG: answers from the documents imported in the "RAG Docs" panel
    "document_qa_agent": {
        "agent": document_qa_agent,
        "label": "Document Q&A",
        "description": "Answers questions about your own documents, with sources.",
        "icon": "🗂️",
        "has_rag": config.USE_ENTERPRISE,
    },
    # Agent team (dynamic ADK workflow): Wikipedia -> summary -> 3 translations -> PDF
    "wiki_report_agent": {
        "agent": wiki_report_workflow,
        "label": "Wiki Report",
        "description": "Agent team: Wikipedia article + your documents → summary → DE/FR/IT translations → PDF.",
        "icon": "📚",
        "has_artifacts": True,
        "has_memory": bool(MEMORY_TOOLS),
        "has_rag": config.USE_ENTERPRISE,
        # Display names of the team's agents (event authors) for the chat UI.
        "members": {
            "wikipedia_agent": {"label": "Wikipedia Researcher", "icon": "🔎"},
            "document_qa_agent": {"label": "Document Q&A", "icon": "🗂️"},
            "summarizer_agent": {"label": "Summarizer", "icon": "📝"},
            "summary_critic_agent": {"label": "Summary Critic (A2A)", "icon": "🧐"},
            **{
                f"translator_agent_{code}": {"label": f"{english} Translator", "icon": flag}
                for code, (english, _native, flag) in LANGUAGES.items()
            },
        },
    },
}

# External A2A agent – only listed when SUMMARY_CRITIC_A2A_URL is configured.
if summary_critic_agent is not None:
    AGENT_REGISTRY["summary_critic_agent"] = {
        "agent": summary_critic_agent,
        "label": "Summary Critic",
        "description": "External A2A agent: evaluates a summary against its source text.",
        "icon": "🧐",
    }

# Optional capability flags forwarded to the UI (default: False).
_UI_FLAGS = ("has_upload", "has_artifacts", "has_memory", "has_rag")


def get_agent(agent_id: str) -> BaseNode:
    """Look up an agent (LlmAgent or Workflow) by ID. Raises KeyError if not found."""
    entry = AGENT_REGISTRY[agent_id]
    return entry["agent"]


def list_agents() -> list[dict]:
    """Return metadata for all registered agents (for the UI).

    The UI also understands the optional flags ``has_upload`` (shows the
    file upload button), ``has_artifacts``, ``has_memory`` and ``has_rag``
    (show the corresponding sidebar panel for that agent). ``members`` maps the
    names of an agent team's inner agents to display labels/icons.
    """
    return [
        {
            "id": agent_id,
            "label": meta["label"],
            "description": meta["description"],
            "icon": meta["icon"],
            **{flag: bool(meta.get(flag, False)) for flag in _UI_FLAGS},
            "members": meta.get("members", {}),
        }
        for agent_id, meta in AGENT_REGISTRY.items()
    ]
