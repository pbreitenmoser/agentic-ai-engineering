"""Wiki Report agent team – an ADK 2.x *dynamic workflow*.

    user question
         │
    wiki_report_orchestrator  (dynamic parent node: decides at runtime what to run)
         ├─ 1. wikipedia_agent            find the best article   (new LlmAgent + tool)
         │      ├─ memory tools: load memories / memorize the session (Memory Bank)
         │      ├─ artifact tools: list / save / load documents (Cloud Storage)
         │      ├─ question about the user's documents → document_qa_agent answers, stop
         │      └─ no topic / no article → answer directly and stop
         ├─ 2. fetch_wikipedia_article    article plain text      (function node)
         ├─ 3. document_qa_agent          facts from the user's own documents (reused agent, RAG)
         ├─ 4. summarizer_agent           summary (+ MeteoSwiss weather for Swiss places)
         │                                                         (reused agent)
         ├─ 5. summary_critic_agent       quality check over A2A   (external agent)
         │      └─ verdict "revise" → summarizer revises once → checked again
         ├─ 6. translator_agent_de/fr/it  translations, in parallel (new LlmAgents)
         └─ 7. create_pdf_report          PDF → session artifact   (function node)
                                          (+ saved file, if the user asked to save it)

Step 3 only runs if the user imported documents ("RAG Docs" panel, app/context/rag).
Step 5 only runs if SUMMARY_CRITIC_A2A_URL points to the Summary Critic
(a2a_servers/summary_critic), which runs as a separate service.

Every ``ctx.run_node()`` call is a checkpointed child node, so its events (tool
calls, outputs) appear in the session with their own author and node path.

Session state (app/context/state): the orchestrator tracks its steps in
``task_progress`` (finished runs in ``task_history``) and accumulates the final
summary of every report in ``summaries``.

Long-term memory (app/context/memory) and saved documents (app/context/artifacts): the
wikipedia_agent is the only agent with these tools. It answers requests about them
(``storage_reply``) and passes remembered preferences on to the summarizer
(``user_context``). ``save_report`` asks for the new PDF to be saved once it exists.
"""

import asyncio
import itertools
import re
from typing import Any

import structlog
from google.adk import Context, Event, Workflow
from google.adk.workflow import node
from google.genai import types

from app.agent_repo.document_qa_agent import (
    NO_RELEVANT_DOCUMENTS,
    document_qa_agent,
    research_prompt,
)
from app.agent_repo.summarizer_agent import summarizer_agent
from app.agent_repo.summary_critic_agent import (
    SummaryCriticError,
    critic_is_configured,
    request_critique,
)
from app.agent_repo.translator_agent import LANGUAGES, translator_agents
from app.agent_repo.wiki_report_team.pdf_report import build_report_pdf
from app.agent_repo.wikipedia_agent import wikipedia_agent
from app.agent_repo.wikipedia_agent.tools import fetch_wikipedia_article as _fetch_article
from app.context.artifacts.artifact_storage_service import (
    SAVED_PREFIX,
    download_url,
    strip_accents,
)
from app.context.memory.memory_tools import MEMORY_TOOLS
from app.context.rag.rag_engine_handler import rag_engine_handler
from app.context.state import (
    STEP_DONE,
    STEP_IN_PROGRESS,
    STEP_SKIPPED,
    add_summary,
    finish_task,
    start_task,
    update_step,
)
from app.telemetry import record_critique, record_wiki_report

logger = structlog.get_logger(__name__)

WORKFLOW_NAME = "wiki_report_agent"  # = registry id (artifact download uses it)

# Steps tracked in the session state key ``task_progress``.
TASK_STEPS = [
    "find_article", "fetch_article", "search_documents", "summarize", "review", "translate",
    "create_pdf",
]

# How often the summarizer may revise its summary after a "revise" verdict.
MAX_REVISIONS = 1

# Tells the critic which content is expected although it is not in the article.
CRITIC_GUIDELINES = (
    "The summary is written for the reader's question and will be translated into German, "
    "French and Italian. It may end with a 'Current weather' section: live data from the "
    "MeteoSwiss weather tool for Swiss places in the article. That data is expected and "
    "not part of the source text, so do not treat it as a faithfulness issue. A section "
    "'From your documents' is also expected; its facts are at the end of the source text."
)

INTRO_MESSAGE = (
    "Hi! 📚 I'm the **Wiki Report** agent team. Ask me about any topic, e.g. "
    "*\"Why is the sky blue?\"* or *\"Tell me about the Matterhorn\"*. I'll find the "
    "matching Wikipedia article, summarize it, translate the summary into "
    "🇩🇪 German, 🇫🇷 French and 🇮🇹 Italian and give you everything as a PDF. "
    "Say *\"Save this report\"* to keep it and *\"Load my Matterhorn report\"* to get it back."
)
MEMORY_HINT = (
    "\n\n🧠 Say *\"Remember this session\"* to save our chat, and ask *\"What do you "
    "remember?\"* in a later session."
)


def _text_of(node_input: Any) -> str:
    if isinstance(node_input, types.Content):
        return "".join(p.text or "" for p in node_input.parts or []).strip()
    return str(node_input or "").strip()


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", strip_accents(text).lower()).strip("_")[:60] or "report"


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
    part = types.Part(inline_data=types.Blob(mime_type="application/pdf", data=pdf_bytes))
    version = await ctx.save_artifact(filename, part)
    result = {"filename": filename, "version": version, "size_bytes": len(pdf_bytes)}
    if node_input["save"]:
        try:
            await ctx.save_artifact(SAVED_PREFIX + filename, part)
            result["saved"] = True
        except Exception as exc:  # the report itself exists, so do not fail the workflow
            logger.warning("Saving the report failed", filename=filename, exc_info=True)
            result |= {"saved": False, "save_error": str(exc)}
    return result


@node(name="summary_critic_agent")
async def critique_summary(ctx: Context, node_input: dict):
    """Ask the external Summary Critic (A2A) to evaluate the summary.

    Yields the critique as a chat message (shown as a collapsible step) and as the
    node output. If the critic is unreachable, the workflow goes on without it.
    """
    # Function nodes inherit the workflow as event author; author the critique as the
    # critic, so the chat UI shows it as the step of a team member.
    ctx.event_author = critique_summary.name
    try:
        critique = await request_critique(
            node_input["summary"],
            source=node_input["source"],
            question=node_input["question"],
            guidelines=CRITIC_GUIDELINES,
        )
    except SummaryCriticError as exc:
        record_critique("unavailable")
        yield Event(
            message=f"⚠️ The Summary Critic is not reachable ({exc}). Continuing without review.",
            output={"verdict": "unavailable", "error": str(exc)},
        )
        return
    record_critique(critique.get("verdict", "unknown"), critique.get("overall_score"))
    yield Event(message=critique.pop("markdown"), output=critique)


def _user_context_block(user_context: str | None) -> str:
    """Prompt section with remembered facts about the user (empty if there are none)."""
    if not user_context:
        return ""
    return (
        "Remembered from earlier sessions with this user. Preferences about length, format "
        "or focus take precedence over your default summary format and over the request for "
        "a complete overview. Take all facts from the sources below, and do not mention these "
        f"notes in the summary:\n{user_context}\n\n"
    )


def _documents_block(findings: str) -> str:
    """Prompt section with facts from the user's documents (empty if there are none)."""
    if not findings:
        return ""
    return (
        "\n\n[Findings from the reader's own documents, collected by the Document Q&A agent. "
        "Put them in a separate section 'From your documents' after the summary of the article "
        "and keep the cited sources. If they contradict the article, point it out.]\n"
        f"{findings}"
    )


def _revision_prompt(
    question: str, summary: str, critique: dict, article_block: str, user_context: str = ""
) -> str:
    feedback = [
        f"- [{issue['severity']}] {issue['criterion']}: {issue['description']}"
        + (f' (affected passage: "{issue["quote"]}")' if issue.get("quote") else "")
        for issue in critique.get("issues", [])
    ] + [f"- Suggestion: {s}" for s in critique.get("suggestions", [])]
    return (
        f'The user asked: "{question}"\n\n'
        "An editor reviewed your summary of the Wikipedia article below. Revise the summary: "
        "fix every issue, apply the suggestions and keep everything that was correct. Write "
        "the summary in English and start directly with the summary itself (no introductory "
        "sentence and no remarks about the revision), because it is translated and put into "
        "a PDF as-is.\n\n"
        "Editor feedback:\n" + "\n".join(feedback) + "\n\n"
        f"{user_context}"
        f"Your previous summary:\n{summary}\n\n"
        f"{article_block}"
    )


# ── Orchestrator (dynamic parent node) ────────────────────────────────────


@node(name="wiki_report_orchestrator", rerun_on_resume=True)
async def wiki_report_orchestrator(ctx: Context, node_input: Any):
    question = _text_of(node_input)

    # 1. Find the matching Wikipedia article. The progress message comes only after
    # the researcher has decided: a greeting (e.g. the UI's automatic "please introduce
    # yourself" on an agent switch) gets the intro without any "Step 1" message.
    selection: dict = await ctx.run_node(wikipedia_agent, question)

    if selection.get("is_document_question"):
        answer = await ctx.run_node(document_qa_agent, question)
        yield Event(message=str(answer), output={"status": "documents"})
        return

    # The flag decides, because the model sometimes fills storage_reply for a greeting, too.
    storage_reply = selection.get("storage_reply") if selection.get("is_storage_request") else None

    if not selection.get("is_topic_request"):
        if storage_reply:
            yield Event(message=storage_reply, output={"status": "storage"})
        else:
            intro = INTRO_MESSAGE + (MEMORY_HINT if MEMORY_TOOLS else "")
            yield Event(message=intro, output={"status": "intro"})
        return
    if storage_reply:
        yield Event(message=storage_reply)

    # Small talk does not start a task; every topic request is tracked in the state.
    start_task(ctx.state, "wiki_report", TASK_STEPS, task_input=question)
    if not selection.get("found") or not selection.get("title"):
        update_step(ctx.state, "find_article", "failed", selection.get("reason", ""))
        finish_task(ctx.state, "stopped", "No fitting Wikipedia article found.")
        record_wiki_report("not_found")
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
        update_step(ctx.state, "find_article", STEP_DONE, selection["title"])
        update_step(ctx.state, "fetch_article", "failed", "Article could not be loaded.")
        finish_task(ctx.state, "failed", "The article could not be loaded from Wikipedia.")
        record_wiki_report("fetch_failed")
        yield Event(
            message=f"😕 The article **{selection['title']}** could not be loaded from Wikipedia.",
            output={"status": "fetch_failed"},
        )
        return

    review = critic_is_configured()
    search_docs = await rag_engine_handler.has_documents()
    total = 4 + review + search_docs
    numbers = itertools.count(1)

    def step() -> str:
        return f"**Step {next(numbers)}/{total}**"

    update_step(ctx.state, "find_article", STEP_DONE, f"{article['title']} ({article['url']})")
    update_step(
        ctx.state, "fetch_article", STEP_DONE,
        f"{len(article['text'])} characters" + (" (truncated)" if article["truncated"] else ""),
    )
    yield Event(
        message=f"🔎 {step()} – Found the Wikipedia article "
        f"[{article['title']}]({article['url']})."
    )

    # 2. Search the user's own documents (reused Document Q&A agent)
    findings = ""
    if search_docs:
        update_step(ctx.state, "search_documents", STEP_IN_PROGRESS)
        yield Event(message=f"🗂️ {step()} – Searching your documents …")
        findings = str(
            await ctx.run_node(document_qa_agent, research_prompt(article["title"], question))
        ).strip()
        if NO_RELEVANT_DOCUMENTS in findings:
            findings = ""
        update_step(
            ctx.state, "search_documents", STEP_DONE,
            f"{len(findings)} characters" if findings else "Nothing relevant found.",
        )
    else:
        update_step(ctx.state, "search_documents", STEP_SKIPPED, "No documents imported.")

    # 3. Summarize (reused summarizer agent – incl. MeteoSwiss weather for Swiss places)
    update_step(ctx.state, "summarize", STEP_IN_PROGRESS)
    yield Event(message=f"📖 {step()} – Summarizing the article …")
    truncation_note = " (article truncated to its first part)" if article["truncated"] else ""
    article_block = (
        f"[File: Wikipedia – {article['title']} ({article['url']}){truncation_note}]\n"
        f"{article['text']}{_documents_block(findings)}"
    )
    user_context = _user_context_block(selection.get("user_context"))
    summary: str = await ctx.run_node(
        summarizer_agent,
        f'The user asked: "{question}"\n\n'
        "Summarize the following Wikipedia article for this user: give a complete overview "
        "and make sure the summary answers the question. Write the summary in English and "
        "start directly with the summary itself (no introductory sentence such as "
        "'Here is a summary'), because it is translated and put into a PDF as-is.\n\n"
        f"{user_context}{article_block}",
    )

    # 4. Quality check by the external Summary Critic (A2A), with up to MAX_REVISIONS revisions
    critique: dict = {}
    revisions = 0
    update_step(ctx.state, "summarize", STEP_DONE, f"{len(summary)} characters")
    if review:
        update_step(ctx.state, "review", STEP_IN_PROGRESS)
        yield Event(message=f"🧐 {step()} – The Summary Critic (A2A) reviews the summary …")
        review_input = {"source": article["text"] + _documents_block(findings), "question": question}
        critique = await ctx.run_node(critique_summary, {**review_input, "summary": summary})
        for revision in range(1, MAX_REVISIONS + 1):
            if critique.get("verdict") != "revise":
                break
            revisions = revision
            update_step(ctx.state, "review", STEP_IN_PROGRESS, f"revision {revision}")
            yield Event(message=f"✏️ Revising the summary based on the critique (revision {revision}) …")
            summary = await ctx.run_node(
                summarizer_agent,
                _revision_prompt(question, summary, critique, article_block, user_context),
            )
            critique = await ctx.run_node(critique_summary, {**review_input, "summary": summary})
        update_step(
            ctx.state, "review", STEP_DONE,
            f"verdict: {critique.get('verdict')}"
            + (f", score {critique['overall_score']}/5" if critique.get("overall_score") else "")
            + f", {revisions} revision(s)",
        )
    else:
        update_step(ctx.state, "review", STEP_SKIPPED, "Summary Critic not configured.")

    # The final (possibly revised) summary is accumulated in the session state.
    add_summary(
        ctx.state, summary,
        source=f"Wikipedia – {article['title']} ({article['url']})",
        agent="summarizer_agent", question=question,
        critic_verdict=critique.get("verdict"), revisions=revisions,
    )

    # 5. Translate – the three translator agents run in parallel
    update_step(ctx.state, "translate", STEP_IN_PROGRESS)
    yield Event(
        message=f"🌍 {step()} – Translating into "
        + ", ".join(f"{flag} {native}" for _, native, flag in LANGUAGES.values())
        + " (in parallel) …"
    )
    results = await asyncio.gather(
        *(ctx.run_node(agent, summary, use_sub_branch=True) for agent in translator_agents.values())
    )
    translations = dict(zip(translator_agents.keys(), (str(r) for r in results)))
    update_step(ctx.state, "translate", STEP_DONE, ", ".join(translations))
    update_step(ctx.state, "create_pdf", STEP_IN_PROGRESS)

    # 6. Build the PDF and hand it back
    yield Event(message=f"📄 {step()} – Creating the PDF …")
    pdf: dict = await ctx.run_node(
        create_pdf_report,
        {
            "title": article["title"],
            "url": article["url"],
            "question": question,
            "translations": translations,
            "save": bool(selection.get("save_report")),
        },
    )
    if pdf.get("saved"):
        storage_note = "💾 The PDF is **saved**: you can load it in later sessions."
    elif "saved" in pdf:
        storage_note = f"⚠️ The PDF could not be saved permanently ({pdf['save_error']})."
    else:
        storage_note = (
            "💾 To keep it for later sessions, say *\"Save this report\"* or click 💾 in the "
            "**Artifacts** panel."
        )
    languages = " · ".join(f"{flag} {native}" for _, native, flag in LANGUAGES.values())
    update_step(ctx.state, "create_pdf", STEP_DONE, pdf["filename"])
    finish_task(ctx.state, "completed", f"PDF {pdf['filename']}")
    record_wiki_report("ok", revisions=revisions)
    quality = (
        f"**Quality check:** {'✅ approved' if critique['verdict'] == 'approve' else '⚠️ not approved'}"
        f" by the Summary Critic ({critique['overall_score']}/5)  \n"
        if critique.get("verdict") in ("approve", "revise")
        else ""
    )
    yield Event(
        message=(
            f"### ✅ Your Wikipedia report is ready\n\n"
            f"**Topic:** [{article['title']}]({article['url']})  \n"
            f"{quality}"
            + ("**Your documents:** 🗂️ relevant facts included  \n" if findings else "")
            + f"**Languages:** {languages}\n\n"
            f"**[⬇️ Download PDF – {pdf['filename']}]({download_url(WORKFLOW_NAME, pdf['filename'])})**\n\n"
            f"{storage_note}\n\n"
            "The PDF is also listed in the **Artifacts** panel. Expand the steps above to see "
            "what each agent of the team produced."
        ),
        output={
            "status": "ok",
            **pdf,
            "title": article["title"],
            "url": article["url"],
            "critique": {k: critique.get(k) for k in ("verdict", "overall_score")}
            if critique
            else None,
        },
    )


wiki_report_workflow = Workflow(
    name=WORKFLOW_NAME,
    description=(
        "Agent team: finds a Wikipedia article for a question, adds facts from the user's own "
        "documents, summarizes it, translates "
        "the summary into German, French and Italian and returns a PDF."
    ),
    edges=[("START", wiki_report_orchestrator)],
)
