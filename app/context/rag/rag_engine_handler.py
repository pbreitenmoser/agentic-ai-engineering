"""RAG engine handler – manages an Agent Platform RAG corpus for document retrieval.

Provides helpers for importing, listing, deleting and searching documents. The corpus is
created by the first import if ``RAG_CORPUS`` is not set.

Uses the ``agentplatform`` client (``client.rag``), which replaces the
deprecated ``vertexai.preview.rag`` module.
"""

from __future__ import annotations

import asyncio
import re
import threading
from functools import cache

import agentplatform
import structlog
from agentplatform import types
from google.cloud import storage
from google.genai import types as genai_types

from app import config

logger = structlog.get_logger(__name__)

_DISPLAY_NAME = "agentic-ai-engineering-rag"


@cache
def _rag(project: str = config.GOOGLE_CLOUD_PROJECT):
    """Return the RAG API module bound to ``GOOGLE_CLOUD_LOCATION`` (RAG Engine is regional)."""
    client = agentplatform.Client(
        project=project,
        location=config.GOOGLE_CLOUD_LOCATION,
    )
    return client.rag


@cache
def _project_number() -> str:
    """Return the number of ``GOOGLE_CLOUD_PROJECT``.

    Before an import, the SDK checks that the bucket belongs to the project. With a project ID
    it needs the Cloud Resource Manager API for this and, if that is disabled, fails with
    "Bucket ... does not belong to project". With the project number it does not need the API.
    The number is part of the project's Cloud Storage service account:
    ``service-{number}@gs-project-accounts.iam.gserviceaccount.com``.
    """
    client = storage.Client(project=config.GOOGLE_CLOUD_PROJECT)
    email = client.get_service_account_email()
    match = re.match(r"service-(\d+)@", email)
    if not match:
        raise RuntimeError(f"Unexpected Cloud Storage service account: {email}")
    return match.group(1)


def _find_corpus() -> str | None:
    """Return the resource name of the existing RAG corpus, or ``None``."""
    if config.RAG_CORPUS:
        return config.RAG_CORPUS
    if not config.USE_ENTERPRISE:
        return None

    # Look for an existing corpus with our display name (paginated).
    page_token = None
    while True:
        page = _rag().list_corpora(config=types.ListRagCorporaConfig(page_token=page_token))
        for corpus in page.rag_corpora or []:
            if corpus.display_name == _DISPLAY_NAME:
                logger.info("Found existing RAG corpus", corpus_name=corpus.name)
                return corpus.name
        page_token = page.next_page_token
        if not page_token:
            return None


def _create_corpus() -> str:
    """Create the RAG corpus and return its resource name."""
    if not config.USE_ENTERPRISE:
        raise RuntimeError("RAG Engine requires GOOGLE_GENAI_USE_ENTERPRISE=TRUE")
    logger.info("Creating a RAG corpus", display_name=_DISPLAY_NAME)
    corpus = _rag().create_corpus(
        rag_corpus=types.RagCorpus(
            display_name=_DISPLAY_NAME,
            vector_db_config=types.RagVectorDbConfig(
                rag_embedding_model_config=types.RagEmbeddingModelConfig(
                    vertex_prediction_endpoint=types.RagEmbeddingModelConfigVertexPredictionEndpoint(
                        endpoint=config.publisher_model(config.RAG_EMBEDDING_MODEL),
                    ),
                ),
            ),
        ),
    )
    logger.info("Created RAG corpus", corpus_name=corpus.name)
    return corpus.name


class RagEngineHandler:
    """Provides the RAG corpus: import, list, delete and search documents.

    The corpus is created only by the first import, never by reading: with the default
    Spanner mode of RAG Engine, a corpus needs a database that is billed continuously.
    """

    def __init__(self) -> None:
        self._corpus_name: str | None = None
        self._lock = threading.Lock()

    def _get_corpus_sync(self, *, create: bool = False) -> str | None:
        # A missing corpus is not cached: another instance may create it at any time.
        with self._lock:
            if self._corpus_name is None:
                self._corpus_name = _find_corpus() or (_create_corpus() if create else None)
            return self._corpus_name

    async def find_corpus(self) -> str | None:
        """Return the corpus resource name, or ``None`` if no corpus exists yet."""
        return await asyncio.to_thread(self._get_corpus_sync)

    async def has_documents(self) -> bool:
        """Return whether there is anything to search. Errors count as "no"."""
        try:
            return bool(await self.list_files())
        except Exception:
            logger.warning("Document collection unavailable", exc_info=True)
            return False

    def _search_sync(self, query: str, top_k: int) -> list[dict]:
        corpus = self._get_corpus_sync()
        if corpus is None:
            return []
        response = _rag().retrieve_contexts(
            vertex_rag_store=genai_types.VertexRagStore(
                rag_resources=[genai_types.VertexRagStoreRagResource(rag_corpus=corpus)]
            ),
            query=types.RagQuery(text=query, similarity_top_k=top_k),
        )
        passages = []
        for context in (response.contexts.contexts if response.contexts else None) or []:
            if not context.text:
                continue
            passage = {
                "source": context.source_display_name or context.source_uri or "unknown",
                "text": context.text,
            }
            span = context.chunk.page_span if context.chunk else None
            if span and span.first_page:
                last = span.last_page or span.first_page
                passage["pages"] = (
                    f"{span.first_page}" if last == span.first_page else f"{span.first_page}-{last}"
                )
            passages.append(passage)
        return passages

    async def search(self, query: str, top_k: int = 8) -> list[dict]:
        """Return the passages most similar to *query*, best match first."""
        return await asyncio.to_thread(self._search_sync, query, top_k)

    def _import_files_sync(self, gcs_uris: list[str]) -> dict:
        """Synchronous implementation of file import (creates the corpus if needed)."""
        corpus = self._get_corpus_sync(create=True)
        response = _rag(_project_number()).import_files(
            name=corpus,
            import_config=types.ImportRagFilesConfig(
                gcs_source=genai_types.GcsSource(uris=gcs_uris),
                rag_file_transformation_config=types.RagFileTransformationConfig(
                    rag_file_chunking_config=types.RagFileChunkingConfig(
                        fixed_length_chunking=types.RagFileChunkingConfigFixedLengthChunking(
                            chunk_size=1024,
                            chunk_overlap=200,
                        ),
                    ),
                ),
            ),
        )
        imported = response.imported_rag_files_count or 0
        failed = response.failed_rag_files_count or 0
        skipped = response.skipped_rag_files_count or 0
        logger.info(
            "Files imported into RAG corpus",
            corpus=corpus,
            imported=imported,
            failed=failed,
            skipped=skipped,
        )
        result = {"imported_count": imported, "failed_count": failed, "skipped_count": skipped}
        if failed or not (imported or skipped):
            return {
                "status": "error",
                "message": f"{imported} file(s) imported, {failed} failed. Check the path, the "
                "file type and the access of RAG Engine to the bucket.",
                **result,
            }
        return {"status": "ok", **result}

    async def import_files(self, gcs_uris: list[str]) -> dict:
        """Import files from GCS URIs into the corpus.

        Args:
            gcs_uris: List of ``gs://bucket/path`` URIs. The bucket must
                belong to ``GOOGLE_CLOUD_PROJECT``.

        Returns:
            A summary dict with the status and the file counts.
        """
        try:
            return await asyncio.to_thread(self._import_files_sync, gcs_uris)
        except Exception as e:
            logger.error("Failed to import files", error=str(e))
            return {"status": "error", "message": str(e)}

    def _list_files_sync(self) -> list[dict]:
        """Synchronous implementation of file listing (paginated)."""
        corpus = self._get_corpus_sync()
        if corpus is None:
            return []
        rag = _rag()
        files: list[dict] = []
        page_token = None
        while True:
            page = rag.list_files(
                name=corpus,
                config=types.ListRagFilesConfig(page_token=page_token),
            )
            files.extend(
                {
                    "name": f.name,
                    "display_name": f.display_name,
                    "size_bytes": f.size_bytes,
                }
                for f in page.rag_files or []
            )
            page_token = page.next_page_token
            if not page_token:
                return files

    async def list_files(self) -> list[dict]:
        """List files currently in the corpus (empty if there is no corpus)."""
        return await asyncio.to_thread(self._list_files_sync)

    def _delete_file_sync(self, file_name: str) -> dict:
        """Synchronous implementation of file deletion."""
        corpus = self._get_corpus_sync()
        # Only files of our corpus: the name comes from the browser. Compare by corpus ID,
        # because resource names contain the project either as ID or as number.
        corpus_id = corpus.rsplit("/", 1)[-1] if corpus else ""
        if not corpus_id or not re.fullmatch(
            rf"projects/[^/]+/locations/[^/]+/ragCorpora/{re.escape(corpus_id)}/ragFiles/[^/]+",
            file_name,
        ):
            raise ValueError("The file is not in the document collection.")
        _rag().delete_file(name=file_name)
        logger.info("Deleted RAG file", file_name=file_name)
        return {"status": "ok"}

    async def delete_file(self, file_name: str) -> dict:
        """Delete a file from the corpus by resource name."""
        try:
            return await asyncio.to_thread(self._delete_file_sync, file_name)
        except Exception as e:
            logger.error("Failed to delete RAG file", error=str(e))
            return {"status": "error", "message": str(e)}


# ---------------------------------------------------------------------------
# Singleton
# ---------------------------------------------------------------------------

rag_engine_handler = RagEngineHandler()
