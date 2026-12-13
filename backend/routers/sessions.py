from __future__ import annotations

import time
import uuid
from dataclasses import asdict
from typing import Literal

from fastapi import APIRouter, HTTPException, Request, status
from pydantic import BaseModel, Field

from services.context_memory import ContextMemory
from services.key_router import AllProvidersFailedError, KeyRouter
from services.prompt_builder import PromptBuilder, STYLE_TEMPLATES
from services.screen_capture import ScreenCaptureService
from services.ws_hub import WebSocketHub

router = APIRouter(prefix="/api/sessions", tags=["sessions"])


class SessionCreateRequest(BaseModel):
    id: str | None = Field(default=None, max_length=64)
    title: str = Field(default="Live Meeting", max_length=120)
    active_style: str = Field(default="Short Bullets", max_length=64)


class StyleUpdateRequest(BaseModel):
    style: str = Field(min_length=1, max_length=64)


class PinUpdateRequest(BaseModel):
    is_pinned: bool


class TurnCreateRequest(BaseModel):
    speaker: Literal["You", "Other", "AI"]
    content: str = Field(min_length=1, max_length=8000)


class AssistRequest(BaseModel):
    instruction: str | None = Field(default=None, max_length=2000)
    system_prompt: str | None = Field(default=None, max_length=2000)
    style: str | None = Field(default=None, max_length=64)
    include_screen: bool = True


def _memory(request: Request) -> ContextMemory:
    return request.app.state.context_memory


def _router(request: Request) -> KeyRouter:
    return request.app.state.key_router


def _prompt_builder(request: Request) -> PromptBuilder:
    return request.app.state.prompt_builder


def _validate_style_name(raw_style: str) -> str:
    for canonical in STYLE_TEMPLATES:
        if canonical.lower() == raw_style.strip().lower():
            return canonical
    raise HTTPException(
        status_code=400,
        detail=f"Unknown style {raw_style!r}. Valid styles: {list(STYLE_TEMPLATES.keys())}",
    )


@router.get("")
def list_sessions(request: Request) -> list[dict[str, object]]:
    return _memory(request).list_sessions()


@router.post("", status_code=status.HTTP_201_CREATED)
def create_session(request: Request, payload: SessionCreateRequest) -> dict[str, str]:
    session_id = (payload.id or "").strip() or str(uuid.uuid4())
    style = _validate_style_name(payload.active_style)
    return _memory(request).ensure_session(
        session_id=session_id,
        title=payload.title,
        active_style=style,
    )


@router.get("/{session_id}")
def get_session_details(request: Request, session_id: str) -> dict[str, object]:
    details = _memory(request).get_session_details(session_id)
    if details is None:
        raise HTTPException(status_code=404, detail="Session not found")
    return details


@router.patch("/{session_id}/style")
async def update_session_style(
    request: Request,
    session_id: str,
    payload: StyleUpdateRequest,
) -> dict[str, object]:
    canonical = _validate_style_name(payload.style)
    session = _memory(request).set_session_style(session_id, canonical)
    ws_hub: WebSocketHub = request.app.state.ws_hub
    await ws_hub.broadcast(
        session_id,
        {"type": "style_updated", "session_id": session_id, "active_style": canonical},
    )
    return session


@router.patch("/{session_id}/turns/{turn_id}/pin")
def update_turn_pin(
    request: Request,
    session_id: str,
    turn_id: int,
    payload: PinUpdateRequest,
) -> dict[str, object]:
    updated = _memory(request).set_turn_pinned(session_id, turn_id, payload.is_pinned)
    if updated is None:
        raise HTTPException(status_code=404, detail="Turn not found")
    return asdict(updated)


@router.get("/{session_id}/turns")
def get_session_turns(request: Request, session_id: str) -> dict[str, object]:
    memory = _memory(request)
    session = memory.ensure_session(session_id)
    all_turns = memory.get_all_turns(session_id)
    recent_turns = memory.get_recent_turns(session_id, limit=10)
    return {
        "session": session,
        "total_turns": len(all_turns),
        "window_size": memory.window_size,
        "recent_turns": [asdict(t) for t in recent_turns],
        "all_turns": [asdict(t) for t in all_turns],
    }


@router.post("/{session_id}/turns", status_code=status.HTTP_201_CREATED)
def add_turn(request: Request, session_id: str, payload: TurnCreateRequest) -> dict[str, object]:
    try:
        record = _memory(request).add_turn(
            session_id=session_id,
            speaker=payload.speaker,
            content=payload.content,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return asdict(record)


@router.post("/{session_id}/assist")
async def assist_session(request: Request, session_id: str, payload: AssistRequest) -> dict[str, object]:
    memory = _memory(request)
    key_router = _router(request)
    prompt_builder = _prompt_builder(request)
    screen_capture: ScreenCaptureService = request.app.state.screen_capture
    ws_hub: WebSocketHub = request.app.state.ws_hub

    requested_style = _validate_style_name(payload.style) if payload.style else None
    latest_frame = screen_capture.get_latest_frame(session_id) if payload.include_screen else None

    assembled = prompt_builder.build_prompt(
        session_id=session_id,
        style_name=requested_style,
        current_question=payload.instruction,
        system_prompt=payload.system_prompt,
        has_screen_context=latest_frame is not None,
        screen_ocr_hint=latest_frame.ocr_text if latest_frame else None,
    )

    t0 = time.perf_counter()
    try:
        result = await key_router.generate(
            assembled.messages,
            image_bytes=latest_frame.jpeg_bytes if latest_frame else None,
            ocr_fallback_fn=screen_capture.extract_text_from_jpeg if latest_frame else None,
        )
    except AllProvidersFailedError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
        )
    latency_ms = max(1, int(round((time.perf_counter() - t0) * 1000.0)))

    saved_turn = memory.add_turn(
        session_id=session_id,
        speaker="AI",
        content=result.text,
        provider=result.provider,
        model=result.model,
        key_id=result.key_id,
        latency_ms=latency_ms,
    )

    response_payload = {
        "turn": asdict(saved_turn),
        "style": assembled.style_name,
        "latency_ms": latency_ms,
        "rag_retrieval_ms": assembled.rag_retrieval_ms,
        "rag_chunks": [asdict(c) for c in assembled.rag_chunks],
        "routing": {
            "tier_id": result.tier_id,
            "tier_display_name": result.tier_display_name,
            "provider": result.provider,
            "model": result.model,
            "key_id": result.key_id,
            "key_label": result.key_label,
            "used_screen_frame": latest_frame is not None,
            "attempts": [asdict(a) for a in result.attempts],
        },
        "context_turns_used": len(assembled.recent_turns),
    }

    await ws_hub.broadcast(
        session_id,
        {
            "type": "ai_response",
            "session_id": session_id,
            **response_payload,
        },
    )

    return response_payload
