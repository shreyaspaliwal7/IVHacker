from __future__ import annotations

from dataclasses import asdict

from fastapi import APIRouter, File, HTTPException, Request, UploadFile, status
from pydantic import BaseModel, Field

from services.context_memory import ContextMemory
from services.prompt_builder import list_styles
from services.rag_engine import RagEngine
from services.supabase_sync import SupabaseSyncService

router = APIRouter(tags=["documents-and-styles"])


class RagSearchRequest(BaseModel):
    query: str = Field(min_length=1, max_length=2000)
    top_k: int = Field(default=3, ge=1, le=10)
    session_id: str | None = Field(default=None, max_length=64)


class DocumentToggleRequest(BaseModel):
    is_active: bool


def _rag(request: Request) -> RagEngine:
    return request.app.state.rag_engine


def _memory(request: Request) -> ContextMemory:
    return request.app.state.context_memory


def _sync(request: Request) -> SupabaseSyncService:
    return request.app.state.supabase_sync


@router.post("/api/documents/upload", status_code=status.HTTP_201_CREATED)
async def upload_document(request: Request, file: UploadFile = File(...)) -> dict[str, object]:
    filename = (file.filename or "untitled.txt").strip()
    raw_bytes = await file.read()
    if not raw_bytes:
        raise HTTPException(status_code=400, detail="Uploaded file is empty")
    try:
        return _rag(request).ingest_document(filename=filename, raw_bytes=raw_bytes)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.get("/api/documents")
def list_documents(request: Request, session_id: str | None = None) -> list[dict[str, object]]:
    return _rag(request).list_documents(session_id=session_id)


@router.get("/api/documents/{document_id}/chunks")
def get_document_chunks(request: Request, document_id: int) -> list[dict[str, object]]:
    chunks = _rag(request).get_document_chunks(document_id)
    if chunks is None:
        raise HTTPException(status_code=404, detail="Document not found")
    return chunks


@router.patch("/api/documents/{document_id}")
def toggle_document(
    request: Request,
    document_id: int,
    payload: DocumentToggleRequest,
) -> dict[str, object]:
    updated = _rag(request).set_document_active(document_id, payload.is_active)
    if updated is None:
        raise HTTPException(status_code=404, detail="Document not found")
    return updated


@router.patch("/api/sessions/{session_id}/documents/{document_id}")
def toggle_session_document(
    request: Request,
    session_id: str,
    document_id: int,
    payload: DocumentToggleRequest,
) -> dict[str, object]:
    updated = _rag(request).set_session_document_active(session_id, document_id, payload.is_active)
    if updated is None:
        raise HTTPException(status_code=404, detail="Document not found")
    return updated


@router.delete("/api/documents/{document_id}")
def delete_document(request: Request, document_id: int) -> dict[str, object]:
    deleted = _rag(request).delete_document(document_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="Document not found")
    return {"deleted": True, "id": document_id}


@router.post("/api/documents/search")
def search_documents(request: Request, payload: RagSearchRequest) -> dict[str, object]:
    result = _rag(request).search_top_k(
        payload.query,
        top_k=payload.top_k,
        session_id=payload.session_id,
    )
    return {
        "query": payload.query,
        "retrieval_ms": result.retrieval_ms,
        "chunks": [asdict(c) for c in result.chunks],
    }


@router.get("/api/styles")
def get_styles() -> list[dict[str, str]]:
    return list_styles()


@router.get("/api/sync/status")
def get_sync_status(request: Request) -> dict[str, object]:
    return _sync(request).status()


@router.post("/api/sessions/{session_id}/sync")
async def sync_session_to_cloud(request: Request, session_id: str) -> dict[str, object]:
    details = _memory(request).get_session_details(session_id)
    if details is None:
        raise HTTPException(status_code=404, detail="Session not found")
    return await _sync(request).sync_session(details)
