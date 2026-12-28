"""RAG tools for agents: search the document collection (Agent Platform RAG Engine).

ADK's built-in ``VertexAiRagRetrieval`` is not used, because it needs the corpus name when
the agent is created. This app looks the corpus up at runtime: it may not exist yet, and it
is created only when the user imports the first document.
"""

import structlog

from app.context.rag.rag_engine_handler import rag_engine_handler
from app.telemetry import record_rag_search

logger = structlog.get_logger(__name__)


async def search_documents(query: str) -> dict:
    """Search the user's document collection for passages relevant to a query.

    Call it again with different keywords, or in the language of the documents, if the
    passages do not answer the question.

    Args:
        query: What to look for, as a short question or keywords.

    Returns:
        A dict with "status" ("ok", "no_results", "no_documents" or "error") and, if ok,
        "passages": a list of {"source", "pages", "text"}, most relevant first.
    """
    try:
        if await rag_engine_handler.find_corpus() is None:
            record_rag_search("no_documents")
            return {"status": "no_documents", "message": "The document collection is empty."}
        passages = await rag_engine_handler.search(query)
    except Exception as exc:
        logger.warning("Document search failed", exc_info=True)
        record_rag_search("error")
        return {"status": "error", "message": f"The documents could not be searched: {exc}"}
    logger.info("Documents searched", query=query, passages=len(passages))
    status = "ok" if passages else "no_results"
    record_rag_search(status, len(passages))
    return {"status": status, "passages": passages}
