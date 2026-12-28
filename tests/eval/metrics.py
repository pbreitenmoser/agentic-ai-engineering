"""Custom ADK evaluation metric for structured (JSON) agent answers."""

import json

from google.adk.evaluation.eval_case import Invocation
from google.adk.evaluation.eval_metrics import EvalMetric, EvalStatus
from google.adk.evaluation.evaluator import EvaluationResult, PerInvocationResult


def _answer(invocation: Invocation) -> dict:
    content = invocation.final_response
    text = "".join(p.text or "" for p in (content.parts if content else None) or [])
    try:
        answer = json.loads(text)
    except ValueError:
        return {}
    return answer if isinstance(answer, dict) else {}


def _matches(expected: Invocation, actual: Invocation) -> bool:
    """Compare only the fields named in the eval case. A list means "any of these"."""
    answer = _answer(actual)
    return all(
        field in answer and answer[field] in (value if isinstance(value, list) else [value])
        for field, value in _answer(expected).items()
    )


def expected_fields_match(
    eval_metric: EvalMetric,
    actual_invocations: list[Invocation],
    expected_invocations: list[Invocation] | None,
    conversation_scenario=None,
) -> EvaluationResult:
    """Score 1.0 if every expected field has an expected value, else 0.0."""
    results = []
    for actual, expected in zip(actual_invocations, expected_invocations or [], strict=True):
        ok = _matches(expected, actual)
        results.append(
            PerInvocationResult(
                actual_invocation=actual,
                expected_invocation=expected,
                score=float(ok),
                eval_status=EvalStatus.PASSED if ok else EvalStatus.FAILED,
            )
        )
    passed = all(r.eval_status == EvalStatus.PASSED for r in results)
    return EvaluationResult(
        overall_score=sum(r.score for r in results) / len(results),
        overall_eval_status=EvalStatus.PASSED if passed else EvalStatus.FAILED,
        per_invocation_results=results,
    )
