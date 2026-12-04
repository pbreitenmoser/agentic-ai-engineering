"""Wiki Report agent team – an ADK 2.x *dynamic workflow*.

    user question
         │
    wiki_report_orchestrator  (dynamic parent node: decides at runtime what to run)
         ├─ 1. wikipedia_agent            find the best article   (new LlmAgent + tool)
         │      └─ no topic / no article → answer directly and stop
         ├─ 2. fetch_wikipedia_article    article plain text      (function node)
         ├─ 3. summarizer_agent           summary (+ MeteoSwiss weather for Swiss places)
         │                                                         (reused agent)
         ├─ 4. translator_agent_de/fr/it  translations, in parallel (new LlmAgents)
         └─ 5. create_pdf_report          PDF → session artifact   (function node)

Every ``ctx.run_node()`` call is a checkpointed child node, so its events (tool
calls, outputs) appear in the session with their own author and node path.
"""

import asyncio
import re
from typing import Any

from google.adk import Context, Event, Workflow
from google.adk.workflow import node
from google.genai import types

from app.agent_repo.summarizer_agent import summarizer_agent
from app.agent_repo.translator_agent import LANGUAGES, translator_agents
from app.agent_repo.wiki_report_team.pdf_report import build_report_pdf
from app.agent_repo.wikipedia_agent import wikipedia_agent
from app.agent_repo.wikipedia_agent.tools import fetch_wikipedia_article as _fetch_article

WORKFLOW_NAME = "wiki_report_agent"  # = registry id (artifact download uses it)

INTRO_MESSAGE = (
    "Hi! 📚 I'm the **Wiki Report** agent team. Ask me about any topic, e.g. "
    "*\"Why is the sky blue?\"* or *\"Tell me about the Matterhorn\"*. I'll find the "
    "matching Wikipedia article, summarize it, translate the summary into "
    "🇩🇪 German, 🇫🇷 French and 🇮🇹 Italian and give you everything as a PDF."
)


def _text_of(node_input: Any) -> str:
    if isinstance(node_input, types.Content):
        return "".join(p.text or "" for p in node_input.parts or []).strip()
    return str(node_input or "").strip()


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_")[:60] or "report"


# ── Function nodes ────────────────────────────────────────────────────────


@node(name="fetch_wikipedia_article")
async def fetch_wikipedia_article(node_input: dict) -> dict:
    """Fetch the plain text of the selected article."""
    return await _fetch_article(node_input["title"], node_input.get("language", "en"))


@node(name="create_pdf_report")
async def create_pdf_report(ctx: Context, node_input: dict) -> dict:
    """Render the translations into a PDF and store it as a session artifact."""
    sections = [
        (f"{LANGUAGES[code][1]} ({LANGUAGES[code][0]})", text)
        for code, text in node_input["translations"].items()
    ]
    pdf_bytes = build_report_pdf(
        article_title=node_input["title"],
        article_url=node_input["url"],
        question=node_input["question"],
        sections=sections,
    )
    filename = f"wiki_report_{_slug(node_input['title'])}.pdf"
    version = await ctx.save_artifact(
        filename,
        types.Part(inline_data=types.Blob(mime_type="application/pdf", data=pdf_bytes)),
    )
    return {"filename": filename, "version": version, "size_bytes": len(pdf_bytes)}


# ── Orchestrator (dynamic parent node) ────────────────────────────────────


@node(name="wiki_report_orchestrator", rerun_on_resume=True)
async def wiki_report_orchestrator(ctx: Context, node_input: Any):
    question = _text_of(node_input)

    # 1. Find the matching Wikipedia article
    yield Event(message="🔎 **Step 1/4** – Looking for a matching Wikipedia article …")
    selection: dict = await ctx.run_node(wikipedia_agent, question)

    if not selection.get("is_topic_request"):
        yield Event(message=INTRO_MESSAGE, output={"status": "intro"})
        return
    if not selection.get("found") or not selection.get("title"):
        yield Event(
            message=f"😕 I couldn't find a fitting Wikipedia article. {selection.get('reason', '')}"
            "\n\nPlease rephrase your question or name the topic more precisely.",
            output={"status": "not_found"},
        )
        return

    article: dict = await ctx.run_node(
        fetch_wikipedia_article,
        {"title": selection["title"], "language": selection.get("language", "en")},
    )
    if not article.get("text"):
        yield Event(
            message=f"😕 The article **{selection['title']}** could not be loaded from Wikipedia.",
            output={"status": "fetch_failed"},
        )
        return

    # 2. Summarize (reused summarizer agent – incl. MeteoSwiss weather for Swiss places)
    yield Event(
        message=f"📖 **Step 2/4** – Found [{article['title']}]({article['url']}). Summarizing …"
    )
    truncation_note = " (article truncated to its first part)" if article["truncated"] else ""
    summary: str = await ctx.run_node(
        summarizer_agent,
        f'The user asked: "{question}"\n\n'
        "Summarize the following Wikipedia article for this user: give a complete overview "
        "and make sure the summary answers the question. Write the summary in English and "
        "start directly with the summary itself (no introductory sentence such as "
        "'Here is a summary'), because it is translated and put into a PDF as-is.\n\n"
        f"[File: Wikipedia – {article['title']} ({article['url']}){truncation_note}]\n"
        f"{article['text']}",
    )

    # 3. Translate – the three translator agents run in parallel
    yield Event(
        message="🌍 **Step 3/4** – Translating into "
        + ", ".join(f"{flag} {native}" for _, native, flag in LANGUAGES.values())
        + " (in parallel) …"
    )
    results = await asyncio.gather(
        *(ctx.run_node(agent, summary, use_sub_branch=True) for agent in translator_agents.values())
    )
    translations = dict(zip(translator_agents.keys(), (str(r) for r in results)))

    # 4. Build the PDF and hand it back
    yield Event(message="📄 **Step 4/4** – Creating the PDF …")
    pdf: dict = await ctx.run_node(
        create_pdf_report,
        {
            "title": article["title"],
            "url": article["url"],
            "question": question,
            "translations": translations,
        },
    )
    download_url = (
        f"/api/v1/artifacts/download?agent_id={WORKFLOW_NAME}&filename={pdf['filename']}"
    )
    languages = " · ".join(f"{flag} {native}" for _, native, flag in LANGUAGES.values())
    yield Event(
        message=(
            f"### ✅ Your Wikipedia report is ready\n\n"
            f"**Topic:** [{article['title']}]({article['url']})  \n"
            f"**Languages:** {languages}\n\n"
            f"**[⬇️ Download PDF – {pdf['filename']}]({download_url})**\n\n"
            "The PDF is also listed in the **Artifacts** panel. Expand the steps above to see "
            "what each agent of the team produced."
        ),
        output={"status": "ok", **pdf, "title": article["title"], "url": article["url"]},
    )


wiki_report_workflow = Workflow(
    name=WORKFLOW_NAME,
    description=(
        "Agent team: finds a Wikipedia article for a question, summarizes it, translates "
        "the summary into German, French and Italian and returns a PDF."
    ),
    edges=[("START", wiki_report_orchestrator)],
)
