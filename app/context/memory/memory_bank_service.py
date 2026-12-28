"""Memory service based on ADK's ``VertexAiMemoryBankService``.

Memories are facts that Memory Bank extracts from conversations. They are scoped to
``app_name`` + ``user_id``, so they outlive a session: a new session of the same agent
and user can load them again.
"""

import asyncio
import re

from google.adk.memory import VertexAiMemoryBankService
from google.adk.memory.base_memory_service import SearchMemoryResponse
from google.adk.memory.memory_entry import MemoryEntry
from google.genai import types

# Facts returned per similarity search (the Memory Bank default is only 3).
SEARCH_TOP_K = 10
# Upper limit of the Memory Bank API for one retrieval.
MAX_LISTED_MEMORIES = 100


class MemoryBankService(VertexAiMemoryBankService):
    """``VertexAiMemoryBankService`` that returns more facts and can list and delete them."""

    async def search_memory(
        self, *, app_name: str, user_id: str, query: str
    ) -> SearchMemoryResponse:
        """Return the facts most similar to *query* (used by ADK's memory tools)."""
        return SearchMemoryResponse(
            memories=await self._retrieve(
                app_name,
                user_id,
                similarity_search_params={"search_query": query, "top_k": SEARCH_TOP_K},
            )
        )

    async def list_memories(self, *, app_name: str, user_id: str) -> list[MemoryEntry]:
        """Return the stored facts (max. ``MAX_LISTED_MEMORIES``), newest first."""
        memories = await self._retrieve(
            app_name, user_id, simple_retrieval_params={"page_size": MAX_LISTED_MEMORIES}
        )
        return sorted(memories, key=lambda m: m.timestamp or "", reverse=True)

    async def delete_memory(
        self, *, app_name: str, user_id: str, memory_id: str | None = None
    ) -> None:
        """Delete one fact. Raises ``ValueError`` if it is not in the given scope."""
        # The ID becomes part of a resource name, so do not accept a path.
        if not re.fullmatch(r"[A-Za-z0-9_-]+", memory_id or ""):
            raise ValueError("Invalid memory ID.")
        api = self._get_api_client().memory_banks.memories
        name = f"reasoningEngines/{self._agent_engine_id}/memories/{memory_id}"
        memory = await api.get(name=name)
        if memory.scope != {"app_name": app_name, "user_id": user_id}:
            raise ValueError("Memory not found.")
        await api.delete(name=name)

    async def delete_all_memories(self, *, app_name: str, user_id: str) -> int:
        """Delete all facts of the given scope and return how many were deleted."""
        scope = {"app_name": app_name, "user_id": user_id}
        deleted: set[str] = set()
        # One listing returns at most MAX_LISTED_MEMORIES facts, so repeat until none is new.
        while ids := {m.id for m in await self.list_memories(**scope)} - deleted:
            limit = asyncio.Semaphore(10)

            async def delete(memory_id: str) -> None:
                async with limit:
                    await self.delete_memory(**scope, memory_id=memory_id)

            await asyncio.gather(*(delete(i) for i in ids))
            deleted |= ids
        return len(deleted)

    async def _retrieve(self, app_name: str, user_id: str, **params) -> list[MemoryEntry]:
        pager = await self._get_api_client().memory_banks.memories.retrieve(
            name=f"reasoningEngines/{self._agent_engine_id}",
            scope={"app_name": app_name, "user_id": user_id},
            **params,
        )
        # Only the first page: the limits above already define how many facts we want.
        memories = [item.memory for item in pager.page if item.memory and item.memory.fact]
        return [
            MemoryEntry(
                id=m.name.rsplit("/", 1)[-1],
                author="user",
                content=types.Content(role="user", parts=[types.Part(text=m.fact)]),
                timestamp=m.update_time.isoformat() if m.update_time else None,
            )
            for m in memories
        ]
