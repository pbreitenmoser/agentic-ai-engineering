"""Optional OpenTelemetry tracing to Cloud Trace.

The main app sends its trace context along with every A2A request (``traceparent`` header), so
the spans of the critic appear inside the trace of the chat turn that asked for the review.

On by default on Cloud Run (``K_SERVICE`` set), off elsewhere; ``OTEL_ENABLED`` overrides both.
Needs GOOGLE_CLOUD_PROJECT, Google credentials (ADC) and ``roles/cloudtrace.agent``.
"""

from __future__ import annotations

import asyncio
import logging
import os

from opentelemetry import trace
from starlette.types import ASGIApp

logger = logging.getLogger("summary_critic")

_TRACES_ENDPOINT = "https://telemetry.googleapis.com/v1/traces"
_EXCLUDED_URLS = "/health,/.well-known/"


def _enabled() -> bool:
    default = "true" if "K_SERVICE" in os.environ else "false"
    return os.getenv("OTEL_ENABLED", default).strip().lower() in {"1", "true", "yes", "on"}


def configure_telemetry(app: ASGIApp) -> ASGIApp:
    """Install the exporter and return *app* wrapped with request tracing."""
    if not _enabled():
        return app
    try:
        import google.auth
        from google.auth.transport.requests import AuthorizedSession
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
        from opentelemetry.instrumentation.asgi import OpenTelemetryMiddleware
        from opentelemetry.sdk.resources import SERVICE_NAME, Resource
        from opentelemetry.sdk.trace import TracerProvider
        from opentelemetry.sdk.trace.export import BatchSpanProcessor

        credentials, project = google.auth.default(
            scopes=["https://www.googleapis.com/auth/cloud-platform"]
        )
        project = os.getenv("GOOGLE_CLOUD_PROJECT") or project
        exporter = OTLPSpanExporter(
            endpoint=_TRACES_ENDPOINT, session=AuthorizedSession(credentials)
        )
    except Exception as exc:  # tracing must never keep the critic from starting
        logger.warning("Tracing disabled: %s", exc)
        return app

    provider = TracerProvider(
        resource=Resource.create(
            {SERVICE_NAME: os.getenv("K_SERVICE", "summary-critic"), "gcp.project_id": project}
        )
    )
    provider.add_span_processor(BatchSpanProcessor(exporter))
    trace.set_tracer_provider(provider)
    logger.info("Tracing enabled: project=%s", project)
    return OpenTelemetryMiddleware(
        app, excluded_urls=_EXCLUDED_URLS, exclude_spans=["receive", "send"]
    )


async def flush_telemetry() -> None:
    """Send buffered spans on shutdown (uvicorn ends the process before exit handlers run)."""
    provider = trace.get_tracer_provider()
    if hasattr(provider, "force_flush"):  # not the no-op provider
        await asyncio.to_thread(provider.force_flush, 5_000)
