from __future__ import annotations

import asyncio
import base64
import time
from dataclasses import asdict
from typing import Literal

from fastapi import APIRouter, Body, HTTPException, Request, status
from pydantic import BaseModel, Field

from services.audio_capture import AudioCaptureService
from services.context_memory import ContextMemory, Speaker
from services.key_router import AllProvidersFailedError, KeyRouter
from services.prompt_builder import PromptBuilder
from services.screen_capture import ScreenCaptureService
from services.transcriber import TranscriberService
from services.ws_hub import WebSocketHub

router = APIRouter(tags=["capture"])


class ScreenCaptureRequest(BaseModel):
    session_id: str | None = Field(default=None, max_length=64)
    monitor_index: int = Field(default=1, ge=0, le=16)
    quality: int | None = Field(default=None, ge=10, le=100)
    run_ocr: bool = False
    analyze: bool = False
    instruction: str | None = Field(default=None, max_length=2000)


class AudioStartRequest(BaseModel):
    session_id: str = Field(default="default-meeting", min_length=1, max_length=64)


class AudioIngestRequest(BaseModel):
    session_id: str = Field(default="default-meeting", min_length=1, max_length=64)
    speaker: Literal["You", "Other"]
    audio_base64: str = Field(min_length=4)


@router.post("/api/capture/screen")
async def capture_screen(
    request: Request,
    payload: ScreenCaptureRequest | None = Body(default=None),
) -> dict[str, object]:
    opts = payload or ScreenCaptureRequest()
    screen_capture: ScreenCaptureService = request.app.state.screen_capture
    ws_hub: WebSocketHub = request.app.state.ws_hub
    memory: ContextMemory = request.app.state.context_memory
    key_router: KeyRouter = request.app.state.key_router

    try:
        frame = screen_capture.capture(
            session_id=opts.session_id,
            monitor_index=opts.monitor_index,
            quality=opts.quality,
            run_ocr=opts.run_ocr,
        )
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Screen capture failed: {exc}",
        )

    if opts.session_id:
        memory.ensure_session(opts.session_id)
        await ws_hub.broadcast(
            opts.session_id,
            {
                "type": "screen_captured",
                "session_id": opts.session_id,
                "width": frame.width,
                "height": frame.height,
                "quality": frame.quality,
                "byte_size": len(frame.jpeg_bytes),
                "captured_at": frame.captured_at,
                "ocr_text": frame.ocr_text,
            },
        )

    analysis: dict[str, object] | None = None
    if opts.analyze:
        session_id = opts.session_id or "default-meeting"
        memory.ensure_session(session_id)
        prompt_builder: PromptBuilder = request.app.state.prompt_builder
        assembled = prompt_builder.build_prompt(
            session_id=session_id,
            current_question=opts.instruction
            or "Analyze the attached screen capture and assist [You] concisely.",
            has_screen_context=True,
            screen_ocr_hint=frame.ocr_text,
        )
        t0 = time.perf_counter()
        try:
            res = await key_router.generate(
                assembled.messages,
                image_bytes=frame.jpeg_bytes,
                ocr_fallback_fn=screen_capture.extract_text_from_jpeg,
            )
        except AllProvidersFailedError as exc:
            raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc))
        latency_ms = max(1, int(round((time.perf_counter() - t0) * 1000.0)))

        saved_turn = memory.add_turn(
            session_id=session_id,
            speaker="AI",
            content=res.text,
            provider=res.provider,
            model=res.model,
            key_id=res.key_id,
            latency_ms=latency_ms,
        )
        analysis = {
            "turn": asdict(saved_turn),
            "style": assembled.style_name,
            "latency_ms": latency_ms,
            "rag_retrieval_ms": assembled.rag_retrieval_ms,
            "rag_chunks": [asdict(c) for c in assembled.rag_chunks],
            "routing": {
                "tier_id": res.tier_id,
                "tier_display_name": res.tier_display_name,
                "provider": res.provider,
                "model": res.model,
                "key_label": res.key_label,
                "attempts": [asdict(a) for a in res.attempts],
            },
        }
        await ws_hub.broadcast(
            session_id,
            {
                "type": "ai_response",
                "session_id": session_id,
                **analysis,
            },
        )

    return {
        "session_id": frame.session_id,
        "width": frame.width,
        "height": frame.height,
        "quality": frame.quality,
        "byte_size": len(frame.jpeg_bytes),
        "monitor_index": frame.monitor_index,
        "captured_at": frame.captured_at,
        "image_base64": frame.base64_jpeg,
        "ocr_text": frame.ocr_text,
        "analysis": analysis,
    }


@router.get("/api/audio/devices")
def list_audio_devices() -> dict[str, object]:
    try:
        return AudioCaptureService.list_devices()
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Unable to enumerate audio devices: {exc}")


@router.get("/api/audio/status")
def audio_status(request: Request) -> dict[str, object]:
    audio_capture: AudioCaptureService = request.app.state.audio_capture
    return audio_capture.status()


@router.post("/api/audio/start")
async def start_audio_capture(request: Request, payload: AudioStartRequest) -> dict[str, object]:
    audio_capture: AudioCaptureService = request.app.state.audio_capture
    transcriber: TranscriberService = request.app.state.transcriber
    ws_hub: WebSocketHub = request.app.state.ws_hub
    memory: ContextMemory = request.app.state.context_memory

    session_id = payload.session_id.strip()
    memory.ensure_session(session_id)
    loop = asyncio.get_running_loop()

    async def handle_chunk(speaker: Speaker, wav_bytes: bytes) -> None:
        await transcriber.process_and_publish(
            session_id=session_id,
            speaker=speaker,
            wav_bytes=wav_bytes,
            ws_hub=ws_hub,
        )

    try:
        started = audio_capture.start(session_id=session_id, loop=loop, on_chunk=handle_chunk)
    except Exception as exc:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(exc))

    await ws_hub.broadcast(session_id, {"type": "audio_status", **started})
    return started


@router.post("/api/audio/stop")
async def stop_audio_capture(request: Request) -> dict[str, object]:
    audio_capture: AudioCaptureService = request.app.state.audio_capture
    ws_hub: WebSocketHub = request.app.state.ws_hub
    stopped = audio_capture.stop()
    if stopped.get("session_id"):
        await ws_hub.broadcast(str(stopped["session_id"]), {"type": "audio_status", **stopped})
    return stopped


@router.post("/api/audio/ingest")
async def ingest_audio_chunk(request: Request, payload: AudioIngestRequest) -> dict[str, object]:
    transcriber: TranscriberService = request.app.state.transcriber
    ws_hub: WebSocketHub = request.app.state.ws_hub
    try:
        wav_bytes = base64.b64decode(payload.audio_base64)
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid base64 audio payload")

    return await transcriber.process_and_publish(
        session_id=payload.session_id.strip(),
        speaker=payload.speaker,
        wav_bytes=wav_bytes,
        ws_hub=ws_hub,
    )
