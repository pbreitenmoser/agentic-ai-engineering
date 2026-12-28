"""Critique logic: evaluates a summary (against its source text) with Gemini.

The model scores four criteria and lists issues, strengths and suggestions
(structured output). The overall score and the verdict are computed here in
code, so the same scores always lead to the same verdict.
"""

from __future__ import annotations

import os
from typing import Literal

from google import genai
from google.genai import types
from opentelemetry import trace
from pydantic import BaseModel, Field

MODEL = os.getenv("CRITIC_MODEL", "gemini-3.5-flash")

_tracer = trace.get_tracer("summary_critic")  # no-op unless telemetry.py enables tracing

CRITERIA: dict[str, tuple[str, str]] = {
    "faithfulness": (
        "Faithfulness",
        (
            "Every statement is supported by the source: no invented or distorted facts, "
            "numbers, names or dates."
        ),
    ),
    "coverage": (
        "Coverage",
        (
            "The key points of the source are included, and the reader's question (if given) "
            "is answered."
        ),
    ),
    "conciseness": (
        "Conciseness",
        "No padding, repetition or minor details that crowd out the important ones.",
    ),
    "clarity": (
        "Clarity",
        "Logical structure, readable sentences, correct grammar and consistent formatting.",
    ),
}
Criterion = Literal["faithfulness", "coverage", "conciseness", "clarity"]

# A summary is approved if no criterion scores below this value …
MIN_SCORE = 3
# … faithfulness reaches at least this value (when the source was available) …
MIN_FAITHFULNESS = 4
# … and the critic found no major issue.


class CritiqueRequest(BaseModel):
    """What the critic evaluates. Only ``summary`` is required."""

    summary: str
    source: str | None = None
    question: str | None = None
    guidelines: str | None = None


class CriterionScore(BaseModel):
    score: int = Field(description="Score from 1 (very poor) to 5 (excellent).")
    comment: str = Field(description="One or two sentences that justify the score.")


class Issue(BaseModel):
    severity: Literal["major", "minor"] = Field(
        description="major: wrong or misleading content, or a key point missing. "
        "minor: wording, style or small omissions."
    )
    criterion: Criterion
    description: str = Field(description="What is wrong and why.")
    quote: str | None = Field(
        default=None, description="The affected passage of the summary, quoted verbatim."
    )


class ModelCritique(BaseModel):
    """The structured answer the model must produce."""

    source_available: bool = Field(
        description="True if the source text was available to check the summary against."
    )
    faithfulness: CriterionScore
    coverage: CriterionScore
    conciseness: CriterionScore
    clarity: CriterionScore
    strengths: list[str] = Field(description="Up to 3 short points.")
    issues: list[Issue] = Field(description="Concrete problems, most severe first. May be empty.")
    suggestions: list[str] = Field(
        description="Up to 5 concrete, actionable instructions for a revised summary."
    )


class Critique(ModelCritique):
    """Model critique plus the overall score and verdict computed in code."""

    overall_score: float = Field(description="Mean of the four criterion scores (1–5).")
    verdict: Literal["approve", "revise"]
    model: str


SYSTEM_INSTRUCTION = f"""\
You are a meticulous, fair editor who evaluates summaries.

Score each criterion from 1 (very poor) to 5 (excellent):
{chr(10).join(f"- {key}: {desc}" for key, (_label, desc) in CRITERIA.items())}

Rules:
- Compare the summary with the source text claim by claim. Only report a
  faithfulness issue if the source contradicts the claim or does not contain it.
- If no source text is available, judge faithfulness only on internal consistency
  and plausibility, say so in the comment, and set source_available to false.
- Follow the additional guidelines if there are any: they describe content the
  summary is allowed or expected to contain.
- Be specific: quote the affected passage of the summary for every issue.
- Suggestions must be instructions a writer can act on directly.
- Write all comments in English, whatever the language of the summary.
"""


def _clamp(score: int) -> int:
    return max(1, min(5, int(score)))


def _build_prompt(request: CritiqueRequest) -> str:
    parts = []
    if request.question:
        parts.append(f"<reader_question>\n{request.question}\n</reader_question>")
    if request.guidelines:
        parts.append(f"<guidelines>\n{request.guidelines}\n</guidelines>")
    if request.source:
        parts.append(f"<source_text>\n{request.source}\n</source_text>")
        parts.append(f"<summary>\n{request.summary}\n</summary>")
        parts.append("Evaluate the summary against the source text.")
    else:
        # Free text from a chat: it usually contains the source and the summary.
        parts.append(f"<input>\n{request.summary}\n</input>")
        parts.append(
            "The input contains a summary to evaluate and usually also the source text it "
            "was made from (for example marked with 'Source:' and 'Summary:'). Identify "
            "both and evaluate the summary against the source. If the input contains only "
            "a summary, evaluate it without a source."
        )
    return "\n\n".join(parts)


_client: genai.Client | None = None


def _get_client() -> genai.Client:
    """Gemini client configured from the environment.

    GOOGLE_API_KEY (or GEMINI_API_KEY) → Gemini Developer API (e.g. Hugging Face);
    GOOGLE_GENAI_USE_ENTERPRISE=true + GOOGLE_CLOUD_PROJECT/LOCATION → Vertex AI (ADC).
    """
    global _client
    if _client is None:
        _client = genai.Client()
    return _client


async def critique_summary(request: CritiqueRequest) -> Critique:
    # Names follow the OpenTelemetry GenAI conventions. No prompts or answers on the span.
    with _tracer.start_as_current_span(
        f"generate_content {MODEL}",
        kind=trace.SpanKind.CLIENT,
        attributes={"gen_ai.operation.name": "generate_content", "gen_ai.request.model": MODEL},
    ) as span:
        response = await _get_client().aio.models.generate_content(
            model=MODEL,
            contents=_build_prompt(request),
            config=types.GenerateContentConfig(
                system_instruction=SYSTEM_INSTRUCTION,
                response_mime_type="application/json",
                response_schema=ModelCritique,
                temperature=0.2,
            ),
        )
        if usage := response.usage_metadata:
            span.set_attribute("gen_ai.usage.input_tokens", usage.prompt_token_count or 0)
            span.set_attribute("gen_ai.usage.output_tokens", usage.candidates_token_count or 0)
    result = ModelCritique.model_validate_json(response.text or "")

    for key in CRITERIA:
        getattr(result, key).score = _clamp(getattr(result, key).score)
    scores = {key: getattr(result, key).score for key in CRITERIA}
    approved = (
        min(scores.values()) >= MIN_SCORE
        and (not result.source_available or scores["faithfulness"] >= MIN_FAITHFULNESS)
        and not any(issue.severity == "major" for issue in result.issues)
    )
    return Critique(
        **result.model_dump(),
        overall_score=round(sum(scores.values()) / len(scores), 1),
        verdict="approve" if approved else "revise",
        model=MODEL,
    )


def critique_to_markdown(critique: Critique) -> str:
    """Human-readable rendering (chat clients show this text part)."""
    headline = "✅ Approved" if critique.verdict == "approve" else "✏️ Revision suggested"
    lines = [
        f"### 🧐 Summary critique: {headline} ({critique.overall_score}/5)",
        "",
        "| Criterion | Score | Comment |",
        "|---|---|---|",
    ]
    for key, (label, _desc) in CRITERIA.items():
        item: CriterionScore = getattr(critique, key)
        stars = "★" * item.score + "☆" * (5 - item.score)
        lines.append(f"| {label} | {stars} {item.score}/5 | {item.comment} |")
    if not critique.source_available:
        lines += ["", "_No source text was provided, so faithfulness could not be verified._"]
    if critique.strengths:
        lines += ["", "**Strengths**", *(f"- {s}" for s in critique.strengths)]
    if critique.issues:
        lines += ["", "**Issues**"]
        for issue in critique.issues:
            icon = "🔴" if issue.severity == "major" else "🟡"
            quote = f' – "{issue.quote}"' if issue.quote else ""
            lines.append(f"- {icon} **{issue.criterion}**: {issue.description}{quote}")
    if critique.suggestions:
        lines += ["", "**Suggestions**", *(f"- {s}" for s in critique.suggestions)]
    return "\n".join(lines)
