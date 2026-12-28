"""OpenTelemetry setup and the app's own spans and metrics.

Traces go to Cloud Trace and metrics to Cloud Monitoring, both over OTLP to
``telemetry.googleapis.com``. Three sources feed them:

* ADK: spans for agents, workflow nodes, LLM calls and tools, and metrics such as
  ``gen_ai.client.token.usage`` and ``gen_ai.execute_tool.duration``.
* FastAPI / httpx / requests instrumentation: HTTP spans and metrics. The httpx one also
  passes the trace on to the Summary Critic (A2A), so its spans join the same trace.
* This module: what only the app knows, i.e. the outcome of a chat turn, the results of
  the Wiki Report team, the verdicts of the critic and the hits of a document search.

Logs are not exported here: Cloud Run already sends stdout to Cloud Logging, and
``app.config`` adds the trace ID to every entry.

Enabled on Cloud Run (``K_SERVICE`` set), disabled locally; ``OTEL_ENABLED`` overrides both.
Without it, all spans and metrics below are no-ops.
"""

from __future__ import annotations

import asyncio
import os
import time
from collections.abc import Iterator
from contextlib import contextmanager

import structlog
from fastapi import FastAPI
from opentelemetry import metrics, trace
from opentelemetry.context import Context
from opentelemetry.trace import Link, Span, Status, StatusCode

from app.config import GOOGLE_CLOUD_LOCATION, GOOGLE_CLOUD_PROJECT, IS_CLOUD_RUN

logger = structlog.get_logger(__name__)

_METRICS_ENDPOINT = "https://telemetry.googleapis.com/v1/metrics"
_METRICS_INTERVAL_MS = 60_000
# Cloud Run kills the container 10 s after SIGTERM.
_FLUSH_TIMEOUT_MS = 4_000
# Health probes and static files would outnumber the interesting traces by far.
_EXCLUDED_URLS = "/health,/static/,/favicon.ico"

_initialised = False

# The API returns proxies here: they start recording once the providers are installed.
_tracer = trace.get_tracer("app")
_meter = metrics.get_meter("app")

_turn_duration = _meter.create_histogram(
    "app.chat.turn.duration",
    unit="s",
    description="Time from the user's message to the end of the answer",
    explicit_bucket_boundaries_advisory=[0.5, 1, 2, 5, 10, 20, 30, 60, 120, 300],
)
_first_response = _meter.create_histogram(
    "app.chat.time_to_first_response",
    unit="s",
    description="Time from the user's message to the first output in the chat",
    explicit_bucket_boundaries_advisory=[0.25, 0.5, 1, 2, 3, 5, 10, 20, 30, 60],
)
_wiki_reports = _meter.create_counter(
    "app.wiki_report.runs", unit="{run}", description="Finished Wiki Report runs by status"
)
_critic_reviews = _meter.create_counter(
    "app.summary_critic.reviews", unit="{review}", description="Summary Critic verdicts"
)
_critic_score = _meter.create_histogram(
    "app.summary_critic.score",
    unit="1",
    description="Overall score (1-5) given by the Summary Critic",
    explicit_bucket_boundaries_advisory=[1, 2, 3, 3.5, 4, 4.5, 5],
)
_rag_searches = _meter.create_counter(
    "app.rag.searches", unit="{search}", description="Document searches by status"
)


# ── The app's own signals ─────────────────────────────────────────────────


class ChatTurn:
    """Handle for the running turn; see :func:`chat_turn`."""

    def __init__(self, span: Span, agent_id: str) -> None:
        self._span = span
        self._agent_id = agent_id
        self._start = time.perf_counter()
        self._responded = False
        self.outcome = "ok"

    def event(self, event_type: str) -> None:
        """Note a message that was sent to the chat UI."""
        if event_type == "error":
            self.outcome = "error"
        if not self._responded:
            self._responded = True
            elapsed = time.perf_counter() - self._start
            self._span.set_attribute("app.chat.time_to_first_response", elapsed)
            _first_response.record(elapsed, {"app.agent.id": self._agent_id})

    def _finish(self) -> None:
        self._span.set_attribute("app.chat.outcome", self.outcome)
        if self.outcome == "error":
            self._span.set_status(Status(StatusCode.ERROR))
        _turn_duration.record(
            time.perf_counter() - self._start,
            {"app.agent.id": self._agent_id, "app.chat.outcome": self.outcome},
        )


@contextmanager
def chat_turn(agent_id: str, session_id: str, *, file_count: int = 0) -> Iterator[ChatTurn]:
    """Record one user message and its answer as a trace of its own.

    A WebSocket stays open for up to an hour, and its span is exported only when it closes.
    So a turn is not a child of that span but the root of a new trace, linked to it.
    """
    connection = trace.get_current_span().get_span_context()
    with _tracer.start_as_current_span(
        "chat.turn",
        context=Context(),
        links=[Link(connection)] if connection.is_valid else None,
        attributes={
            "app.agent.id": agent_id,
            "gen_ai.conversation.id": session_id,
            "app.chat.file_count": file_count,
        },
        record_exception=False,
        set_status_on_exception=False,
    ) as span:
        turn = ChatTurn(span, agent_id)
        try:
            yield turn
        except (asyncio.CancelledError, GeneratorExit):
            turn.outcome = "disconnected"
            raise
        except Exception as exc:
            # The user closing the page is not an error of the app.
            if type(exc).__name__ in ("WebSocketDisconnect", "ClientDisconnected"):
                turn.outcome = "disconnected"
            else:
                turn.outcome = "error"
                span.record_exception(exc)
            raise
        finally:
            turn._finish()


def record_wiki_report(status: str, *, revisions: int = 0) -> None:
    """Record the result of a Wiki Report run: ``ok``, ``not_found`` or ``fetch_failed``."""
    trace.get_current_span().set_attributes(
        {"app.wiki_report.status": status, "app.wiki_report.revisions": revisions}
    )
    _wiki_reports.add(1, {"app.wiki_report.status": status})


def record_critique(verdict: str, score: float | None = None) -> None:
    """Record a review: ``approve``, ``revise`` or ``unavailable`` (critic not reachable)."""
    span = trace.get_current_span()
    span.set_attribute("app.summary_critic.verdict", verdict)
    _critic_reviews.add(1, {"app.summary_critic.verdict": verdict})
    if score is not None:
        span.set_attribute("app.summary_critic.score", score)
        _critic_score.record(score)


def record_rag_search(status: str, passages: int = 0) -> None:
    """Record a document search: ``ok``, ``no_results``, ``no_documents`` or ``error``."""
    trace.get_current_span().set_attributes(
        {"app.rag.status": status, "app.rag.passages": passages}
    )
    _rag_searches.add(1, {"app.rag.status": status})


# ── Setup ─────────────────────────────────────────────────────────────────


def _enabled() -> bool:
    override = os.getenv("OTEL_ENABLED")
    if override is not None:
        return override.strip().lower() in {"1", "true", "yes", "on"}
    return IS_CLOUD_RUN


def configure_telemetry(app: FastAPI) -> None:
    """Install the trace and metric exporters and instrument the FastAPI app.

    Safe to call multiple times — only the first call has effect.
    """
    global _initialised
    if _initialised:
        return

    if not _enabled():
        logger.info("telemetry.disabled", reason="OTEL_ENABLED not set and not on Cloud Run")
        return

    try:
        import google.auth
        from google.adk.telemetry.google_cloud import get_gcp_exporters, get_gcp_resource
        from google.auth.transport.requests import AuthorizedSession
        from opentelemetry.exporter.otlp.proto.http.metric_exporter import OTLPMetricExporter
        from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
        from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor
        from opentelemetry.instrumentation.requests import RequestsInstrumentor
        from opentelemetry.sdk.metrics import MeterProvider
        from opentelemetry.sdk.metrics.export import PeriodicExportingMetricReader
        from opentelemetry.sdk.resources import SERVICE_NAME, SERVICE_VERSION, Resource
        from opentelemetry.sdk.trace import TracerProvider
        from opentelemetry.sdk.trace.sampling import ParentBased, TraceIdRatioBased
    except ImportError as exc:
        logger.warning("telemetry.import_failed", error=str(exc))
        return

    # ADK puts prompts, answers and tool arguments on its spans by default. Keep them out of
    # Cloud Trace unless it is asked for (ADK_CAPTURE_MESSAGE_CONTENT_IN_SPANS=true).
    os.environ.setdefault("ADK_CAPTURE_MESSAGE_CONTENT_IN_SPANS", "false")

    service_name = os.getenv("OTEL_SERVICE_NAME") or os.getenv("K_SERVICE", "agentic-ai-engineering")
    sample_ratio = float(os.getenv("OTEL_TRACES_SAMPLER_RATIO", "1.0"))

    try:
        credentials, _ = google.auth.default(
            scopes=["https://www.googleapis.com/auth/cloud-platform"]
        )
        hooks = get_gcp_exporters(
            enable_cloud_tracing=True,
            google_auth=(credentials, GOOGLE_CLOUD_PROJECT),
        )
        # ADK's own metric reader exports every 5 s; once a minute is enough here.
        metric_reader = PeriodicExportingMetricReader(
            OTLPMetricExporter(
                endpoint=_METRICS_ENDPOINT, session=AuthorizedSession(credentials)
            ),
            export_interval_millis=_METRICS_INTERVAL_MS,
        )
    except Exception as exc:  # no ADC credentials, etc.
        logger.warning("telemetry.exporter_failed", error=str(exc))
        return

    # Cloud Monitoring rejects metrics without a region. On Cloud Run ADK detects it
    # (and the instance); the first line is the fallback for local runs.
    resource = (
        Resource({"cloud.region": GOOGLE_CLOUD_LOCATION})
        .merge(get_gcp_resource(GOOGLE_CLOUD_PROJECT))
        .merge(
            Resource(
                {SERVICE_NAME: service_name, SERVICE_VERSION: os.getenv("K_REVISION", "local")}
            )
        )
    )

    # Cloud Run's load balancer marks most requests as "not sampled" in the traceparent
    # header. By default ParentBased obeys that and drops the trace; decide by our ratio instead.
    ratio = TraceIdRatioBased(sample_ratio)
    provider = TracerProvider(
        resource=resource,
        sampler=ParentBased(ratio, remote_parent_not_sampled=ratio),
    )
    for processor in hooks.span_processors:
        provider.add_span_processor(processor)
    trace.set_tracer_provider(provider)
    # No second export on exit: right after flush_telemetry() it would be rejected as too frequent.
    metrics.set_meter_provider(
        MeterProvider(metric_readers=[metric_reader], resource=resource, shutdown_on_exit=False)
    )

    # exclude_spans: no extra span for every single WebSocket / HTTP body message.
    FastAPIInstrumentor.instrument_app(
        app, excluded_urls=_EXCLUDED_URLS, exclude_spans=["receive", "send"]
    )
    HTTPXClientInstrumentor().instrument()
    RequestsInstrumentor().instrument()

    _initialised = True
    logger.info(
        "telemetry.enabled",
        exporter="otlp:telemetry.googleapis.com",
        project=GOOGLE_CLOUD_PROJECT,
        service=service_name,
        sample_ratio=sample_ratio,
    )


async def flush_telemetry() -> None:
    """Send what is still buffered. Call it on shutdown.

    uvicorn ends the process with SIGTERM, so the exit handlers of the SDK never run.
    """
    if not _initialised:
        return
    results = await asyncio.gather(
        asyncio.to_thread(trace.get_tracer_provider().force_flush, _FLUSH_TIMEOUT_MS),
        asyncio.to_thread(metrics.get_meter_provider().force_flush, _FLUSH_TIMEOUT_MS),
        return_exceptions=True,
    )
    for result in results:
        if result is not True:
            logger.warning("telemetry.flush_failed", result=repr(result))
