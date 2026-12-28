# Evaluation of the Wiki Report team

Evaluates the two steps that decide whether a report is good, with [ADK evaluation](https://adk.dev/evaluate/):

| Step | Why it is critical | Criterion | Passes if |
|---|---|---|---|
| **Article selection** (`wikipedia_agent`) | A wrong article, or a report for a mere greeting, makes all later steps useless. | `expected_fields_match` (custom, `metrics.py`) | every expected field of the JSON answer is right (1.0) |
| **Summary** (`summarizer_agent`) | An invented fact is translated three times and ends up in the PDF. | `hallucinations_v1` (LLM judge) | at least 80 % of the sentences are supported by the article |
| | | `rubric_based_final_response_quality_v1` (LLM judge) | it answers the question, or says that the article doesn't, and starts without an introduction (1.0) |

Article selection has a clear right answer, so it is compared exactly, without an LLM judge. Only the fields named in the eval case count; a list means "any of these". A summary has many good versions, so it is judged against its source text instead of a reference summary.

## Run

From the project root, with a configured `.env`:

```bash
uv run pytest tests/eval --no-cov                        # everything, about 3-4 minutes
uv run pytest tests/eval --no-cov -k article_selection   # one part
```

Add `-s` to see the scores of passed cases. Every case runs twice, because model answers vary. The evaluation calls Gemini, which costs a little.

## Add a case

Add an entry to `eval_cases` in `article_selection/article_selection.test.json` or `summary/summary.test.json`. Thresholds and rubrics are in the `test_config.json` next to it.

Article selection searches recorded results instead of the live Wikipedia, whose rate limit would make the evaluation unreliable. For a new topic, add its results to `article_selection/search_results.json`; the key is a keyword that the agent's search query must contain. Unknown queries find nothing.

## Limits

- The agents are evaluated one by one, not the whole workflow. Translation, critic and PDF are not covered.
- The summary cases contain a copy of the prompt from `workflow.py`. If you change the prompt there, change it here, too.
- The judge uses the same model as the agents, so it may miss errors that the model itself does not notice.
