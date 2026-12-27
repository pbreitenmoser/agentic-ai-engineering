"""Agent listing API – v1."""

import base64
from urllib.parse import quote

from fastapi import APIRouter, Query
from fastapi.responses import Response
from pydantic import BaseModel

from app.agent_repo import list_agents
from app import config
from app.context.artifacts.artifact_service_handler import artifact_service_handler
from app.context.artifacts.artifact_storage_service import SAVED_PREFIX
from app.context.memory.memory_bank_handler import memory_bank_handler
from app.context.rag.rag_engine_handler import rag_engine_handler
from app.handlers.session_handler import session_handler

agent_router = APIRouter(prefix="/api/v1", tags=["agents"])


@agent_router.get("/agents")
async def get_agents() -> dict:
    """Return all registered agents and the current default."""
    return {"agents": list_agents(), "default": config.DEFAULT_AGENT_ID}


@agent_router.get("/artifacts")
async def get_artifacts(agent_id: str = Query(..., description="Agent ID")) -> dict:
    """Return the files of the agent's current session and the permanently saved files."""
    scope = {"app_name": f"{agent_id}_app", "user_id": config.USER_ID}
    session_id = session_handler._agent_session_mapping.get(agent_id)
    service = artifact_service_handler.service
    try:
        session_files = (
            await service.list_session_files(**scope, session_id=session_id) if session_id else []
        )
        return {
            "artifacts": [f["filename"] for f in session_files],
            "saved": await service.list_saved_files(**scope),
        }
    except Exception as e:
        return {"artifacts": [], "saved": [], "error": str(e)}


@agent_router.post("/artifacts/save")
async def save_artifact(
    agent_id: str = Query(..., description="Agent ID"),
    filename: str = Query(..., description="Filename in the current session"),
) -> dict:
    """Save a file of the agent's current session permanently."""
    session_id = session_handler._agent_session_mapping.get(agent_id)
    if not session_id:
        return {"status": "error", "message": "No session found"}
    try:
        version = await artifact_service_handler.service.save_session_file(
            app_name=f"{agent_id}_app",
            user_id=config.USER_ID,
            session_id=session_id,
            filename=filename,
        )
        return {"status": "ok", "version": version}
    except Exception as e:
        return {"status": "error", "message": str(e)}


@agent_router.delete("/artifacts/saved")
async def delete_saved_artifact(
    agent_id: str = Query(..., description="Agent ID"),
    filename: str = Query(..., description="Filename of the saved file"),
) -> dict:
    """Delete a permanently saved file with all its versions."""
    try:
        await artifact_service_handler.service.delete_saved_file(
            app_name=f"{agent_id}_app", user_id=config.USER_ID, filename=filename
        )
        return {"status": "ok"}
    except Exception as e:
        return {"status": "error", "message": str(e)}


@agent_router.get("/artifacts/download")
async def download_artifact(
    agent_id: str = Query(..., description="Agent ID"),
    filename: str = Query(..., description="Artifact filename"),
    saved: bool = Query(False, description="Load from the saved files instead of the session"),
) -> Response:
    """Download a single artifact by filename."""
    app_name = f"{agent_id}_app"
    session_id = session_handler._agent_session_mapping.get(agent_id)
    if not session_id and not saved:
        return Response(content="No session found", status_code=404)

    part = await artifact_service_handler.service.load_artifact(
        app_name=app_name,
        user_id=config.USER_ID,
        session_id=session_id,
        filename=SAVED_PREFIX + filename if saved else filename,
    )
    if part is None:
        return Response(content="Artifact not found", status_code=404)

    if part.text:
        data = part.text.encode("utf-8")
        mime = "text/plain"
    elif part.inline_data:
        data = part.inline_data.data
        mime = part.inline_data.mime_type or "application/octet-stream"
    else:
        return Response(content="Artifact has no content", status_code=404)

    return Response(
        content=data,
        media_type=mime,
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(filename, safe='')}"},
    )


@agent_router.get("/memories")
async def get_memories(
    agent_id: str = Query(..., description="Agent ID"),
    query: str = Query("", description="Search query; empty lists all memory facts"),
) -> dict:
    """Return memory facts for the given agent's user scope."""
    app_name = f"{agent_id}_app"
    if memory_bank_handler.service is None:
        return {"memories": [], "error": "Memory bank not available"}
    try:
        service = memory_bank_handler.service
        scope = {"app_name": app_name, "user_id": config.USER_ID}
        if query:
            memories = (await service.search_memory(**scope, query=query)).memories
        else:
            memories = await service.list_memories(**scope)
        facts = [
            {
                "id": entry.id,
                "text": entry.content.parts[0].text if entry.content and entry.content.parts else "",
                "timestamp": entry.timestamp or "",
            }
            for entry in memories
        ]
        return {"memories": facts}
    except Exception as e:
        return {"memories": [], "error": str(e)}


@agent_router.delete("/memories")
async def delete_memory(
    agent_id: str = Query(..., description="Agent ID"),
    memory_id: str = Query(..., description="ID of the memory fact"),
) -> dict:
    """Delete one memory fact of the given agent's user scope."""
    if memory_bank_handler.service is None:
        return {"status": "error", "message": "Memory bank not available"}
    try:
        await memory_bank_handler.service.delete_memory(
            app_name=f"{agent_id}_app", user_id=config.USER_ID, memory_id=memory_id
        )
        return {"status": "ok", "deleted": 1}
    except Exception as e:
        return {"status": "error", "message": str(e)}


@agent_router.delete("/memories/all")
async def delete_all_memories(agent_id: str = Query(..., description="Agent ID")) -> dict:
    """Delete all memory facts of the given agent's user scope."""
    if memory_bank_handler.service is None:
        return {"status": "error", "message": "Memory bank not available"}
    try:
        deleted = await memory_bank_handler.service.delete_all_memories(
            app_name=f"{agent_id}_app", user_id=config.USER_ID
        )
        return {"status": "ok", "deleted": deleted}
    except Exception as e:
        return {"status": "error", "message": str(e)}


# ── RAG corpus management ───────────────────────────────────────────────


@agent_router.get("/rag/files")
async def get_rag_files() -> dict:
    """List all files in the RAG corpus."""
    try:
        corpus_exists = await rag_engine_handler.find_corpus() is not None
        files = await rag_engine_handler.list_files() if corpus_exists else []
        return {"files": files, "corpus_exists": corpus_exists}
    except Exception as e:
        return {"files": [], "error": str(e)}


class RagImportRequest(BaseModel):
    gcs_uris: list[str]
    create_corpus: bool = False  # confirmation, because a corpus causes running costs


@agent_router.post("/rag/import")
async def import_rag_files(body: RagImportRequest) -> dict:
    """Import files from GCS URIs into the RAG corpus."""
    try:
        if not body.create_corpus and await rag_engine_handler.find_corpus() is None:
            return {"status": "confirm_create", "message": "There is no RAG corpus yet."}
    except Exception as e:
        return {"status": "error", "message": str(e)}
    return await rag_engine_handler.import_files(body.gcs_uris)


@agent_router.delete("/rag/files")
async def delete_rag_file(
    file_name: str = Query(..., description="RAG file resource name"),
) -> dict:
    """Delete a file from the RAG corpus."""
    return await rag_engine_handler.delete_file(file_name)
