"""Evaluates the two critical steps of the Wiki Report team with ADK (see README.md here).

Calls Gemini, so it needs a configured .env and costs a little.
"""

import functools
import json
from pathlib import Path

import pytest
from google.adk.evaluation.agent_evaluator import AgentEvaluator

from app.agent_repo.summarizer_agent import summarizer_agent
from app.agent_repo.wikipedia_agent import wikipedia_agent
from app.agent_repo.wikipedia_agent.tools import search_wikipedia

HERE = Path(__file__).parent
RECORDED = json.loads((HERE / "article_selection/search_results.json").read_text("utf-8"))


@functools.wraps(search_wikipedia)  # same name, parameters and description for the model
async def recorded_search(query: str, language: str = "en") -> dict:
    """Return recorded results: Wikipedia's rate limit would make the evaluation unreliable."""
    results = next((r for keyword, r in RECORDED.items() if keyword in query.lower()), [])
    return {"language": language, "results": results}


@pytest.mark.asyncio
async def test_article_selection():
    tools = [recorded_search if t is search_wikipedia else t for t in wikipedia_agent.tools]
    assert recorded_search in tools
    agent = wikipedia_agent.clone(update={"tools": tools})
    # Each case runs twice, because the answers of a model vary.
    await AgentEvaluator.evaluate(agent, str(HERE / "article_selection"), num_runs=2)


@pytest.mark.asyncio
async def test_summary():
    await AgentEvaluator.evaluate(summarizer_agent, str(HERE / "summary"), num_runs=2)
