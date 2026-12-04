"""Translator agents – one specialised LlmAgent per target language."""

from google.adk.agents import LlmAgent

from app import config
from app.agent_repo.translator_agent.prompt import TRANSLATOR_AGENT_INSTRUCTION

# code -> (English name, native name, flag) – used for agent names, UI labels and the PDF.
LANGUAGES: dict[str, tuple[str, str, str]] = {
    "de": ("German", "Deutsch", "🇩🇪"),
    "fr": ("French", "Français", "🇫🇷"),
    "it": ("Italian", "Italiano", "🇮🇹"),
}


def create_translator_agent(language_code: str) -> LlmAgent:
    """Create a translator agent for *language_code* (a key of ``LANGUAGES``)."""
    english_name, native_name, _flag = LANGUAGES[language_code]
    return LlmAgent(
        name=f"translator_agent_{language_code}",
        model=config.DEFAULT_LLM_MODEL,
        description=f"Translates texts into {english_name} ({native_name}).",
        instruction=TRANSLATOR_AGENT_INSTRUCTION.format(
            language=english_name, native_language=native_name
        ),
    )


translator_agents: dict[str, LlmAgent] = {
    code: create_translator_agent(code) for code in LANGUAGES
}
