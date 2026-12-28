"""Memory bank handler – provides the shared MemoryBankService of the application."""

from __future__ import annotations

import structlog

from app import config
from app.context.agent_engine import get_agent_engine_id
from app.context.memory.memory_bank_service import MemoryBankService

logger = structlog.get_logger(__name__)


class MemoryBankHandler:
    """Provides a configured Agent Platform Memory Bank service.

    Initialisation is best-effort: if the Agent Runtime cannot be
    created (e.g. region not supported), the handler logs a warning
    and ``service`` returns ``None``.
    """

    def __init__(self) -> None:
        self._service: MemoryBankService | None = None
        try:
            agent_engine_id = get_agent_engine_id()
            self._service = MemoryBankService(
                project=config.GOOGLE_CLOUD_PROJECT,
                location=config.MEMORY_BANK_LOCATION,
                agent_engine_id=agent_engine_id,
            )
            logger.info(
                "Memory bank service initialized",
                project=config.GOOGLE_CLOUD_PROJECT,
                location=config.MEMORY_BANK_LOCATION,
                agent_engine_id=agent_engine_id,
            )
        except Exception:
            logger.warning(
                "Memory bank unavailable – running without memory",
                exc_info=True,
            )

    @property
    def service(self) -> MemoryBankService | None:
        """The underlying memory bank service, or ``None`` if init failed."""
        return self._service


# ---------------------------------------------------------------------------
# Singleton – shared across all connections for the application lifetime.
# ---------------------------------------------------------------------------

memory_bank_handler = MemoryBankHandler()
