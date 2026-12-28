"""Summary Critic – an external A2A agent (a2a-sdk, JSON-RPC over HTTP).

Run locally (from the repository root):

    uv run python -m a2a_servers.summary_critic.server            # port 7860
    PORT=8090 uv run python -m a2a_servers.summary_critic.server

Endpoints:
    GET  /.well-known/agent-card.json   agent card (public)
    POST /                              A2A JSON-RPC (message/send, message/stream, tasks/get …)
    GET  /health                        liveness check (public)

Environment:
    PORT                 listen port (default 7860 = Hugging Face Spaces; Cloud Run sets 8080)
    PUBLIC_URL           public base URL written into the agent card; by default it
                         is taken from the request (Host / X-Forwarded-* headers)
    A2A_API_KEY          if set, every A2A request needs "Authorization: Bearer <key>"
    CRITIC_MODEL         Gemini model (default gemini-3.5-flash)
    GOOGLE_API_KEY       Gemini Developer API key, or instead
    GOOGLE_GENAI_USE_ENTERPRISE=true + GOOGLE_CLOUD_PROJECT + GOOGLE_CLOUD_LOCATION (ADC)
    OTEL_ENABLED         traces to Cloud Trace (default: on on Cloud Run, off elsewhere)
"""

from __future__ import annotations

import contextvars
import logging
import os
import secrets
from contextlib import asynccontextmanager

import uvicorn
from a2a.server.apps import A2AStarletteApplication
from a2a.server.request_handlers import DefaultRequestHandler
from a2a.server.tasks import InMemoryTaskStore
from a2a.types import (
    AgentCapabilities,
    AgentCard,
    AgentSkill,
    HTTPAuthSecurityScheme,
    SecurityScheme,
)
from a2a.utils.constants import AGENT_CARD_WELL_KNOWN_PATH, PREV_AGENT_CARD_WELL_KNOWN_PATH
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route
from starlette.types import ASGIApp, Receive, Scope, Send

from .critic import MODEL
from .executor import SummaryCriticExecutor
from .telemetry import configure_telemetry, flush_telemetry

logger = logging.getLogger("summary_critic")

VERSION = "1.0.0"
PUBLIC_PATHS = {AGENT_CARD_WELL_KNOWN_PATH, PREV_AGENT_CARD_WELL_KNOWN_PATH, "/health"}

_request_base_url: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "request_base_url", default=None
)


def build_agent_card(base_url: str, *, requires_auth: bool) -> AgentCard:
    security = {}
    if requires_auth:
        security = {
            "security_schemes": {
                "bearer": SecurityScheme(
                    root=HTTPAuthSecurityScheme(
                        scheme="bearer", description="Authorization: Bearer <A2A_API_KEY>"
                    )
                )
            },
            "security": [{"bearer": []}],
        }
    return AgentCard(
        name="Summary Critic",
        description=(
            "Evaluates a summary against its source text: scores faithfulness, coverage, "
            "conciseness and clarity (1–5), lists concrete issues with quotes, and "
            "suggests improvements. Verdict: approve or revise."
        ),
        url=base_url.rstrip("/") + "/",
        version=VERSION,
        default_input_modes=["text/plain", "application/json"],
        default_output_modes=["text/markdown", "application/json"],
        capabilities=AgentCapabilities(streaming=True),
        skills=[
            AgentSkill(
                id="critique_summary",
                name="Critique a summary",
                description=(
                    "Send a data part {summary, source?, question?, guidelines?} or plain "
                    "text containing the source text and the summary. Returns the critique "
                    "as JSON (data part) and as markdown (text part)."
                ),
                tags=["evaluation", "summarization", "critique", "llm-as-a-judge"],
                examples=[
                    "Source: <original text>\n\nSummary: <summary to evaluate>",
                ],
                input_modes=["text/plain", "application/json"],
                output_modes=["text/markdown", "application/json"],
            )
        ],
        **security,
    )


class RequestContextMiddleware:
    """Remembers the request's base URL (for the agent card) and checks the API key."""

    def __init__(self, app: ASGIApp, api_key: str | None) -> None:
        self.app = app
        self.api_key = api_key

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        request = Request(scope)
        token = _request_base_url.set(str(request.base_url))
        try:
            if self.api_key and request.url.path not in PUBLIC_PATHS:
                auth = request.headers.get("authorization", "")
                if not secrets.compare_digest(auth, f"Bearer {self.api_key}"):
                    response = JSONResponse(
                        {"error": "Unauthorized: send 'Authorization: Bearer <A2A_API_KEY>'"},
                        status_code=401,
                        headers={"WWW-Authenticate": "Bearer"},
                    )
                    await response(scope, receive, send)
                    return
            await self.app(scope, receive, send)
        finally:
            _request_base_url.reset(token)


def create_app() -> ASGIApp:
    port = int(os.getenv("PORT", "7860"))
    public_url = os.getenv("PUBLIC_URL", "").strip()
    api_key = os.getenv("A2A_API_KEY", "").strip() or None

    card = build_agent_card(public_url or f"http://localhost:{port}", requires_auth=bool(api_key))

    def card_modifier(served: AgentCard) -> AgentCard:
        # Without PUBLIC_URL, advertise the URL the client used to reach us, so the
        # card is correct locally, on Cloud Run and on Hugging Face without config.
        base_url = public_url or _request_base_url.get()
        if not base_url:
            return served
        return served.model_copy(update={"url": base_url.rstrip("/") + "/"})

    a2a_app = A2AStarletteApplication(
        agent_card=card,
        http_handler=DefaultRequestHandler(
            agent_executor=SummaryCriticExecutor(),
            task_store=InMemoryTaskStore(),
        ),
        card_modifier=card_modifier,
    )

    async def health(_: Request) -> JSONResponse:
        return JSONResponse({"status": "ok", "agent": card.name, "version": VERSION, "model": MODEL})

    @asynccontextmanager
    async def lifespan(_):
        yield
        await flush_telemetry()

    app = a2a_app.build(routes=[Route("/health", health, methods=["GET"])], lifespan=lifespan)
    return configure_telemetry(RequestContextMiddleware(app, api_key))


def main() -> None:
    logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"), format="%(levelname)s %(name)s: %(message)s")
    port = int(os.getenv("PORT", "7860"))
    if not os.getenv("A2A_API_KEY"):
        logger.warning("A2A_API_KEY is not set: the agent accepts requests from anyone.")
    uvicorn.run(
        create_app(),
        host="0.0.0.0",
        port=port,
        # Cloud Run and Hugging Face terminate TLS in a proxy: trust its
        # X-Forwarded-Proto/For headers so the agent card shows https://.
        proxy_headers=True,
        forwarded_allow_ips="*",
    )


if __name__ == "__main__":
    main()
