"""Artifact tools for agents: save documents to Cloud Storage and load them later.

* ``list_documents``  – files of the current session and saved files.
* ``save_document``   – save a session file (e.g. a generated PDF), or new Markdown content
                        as a ``.md`` or ``.pdf`` file.
* ``load_document``   – find a saved file and return its download link.
* ``load_artifacts``  (ADK built-in) – lets the model read the content of a file.
"""

import re

import structlog
from google.adk.tools import ToolContext, load_artifacts
from google.genai import types

from app.context.artifacts.artifact_service_handler import artifact_service_handler
from app.context.artifacts.artifact_storage_service import (
    SAVED_PREFIX,
    download_url,
    strip_accents,
)
from app.context.artifacts.markdown_pdf import build_markdown_pdf

logger = structlog.get_logger(__name__)


def _scope(tool_context: ToolContext) -> dict:
    return {"app_name": tool_context.session.app_name, "user_id": tool_context.session.user_id}


def _link(tool_context: ToolContext, filename: str) -> str:
    agent_id = tool_context.session.app_name.removesuffix("_app")
    return f"[{filename}]({download_url(agent_id, filename, saved=True)})"


def _clean_filename(filename: str) -> str:
    """Drop the ADK prefix and folders, and replace characters that are unsafe in file names."""
    name = re.split(r"[/\\]", filename.strip().removeprefix(SAVED_PREFIX))[-1]
    return re.sub(r"[^\w.\- ]+", "_", name).strip(". ")


async def list_documents(tool_context: ToolContext) -> dict:
    """List the documents of the user, newest first.

    Returns:
        A dict with "session_files" (created in this chat, not saved permanently) and
        "saved_files" (saved permanently, also in earlier sessions, with "download_link").
    """
    service = artifact_service_handler.service
    try:
        saved = await service.list_saved_files(**_scope(tool_context))
        return {
            "status": "ok",
            "session_files": await service.list_session_files(
                **_scope(tool_context), session_id=tool_context.session.id
            ),
            "saved_files": [
                {**f, "download_link": _link(tool_context, f["filename"])} for f in saved
            ],
        }
    except Exception as exc:
        logger.warning("Listing documents failed", exc_info=True)
        return {"status": "error", "message": f"The documents could not be listed: {exc}"}


async def save_document(filename: str, tool_context: ToolContext, content: str = "") -> dict:
    """Save a document permanently, so the user can load it in later sessions.

    Args:
        filename: File name ending in ".pdf" or ".md". Without `content`, the exact name of
            a file of this session (see `list_documents`), e.g. a generated report.
        content: Only for a new document: its complete text in Markdown. It is stored as
            is (.md) or rendered as a PDF (.pdf). Leave empty to save a file of this session.

    Returns:
        A dict with "status" ("saved" or "error") and "download_link" or "message".
    """
    name = _clean_filename(filename)
    try:
        if not content.strip():
            version = await artifact_service_handler.service.save_session_file(
                **_scope(tool_context), session_id=tool_context.session.id, filename=name
            )
        else:
            if name.lower().endswith(".md"):
                data, mime_type = content.encode("utf-8"), "text/markdown"
            elif name.lower().endswith(".pdf"):
                data, mime_type = build_markdown_pdf(name[:-4], content), "application/pdf"
            else:
                return {"status": "error", "message": "The file name must end in .md or .pdf."}
            version = await tool_context.save_artifact(
                SAVED_PREFIX + name,
                types.Part(inline_data=types.Blob(mime_type=mime_type, data=data)),
            )
    except FileNotFoundError as exc:
        return {"status": "error", "message": str(exc)}
    except Exception as exc:
        logger.warning("Saving a document failed", filename=name, exc_info=True)
        return {"status": "error", "message": f"The document could not be saved: {exc}"}
    logger.info("Document saved", filename=name, version=version)
    return {
        "status": "saved",
        "filename": name,
        "version": version,
        "download_link": _link(tool_context, name),
    }


async def load_document(name: str, tool_context: ToolContext) -> dict:
    """Find documents that were saved permanently and return their download links.

    Args:
        name: The file name or a part of it, e.g. "matterhorn".

    Returns:
        A dict with "status" ("found", "not_found" or "error") and "documents" (matches
        with "download_link") or "saved_files" (names of all saved files, if none matches).
    """
    try:
        files = await artifact_service_handler.service.list_saved_files(**_scope(tool_context))
    except Exception as exc:
        logger.warning("Loading a document failed", name=name, exc_info=True)
        return {"status": "error", "message": f"The saved documents could not be read: {exc}"}

    def key(text: str) -> str:  # "Säntis" matches "wiki_report_santis.pdf"
        return re.sub(r"[\W_]+", " ", strip_accents(text).casefold()).strip()

    wanted = key(name.strip().removeprefix(SAVED_PREFIX))
    matches = [f for f in files if key(f["filename"]) == wanted] or [
        f for f in files if wanted in key(f["filename"])
    ]
    if not matches:
        return {"status": "not_found", "saved_files": [f["filename"] for f in files]}
    return {
        "status": "found",
        "documents": [{**f, "download_link": _link(tool_context, f["filename"])} for f in matches],
    }


ARTIFACT_TOOLS: list = [list_documents, save_document, load_document, load_artifacts]
